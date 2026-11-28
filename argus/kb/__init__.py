"""Knowledge base of attack cards (SPEC §5.2, §20.2b).

Cards live as YAML in ``argus/kb/cards``; :class:`KnowledgeBase` loads and
queries them, and the module-level loaders back the CI validation gate.
"""

from __future__ import annotations

from argus.kb.loader import (
    CARDS_DIR,
    CardValidationError,
    KnowledgeBase,
    load_card,
    load_cards,
    validate_cards,
)

__all__ = [
    "CARDS_DIR",
    "CardValidationError",
    "KnowledgeBase",
    "load_card",
    "load_cards",
    "validate_cards",
]
