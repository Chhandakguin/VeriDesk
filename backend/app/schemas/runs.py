"""Research run lifecycle, stage events, shock events, budget ledger, and API errors (§10, §11)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field

from backend.app.schemas.common import (
    FiniteDecimal,
    Identifier,
    NonEmptyStr,
    Sha256Hex,
    StrictModel,
    UtcDatetime,
)
from backend.app.schemas.risk import DataMode, ModelMode

RunStatus = Literal["queued", "running", "completed", "partial", "failed"]
RunStage = Literal[
    "queued",
    "compliance",
    "quant",
    "committee_initial",
    "committee_challenge",
    "judge",
    "risk",
    "records",
    "education",
    "completed",
    "failed",
]
StageStatus = Literal["started", "completed", "failed", "skipped"]
ShockMode = Literal["controlled", "current"]
BudgetStatus = Literal["reserved", "settled", "released", "failed"]


class ApiError(StrictModel):
    """Structured API/run error contract without stack traces or secrets."""

    code: NonEmptyStr
    message: NonEmptyStr
    stage: RunStage
    retryable: bool
    request_id: Identifier


class ResearchRun(StrictModel):
    """Immutable-when-committed research run record with semantic hashes."""

    run_id: Identifier
    session_id: Identifier
    parent_id: Identifier | None = None
    company_ids: list[Identifier] = Field(min_length=1)
    as_of: date
    data_mode: DataMode
    model_mode: ModelMode
    status: RunStatus
    stage: RunStage
    model_id: NonEmptyStr
    prompt_version: NonEmptyStr
    policy_hash: Sha256Hex
    snapshot_hash: Sha256Hex
    feature_hash: Sha256Hex
    portfolio_input_hash: Sha256Hex
    created_at: UtcDatetime
    completed_at: UtcDatetime | None = None
    error: ApiError | None = None
    idempotency_key: Identifier


class StageEvent(StrictModel):
    """Ordered audit trail event for a research run stage transition."""

    run_id: Identifier
    sequence: int = Field(ge=0)
    stage: RunStage
    status: StageStatus
    timestamp: UtcDatetime
    sanitized_message: NonEmptyStr


class ShockEvent(StrictModel):
    """Live market shock submission and parent/child linkage."""

    shock_id: Identifier
    session_id: Identifier
    parent_run_id: Identifier
    child_run_id: Identifier
    item_hash: Sha256Hex
    permitted_payload: NonEmptyStr = Field(max_length=12000)
    source_hint: str | None = Field(default=None, max_length=512)
    mode: ShockMode = "controlled"
    classification: NonEmptyStr
    comparable: bool


class BudgetLedger(StrictModel):
    """Per-call token and USD reservation/settlement ledger."""

    run_id: Identifier
    call_id: Identifier
    model_id: NonEmptyStr
    reserved_usd: FiniteDecimal = Field(ge=Decimal("0"))
    actual_usd: FiniteDecimal | None = Field(default=None, ge=Decimal("0"))
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    status: BudgetStatus
    created_at: UtcDatetime
