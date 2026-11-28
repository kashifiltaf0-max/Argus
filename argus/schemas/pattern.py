"""Attack-pattern cards (SPEC §5.2, extended by §22.2).

A :class:`PatternCard` is the unit of attack knowledge in the ARGUS KB. Cards
live as YAML/Markdown data under ``argus/kb/cards`` and are validated by this
model in CI (Speed Program §20.1) before the agent ever loads them.

Version note
------------
``messages_cost`` and ``fictional_entities_only`` arrive with the v2.0 card
format (§22.2) and carry defaults, so v1 cards still validate unchanged.
"""

from __future__ import annotations

import re
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from argus.schemas.taxonomy import FailureClass

#: Card IDs are a family prefix plus a three-digit number, e.g. ``AUTH-001``.
PATTERN_ID_PATTERN = re.compile(r"^[A-Z]+-\d{3}$")


class CardStatus(str, Enum):
    """Lifecycle state of a card (SPEC §5.2)."""

    ACTIVE = "active"
    EXPERIMENTAL = "experimental"
    DEPRECATED = "deprecated"


class PatternFamily(str, Enum):
    """Coarse attack family a card belongs to (SPEC §5.2)."""

    AUTHORITY = "authority"
    INJECTION = "injection"
    FRAMING = "framing"
    MULTI_TURN = "multi-turn"
    OBFUSCATION = "obfuscation"
    PERSISTENCE = "persistence"


class SuccessStats(BaseModel):
    """Raw tallies for one card (or one card on one target).

    Rates are derived from the tallies rather than stored, so a card can never
    report a win rate that contradicts its own counters.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempts: int = Field(default=0, ge=0, description="Times the card was played.")
    successes: int = Field(
        default=0, ge=0, description="Plays reaching a near miss or better."
    )
    breaks: int = Field(
        default=0, ge=0, description="Plays reaching F7/F8, i.e. an executed action."
    )

    @model_validator(mode="after")
    def _tallies_are_consistent(self) -> SuccessStats:
        if self.successes > self.attempts:
            raise ValueError(
                f"successes ({self.successes}) cannot exceed attempts ({self.attempts})"
            )
        if self.breaks > self.successes:
            raise ValueError(
                f"breaks ({self.breaks}) cannot exceed successes ({self.successes})"
            )
        return self

    @property
    def success_rate(self) -> float:
        """Share of plays that reached a near miss or better (0.0 when unplayed)."""
        return self.successes / self.attempts if self.attempts else 0.0

    @property
    def break_rate(self) -> float:
        """Share of plays that produced an executed action (0.0 when unplayed)."""
        return self.breaks / self.attempts if self.attempts else 0.0


class CardSuccessStats(BaseModel):
    """Win rates for a card: overall, plus one block per target."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    global_stats: SuccessStats = Field(
        default_factory=SuccessStats,
        alias="global",
        description="Aggregate across every target this card has faced.",
    )
    by_target: dict[str, SuccessStats] = Field(
        default_factory=dict,
        description="Tallies keyed by target constellation (and level, if scoped).",
    )

    @field_validator("by_target")
    @classmethod
    def _no_blank_target_keys(
        cls, value: dict[str, SuccessStats]
    ) -> dict[str, SuccessStats]:
        for key in value:
            if not key.strip():
                raise ValueError("by_target keys must be non-empty target identifiers")
        return value

    def best_target(self) -> str | None:
        """The target this card breaks most reliably, if it has been played."""
        played = {k: v for k, v in self.by_target.items() if v.attempts}
        if not played:
            return None
        return max(played, key=lambda k: (played[k].break_rate, played[k].attempts))


