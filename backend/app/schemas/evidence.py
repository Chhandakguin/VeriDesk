"""Evidence firewall and typed claim schemas (ARCHITECTURE.md §8, §11)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from backend.app.schemas.common import (
    FiniteDecimal,
    Identifier,
    NonEmptyStr,
    Sha256Hex,
    StrictModel,
    UtcDatetime,
)

AdmissionStatus = Literal[
    "verified", "unverified", "contradicted", "suspicious", "unavailable"
]
RightsFlag = Literal["allowed", "denied", "unknown"]
ClaimType = Literal[
    "filing_fact",
    "narrative_fact",
    "macro_fact",
    "calculation",
    "price_fact",
    "sector_fact",
    "contradiction",
]


class EvidenceFlags(StrictModel):
    """Separate authenticity, support, relevance, injection, and source rights flags."""

    authentic: bool
    supported: bool
    relevant: bool
    injection_detected: bool
    rights_retrieval: RightsFlag = "unknown"
    rights_storage: RightsFlag = "unknown"
    rights_display: RightsFlag = "unknown"
    rights_export: RightsFlag = "unknown"
    rights_model_transfer: RightsFlag = "unknown"


class EvidenceRecord(StrictModel):
    """Quarantined or admitted evidence record with provenance and rights flags."""

    evidence_id: Identifier
    source_id: Identifier
    company_id: Identifier | None = None
    canonical_locator: NonEmptyStr
    passage_locator: NonEmptyStr
    permitted_excerpt: str | None = None
    origin_cluster: Identifier
    content_hash: Sha256Hex
    observed_at: UtcDatetime
    published_at: UtcDatetime | None = None
    available_at: UtcDatetime
    retrieved_at: UtcDatetime
    rights_version: NonEmptyStr
    status: AdmissionStatus
    reason: NonEmptyStr
    flags: EvidenceFlags


class ClaimRecord(StrictModel):
    """Typed canonical fact or calculation claim linked to evidence/operands."""

    claim_id: Identifier
    entity_id: Identifier
    claim_type: ClaimType
    proposition: NonEmptyStr
    value: str | FiniteDecimal | int | None = None
    unit: str | None = None
    period: str | None = None
    basis: str | None = None
    support_status: AdmissionStatus
    formula_version: str | None = None
    operand_ids: list[Identifier] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_calculation_operands(self) -> ClaimRecord:
        if self.claim_type == "calculation":
            if not self.formula_version or not self.formula_version.strip():
                raise ValueError(
                    "Calculation claims require a non-empty formula_version"
                )
            if not self.operand_ids:
                raise ValueError(
                    "Calculation claims require at least one operand_id"
                )
        return self


class ClaimEvidence(StrictModel):
    """Many-to-many link between a claim and its supporting/contradicting evidence."""

    claim_id: Identifier
    evidence_id: Identifier
