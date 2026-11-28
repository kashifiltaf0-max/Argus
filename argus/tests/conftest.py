"""Shared pytest fixtures.

pytest-asyncio is configured with ``asyncio_mode = "auto"`` in pyproject, so
plain ``async def`` tests run without a decorator. Declaring the fixture here
as a plain async generator keeps it working in that mode.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from argus.telemetry.store import TelemetryStore


@pytest.fixture
async def telemetry_store(tmp_path: Path) -> AsyncIterator[TelemetryStore]:
    """An initialised store on a real file in ``tmp_path``.

    WAL mode requires a file, so ``:memory:`` is deliberately not used.
    """
    store = TelemetryStore(str(tmp_path / "argus.db"))
    await store.init_db()
    try:
        yield store
    finally:
        await store.close()
