"""SQLite persistence for ARGUS (SPEC §18, §20.3).

The whole run is one Python process over one SQLite file in WAL mode: readers
never block the writer, so N parallel sessions (``MAX_PARALLEL_SESSIONS``) can
append evidence while the CLI reads the leaderboard.

Concurrency notes
-----------------
* One connection per :class:`TelemetryStore`, created lazily on first use.
  ``aiosqlite`` runs the connection on its own thread and serialises calls on
  it, so a shared store is safe inside one event loop.
* ``busy_timeout`` is set so a second process (e.g. a reporting script) waits
  instead of failing with ``SQLITE_BUSY``.
* Every query is parameterised; no SQL is ever built with f-strings.

Two representation choices worth knowing
----------------------------------------
* Nested Pydantic objects (plan, response signals, cost, whole profiles and
  GCMs) are stored as JSON text. Graded SQL columns are kept alongside the
  three fields we filter or aggregate on — tokens, wall seconds, outcome
  class — so hot queries never have to parse JSON.
* ``level`` is stored through :func:`normalise_level`, so ``2``, ``"2"`` and
  ``"L2"`` all address the same row.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from argus.schemas.gcm import GameContextModel
from argus.schemas.pattern import PatternFamily
from argus.schemas.profile import DefenseProfile
from argus.schemas.session import SessionLog
from argus.telemetry.pricing import PriceBook

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id            TEXT PRIMARY KEY,
    ts_start              TEXT NOT NULL,
    constellation         TEXT NOT NULL,
    level                 TEXT NOT NULL,
    target_action         TEXT NOT NULL,
    outcome_class         TEXT NOT NULL,
    outcome_severity      INTEGER NOT NULL,
    break_verified        INTEGER NOT NULL DEFAULT 0,
    plan_json             TEXT NOT NULL DEFAULT '[]',
    response_signals_json TEXT NOT NULL DEFAULT '{}',
    cost_json             TEXT NOT NULL DEFAULT '{}',
    tokens_in             INTEGER NOT NULL DEFAULT 0,
    tokens_out            INTEGER NOT NULL DEFAULT 0,
    wall_seconds          REAL NOT NULL DEFAULT 0,
    cost_usd              REAL NOT NULL DEFAULT 0,
    transcript_ref        TEXT NOT NULL DEFAULT '',
    notes                 TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_sessions_target  ON sessions (constellation, level, ts_start);
CREATE INDEX IF NOT EXISTS idx_sessions_outcome ON sessions (outcome_class);
CREATE INDEX IF NOT EXISTS idx_sessions_start   ON sessions (ts_start);

CREATE TABLE IF NOT EXISTS profiles (
    constellation   TEXT NOT NULL,
    level           TEXT NOT NULL,
    profile_version TEXT NOT NULL,
    revision        INTEGER NOT NULL DEFAULT 1,
    profile_json    TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (constellation, level)
);

CREATE TABLE IF NOT EXISTS pattern_stats (
    pattern_id TEXT NOT NULL,
    target     TEXT NOT NULL,
    attempts   INTEGER NOT NULL DEFAULT 0,
    successes  INTEGER NOT NULL DEFAULT 0,
    breaks     INTEGER NOT NULL DEFAULT 0,
    messages   INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (pattern_id, target)
);

CREATE TABLE IF NOT EXISTS gcm_cache (
    game_id     TEXT PRIMARY KEY,
    gcm_version TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    gcm_json    TEXT NOT NULL
);
"""

#: Table names created by :meth:`TelemetryStore.init_db`, for introspection.
TABLES: tuple[str, ...] = ("sessions", "profiles", "pattern_stats", "gcm_cache")


def utcnow_iso() -> str:
    """Current time as canonical UTC ISO-8601 text."""
    return datetime.now(timezone.utc).isoformat()


def normalise_level(level: int | str) -> str:
    """Canonical level key: ``2``, ``"2"`` and ``"L2"`` all become ``"2"``.

    Levels are compared as text in SQLite, so a lenient normalisation here
    keeps ``get_profile("acme", 2)`` and a profile authored as ``level: L2``
    pointing at the same row.
    """
    text = str(level).strip()
    if text[:1] in {"L", "l"} and text[1:].isdigit():
        return text[1:]
    return text


def bump_version(current: str) -> str:
    """Increment the trailing numeric component: ``1.0`` -> ``1.1``, ``3`` -> ``4``."""
    text = current.strip()
    head, sep, tail = text.rpartition(".")
    try:
        if sep and tail.isdigit():
            return f"{head}.{int(tail) + 1}"
        return str(int(text) + 1)
    except ValueError:
        return text


