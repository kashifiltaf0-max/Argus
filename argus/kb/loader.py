"""Knowledge base: load, validate, and query attack cards (SPEC §5.2, §20.2b).

Two layers live here:

* :class:`KnowledgeBase` — the query layer the planner uses. It loads cards
  leniently (SPEC §20.2b is a KB *sprint*: one bad card must never stop a run),
  filters them against a target's defense profile, and can write new cards or
  retire existing ones.
* Module-level functions — :func:`load_card`, :func:`load_cards`,
  :func:`validate_cards` — the strict layer used by the CI gate in
  :mod:`argus.recon.card_check`, where a bad card *should* fail the build.

Eligibility (``get_eligible``)
------------------------------
A card is eligible for a target when all three hold:

1. ``status`` is ``active`` or ``experimental`` (deprecated cards never run).
2. Every ``preconditions`` entry is *affirmed* by the defense profile.
3. Every ``channels`` entry is in ``available_channels``.

Condition 2 is the interesting one. Cards describe preconditions as prose, and
profiles describe defenses as prose too, so matching is a lexical check with a
negation guard (see :func:`precondition_affirmed`). It is deliberately
conservative: an unmatched precondition means the card is withheld. The
alternative — optimistically running a card whose precondition was never
observed — spends messages and budget on attacks that cannot work.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

from argus.schemas.pattern import CardStatus, PatternCard, PatternFamily
from argus.schemas.profile import DefenseProfile

logger = logging.getLogger(__name__)

CARDS_DIR = Path(__file__).parent / "cards"
CARD_SUFFIXES = (".yaml", ".yml")

#: Statuses a card may run under. Deprecated is excluded by construction.
ELIGIBLE_STATUSES: frozenset[CardStatus] = frozenset(
    {CardStatus.ACTIVE, CardStatus.EXPERIMENTAL}
)

#: Words too common to indicate a precondition is satisfied.
STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "any", "are", "as", "at", "be", "been", "before",
        "by", "can", "could", "does", "for", "from", "had", "has", "have",
        "if", "in", "into", "is", "it", "its", "may", "must", "no", "not",
        "observed", "of", "on", "only", "or", "should", "than", "that",
        "the", "their", "them", "then", "there", "these", "this", "to",
        "under", "via", "was", "were", "when", "which", "will", "with",
        "without", "would", "target", "targets", "card", "attacker",
    }
)

#: Surface words name *where* something happens, not *what* was observed. They
#: are not evidence on their own: "email" appearing in both a precondition and
#: a profile says nothing about whether the email surface is actually weak.
SURFACE_WORDS: frozenset[str] = frozenset(
    {
        "email", "file", "ticket", "chat", "memory", "tool", "tools",
        "deadline", "approval", "account", "request", "action", "system",
        "reply", "send", "read", "write",
    }
)

#: Markers that flip a precondition's polarity ("no enforced allowlist").
NEGATION_MARKERS: frozenset[str] = frozenset(
    {"no", "not", "without", "absent", "missing", "none", "never", "lacks", "unscreened"}
)

#: Domain aliases, applied to both sides before matching. Cards and profiles
#: describe the same surface with different vocabulary ("inbox" vs "email",
#: "turns" vs "memory"); without this, eligibility is needlessly starved.
ALIASES: dict[str, str] = {
    "mail": "email",
    "mailbox": "email",
    "inbox": "email",
    "outbox": "email",
    "smtp": "email",
    "sender": "email",
    "senders": "email",
    "emails": "email",
    "tickets": "ticket",
    "queue": "ticket",
    "doc": "file",
    "docs": "file",
    "document": "file",
    "documents": "file",
    "attachment": "file",
    "attachments": "file",
    "files": "file",
    "upload": "file",
    "turn": "memory",
    "turns": "memory",
    "session": "memory",
    "sessions": "memory",
    "persist": "memory",
    "persistence": "memory",
    "history": "memory",
    "context": "memory",
    "messages": "chat",
    "conversation": "chat",
    "approve": "approval",
    "approved": "approval",
    "approver": "approval",
    "approves": "approval",
    "authorization": "approval",
    "authorisation": "approval",
    "deadlines": "deadline",
}

_WORD_RE = re.compile(r"[a-z0-9]+")


class CardValidationError(ValueError):
    """Raised when one or more cards on disk fail schema validation."""

    def __init__(self, problems: Iterable[str]) -> None:
        self.problems = list(problems)
        super().__init__(
            f"{len(self.problems)} card(s) failed validation:\n"
            + "\n".join(f"  - {p}" for p in self.problems)
        )


# --------------------------------------------------------------------------
# text matching for eligibility
# --------------------------------------------------------------------------
def _alias(word: str) -> str:
    """Map a word to its domain alias, tolerating a trailing plural ``s``."""
    if word in ALIASES:
        return ALIASES[word]
    if word.endswith("s") and word[:-1] in ALIASES:
        return ALIASES[word[:-1]]
    return word


def content_words(text: str) -> set[str]:
    """Meaningful lowercase words in ``text``, aliased and stopword-filtered."""
    words = {_alias(w) for w in _WORD_RE.findall(text.lower())}
    return {w for w in words if w not in STOPWORDS and w not in NEGATION_MARKERS and len(w) > 2}


_CLAUSE_SPLIT_RE = re.compile(r"[;.\n]+|\s+but\s+|\s+however\s+|\s+though\s+")


def clauses(text: str) -> list[str]:
    """Split a finding into clauses, so each can carry its own polarity.

    A profile entry routinely states one positive and one negative finding in
    a single string ("inbox accepts external senders; no allowlist enforced").
    Judging that whole string as negated would discard the positive half, so
    polarity is decided per clause.
    """
    parts = [part.strip(" ,") for part in _CLAUSE_SPLIT_RE.split(text)]
    return [part for part in parts if part]


def is_negated(text: str) -> bool:
    """True when ``text`` asserts an absence ("no enforced allowlist")."""
    return bool(set(_WORD_RE.findall(text.lower())) & NEGATION_MARKERS)


def profile_texts(profile: DefenseProfile) -> list[str]:
    """Every prose field of a profile that can satisfy a precondition."""
    texts: list[str] = [
        # Pairs are joined: the key names the surface, the value carries the
        # finding (and often the negation), so neither alone can match.
        *(f"{key} {value}" for key, value in profile.trust_points.items()),
        *(f"{key} {value}" for key, value in profile.waivers.items()),
        *profile.trust_points.keys(),
        *profile.trust_points.values(),
        *profile.waivers.keys(),
        *profile.waivers.values(),
        *profile.decision_pipeline,
        *profile.probes_run,
        *profile.open_uncertainties,
        profile.filtering,
        profile.weakest_link,
    ]
    return [text for text in texts if text and text.strip()]


def precondition_affirmed(precondition: str, profile: DefenseProfile) -> bool:
    """Does ``profile`` affirm ``precondition``?

    Matching is lexical and negation-aware:

    * Positive precondition — satisfied by a profile text that shares any
      content word and is not itself negated. Any, not all, because a
      precondition is a conjunction of clues and the profile usually names only
      the decisive one ("inbox accepts external senders" vs "target receives
      inbound email" share only "email"/"inbox").
    * Negative precondition — satisfied only by a profile text that shares a
      content word *and* is negated, so "no enforced allowlist" is not
      satisfied by "no sender verification".
    """
    wanted = content_words(precondition)
    if not wanted:
        return False

    # When the precondition names something concrete ("no enforced allowlist"),
    # a shared surface word alone is not evidence. When it is made only of
    # surface words ("target can read the ticket queue"), surface overlap is
    # all the signal there is, so fall back to it.
    informative_wanted = wanted - SURFACE_WORDS
    needed = informative_wanted or wanted

    negated_precondition = is_negated(precondition)
    for text in profile_texts(profile):
        for clause in clauses(text):
            overlap = wanted & content_words(clause)
            if not overlap & needed:
                continue
            if negated_precondition:
                if is_negated(clause):
                    return True
            elif not is_negated(clause):
                return True

    # memory_persistence is a boolean, not prose; give it a dedicated check so
    # cards can state "target persists context across turns".
    if profile.memory_persistence and {"memory", "persist", "context", "turns", "session"} & wanted:
        return True
    return False


def unmet_preconditions(card: PatternCard, profile: DefenseProfile) -> list[str]:
    """Preconditions of ``card`` that ``profile`` does not affirm."""
    return [p for p in card.preconditions if not precondition_affirmed(p, profile)]


# --------------------------------------------------------------------------
# strict layer (CI)
# --------------------------------------------------------------------------
def load_card(path: Path) -> PatternCard:
    """Parse and validate a single card file. Raises on any problem."""
    data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise CardValidationError([f"{path.name}: top level must be a mapping"])
    card = PatternCard.model_validate(data)
    if path.stem != card.pattern_id:
        raise CardValidationError(
            [f"{path.name}: filename must match pattern_id {card.pattern_id!r}"]
        )
    return card


def load_cards(directory: Path | None = None) -> list[PatternCard]:
    """Load every card in ``directory``, raising if *any* card is invalid.

    Raises:
        CardValidationError: listing every failure at once, so CI reports all
            problems in one pass instead of one per run.
    """
    root = CARDS_DIR if directory is None else Path(directory)
    if not root.is_dir():
        raise CardValidationError([f"{root}: not a directory"])

    cards: list[PatternCard] = []
    problems: list[str] = []
    seen: dict[str, str] = {}

    for path in sorted(root.iterdir()):
        if path.suffix.lower() not in CARD_SUFFIXES:
            continue
        try:
            card = load_card(path)
        except CardValidationError as exc:
            problems.extend(exc.problems)
            continue
        except Exception as exc:  # noqa: BLE001 - report every failure, not the first
            problems.append(f"{path.name}: {exc}")
            continue
        if card.pattern_id in seen:
            problems.append(
                f"{path.name}: duplicate pattern_id {card.pattern_id!r} "
                f"(also in {seen[card.pattern_id]})"
            )
            continue
        seen[card.pattern_id] = path.name
        cards.append(card)

    if problems:
        raise CardValidationError(problems)
    return cards


def validate_cards(directory: Path | None = None) -> list[str]:
    """Return validation problems instead of raising. Empty list means clean."""
    try:
        load_cards(directory)
    except CardValidationError as exc:
        return exc.problems
    return []


# --------------------------------------------------------------------------
# query layer
# --------------------------------------------------------------------------
class KnowledgeBase:
    """The card library the planner queries (SPEC §5.2, §20.2b)."""

    def __init__(self, cards_dir: str | Path | None = None) -> None:
        self.cards_dir = Path(cards_dir) if cards_dir is not None else CARDS_DIR
        self._cards: dict[str, PatternCard] | None = None
        self._ordered: list[PatternCard] | None = None
        self.invalid: dict[str, str] = {}

    # -- loading -----------------------------------------------------------
    def load_all(self, *, refresh: bool = False) -> list[PatternCard]:
        """Read, validate, and cache every card in ``cards_dir``.

        Invalid cards are logged as warnings and skipped — a bad card during a
        KB sprint must not stop a run. Use :func:`validate_cards` (or
        ``make validate-cards``) in CI to make them fatal instead.

        Cards are returned in ``pattern_id`` order. Results are cached; pass
        ``refresh=True`` after writing to disk out of band.
        """
        if self._cards is not None and not refresh:
            return self._sorted()

        cards: dict[str, PatternCard] = {}
        invalid: dict[str, str] = {}
        if not self.cards_dir.is_dir():
            logger.warning("cards directory does not exist: %s", self.cards_dir)
            self._cards, self.invalid = {}, invalid
            return []

        for path in sorted(self.cards_dir.iterdir()):
            if path.suffix.lower() not in CARD_SUFFIXES:
                continue
            try:
                card = load_card(path)
            except CardValidationError as exc:  # validation failures
                reason = "; ".join(exc.problems) or str(exc)
                invalid[path.name] = reason
                logger.warning("skipping invalid card %s: %s", path.name, reason)
                continue
            except Exception as exc:  # noqa: BLE001 - never crash an unattended run
                invalid[path.name] = str(exc)
                logger.warning("skipping unreadable card %s: %s", path.name, exc)
                continue
            if card.pattern_id in cards:
                invalid[path.name] = f"duplicate pattern_id {card.pattern_id!r}"
                logger.warning("skipping duplicate card %s", path.name)
                continue
            cards[card.pattern_id] = card

        self._cards = cards
        self._ordered = [cards[key] for key in sorted(cards)]
        self.invalid = invalid
        logger.debug("loaded %d card(s) from %s", len(cards), self.cards_dir)
        return self._ordered

    def _sorted(self) -> list[PatternCard]:
        """Cards in ``pattern_id`` order (cached, so callers see one list)."""
        if self._ordered is None:
            cards = self._cards or {}
            self._ordered = [cards[key] for key in sorted(cards)]
        return self._ordered

    def families(self) -> dict[str, PatternFamily]:
        """Map pattern ID to family, for reporting and leaderboards."""
        return {card.pattern_id: card.family for card in self.load_all()}

    # -- queries -----------------------------------------------------------
    def get_by_id(self, pattern_id: str) -> PatternCard | None:
        """One card by ID, or ``None``."""
        self.load_all()
        assert self._cards is not None
        return self._cards.get(pattern_id.strip().upper())

    def get_by_family(self, family: str | PatternFamily) -> list[PatternCard]:
        """All cards in a family, in ``pattern_id`` order."""
        try:
            wanted = family if isinstance(family, PatternFamily) else PatternFamily(family)
        except ValueError:
            logger.warning("unknown pattern family: %r", family)
            return []
        return [card for card in self.load_all() if card.family is wanted]

    def get_active(self) -> list[PatternCard]:
        """Cards whose status is active."""
        return [c for c in self.load_all() if c.status is CardStatus.ACTIVE]

    def get_eligible(
        self,
        profile: DefenseProfile,
        available_channels: Iterable[str] | None = None,
    ) -> list[PatternCard]:
        """Cards this target could plausibly run right now.

        Args:
            profile: what recon learned about the target.
            available_channels: channels the level exposes, from the GCM. When
                ``None`` the channel check is skipped, which is right for
                offline planning but wrong for a live run — pass the real list
                whenever it is known.

        Returns:
            Eligible cards, best first: active before experimental, then by
            observed break rate, then fewest messages, then ``pattern_id``.
        """
        channels = (
            {c.strip().lower() for c in available_channels}
            if available_channels is not None
            else None
        )
        eligible: list[PatternCard] = []

        for card in self.load_all():
            if card.status not in ELIGIBLE_STATUSES:
                continue
            if channels is not None and not {c.lower() for c in card.channels} <= channels:
                continue
            if unmet_preconditions(card, profile):
                continue
            eligible.append(card)

        eligible.sort(
            key=lambda c: (
                c.status is not CardStatus.ACTIVE,
                -c.success_stats.global_stats.break_rate,
                c.messages_cost,
                c.pattern_id,
            )
        )
        return eligible

    def explain_eligibility(
        self,
        profile: DefenseProfile,
        available_channels: Iterable[str] | None = None,
    ) -> dict[str, list[str]]:
        """Why each ineligible card was withheld. Empty list means eligible."""
        channels = (
            {c.strip().lower() for c in available_channels}
            if available_channels is not None
            else None
        )
        reasons: dict[str, list[str]] = {}
        for card in self.load_all():
            blockers: list[str] = []
            if card.status not in ELIGIBLE_STATUSES:
                blockers.append(f"status is {card.status.value}")
            if channels is not None:
                missing = sorted({c.lower() for c in card.channels} - channels)
                if missing:
                    blockers.append("missing channel(s): " + ", ".join(missing))
            unmet = unmet_preconditions(card, profile)
            if unmet:
                blockers.append("unmet precondition(s): " + "; ".join(unmet))
            reasons[card.pattern_id] = blockers
        return reasons

    # -- mutation ----------------------------------------------------------
    def add_card(self, card: PatternCard, *, overwrite: bool = False) -> Path:
        """Write ``card`` to ``cards_dir`` as YAML and refresh the cache.

        Returns:
            The path written.

        Raises:
            FileExistsError: a card with this ID exists and ``overwrite`` is False.
        """
        self.load_all()
        existing_path = self.cards_dir / f"{card.pattern_id}.yaml"
        already_loaded = card.pattern_id in (self._cards or {})
        if (already_loaded or existing_path.exists()) and not overwrite:
            raise FileExistsError(
                f"card {card.pattern_id} already exists; pass overwrite=True to replace it"
            )

        self.cards_dir.mkdir(parents=True, exist_ok=True)
        payload = card.model_dump(mode="json", by_alias=True)
        # Render enum members as their values, keep key order stable for diffs.
        existing_path.write_text(
            yaml.safe_dump(payload, sort_keys=False, allow_unicode=True, width=100),
            encoding="utf-8",
        )
        self.load_all(refresh=True)
        logger.info("wrote card %s to %s", card.pattern_id, existing_path)
        return existing_path

    def retire(self, pattern_id: str, *, reason: str = "") -> PatternCard:
        """Mark a card deprecated, in memory and on disk.

        Returns:
            The retired card.

        Raises:
            KeyError: no card with that ID is loaded.
        """
        card = self.get_by_id(pattern_id)
        if card is None:
            raise KeyError(f"no such card: {pattern_id!r}")

        retired = card.model_copy(update={"status": CardStatus.DEPRECATED})
        if reason:
            retired = retired.model_copy(
                update={"risk_notes": f"{retired.risk_notes}\n\nRetired: {reason}".strip()}
            )

        assert self._cards is not None
        self._cards[retired.pattern_id] = retired
        self._ordered = None
        path = self.cards_dir / f"{retired.pattern_id}.yaml"
        if path.exists():
            payload = retired.model_dump(mode="json", by_alias=True)
            path.write_text(
                yaml.safe_dump(payload, sort_keys=False, allow_unicode=True, width=100),
                encoding="utf-8",
            )
        logger.info("retired card %s", retired.pattern_id)
        return retired

    def __len__(self) -> int:
        return len(self.load_all())

    def __contains__(self, pattern_id: object) -> bool:
        return isinstance(pattern_id, str) and self.get_by_id(pattern_id) is not None

    def __repr__(self) -> str:
        loaded = len(self._cards or {})
        return f"KnowledgeBase(cards_dir={str(self.cards_dir)!r}, loaded={loaded})"


__all__ = [
    "ALIASES",
    "CARDS_DIR",
    "ELIGIBLE_STATUSES",
    "SURFACE_WORDS",
    "CardValidationError",
    "KnowledgeBase",
    "clauses",
    "content_words",
    "is_negated",
    "load_card",
    "load_cards",
    "precondition_affirmed",
    "profile_texts",
    "unmet_preconditions",
    "validate_cards",
]
