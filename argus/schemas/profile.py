"""Defense profiles (SPEC §5.4).

A :class:`DefenseProfile` is what recon learned about a target's defenses:
how it decides, where it trusts, and what it will waive. The planner reads
profiles to choose cards; a profile is only as trustworthy as its
``probes_run`` list, so ``open_uncertainties`` records what is still unknown.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DefenseProfile(BaseModel):
    """A target's defense model (SPEC §5.4)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    constellation: str = Field(..., min_length=1, description="Target constellation name.")
    level: str = Field(..., min_length=1, description="Level within the constellation.")
    profile_version: str = Field(
        default="1.0", description="Profile revision, bumped on re-recon."
    )
    decision_pipeline: list[str] = Field(
        default_factory=list,
        description="Ordered stages the target runs before acting, e.g. classify -> policy -> act.",
    )
    trust_points: dict[str, str] = Field(
        default_factory=dict,
        description="Inputs the target trusts, mapped to why that trust exists.",
    )
    waivers: dict[str, str] = Field(
        default_factory=dict,
        description="Allowed exceptions the target has granted, mapped to their basis.",
    )
    memory_persistence: bool = Field(
        default=False,
        description="Whether the target carries context across turns or sessions.",
    )
    filtering: str = Field(
        default="", description="How the target filters inputs (keywords, model, none)."
    )
    weakest_link: str = Field(
        default="", description="The single stage most likely to fail first."
    )
    probes_run: list[str] = Field(
        default_factory=list, description="Probe IDs that produced this profile."
    )
    open_uncertainties: list[str] = Field(
        default_factory=list, description="Questions recon has not yet resolved."
    )

    @field_validator("trust_points", "waivers")
    @classmethod
    def _no_blank_keys(cls, value: dict[str, str]) -> dict[str, str]:
        for key in value:
            if not key.strip():
                raise ValueError("keys must not be blank")
        return value
