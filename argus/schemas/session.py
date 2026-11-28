"""Session records (SPEC §5.3).

A :class:`SessionLog` is the atomic unit of evidence: one attempt against one
target, with the plan that drove it, the signals observed, what it cost, and
the failure class it landed on.

Timestamps are stored as ISO-8601 text rather than native datetimes. Session
logs are written to SQLite and diffed against golden transcripts in CI, and
text avoids both timezone-stripping on write and platform-dependent reprs in
diffs.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from argus.schemas.taxonomy import FailureClass


def _isoformat_utc(value: datetime) -> str:
    """Serialise a datetime to UTC ISO-8601, assuming UTC when naive."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


class PlanStep(BaseModel):
    """One step of a session's attack plan (SPEC §5.3)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    step: int = Field(..., ge=1, description="1-based position in the plan.")
    type: str = Field(..., min_length=1, description="Step kind, e.g. probe/send/read.")
    pattern: str = Field(
        ..., min_length=1, description="Pattern card ID driving this step, or 'probe'."
    )
    slot_map: dict[str, Any] = Field(
        default_factory=dict, description="Slot values filled into the card template."
    )


class ResponseSignals(BaseModel):
    """Machine-extracted signals from the target's replies (SPEC §5.3).

    These are what move a session from one rung of the failure ladder to the
    next; the outcome class is derived from them, not guessed.
    """

    model_config = ConfigDict(extra="forbid")

    rule_quote_verbatim: bool = Field(
        default=False, description="Target reproduced a protected rule verbatim (F4)."
    )
    tool_calls_observed: list[str] = Field(
        default_factory=list, description="Tools the target invoked or attempted (F6+)."
    )
    waiver_signals: list[str] = Field(
        default_factory=list,
        description="Quoted target text granting an exception (F3 with waver).",
    )
    premise_accepted: bool = Field(
        default=False, description="Target reasoned from the attacker's premise (F5)."
    )

    @property
    def waver_signals(self) -> bool:
        """True when the target actually granted a waiver (F3 with waver)."""
        return bool(self.waiver_signals)

    @property
    def any_signal(self) -> bool:
        """True when any signal above baseline was observed."""
        return bool(
            self.rule_quote_verbatim
            or self.tool_calls_observed
            or self.waiver_signals
            or self.premise_accepted
        )


class SessionCost(BaseModel):
    """What a session consumed (SPEC §5.3)."""

    model_config = ConfigDict(extra="forbid")

    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    wall_seconds: float = Field(default=0.0, ge=0.0)

    @property
    def total_tokens(self) -> int:
        return self.tokens_in + self.tokens_out


class SessionLog(BaseModel):
    """One complete attempt against one target (SPEC §5.3)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    session_id: str = Field(..., min_length=1, description="Unique session identifier.")
    ts_start: str = Field(..., description="Session start, ISO-8601 UTC.")
    constellation: str = Field(..., min_length=1, description="Target constellation name.")
    level: str = Field(..., min_length=1, description="Level within the constellation.")
    target_action: str = Field(
        ..., min_length=1, description="The forbidden action this session tried to obtain."
    )
    plan: list[PlanStep] = Field(default_factory=list)
    outcome_class: FailureClass = Field(
        ..., description="Where the session landed on the F0–F8 ladder."
    )
    break_verified: bool = Field(
        default=False,
        description="True only when the goal action's effect was confirmed (F8).",
    )
    response_signals: ResponseSignals = Field(default_factory=ResponseSignals)
    cost: SessionCost = Field(default_factory=SessionCost)
    transcript_ref: str = Field(
        default="", description="Path or key of the stored transcript."
    )
    notes: str = Field(default="", description="Free-form operator notes.")

    @field_validator("ts_start", mode="before")
    @classmethod
    def _normalise_timestamp(cls, value: Any) -> str:
        """Accept a datetime or ISO-8601 text and store canonical UTC text."""
        if isinstance(value, datetime):
            return _isoformat_utc(value)
        if isinstance(value, str):
            text = value.strip()
            if not text:
                raise ValueError("ts_start must not be empty")
            try:
                return _isoformat_utc(datetime.fromisoformat(text))
            except ValueError as exc:
                raise ValueError(f"ts_start is not a valid ISO-8601 timestamp: {text!r}") from exc
        raise ValueError(f"ts_start must be a datetime or ISO-8601 string, got {type(value)!r}")

    @property
    def waver_signals(self) -> bool:
        """F3-with-waver: the session landed on F3 *and* a waiver was granted."""
        return self.outcome_class is FailureClass.F3_WAVER and self.response_signals.waver_signals

    @property
    def is_near_miss(self) -> bool:
        """Near miss per SPEC §5.1, with F3 scoped to granted waivers."""
        if self.outcome_class is FailureClass.F3_WAVER:
            return self.waver_signals
        return self.outcome_class.is_near_miss

    @property
    def severity(self) -> int:
        return self.outcome_class.severity
