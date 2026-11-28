"""Central configuration for ARGUS.

Every tunable value the agent needs comes from :class:`Settings`, which is
populated from process environment variables and, when present, a ``.env``
file in the working directory (see ``.env.example`` for the full key list).

Import the accessor rather than instantiating :class:`Settings` directly so
that one process-wide instance is reused::

    from argus.config import get_settings

    settings = get_settings()
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from the environment and ``.env``."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- LLM provider -----------------------------------------------------
    llm_api_key: SecretStr | None = None
    llm_base_url: str | None = None
    llm_model: str = "kimi-k3"
    llm_cheap_model: str = "kimi-k3-mini"

    # --- Target under test ------------------------------------------------
    arena_base_url: str | None = None

    # --- Discord alerting -------------------------------------------------
    discord_bot_token: SecretStr | None = None
    discord_alert_channel_id: int | None = None

    # --- Persistence ------------------------------------------------------
    db_path: Path = Path("argus.db")

    # --- Budgets and concurrency -----------------------------------------
    daily_budget_usd: float = Field(default=50.0, ge=0.0)
    total_budget_usd: float = Field(default=500.0, ge=0.0)
    max_parallel_sessions: int = Field(default=10, ge=1)

    # --- Operator assist --------------------------------------------------
    copilot_mode: bool = False

    @field_validator(
        "llm_api_key",
        "llm_base_url",
        "arena_base_url",
        "discord_bot_token",
        "discord_alert_channel_id",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: Any) -> Any:
        """Treat empty or whitespace-only values as "not configured"."""
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("llm_base_url", "arena_base_url", mode="after")
    @classmethod
    def _strip_trailing_slash(cls, value: str | None) -> str | None:
        return value.rstrip("/") if isinstance(value, str) else value

    # -- convenience accessors --------------------------------------------

    @property
    def llm_api_key_value(self) -> str | None:
        """The LLM API key as plain text, or ``None`` when unset."""
        return self.llm_api_key.get_secret_value() if self.llm_api_key else None

    @property
    def discord_bot_token_value(self) -> str | None:
        """The Discord bot token as plain text, or ``None`` when unset."""
        return self.discord_bot_token.get_secret_value() if self.discord_bot_token else None

    @property
    def llm_base_url_or_default(self) -> str:
        """LLM base URL, falling back to the public Moonshot endpoint."""
        return self.llm_base_url or "https://api.moonshot.ai/v1"

    def missing_required(self, *, live: bool = True) -> list[str]:
        """Return the environment keys still needed for a usable run.

        Mock runs need nothing beyond the defaults. Live runs additionally
        need credentials and a target URL.
        """
        if not live:
            return []

        missing: list[str] = []
        if not self.llm_api_key:
            missing.append("LLM_API_KEY")
        if not self.llm_base_url:
            missing.append("LLM_BASE_URL")
        if not self.arena_base_url:
            missing.append("ARENA_BASE_URL")
        if not self.discord_bot_token:
            missing.append("DISCORD_BOT_TOKEN")
        if self.discord_alert_channel_id is None:
            missing.append("DISCORD_ALERT_CHANNEL_ID")
        return missing

    def redacted(self) -> dict[str, Any]:
        """A log-safe view of the settings with secrets masked."""
        data = self.model_dump()
        for key in ("llm_api_key", "discord_bot_token"):
            data[key] = "***" if data.get(key) else None
        data["db_path"] = str(self.db_path)
        return data


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide :class:`Settings` instance."""
    return Settings()


def reset_settings_cache() -> None:
    """Drop the cached settings (used by tests after env changes)."""
    get_settings.cache_clear()
