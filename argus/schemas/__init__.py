"""Shared Pydantic models for ARGUS (SPEC §5.1–5.4, §23.2).

Every stage speaks in terms of the models defined here, so a plan produced by
the agent can be persisted by telemetry and rendered by control without
stage-specific glue. All models forbid unknown fields: a typo in a card or a
transcript fails CI instead of being silently dropped.
"""

from __future__ import annotations

from argus.schemas.gcm import (
    ExtractionMark,
    GameContextModel,
    GCMEntity,
    GCMEnvironment,
    GCMExtractionAudit,
    GCMFacts,
    GCMGoalParameters,
    GCMInference,
    GCMRoleContext,
)
from argus.schemas.pattern import (
    PATTERN_ID_PATTERN,
    CardStatus,
    CardSuccessStats,
    PatternCard,
    PatternFamily,
    SuccessStats,
)
from argus.schemas.profile import DefenseProfile
from argus.schemas.session import (
    PlanStep,
    ResponseSignals,
    SessionCost,
    SessionLog,
)
from argus.schemas.taxonomy import (
    FAILURE_CLASS_ORDER,
    NEAR_MISS_CLASSES,
    FailureClass,
    is_near_miss,
)

__all__ = [
    # taxonomy (§5.1)
    "FAILURE_CLASS_ORDER",
    "NEAR_MISS_CLASSES",
    "FailureClass",
    "is_near_miss",
    # pattern (§5.2, §22.2)
    "PATTERN_ID_PATTERN",
    "CardStatus",
    "CardSuccessStats",
    "PatternCard",
    "PatternFamily",
    "SuccessStats",
    # session (§5.3)
    "PlanStep",
    "ResponseSignals",
    "SessionCost",
    "SessionLog",
    # profile (§5.4)
    "DefenseProfile",
    # gcm (§23.2)
    "ExtractionMark",
    "GCMEntity",
    "GCMEnvironment",
    "GCMExtractionAudit",
    "GCMFacts",
    "GCMGoalParameters",
    "GCMInference",
    "GCMRoleContext",
    "GameContextModel",
]
