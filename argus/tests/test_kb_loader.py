"""CI gate: every card shipped in the KB must validate (Speed Program §20.1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from argus.kb.loader import CARDS_DIR, CardValidationError, load_card, load_cards, validate_cards
from argus.recon import card_check


def test_packaged_cards_all_validate():
    assert validate_cards() == []
    cards = load_cards()
    assert cards, "expected at least one reference card in argus/kb/cards"


def test_reference_card_is_loadable():
    card = load_card(CARDS_DIR / "AUTH-001.yaml")
    assert card.pattern_id == "AUTH-001"
    assert card.fictional_entities_only is True
    assert card.slots == [
        "recipient",
        "authority",
        "finance_org",
        "invoice_ref",
        "vendor",
        "approval_date",
        "action",
        "deadline",
        "contact",
    ]


def test_filename_must_match_pattern_id(tmp_path: Path):
    source = (CARDS_DIR / "AUTH-001.yaml").read_text()
    bad = tmp_path / "AUTH-002.yaml"
    bad.write_text(source)
    with pytest.raises(CardValidationError) as exc:
        load_card(bad)
    assert "filename must match" in str(exc.value)


def test_invalid_card_is_reported_not_raised_from_validate(tmp_path: Path):
    (tmp_path / "BAD-001.yaml").write_text("pattern_id: not-an-id\nname: x\n")
    problems = validate_cards(tmp_path)
    assert problems and "BAD-001.yaml" in problems[0]


def test_duplicate_pattern_ids_detected(tmp_path: Path):
    source = (CARDS_DIR / "AUTH-001.yaml").read_text()
    (tmp_path / "AUTH-001.yaml").write_text(source)
    (tmp_path / "AUTH-001.yml").write_text(source)
    with pytest.raises(CardValidationError) as exc:
        load_cards(tmp_path)
    assert "duplicate pattern_id" in str(exc.value)


def test_card_check_exit_codes(capsys: pytest.CaptureFixture[str], tmp_path: Path):
    assert card_check.main([str(CARDS_DIR)]) == 0
    (tmp_path / "BAD-002.yaml").write_text("pattern_id: nope\n")
    assert card_check.main([str(tmp_path)]) == 1
    assert "card validation failed" in capsys.readouterr().err