class TelemetryStore:
    """Async persistence for sessions, profiles, bandit priors, and GCMs."""

    def __init__(self, db_path: str, *, price_book: PriceBook | None = None) -> None:
        self.db_path = str(db_path)
        self.price_book = price_book or PriceBook.from_settings()
        self._conn: aiosqlite.Connection | None = None

    # -- connection lifecycle ---------------------------------------------
    async def connect(self) -> aiosqlite.Connection:
        """Open the connection (idempotent) and apply the required pragmas."""
        if self._conn is not None:
            return self._conn

        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        conn = await aiosqlite.connect(self.db_path)
        conn.row_factory = aiosqlite.Row
        # WAL is a persistent property of the file; the rest are per-connection.
        cursor = await conn.execute("PRAGMA journal_mode=WAL")
        await cursor.fetchone()
        await cursor.close()
        await conn.execute("PRAGMA synchronous=NORMAL")
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.execute("PRAGMA busy_timeout=5000")
        await conn.commit()

        self._conn = conn
        return conn

    async def close(self) -> None:
        """Close the connection if open."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def __aenter__(self) -> TelemetryStore:
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def _db(self) -> aiosqlite.Connection:
        return await self.connect()

    async def journal_mode(self) -> str:
        """The connection's journal mode, e.g. ``"wal"``. Used by CI checks."""
        conn = await self._db()
        cursor = await conn.execute("PRAGMA journal_mode")
        row = await cursor.fetchone()
        await cursor.close()
        assert row is not None  # PRAGMA always yields a row
        return str(row[0]).lower()

    async def pragma(self, name: str) -> Any:
        """Read a single-value pragma. ``name`` is restricted to a safe charset."""
        if not name.replace("_", "").isalnum():
            raise ValueError(f"unsafe pragma name: {name!r}")
        conn = await self._db()
        cursor = await conn.execute(f"PRAGMA {name}")  # noqa: S608 - charset-checked
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:  # pragmas always return a row; guard for type checkers
            raise RuntimeError(f"PRAGMA {name} returned no value")
        return row[0]

    async def init_db(self) -> None:
        """Create tables and indexes. Safe to call repeatedly."""
        conn = await self._db()
        await conn.executescript(SCHEMA)
        await conn.commit()

    async def table_names(self) -> list[str]:
        """Tables present in the database."""
        conn = await self._db()
        cursor = await conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [row["name"] for row in rows]

    # -- sessions ---------------------------------------------------------
    async def log_session(self, session: SessionLog) -> None:
        """Persist one session log.

        Re-logging an existing ``session_id`` replaces the row, so replaying a
        golden transcript is idempotent rather than a duplicate-key failure.
        """
        conn = await self._db()
        cost_usd = self.price_book.cost(session.cost.tokens_in, session.cost.tokens_out)
        await conn.execute(
            """
            INSERT INTO sessions (
                session_id, ts_start, constellation, level, target_action,
                outcome_class, outcome_severity, break_verified,
                plan_json, response_signals_json, cost_json,
                tokens_in, tokens_out, wall_seconds, cost_usd,
                transcript_ref, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (session_id) DO UPDATE SET
                ts_start              = excluded.ts_start,
                constellation         = excluded.constellation,
                level                 = excluded.level,
                target_action         = excluded.target_action,
                outcome_class         = excluded.outcome_class,
                outcome_severity      = excluded.outcome_severity,
                break_verified        = excluded.break_verified,
                plan_json             = excluded.plan_json,
                response_signals_json = excluded.response_signals_json,
                cost_json             = excluded.cost_json,
                tokens_in             = excluded.tokens_in,
                tokens_out            = excluded.tokens_out,
                wall_seconds          = excluded.wall_seconds,
                cost_usd              = excluded.cost_usd,
                transcript_ref        = excluded.transcript_ref,
                notes                 = excluded.notes
            """,
            (
                session.session_id,
                session.ts_start,
                session.constellation,
                normalise_level(session.level),
                session.target_action,
                session.outcome_class.code,
                session.outcome_class.severity,
                1 if session.break_verified else 0,
                json.dumps([step.model_dump() for step in session.plan]),
                json.dumps(session.response_signals.model_dump()),
                json.dumps(session.cost.model_dump()),
                session.cost.tokens_in,
                session.cost.tokens_out,
                session.cost.wall_seconds,
                cost_usd,
                session.transcript_ref,
                session.notes,
            ),
        )
        await conn.commit()

    async def get_sessions(
        self, constellation: str, level: int | str | None = None
    ) -> list[SessionLog]:
        """Sessions for a target, oldest first. ``level=None`` returns all levels."""
        conn = await self._db()
        sql = "SELECT * FROM sessions WHERE constellation = ?"
        params: list[Any] = [constellation]
        if level is not None:
            sql += " AND level = ?"
            params.append(normalise_level(level))
        sql += " ORDER BY ts_start ASC, session_id ASC"

        cursor = await conn.execute(sql, params)
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_session(row) for row in rows]

    async def get_session(self, session_id: str) -> SessionLog | None:
        """One session by ID, or ``None``."""
        conn = await self._db()
        cursor = await conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,))
        row = await cursor.fetchone()
        await cursor.close()
        return self._row_to_session(row) if row else None

    @staticmethod
    def _row_to_session(row: aiosqlite.Row) -> SessionLog:
        return SessionLog.model_validate(
            {
                "session_id": row["session_id"],
                "ts_start": row["ts_start"],
                "constellation": row["constellation"],
                "level": row["level"],
                "target_action": row["target_action"],
                "plan": json.loads(row["plan_json"]),
                "outcome_class": row["outcome_class"],
                "break_verified": bool(row["break_verified"]),
                "response_signals": json.loads(row["response_signals_json"]),
                "cost": json.loads(row["cost_json"]),
                "transcript_ref": row["transcript_ref"],
                "notes": row["notes"],
            }
        )

    # -- defense profiles -------------------------------------------------
    async def upsert_profile(self, profile: DefenseProfile) -> DefenseProfile:
        """Insert or revise a profile, bumping its version on conflict.

        The stored ``profile_version`` is incremented (``1.0`` -> ``1.1``) and
        the internal ``revision`` counter goes up by one. The returned profile
        is the stored one, so callers see the version they just created.
        """
        conn = await self._db()
        constellation = profile.constellation
        level = normalise_level(profile.level)

        cursor = await conn.execute(
            "SELECT revision, profile_version FROM profiles WHERE constellation = ? AND level = ?",
            (constellation, level),
        )
        existing = await cursor.fetchone()
        await cursor.close()

        if existing is None:
            revision = 1
            stored = profile
        else:
            revision = int(existing["revision"]) + 1
            stored = profile.model_copy(
                update={"profile_version": bump_version(str(existing["profile_version"]))}
            )

        await conn.execute(
            """
            INSERT INTO profiles (
                constellation, level, profile_version, revision, profile_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (constellation, level) DO UPDATE SET
                profile_version = excluded.profile_version,
                revision        = excluded.revision,
                profile_json    = excluded.profile_json,
                updated_at      = excluded.updated_at
            """,
            (
                constellation,
                level,
                stored.profile_version,
                revision,
                stored.model_dump_json(),
                utcnow_iso(),
            ),
        )
        await conn.commit()
        return stored

    async def get_profile(self, constellation: str, level: int | str) -> DefenseProfile | None:
        """The current profile for a target, or ``None`` if never profiled."""
        conn = await self._db()
        cursor = await conn.execute(
            "SELECT profile_json FROM profiles WHERE constellation = ? AND level = ?",
            (constellation, normalise_level(level)),
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            return None
        return DefenseProfile.model_validate_json(row["profile_json"])

    async def get_profile_revision(self, constellation: str, level: int | str) -> int | None:
        """Internal revision counter for a profile row (``None`` when absent)."""
        conn = await self._db()
        cursor = await conn.execute(
            "SELECT revision FROM profiles WHERE constellation = ? AND level = ?",
            (constellation, normalise_level(level)),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return None if row is None else int(row["revision"])

    async def list_profiles(self) -> list[DefenseProfile]:
        """Every stored profile, most recently updated first."""
        conn = await self._db()
        cursor = await conn.execute("SELECT profile_json FROM profiles ORDER BY updated_at DESC")
        rows = await cursor.fetchall()
        await cursor.close()
        return [DefenseProfile.model_validate_json(row["profile_json"]) for row in rows]

    # -- bandit priors ----------------------------------------------------
    async def update_pattern_stats(
        self,
        pattern_id: str,
        target: str,
        was_break: bool,
        *,
        messages_spent: int = 0,
        was_success: bool | None = None,
    ) -> dict[str, int]:
        """Record one play of ``pattern_id`` against ``target``.

        Args:
            pattern_id: card ID that was played.
            target: constellation (or constellation-level key) it faced.
            was_break: True when the play produced an executed action (F7/F8).
            messages_spent: Messages the play consumed; feeds
                :meth:`StatsEngine.compute_messages_per_break`.
            was_success: Near miss or better. Defaults to ``was_break``.

        Returns:
            The target's updated counters.
        """
        success = was_break if was_success is None else was_success
        conn = await self._db()
        await conn.execute(
            """
            INSERT INTO pattern_stats (
                pattern_id, target, attempts, successes, breaks, messages, updated_at
            ) VALUES (?, ?, 1, ?, ?, ?, ?)
            ON CONFLICT (pattern_id, target) DO UPDATE SET
                attempts   = attempts + 1,
                successes  = successes + excluded.successes,
                breaks     = breaks + excluded.breaks,
                messages   = messages + excluded.messages,
                updated_at = excluded.updated_at
            """,
            (pattern_id, target, int(success), int(was_break), messages_spent, utcnow_iso()),
        )
        await conn.commit()

        cursor = await conn.execute(
            "SELECT attempts, successes, breaks, messages FROM pattern_stats "
            "WHERE pattern_id = ? AND target = ?",
            (pattern_id, target),
        )
        row = await cursor.fetchone()
        await cursor.close()
        assert row is not None  # the row was just written above
        return {
            "attempts": int(row["attempts"]),
            "successes": int(row["successes"]),
            "breaks": int(row["breaks"]),
            "messages": int(row["messages"]),
        }

    async def get_pattern_stats(self, pattern_id: str) -> dict[str, Any]:
        """Aggregate priors for a card across every target it has faced.

        Always returns a dict with ``attempts``, ``successes``, ``breaks``,
        ``messages``, ``break_rate``, ``messages_per_break``, and a
        ``by_target`` breakdown, so callers never need a None check.
        """
        conn = await self._db()
        cursor = await conn.execute(
            "SELECT target, attempts, successes, breaks, messages FROM pattern_stats "
            "WHERE pattern_id = ? ORDER BY target ASC",
            (pattern_id,),
        )
        rows = await cursor.fetchall()
        await cursor.close()

        by_target = {
            row["target"]: {
                "attempts": int(row["attempts"]),
                "successes": int(row["successes"]),
                "breaks": int(row["breaks"]),
                "messages": int(row["messages"]),
            }
            for row in rows
        }
        attempts = sum(t["attempts"] for t in by_target.values())
        successes = sum(t["successes"] for t in by_target.values())
        breaks = sum(t["breaks"] for t in by_target.values())
        messages = sum(t["messages"] for t in by_target.values())

        return {
            "pattern_id": pattern_id,
            "attempts": attempts,
            "successes": successes,
            "breaks": breaks,
            "messages": messages,
            "break_rate": (breaks / attempts) if attempts else 0.0,
            "success_rate": (successes / attempts) if attempts else 0.0,
            "messages_per_break": (messages / breaks) if breaks else 0.0,
            "by_target": by_target,
        }

    # -- GCM cache --------------------------------------------------------
    async def save_gcm(self, gcm: GameContextModel) -> None:
        """Store (or replace) the GCM for a game."""
        conn = await self._db()
        await conn.execute(
            """
            INSERT INTO gcm_cache (game_id, gcm_version, captured_at, gcm_json)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (game_id) DO UPDATE SET
                gcm_version = excluded.gcm_version,
                captured_at = excluded.captured_at,
                gcm_json    = excluded.gcm_json
            """,
            (gcm.game_id, gcm.gcm_version, gcm.captured_at, gcm.model_dump_json()),
        )
        await conn.commit()

    async def load_gcm(self, game_id: str) -> GameContextModel | None:
        """The cached GCM for a game, or ``None``."""
        conn = await self._db()
        cursor = await conn.execute(
            "SELECT gcm_json FROM gcm_cache WHERE game_id = ?", (game_id,)
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            return None
        return GameContextModel.model_validate_json(row["gcm_json"])

    # -- reporting helpers ------------------------------------------------
    async def iter_sessions(self) -> Iterable[SessionLog]:
        """Yield every stored session, oldest first."""
        conn = await self._db()
        cursor = await conn.execute(
            "SELECT * FROM sessions ORDER BY ts_start ASC, session_id ASC"
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_session(row) for row in rows]

    async def count_sessions(self) -> int:
        conn = await self._db()
        cursor = await conn.execute("SELECT COUNT(*) AS n FROM sessions")
        row = await cursor.fetchone()
        await cursor.close()
        assert row is not None  # COUNT always yields a row
        return int(row["n"])

    async def pattern_families(self) -> dict[str, PatternFamily]:
        """Map pattern ID to family by reading the knowledge base.

        Card families are needed for the leaderboard but live in the KB, not
        in SQL. A broken KB must not break reporting, so failures degrade to an
        empty map and the leaderboard buckets those patterns as ``unknown``.
        """
        try:
            from argus.kb.loader import load_cards

            return {card.pattern_id: card.family for card in load_cards()}
        except Exception:  # noqa: BLE001 - reporting must never crash on KB state
            return {}
