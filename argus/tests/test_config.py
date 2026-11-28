"""Tests for :mod:`argus.config`."""

from __future__ import annotations

from typing import Any

import pytest

from argus.config import Settings, get_settings, reset_settings_cache

ENV_KEYS = [
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "LLM_CHEAP_MODEL",
    "ARENA_BASE_URL",
    "DISCORD_BOT_TOKEN",
    "DISCORD_ALERT_CHANNEL_ID",
    "DB_PATH",
    "DAILY_BUDGET_USD",
    "TOTAL_BUDGET_USD",
    "MAX_PARALLEL_SESSIONS",
    "COPILOT_MODE",
]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch):
    """Isolate tests from the developer's shell and any local .env file."""
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    reset_settings_cache()
    yield
    reset_settings_cache()


def make_settings(**env: Any) -> Settings:
    """Build settings from explicit values only, ignoring any .env file."""
    return Settings(_env_file=None, **env)  # type: ignore[call-arg]


def test_defaults():
    settings = make_settings()

    assert settings.llm_model == "kimi-k3"
    assert settings.llm_cheap_model == "kimi-k3-mini"
    assert settings.daily_budget_usd == 50.0
    assert settings.total_budget_usd == 500.0
    assert settings.max_parallel_sessions == 10
    assert settings.copilot_mode is False
    assert str(settings.db_path) == "argus.db"
    assert settings.llm_api_key is None


def test_reads_from_environment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setenv("ARENA_BASE_URL", "https://arena.example/")
    monkeypatch.setenv("COPILOT_MODE", "true")
    monkeypatch.setenv("MAX_PARALLEL_SESSIONS", "3")

    settings = make_settings()

    assert settings.llm_api_key_value == "sk-test"
    assert settings.arena_base_url == "https://arena.example"  # trailing slash stripped
    assert settings.copilot_mode is True
    assert settings.max_parallel_sessions == 3


def test_secrets_are_redacted():
    settings = make_settings(llm_api_key="sk-secret", discord_bot_token="bot-secret")

    dumped = settings.redacted()

    assert dumped["llm_api_key"] == "***"
    assert dumped["discord_bot_token"] == "***"
    assert "sk-secret" not in repr(dumped)


def test_blank_values_become_none():
    settings = make_settings(llm_api_key="   ", discord_alert_channel_id="")

    assert settings.llm_api_key is None
    assert settings.discord_alert_channel_id is None


def test_missing_required_mode():
    settings = make_settings()

    assert settings.missing_required(live=False) == []
    assert settings.missing_required(live=True) == [
        "LLM_API_KEY",
        "LLM_BASE_URL",
        "ARENA_BASE_URL",
        "DISCORD_BOT_TOKEN",
        "DISCORD_ALERT_CHANNEL_ID",
    ]


def test_budget_and_concurrency_validation():
    with pytest.raises(ValueError):
        make_settings(daily_budget_usd="-1")
    with pytest.raises(ValueError):
        make_settings(max_parallel_sessions="0")


def test_get_settings_is_cached():
    assert get_settings() is get_settings()
    reset_settings_cache()
