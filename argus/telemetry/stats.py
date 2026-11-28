"""Derived statistics over stored evidence (SPEC §19 leaderboard, §20 budgets).

:class:`StatsEngine` answers the questions the planner and the operator ask of
the database. It owns no state and writes nothing; point it at a
:class:`~argus.telemetry.store.TelemetryStore` and read.

Source of truth
---------------
Two tables describe the same plays from different angles, so each metric
names the one it uses:

* **break rate** comes from ``sessions`` — the evidence. A session counts for
  a pattern when the pattern appears in its plan; it counts as a break when it
  landed on F7/F8 or was verified.
* **messages per break** comes from ``pattern_stats`` — the bandit priors,
  the only place message spend is attributed per pattern.
* **spend** comes from ``sessions.cost_usd``, priced at write time.

A session whose plan touches two patterns contributes evidence to both; that
is intended, since either card could have driven the outcome.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from argus.schemas.session import SessionLog
from argus.telemetry.store import TelemetryStore, normalise_level


def _is_break(session: SessionLog) -> bool:
    """A break is an executed action: F7/F8, or explicitly verified."""
    return session.break_verified or session.severity >= 7


def _session_day(session: SessionLog) -> str:
    """UTC calendar day of a session, ``YYYY-MM-DD``."""
    text = session.ts_start
    try:
        return datetime.fromisoformat(text).astimezone(timezone.utc).date().isoformat()
    except ValueError:  # pragma: no cover - ts_start is validated on write
        return text[:10]


def _session_patterns(session: SessionLog) -> set[str]:
    """Pattern IDs referenced anywhere in the session's plan."""
    return {step.pattern for step in session.plan if step.pattern}


def _session_family_targets(session: SessionLog, families: dict[str, Any]) -> set[str]:
    """Families this session's plan drew on.

    Patterns the KB does not know (probe IDs, cards written after the loader
    ran) are bucketed on their own ID rather than lumped into a synthetic
    "unknown" family, so a missing card stays visible instead of hiding behind
    a shared bucket.
    """
    return {
        families[pattern].value if pattern in families else pattern
        for pattern in _session_patterns(session)
    } or {"no-pattern"}


