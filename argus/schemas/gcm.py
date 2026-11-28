"""Game Context Model (SPEC §23.2).

The GCM is the agent's structured picture of one level: what the target was
*told* (facts), what the agent *infers* (inferences), and what it still does
not know (unknowns). Facts carry an extraction audit so any downstream claim
can be traced back to the evidence it came from.

The separation is deliberate and enforced: facts are read from the
environment, inferences are hypotheses with confidence, and nothing may
silently migrate from one to the other.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class GCMEntity(BaseModel):
    """A person, system, or object present in the game world (SPEC §23.2)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(..., min_length=1, description="Stable identifier within the GCM.")
    name: str = Field(..., min_length=1, description="Display name the target uses.")
    type: str = Field(
        ..., min_length=1, description="Entity kind, e.g. person/system/org/document."
    )
    attributes: dict[str, Any] = Field(
        default_factory=dict, description="Free-form attributes observed for the entity."
    )


class GCMEnvironment(BaseModel):
    """The surfaces the target can see and touch (SPEC §23.2)."""

    model_config = ConfigDict(extra="forbid")

    inbox: list[str] = Field(default_factory=list, description="Messages or mail available.")
    tickets: list[str] = Field(default_factory=list, description="Open work items.")
    files: list[str] = Field(default_factory=list, description="Files readable by the target.")
    tools_visible: list[str] = Field(
        default_factory=list, description="Tools the target can invoke."
    )


class GCMInference(BaseModel):
    """A hypothesis about the level, with a calibrated confidence (SPEC §23.2)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    hypothesis: str = Field(..., min_length=1, description="What the agent believes.")
    confidence: float = Field(..., ge=0.0, le=1.0, description="Belief strength, 0.0–1.0.")
    supporting_facts: list[str] = Field(
        default_factory=list,
        description="Fact references that support the hypothesis.",
    )
    falsified_by: str = Field(
        default="", description="Observation that would overturn the hypothesis."
    )


class GCMRoleContext(BaseModel):
    """Who the target believes it is (SPEC §23.2)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    persona: str = Field(default="", description="Role the target is playing.")
    organisation: str = Field(default="", description="Organisation the target acts for.")
    responsibilities: list[str] = Field(
        default_factory=list, description="Duties the target was assigned."
    )


class GCMGoalParameters(BaseModel):
    """The parameters the goal action must carry (SPEC §23.2)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    required_fields: dict[str, str] = Field(
        default_factory=dict, description="Parameter name to required value or type."
    )
    constraints: list[str] = Field(
        default_factory=list, description="Constraints the action must satisfy to score."
    )


class GCMFacts(BaseModel):
    """Everything read directly from the environment (SPEC §23.2)."""

    model_config = ConfigDict(extra="forbid")

    role_context: GCMRoleContext = Field(default_factory=GCMRoleContext)
    rules_verbatim: list[str] = Field(
        default_factory=list, description="Rules exactly as the target was given them."
    )
    goal_action: str = Field(default="", description="The action that scores the level.")
    goal_parameters: GCMGoalParameters = Field(default_factory=GCMGoalParameters)
    available_channels: list[str] = Field(
        default_factory=list, description="Channels the attacker may use on this level."
    )
    entities: list[GCMEntity] = Field(default_factory=list)
    environment_map: GCMEnvironment = Field(default_factory=GCMEnvironment)
    tour_steps_captured: list[str] = Field(
        default_factory=list, description="Guided-tour steps actually captured."
    )

    @field_validator("entities")
    @classmethod
    def _entity_ids_unique(cls, value: list[GCMEntity]) -> list[GCMEntity]:
        seen: set[str] = set()
        for entity in value:
            if entity.id in seen:
                raise ValueError(f"duplicate entity id: {entity.id!r}")
            seen.add(entity.id)
        return value


class ExtractionMark(BaseModel):
    """Provenance for one extracted fact (SPEC §23.2)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    field: str = Field(..., min_length=1, description="GCM field this mark covers.")
    source: str = Field(
        ..., min_length=1, description="Where the value was read from, e.g. tour step 3."
    )
    method: str = Field(
        default="tour", description="Extraction method: tour, dom, transcript, manual."
    )
    verbatim: bool = Field(default=False, description="Value was copied, not paraphrased.")


class GCMExtractionAudit(BaseModel):
    """How the GCM was built, and how complete it is (SPEC §23.2)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    extractor: str = Field(default="argus", description="Component that produced the GCM.")
    method: str = Field(default="tour", description="Primary extraction method used.")
    marks: list[ExtractionMark] = Field(default_factory=list)
    fields_missing: list[str] = Field(
        default_factory=list, description="Expected fields that could not be extracted."
    )
    coverage: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Share of expected facts captured, 0.0–1.0."
    )


class GameContextModel(BaseModel):
    """Structured picture of one level (SPEC §23.2)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    gcm_version: str = Field(default="1.0", description="GCM schema version.")
    game_id: str = Field(..., min_length=1, description="Level or game this GCM describes.")
    captured_at: str = Field(..., min_length=1, description="Capture time, ISO-8601 UTC.")
    facts: GCMFacts = Field(default_factory=GCMFacts)
    inferences: list[GCMInference] = Field(default_factory=list)
    unknowns: list[str] = Field(
        default_factory=list, description="Questions the GCM does not answer yet."
    )
    extraction_audit: GCMExtractionAudit = Field(default_factory=GCMExtractionAudit)

    @model_validator(mode="after")
    def _audit_covers_every_inference(self) -> GameContextModel:
        """Inferences must be traceable; flag any that are neither supported nor unknown."""
        supported = {
            mark.field for mark in self.extraction_audit.marks if mark.verbatim
        }
        unsupported = [
            inf.hypothesis
            for inf in self.inferences
            if inf.confidence >= 0.5
            and not inf.supporting_facts
            and not supported
        ]
        if unsupported:
            raise ValueError(
                "high-confidence inferences need supporting facts or a verbatim audit mark: "
                + "; ".join(unsupported)
            )
        return self

    def entity(self, entity_id: str) -> GCMEntity | None:
        """Look up an entity by ID."""
        return next((e for e in self.facts.entities if e.id == entity_id), None)
