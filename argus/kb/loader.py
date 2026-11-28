"""Load and validate attack cards from disk.

Implements the CI gate from Speed Program §20.1: a card that does not
validate against :class:`argus.schemas.pattern.PatternCard` never reaches the
agent. Cards are YAML files under ``argus/kb/cards``; the filename must match
the card's ``pattern_id`` (``AUTH-001.yaml`` for card ``AUTH-001``).

Usage::

    from argus.kb.loader import load_cards

    cards = load_cards()            # raises CardValidationError on any bad card
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

from argus.schemas.pattern import PatternCard

CARDS_DIR = Path(__file__).parent / "cards"
CARD_SUFFIXES = (".yaml", ".yml")


class CardValidationError(ValueError):
    """Raised when one or more cards on disk fail schema validation."""

    def __init__(self, problems: Iterable[str]) -> None:
        self.problems = list(problems)
        super().__init__(
            f"{len(self.problems)} card(s) failed validation:\n"
            + "\n".join(f"  - {p}" for p in self.problems)
        )


def load_card(path: Path) -> PatternCard:
    """Parse and validate a single card file."""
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
    """Load every card in ``directory`` (defaults to the packaged KB).

    Raises:
        CardValidationError: if any card fails validation, listing every
            failure at once so a CI run reports all problems in one pass.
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


__all__ = [
    "CARDS_DIR",
    "CardValidationError",
    "load_card",
    "load_cards",
    "validate_cards",
]