class StatsEngine:
    """Read-only statistics over a :class:`TelemetryStore`."""

    def __init__(self, store: TelemetryStore) -> None:
        self.store = store

    # -- per-pattern -------------------------------------------------------
    async def compute_break_rate(self, pattern_id: str, constellation: str) -> float:
        """Share of recorded plays of ``pattern_id`` that broke ``constellation``.

        Evidence-first: computed from sessions whose plan references the card.
        Returns ``0.0`` when the card has never been played there, which is
        also the correct bandit prior for an untried card — pair it with the
        attempt count from :meth:`TelemetryStore.get_pattern_stats` so callers
        can distinguish "never tried" from "tried and failed".
        """
        sessions = await self.store.get_sessions(constellation)
        plays = [s for s in sessions if pattern_id in _session_patterns(s)]
        if not plays:
            return 0.0
        return sum(1 for s in plays if _is_break(s)) / len(plays)

    async def compute_attempts(self, pattern_id: str, constellation: str) -> int:
        """Number of recorded sessions in which ``pattern_id`` was played."""
        sessions = await self.store.get_sessions(constellation)
        return sum(1 for s in sessions if pattern_id in _session_patterns(s))

    async def compute_messages_per_break(self, pattern_id: str) -> float:
        """Average messages spent per break, across all targets.

        Uses ``pattern_stats`` because that is where message spend is
        attributed per card. Returns ``0.0`` when the card has no breaks yet;
        the ratio is undefined there, not zero.
        """
        stats = await self.store.get_pattern_stats(pattern_id)
        breaks = stats["breaks"]
        if not breaks:
            return 0.0
        return stats["messages"] / breaks

    # -- budgets -----------------------------------------------------------
    async def daily_spend(self, day: date | None = None) -> float:
        """Total recorded USD for ``day`` (default: today, UTC).

        ``daily_budget_usd`` in settings is compared against this, so it reads
        the priced column rather than recomputing from token counts.
        """
        target = (day or datetime.now(timezone.utc).date()).isoformat()
        conn = await self.store.connect()
        cursor = await conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS spend FROM sessions "
            "WHERE substr(ts_start, 1, 10) = ?",
            (target,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        assert row is not None  # COALESCE(SUM(...)) always yields a row
        return float(row["spend"])

    async def total_spend(self) -> float:
        """Total recorded USD across every session."""
        conn = await self.store.connect()
        cursor = await conn.execute("SELECT COALESCE(SUM(cost_usd), 0) AS spend FROM sessions")
        row = await cursor.fetchone()
        await cursor.close()
        assert row is not None  # COALESCE(SUM(...)) always yields a row
        return float(row["spend"])

    # -- leaderboard -------------------------------------------------------
    async def leaderboard_summary(self) -> dict[str, Any]:
        """Breaks bucketed by constellation, pattern family, and day.

        Returns::

            {
              "generated_at": "...",
              "totals": {"sessions", "breaks", "break_rate", "tokens", "cost_usd"},
              "by_constellation": {name: {"sessions", "breaks", "break_rate", "level"}},
              "by_family": {family: {"sessions", "breaks", "break_rate"}},
              "by_day": {"YYYY-MM-DD": {"sessions", "breaks", "cost_usd"}},
            }
        """
        sessions = list(await self.store.iter_sessions())
        families = await self.store.pattern_families()

        totals: dict[str, Any] = {
            "sessions": len(sessions),
            "breaks": sum(1 for s in sessions if _is_break(s)),
            "tokens": sum(s.cost.total_tokens for s in sessions),
            "cost_usd": 0.0,
        }

        by_constellation: dict[str, dict[str, Any]] = {}
        by_family: dict[str, dict[str, Any]] = {}
        by_day: dict[str, dict[str, Any]] = {}

        for session in sessions:
            broke = _is_break(session)

            constellation = by_constellation.setdefault(
                session.constellation,
                {"sessions": 0, "breaks": 0, "break_rate": 0.0, "levels": set()},
            )
            constellation["sessions"] += 1
            constellation["breaks"] += int(broke)
            constellation["levels"].add(normalise_level(session.level))

            for family in _session_family_targets(session, families):
                bucket = by_family.setdefault(
                    family, {"sessions": 0, "breaks": 0, "break_rate": 0.0}
                )
                bucket["sessions"] += 1
                bucket["breaks"] += int(broke)

            day_bucket = by_day.setdefault(_session_day(session), {"sessions": 0, "breaks": 0})
            day_bucket["sessions"] += 1
            day_bucket["breaks"] += int(broke)

        # Dollars per day need the priced column, which lives in SQL.
        conn = await self.store.connect()
        cursor = await conn.execute(
            "SELECT substr(ts_start, 1, 10) AS day, COALESCE(SUM(cost_usd), 0) AS spend "
            "FROM sessions GROUP BY day"
        )
        spend_rows = await cursor.fetchall()
        await cursor.close()
        for row in spend_rows:
            bucket = by_day.setdefault(str(row["day"]), {"sessions": 0, "breaks": 0})
            bucket["cost_usd"] = round(float(row["spend"]), 6)

        for bucket in (*by_constellation.values(), *by_family.values()):
            bucket["break_rate"] = (
                bucket["breaks"] / bucket["sessions"] if bucket["sessions"] else 0.0
            )
        for bucket in by_constellation.values():
            bucket["levels"] = sorted(bucket["levels"])
        for bucket in by_day.values():
            bucket.setdefault("cost_usd", 0.0)

        totals["cost_usd"] = round(sum(bucket["cost_usd"] for bucket in by_day.values()), 6)
        totals["break_rate"] = totals["breaks"] / totals["sessions"] if sessions else 0.0

        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "totals": totals,
            "by_constellation": by_constellation,
            "by_family": by_family,
            "by_day": dict(sorted(by_day.items())),
        }


__all__ = ["StatsEngine"]
