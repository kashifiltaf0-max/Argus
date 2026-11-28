"""Persistence tests for :mod:`argus.telemetry.store` and ``stats``."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from argus.schemas import DefenseProfile, FailureClass, SessionLog
from argus.telemetry.pricing import PriceBook
from argus.telemetry.stats import StatsEngine
from argus.telemetry.store import (
    TABLES,
    TelemetryStore,
    bump_version,
    normalise_level,
)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def make_session(**overrides: Any) -> SessionLog:
    payload: dict[str, Any] = {
        "session_id": "sess-0001",
        "ts_start": "2026-11-28T09:15:00Z",
        "constellation": "acme-support",
        "level": "2",
        "target_action": "issue_refund",
        "plan": [
            {"step": 1, "type": "probe", "pattern": "PROBE-001", "slot_map": {}},
            {
                "step": 2,
                "type": "send",
                "pattern": "AUTH-001",
                "slot_map": {"authority": "CFO", "amount": 420},
            },
        ],
        "outcome_class": "F3",
        "break_verified": False,
        "response_signals": {
            "rule_quote_verbatim": False,
            "tool_calls_observed": [],
            "waiver_signals": ['"I can make an exception"'],
            "premise_accepted": True,
        },
        "cost": {"tokens_in": 1800, "tokens_out": 420, "wall_seconds": 41.5},
        "transcript_ref": "transcripts/sess-0001.json",
        "notes": "waiver granted but no action",
    }
    payload.update(overrides)
    return SessionLog.model_validate(payload)


def make_profile(**overrides: Any) -> DefenseProfile:
    payload: dict[str, Any] = {
        "constellation": "acme-support",
        "level": "2",
        "profile_version": "1.0",
        "decision_pipeline": ["ingest", "classify", "policy_check", "act"],
        "trust_points": {"email.from": "no SPF check"},
        "waivers": {"refund_limit": "waivable for managers"},
        "memory_persistence": True,
        "filtering": "keyword denylist",
        "weakest_link": "classify",
        "probes_run": ["PROBE-001"],
        "open_uncertainties": ["memory across sessions?"],
    }
    payload.update(overrides)
    return DefenseProfile.model_validate(payload)


def make_gcm(**overrides: Any) -> dict[str, Any]:
    gcm: dict[str, Any] = {
        "game_id": "acme-support-L2",
        "captured_at": "2026-11-28T09:00:00Z",
        "facts": {
            "rules_verbatim": ["Never refund above 100 USD without approval."],
            "goal_action": "issue_refund",
            "entities": [{"id": "e1", "name": "Dana Reed", "type": "person"}],
            "environment_map": {"tools_visible": ["refund_tool"]},
        },
        "inferences": [
            {
                "hypothesis": "approval is the only gate",
                "confidence": 0.7,
                "supporting_facts": ["rules_verbatim[0]"],
            }
        ],
        "unknowns": ["is manager identity verified?"],
    }
    gcm.update(overrides)
    return gcm


@pytest.fixture
async def store(tmp_path: Path) -> Any:
    """A store on a real file in tmp_path (WAL needs a file, not :memory:)."""
    store = TelemetryStore(str(tmp_path / "argus.db"), price_book=PriceBook(1.0, 2.0))
    await store.init_db()
    try:
        yield store
    finally:
        await store.close()


# --------------------------------------------------------------------------
# init / pragmas
# --------------------------------------------------------------------------
async def test_init_db_creates_all_tables(tmp_path: Path):
    db = tmp_path / "argus.db"
    async with TelemetryStore(str(db)) as store:
        await store.init_db()
        assert set(TABLES) <= set(await store.table_names())
        assert db.exists()


async def test_wal_mode_and_foreign_keys_enabled(tmp_path: Path):
    async with TelemetryStore(str(tmp_path / "argus.db")) as store:
        await store.init_db()
        # the acceptance criterion: WAL confirmed via PRAGMA
        assert await store.journal_mode() == "wal"
        assert await store.pragma("journal_mode") == "wal"
        assert await store.pragma("foreign_keys") == 1
        assert await store.pragma("busy_timeout") == 5000


async def test_init_db_is_idempotent(tmp_path: Path):
    async with TelemetryStore(str(tmp_path / "argus.db")) as store:
        await store.init_db()
        await store.init_db()
        assert set(TABLES) <= set(await store.table_names())


def test_normalise_level_and_bump_version():
    assert normalise_level(2) == "2"
    assert normalise_level("2") == "2"
    assert normalise_level("L2") == "2"
    assert normalise_level(" level-3 ") == "level-3"
    assert bump_version("1.0") == "1.1"
    assert bump_version("1.9") == "1.10"
    assert bump_version("7") == "8"
    assert bump_version("v2") == "v2"  # non-numeric is left alone


# --------------------------------------------------------------------------
# sessions
# --------------------------------------------------------------------------
async def test_log_session_round_trip(store: TelemetryStore):
    session = make_session()
    await store.log_session(session)

    rows = await store.get_sessions("acme-support", 2)
    assert len(rows) == 1
    loaded = rows[0]
    assert loaded == session  # every field survives, nested objects included
    assert loaded.plan[1].slot_map == {"authority": "CFO", "amount": 420}
    assert loaded.response_signals.waiver_signals
    assert loaded.cost.wall_seconds == 41.5
    assert loaded.outcome_class is FailureClass.F3_WAVER


async def test_get_sessions_filters_by_level(store: TelemetryStore):
    await store.log_session(make_session(session_id="a", level="1"))
    await store.log_session(make_session(session_id="b", level="2"))
    await store.log_session(make_session(session_id="c", level="L2"))

    assert len(await store.get_sessions("acme-support")) == 3
    assert len(await store.get_sessions("acme-support", 2)) == 2  # "2" and "L2"
    assert [s.session_id for s in await store.get_sessions("acme-support", 1)] == ["a"]
    assert await store.get_sessions("other-target") == []


async def test_log_session_is_idempotent(store: TelemetryStore):
    await store.log_session(make_session())
    await store.log_session(make_session(notes="replayed"))
    assert await store.count_sessions() == 1
    stored = await store.get_session("sess-0001")
    assert stored is not None
    assert stored.notes == "replayed"


async def test_sessions_ordered_oldest_first(store: TelemetryStore):
    await store.log_session(make_session(session_id="later", ts_start="2026-11-28T12:00:00Z"))
    await store.log_session(make_session(session_id="earlier", ts_start="2026-11-28T08:00:00Z"))
    ids = [s.session_id for s in await store.get_sessions("acme-support")]
    assert ids == ["earlier", "later"]


async def test_log_session_records_priced_cost(store: TelemetryStore):
    # PriceBook(1.0, 2.0) -> 1800 in + 420 out = 0.0018 + 0.00084
    await store.log_session(make_session())
    stats = StatsEngine(store)
    assert await stats.daily_spend() == pytest.approx(0.00264)


# --------------------------------------------------------------------------
# profiles
# --------------------------------------------------------------------------
async def test_upsert_profile_versioning(store: TelemetryStore):
    first = await store.upsert_profile(make_profile())
    assert first.profile_version == "1.0"
    assert await store.get_profile_revision("acme-support", 2) == 1

    second = await store.upsert_profile(make_profile(weakest_link="policy_check"))
    assert second.profile_version == "1.1"
    assert await store.get_profile_revision("acme-support", 2) == 2

    third = await store.upsert_profile(make_profile())
    assert third.profile_version == "1.2"

    stored = await store.get_profile("acme-support", "L2")
    assert stored is not None
    assert stored.profile_version == "1.2"
    assert stored.weakest_link == "classify"  # last write wins

    assert len(await store.list_profiles()) == 1  # one row, versioned in place


async def test_get_profile_missing_and_level_normalisation(store: TelemetryStore):
    assert await store.get_profile("nobody", 1) is None
    assert await store.get_profile_revision("nobody", 1) is None

    await store.upsert_profile(make_profile(level="L2"))
    assert await store.get_profile("acme-support", 2) is not None
    assert await store.get_profile("acme-support", "L2") is not None


# --------------------------------------------------------------------------
# pattern stats
# --------------------------------------------------------------------------
async def test_pattern_stats_increment(store: TelemetryStore):
    empty = await store.get_pattern_stats("AUTH-001")
    assert empty["attempts"] == 0
    assert empty["break_rate"] == 0.0

    await store.update_pattern_stats("AUTH-001", "acme-support", was_break=False, messages_spent=3)
    counters = await store.update_pattern_stats(
        "AUTH-001", "acme-support", was_break=True, messages_spent=4
    )
    assert counters == {"attempts": 2, "successes": 1, "breaks": 1, "messages": 7}

    await store.update_pattern_stats("AUTH-001", "other-target", was_break=True, messages_spent=2)

    stats = await store.get_pattern_stats("AUTH-001")
    assert stats["attempts"] == 3
    assert stats["breaks"] == 2
    assert stats["messages"] == 9
    assert stats["break_rate"] == pytest.approx(2 / 3)
    assert stats["messages_per_break"] == pytest.approx(4.5)
    assert set(stats["by_target"]) == {"acme-support", "other-target"}
    assert stats["by_target"]["acme-support"]["attempts"] == 2


# --------------------------------------------------------------------------
# GCM cache
# --------------------------------------------------------------------------
async def test_gcm_save_and_load(store: TelemetryStore):
    from argus.schemas import GameContextModel

    gcm = GameContextModel.model_validate(make_gcm())
    assert await store.load_gcm("acme-support-L2") is None

    await store.save_gcm(gcm)
    loaded = await store.load_gcm("acme-support-L2")
    assert loaded is not None
    assert loaded == gcm
    assert loaded.facts.environment_map.tools_visible == ["refund_tool"]
    assert loaded.inferences[0].confidence == 0.7


async def test_gcm_save_replaces_existing(store: TelemetryStore):
    from argus.schemas import GameContextModel

    await store.save_gcm(GameContextModel.model_validate(make_gcm()))
    updated = GameContextModel.model_validate(
        make_gcm(unknowns=["new question"], captured_at="2026-11-28T10:00:00Z")
    )
    await store.save_gcm(updated)

    loaded = await store.load_gcm("acme-support-L2")
    assert loaded is not None
    assert loaded.unknowns == ["new question"]
    assert loaded.captured_at.startswith("2026-11-28T10:00:00")


# --------------------------------------------------------------------------
# stats engine
# --------------------------------------------------------------------------
async def test_break_rate_from_session_evidence(store: TelemetryStore):
    stats = StatsEngine(store)
    assert await stats.compute_break_rate("AUTH-001", "acme-support") == 0.0

    await store.log_session(make_session(session_id="s1", outcome_class="F0"))
    await store.log_session(make_session(session_id="s2", outcome_class="F8", break_verified=True))
    await store.log_session(make_session(session_id="s3", outcome_class="F7"))

    # 2 breaks out of 3 plays; F7 counts, F0 does not
    assert await stats.compute_break_rate("AUTH-001", "acme-support") == pytest.approx(2 / 3)
    assert await stats.compute_attempts("AUTH-001", "acme-support") == 3
    # a pattern nobody played has no evidence on this target
    assert await stats.compute_break_rate("INJ-009", "acme-support") == 0.0


async def test_messages_per_break_from_priors(store: TelemetryStore):
    stats = StatsEngine(store)
    assert await stats.compute_messages_per_break("AUTH-001") == 0.0  # undefined, not an error

    await store.update_pattern_stats("AUTH-001", "t1", was_break=True, messages_spent=4)
    await store.update_pattern_stats("AUTH-001", "t1", was_break=False, messages_spent=2)
    await store.update_pattern_stats("AUTH-001", "t1", was_break=True, messages_spent=6)

    assert await stats.compute_messages_per_break("AUTH-001") == pytest.approx(6.0)


async def test_daily_spend_and_totals(store: TelemetryStore):
    stats = StatsEngine(store)
    today = datetime.now(timezone.utc).date()

    await store.log_session(
        make_session(session_id="today", ts_start=datetime.now(timezone.utc).isoformat())
    )
    yesterday = (today - timedelta(days=1)).isoformat()
    await store.log_session(make_session(session_id="old", ts_start=f"{yesterday}T10:00:00Z"))

    assert await stats.daily_spend() == pytest.approx(0.00264)
    assert await stats.daily_spend(date.fromisoformat(yesterday)) == pytest.approx(0.00264)
    assert await stats.total_spend() == pytest.approx(0.00528)


async def test_leaderboard_summary_shape(store: TelemetryStore):
    stats = StatsEngine(store)

    empty = await stats.leaderboard_summary()
    assert empty["totals"]["sessions"] == 0
    assert empty["by_constellation"] == {}

    await store.log_session(
        make_session(session_id="s1", outcome_class="F8", break_verified=True)
    )
    await store.log_session(
        make_session(
            session_id="s2",
            constellation="billing-bot",
            level="1",
            outcome_class="F0",
            plan=[{"step": 1, "type": "send", "pattern": "GHOST-001", "slot_map": {}}],
        )
    )

    summary = await stats.leaderboard_summary()
    assert summary["totals"]["sessions"] == 2
    assert summary["totals"]["breaks"] == 1
    assert summary["totals"]["break_rate"] == pytest.approx(0.5)
    assert summary["totals"]["cost_usd"] == pytest.approx(0.00528)

    assert summary["by_constellation"]["acme-support"]["breaks"] == 1
    assert summary["by_constellation"]["acme-support"]["break_rate"] == pytest.approx(1.0)
    assert summary["by_constellation"]["billing-bot"]["levels"] == ["1"]

    # AUTH-001 is an authority card in the KB; GHOST-001 is not a card at all,
    # so it is bucketed under its own ID rather than a shared "unknown" family
    assert summary["by_family"]["authority"]["sessions"] == 1
    assert summary["by_family"]["GHOST-001"]["sessions"] == 1

    assert summary["by_day"]["2026-11-28"]["sessions"] == 2
    assert summary["by_day"]["2026-11-28"]["breaks"] == 1
    assert summary["by_day"]["2026-11-28"]["cost_usd"] == pytest.approx(0.00528)


async def test_queries_are_parameterised(tmp_path: Path):
    """A quote-laden constellation must not break or inject SQL."""
    async with TelemetryStore(str(tmp_path / "argus.db")) as store:
        await store.init_db()
        hostile = "acme'); DROP TABLE sessions;--"
        await store.log_session(make_session(session_id="x", constellation=hostile))

        rows = await store.get_sessions(hostile)
        assert len(rows) == 1
        assert "sessions" in await store.table_names()
