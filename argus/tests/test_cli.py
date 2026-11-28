"""Smoke tests for the operator CLI skeleton."""

from __future__ import annotations

import pytest

from argus.control import cli


def test_parser_requires_a_command(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args([])
    assert "usage" in capsys.readouterr().err.lower()


def test_parser_rejects_conflicting_modes():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["run", "--mock", "--live"])


def test_run_mock_needs_no_credentials(monkeypatch: pytest.MonkeyPatch):
    for key in ("LLM_API_KEY", "LLM_BASE_URL", "ARENA_BASE_URL"):
        monkeypatch.delenv(key, raising=False)

    assert cli.main(["run", "--mock"]) == 0


def test_run_live_reports_missing_config(monkeypatch: pytest.MonkeyPatch):
    for key in ("LLM_API_KEY", "LLM_BASE_URL", "ARENA_BASE_URL"):
        monkeypatch.delenv(key, raising=False)

    assert cli.main(["run", "--live"]) == 2


def test_config_command_exits_cleanly():
    assert cli.main(["config"]) == 0
