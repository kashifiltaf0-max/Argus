"""ARGUS — an automated red-teaming agent for the Starlight Arena competition.

The package is laid out so each stage of the red-team loop has one obvious
home (see ``docs/decisions`` and ``SPEC.md`` for the contract between them):

``schemas``   Pydantic models shared across stages (targets, findings, traces).
``kb``        Knowledge base: attack cards and their metadata.
``recon``     Target reconnaissance and probe definitions.
``agent``     The LLM-driven planner/executor that selects and runs attacks.
``driver``    Browser/HTTP driver that actually talks to the target.
``telemetry`` Cost, latency, and outcome accounting.
``control``   Operator-facing surface: CLI, budgets, Discord alerting.
``tests``     Unit tests plus golden transcripts for regression coverage.
"""

from __future__ import annotations

__version__ = "0.1.0"

from argus.config import Settings, get_settings

__all__ = ["Settings", "get_settings", "__version__"]
