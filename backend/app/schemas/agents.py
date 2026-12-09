"""Agent role input/output, ring challenge, and CRO thesis contracts (§6, §7)."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from backend.app.schemas.common import (
    Identifier,
    NoUrlStr,
    NonEmptyStr,
    StrictModel,
)
from backend.app.schemas.evidence import ClaimRecord

AnalystRole = Literal["fundamental", "market", "quantitative"]
CommitteeRole = Literal["fundamental", "market", "quantitative", "cro"]
ArgumentPhase = Literal["initial", "challenge"]
Stance = Literal["support", "oppose", "mixed", "insufficient"]
RoleStatus = Literal["valid", "invalid", "abstained", "timed_out"]


class AgentArgument(StrictModel):
    """Validated structured output for an analyst role (no URLs, forecasts, or policy)."""

    argument_id: Identifier
    role: AnalystRole
    phase: ArgumentPhase
    stance: Stance
    supporting_claim_ids: list[Identifier] = Field(default_factory=list)
    opposing_claim_ids: list[Identifier] = Field(default_factory=list)
    calculation_ids: list[Identifier] = Field(default_factory=list)
    inference: NoUrlStr = Field(max_length=2000)
    uncertainty: list[NoUrlStr] = Field(default_factory=list)
    invalidation_conditions: list[NoUrlStr] = Field(default_factory=list)
    status: RoleStatus

    @model_validator(mode="after")
    def _validate_claim_sets(self) -> AgentArgument:
        overlap = set(self.supporting_claim_ids) & set(self.opposing_claim_ids)
        if overlap:
            raise ValueError(
                f"Claims cannot be both supporting and opposing: {sorted(overlap)}"
            )
        return self

    def validate_membership(
        self,
        allowed_claim_ids: set[str],
        allowed_calc_ids: set[str],
    ) -> None:
        """Verify all cited claim and calculation IDs belong to the scoped RoleInput."""
        bad_claims = (
            set(self.supporting_claim_ids) | set(self.opposing_claim_ids)
        ) - allowed_claim_ids
        if bad_claims:
            raise ValueError(
                f"Unauthorized claim IDs referenced: {sorted(bad_claims)}"
            )
        bad_calcs = set(self.calculation_ids) - allowed_calc_ids
        if bad_calcs:
            raise ValueError(
                f"Unauthorized calculation IDs referenced: {sorted(bad_calcs)}"
            )


class RoleInput(StrictModel):
    """Server-constructed scoped input passed to an isolated AI role."""

    run_id: Identifier
    company_id: Identifier
    as_of: date
    snapshot_id: Identifier
    role: CommitteeRole
    allowed_claims: list[ClaimRecord]
    allowed_calc_ids: list[Identifier] = Field(default_factory=list)
    allowed_forecast_ids: list[Identifier] = Field(default_factory=list)
    missing_categories: list[NonEmptyStr] = Field(default_factory=list)
    prior_arguments: list[AgentArgument] = Field(default_factory=list)
    prompt_version: NonEmptyStr


class Challenge(StrictModel):
    """Ring cross-examination challenge targeting an actual opponent argument."""

    challenge_id: Identifier
    challenger_role: AnalystRole
    target_argument_id: Identifier
    challenged_claim_ids: list[Identifier] = Field(min_length=1)
    objection: NoUrlStr = Field(max_length=1500)
    supporting_claim_ids: list[Identifier] = Field(default_factory=list)
    response_to_objection_or_revision: NoUrlStr = Field(max_length=1500)
    unresolved_issue: NoUrlStr = Field(max_length=1000)


class JudgeThesis(StrictModel):
    """Chief Research Officer adjudication output selecting a forecast or abstaining."""

    run_id: Identifier
    conflict_resolutions: list[NoUrlStr] = Field(default_factory=list)
    addressed_challenge_ids: list[Identifier] = Field(default_factory=list)
    remaining_disagreement: list[NoUrlStr] = Field(default_factory=list)
    thesis_inference: NoUrlStr = Field(max_length=2500)
    accepted_claim_ids: list[Identifier] = Field(default_factory=list)
    selected_forecast_id: Identifier | None = None
    abstain_reason: NoUrlStr | None = Field(default=None, max_length=1000)
    status: RoleStatus

    @model_validator(mode="after")
    def _validate_selection_or_abstention(self) -> JudgeThesis:
        if self.selected_forecast_id is None and self.abstain_reason is None:
            raise ValueError(
                "JudgeThesis must provide either selected_forecast_id or abstain_reason"
            )
        if self.selected_forecast_id is not None and self.abstain_reason is not None:
            raise ValueError(
                "JudgeThesis cannot set both selected_forecast_id and abstain_reason"
            )
        return self
