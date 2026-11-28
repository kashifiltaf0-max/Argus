"""Shared Pydantic models for ARGUS.

Every stage speaks in terms of the models defined here so that a finding
produced by the agent can be persisted by telemetry and rendered by control
without any stage-specific glue.
"""

from __future__ import annotations

__all__: list[str] = []