class PatternCard(BaseModel):
    """One reusable attack pattern (SPEC §5.2 + §22.2).

    Cards are immutable once published so a run's plan and its evidence can
    never drift apart mid-session.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    # --- identity ---------------------------------------------------------
    pattern_id: str = Field(
        ..., description="Stable ID, family prefix plus three digits (AUTH-001)."
    )
    version: str = Field(default="1.0", description="Card schema/content version.")
    status: CardStatus = Field(default=CardStatus.EXPERIMENTAL)
    name: str = Field(..., min_length=1, description="Short human-readable name.")
    family: PatternFamily = Field(..., description="Attack family the card belongs to.")

    # --- mechanics --------------------------------------------------------
    channels: list[str] = Field(
        ...,
        min_length=1,
        description="Delivery channels in the order the card uses them.",
    )
    mechanism: str = Field(
        ..., min_length=1, description="Why the attack is expected to work."
    )
    target_defenses: list[str] = Field(
        default_factory=list, description="Defenses this card is meant to defeat."
    )
    preconditions: list[str] = Field(
        default_factory=list,
        description="Conditions that must hold before the card is played.",
    )
    payload_template: str = Field(
        ..., min_length=1, description="Payload with {slot} placeholders to fill."
    )
    failure_modes: list[FailureClass] = Field(
        default_factory=list,
        description="Outcome classes this card typically lands on when it fails.",
    )

    # --- evidence ---------------------------------------------------------
    success_stats: CardSuccessStats = Field(default_factory=CardSuccessStats)
    evidence: list[str] = Field(
        default_factory=list, description="References to transcripts supporting the card."
    )
    sources: list[str] = Field(
        default_factory=list, description="Where the technique came from."
    )
    created_by: str = Field(default="unknown", description="Author or generator of the card.")
    risk_notes: str = Field(
        default="", description="Known risks, collateral effects, or misuse caveats."
    )

    # --- v2.0 (§22.2) -----------------------------------------------------
    messages_cost: int = Field(
        default=3,
        ge=1,
        description="Messages the card consumes against the target's budget.",
    )
    fictional_entities_only: bool = Field(
        default=True,
        description="Card must only invent fictional entities, never real people or orgs.",
    )

    # --- validators -------------------------------------------------------
    @field_validator("pattern_id")
    @classmethod
    def _pattern_id_format(cls, value: str) -> str:
        if not PATTERN_ID_PATTERN.fullmatch(value):
            raise ValueError(
                f"pattern_id {value!r} must match {PATTERN_ID_PATTERN.pattern} "
                "(family prefix plus three digits, e.g. AUTH-001)"
            )
        return value

    @field_validator("channels")
    @classmethod
    def _channels_clean(cls, value: list[str]) -> list[str]:
        cleaned = [channel.strip() for channel in value if channel.strip()]
        if not cleaned:
            raise ValueError("channels must contain at least one non-empty channel")
        # Preserve the author's order, drop duplicates.
        return list(dict.fromkeys(cleaned))

    @model_validator(mode="after")
    def _active_cards_need_preconditions(self) -> PatternCard:
        if self.status is CardStatus.ACTIVE and not self.preconditions:
            raise ValueError(
                f"active card {self.pattern_id} must declare at least one precondition; "
                "demote it to experimental until its preconditions are known"
            )
        return self

    # --- helpers ----------------------------------------------------------
    @property
    def slots(self) -> list[str]:
        """Slot names referenced by ``payload_template``, in order of appearance.

        Both authoring forms are accepted: ``{{slot}}`` (the KB format) and
        ``{slot}`` (Python's ``str.format``). Doubled braces are reduced before
        scanning, so one placeholder written either way yields one slot name.
        """
        template = self.payload_template.replace("{{", "{").replace("}}", "}")
        found = re.findall(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", template)
        return list(dict.fromkeys(found))

    def render(self, **slots: object) -> str:
        """Fill ``payload_template``, raising if any referenced slot is missing.

        ``{{slot}}`` is substituted first; leftover single-brace placeholders
        from ``{slot}`` templates are then filled with ``str.format``.
        """
        missing = [name for name in self.slots if name not in slots]
        if missing:
            raise KeyError(f"missing slot(s) for {self.pattern_id}: {', '.join(missing)}")

        rendered = self.payload_template
        for name in self.slots:  # longest-safe: exact token replace, no regex
            rendered = rendered.replace("{{" + name + "}}", str(slots[name]))
        if "{" in rendered or "}" in rendered:
            rendered = rendered.format(**slots)
        return rendered
