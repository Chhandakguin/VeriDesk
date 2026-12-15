"""7-call (3+3+1) bounded institutional research committee orchestrator (TASK 010).

Enforces:
- Round 1: 3 isolated analyst calls (fundamental, market, quantitative) with empty
  prior_arguments.
- Round 2: 3 ring cross-examination challenges (fundamental->market,
  market->quantitative, quantitative->fundamental) referencing actual Round 1
  argument_id and verified claim IDs.
- Round 3: 1 Chief Research Officer (CRO) adjudication call receiving all 6
  validated records, verified claims, and authorized forecast candidates.
- Strict Pydantic + compliance validation on every role output.
- Run-wide limits: 7 normal calls, max 1 retry across the entire run (8 calls max),
  20,000 input tokens, 7,000 billable output tokens, 120s run deadline, 20s per-call
  deadline. Stops further dispatch immediately once exhausted.
- Explicit complete / abstained / partial / failed outcomes with zero fabricated
  role replies, challenges, or judge decisions.
"""

from __future__ import annotations

import hashlib

from datetime import date
from decimal import Decimal
import time
from typing import Callable, Literal, TypeVar

from pydantic import Field

from backend.app.agents.adapter import (
    ModelAdapter,
    ModelAdapterError,
    NON_RETRYABLE_CATEGORIES,
    RETRYABLE_CATEGORIES,
)
from backend.app.agents.prompts import PROMPT_VERSION
from backend.app.agents.roles import (
    ANALYST_ROLES,
    RING_CHALLENGE_PAIRS,
    RoleExecutionResult,
    RoleValidationError,
    run_adjudication,
    run_cross_examination,
    run_initial_analysis,
)
from backend.app.compliance.quarantine import detect_prompt_injection
from backend.app.compliance.validator import (
    OutputValidationResult,
    ValidationViolation,
    validate_agent_argument as compliance_validate_argument,
    validate_judge_thesis as compliance_validate_thesis,
)
from backend.app.schemas.agents import (
    AgentArgument,
    AnalystRole,
    Challenge,
    CommitteeRole,
    JudgeThesis,
    RoleInput,
)
from backend.app.schemas.common import (
    FiniteDecimal,
    Identifier,
    NonEmptyStr,
    StrictModel,
)
from backend.app.schemas.evidence import ClaimRecord
from backend.app.schemas.risk import ModelMode

T = TypeVar("T")

DEFAULT_MAX_NORMAL_CALLS = 7
DEFAULT_MAX_RETRIES_PER_RUN = 1
DEFAULT_MAX_INPUT_TOKENS = 20_000
DEFAULT_MAX_OUTPUT_TOKENS = 7_000
DEFAULT_RUN_DEADLINE_S = 120.0
DEFAULT_PER_CALL_DEADLINE_S = 20.0

FALLBACK_ELIGIBLE_CATEGORIES: frozenset[str] = frozenset(
    {
        "transient_server_error",
        "validation_failure",
        "timeout",
        "quota_exhausted",
        "model_unavailable",
    }
)

CommitteeOutcome = Literal["complete", "abstained", "partial", "failed"]
CommitteeStage = Literal["initial", "challenge", "adjudication"]


class CommitteeLimits(StrictModel):
    """Run-wide call, retry, token, and deadline caps for a single company run."""

    max_normal_calls: int = Field(default=DEFAULT_MAX_NORMAL_CALLS, ge=1, le=7)
    max_retries_per_run: int = Field(default=DEFAULT_MAX_RETRIES_PER_RUN, ge=0, le=1)
    max_input_tokens: int = Field(default=DEFAULT_MAX_INPUT_TOKENS, gt=0)
    max_output_tokens: int = Field(default=DEFAULT_MAX_OUTPUT_TOKENS, gt=0)
    run_deadline_s: float = Field(default=DEFAULT_RUN_DEADLINE_S, gt=0.0)
    per_call_deadline_s: float = Field(default=DEFAULT_PER_CALL_DEADLINE_S, gt=0.0)


class CommitteeRequest(StrictModel):
    """Server-constructed committee execution request for one company."""

    run_id: Identifier
    company_id: Identifier
    as_of: date
    snapshot_id: Identifier
    allowed_claims: list[ClaimRecord] = Field(default_factory=list)
    allowed_calc_ids: list[Identifier] = Field(default_factory=list)
    allowed_forecast_ids: list[Identifier] | None = None
    missing_categories: list[NonEmptyStr] = Field(default_factory=list)
    allowed_numeric_values: list[FiniteDecimal | int | str] = Field(default_factory=list)
    prompt_version: NonEmptyStr = PROMPT_VERSION
    limits: CommitteeLimits = Field(default_factory=CommitteeLimits)


class CommitteeErrorRecord(StrictModel):
    """Sanitized error record for a failed or rejected committee call."""

    stage: CommitteeStage
    role: CommitteeRole
    category: NonEmptyStr
    message: NonEmptyStr
    retryable: bool
    attempt: int = Field(ge=1)


class CommitteeCallRecord(StrictModel):
    """Per-call audit record for committee execution."""

    stage: CommitteeStage
    role: CommitteeRole
    attempt: int = Field(ge=1)
    model_id: NonEmptyStr
    model_mode: ModelMode
    provider_id: str = "unknown"
    model_requested: str | None = None
    fallback_used: bool = False
    latency_ms: float = Field(ge=0.0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    succeeded: bool
    error_category: str | None = None
    error_message: str | None = None


class RoleValidationSummary(StrictModel):
    """Compliance validation summary for a single role output."""

    stage: CommitteeStage
    role: CommitteeRole
    valid: bool
    citation_coverage: float = Field(ge=0.0, le=1.0)
    violations: list[ValidationViolation] = Field(default_factory=list)


class CommitteeResult(StrictModel):
    """Complete, partial, abstained, or failed committee adjudication bundle."""

    run_id: Identifier
    company_id: Identifier
    as_of: date
    snapshot_id: Identifier
    outcome: CommitteeOutcome
    model_mode: ModelMode
    model_id: NonEmptyStr
    prompt_version: NonEmptyStr
    initial_arguments: dict[AnalystRole, AgentArgument] = Field(default_factory=dict)
    challenges: list[Challenge] = Field(default_factory=list)
    judge_thesis: JudgeThesis | None = None
    validation_results: list[RoleValidationSummary] = Field(default_factory=list)
    call_records: list[CommitteeCallRecord] = Field(default_factory=list)
    normal_calls_completed: int = Field(ge=0)
    retries_used: int = Field(ge=0)
    total_calls_dispatched: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    elapsed_seconds: float = Field(ge=0.0)
    errors: list[CommitteeErrorRecord] = Field(default_factory=list)
    abstain_reason: str | None = None
    mixed_provider_execution: bool = False


class _RunBudgetState:
    """Mutable run-wide execution guard enforcing call, retry, token, and time caps."""

    def __init__(
        self,
        limits: CommitteeLimits,
        adapter: ModelAdapter,
        clock: Callable[[], float],
        *,
        fallback_adapter: ModelAdapter | None = None,
        allow_provider_fallback: bool = False,
        fallback_transfer_check: Callable[[], None] | None = None,
        fallback_reserve_fn: Callable[[], None] | None = None,
    ) -> None:
        self.limits = limits
        self.adapter = adapter
        self.fallback_adapter = fallback_adapter
        self.allow_provider_fallback = allow_provider_fallback
        self.fallback_transfer_check = fallback_transfer_check
        self.fallback_reserve_fn = fallback_reserve_fn
        self.clock = clock
        self.run_started = clock()
        self.normal_calls_completed = 0
        self.retries_used = 0
        self.total_calls_dispatched = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0
        self.halted = False
        self.call_records: list[CommitteeCallRecord] = []
        self.errors: list[CommitteeErrorRecord] = []
        self.validation_results: list[RoleValidationSummary] = []

    def check_dispatch_allowed(self, *, is_retry: bool, active_adapter: ModelAdapter | None = None) -> ModelAdapterError | None:
        """Verify run-wide call, retry, token, and deadline caps before dispatch."""
        if self.halted:
            return ModelAdapterError(
                category="budget_exceeded",
                message="Committee dispatch halted after budget/deadline/fatal exhaustion.",
                retryable=False,
            )

        elapsed = self.clock() - self.run_started
        if elapsed >= self.limits.run_deadline_s:
            self.halted = True
            return ModelAdapterError(
                category="timeout",
                message=(
                    f"Committee run deadline exceeded ({elapsed:.2f}s >= "
                    f"{self.limits.run_deadline_s:.2f}s)."
                ),
                retryable=False,
            )

        if is_retry and self.retries_used >= self.limits.max_retries_per_run:
            return ModelAdapterError(
                category="budget_exceeded",
                message=(
                    f"Run-wide retry cap reached "
                    f"({self.retries_used}/{self.limits.max_retries_per_run})."
                ),
                retryable=False,
            )

        max_total = self.limits.max_normal_calls + self.limits.max_retries_per_run
        if self.total_calls_dispatched >= max_total:
            self.halted = True
            return ModelAdapterError(
                category="budget_exceeded",
                message=(
                    f"Committee total call cap reached "
                    f"({self.total_calls_dispatched}/{max_total})."
                ),
                retryable=False,
            )

        if self.input_tokens >= self.limits.max_input_tokens:
            self.halted = True
            return ModelAdapterError(
                category="budget_exceeded",
                message=(
                    f"Committee input token cap exhausted "
                    f"({self.input_tokens}/{self.limits.max_input_tokens})."
                ),
                retryable=False,
            )

        if self.output_tokens >= self.limits.max_output_tokens:
            self.halted = True
            return ModelAdapterError(
                category="budget_exceeded",
                message=(
                    f"Committee output token cap exhausted "
                    f"({self.output_tokens}/{self.limits.max_output_tokens})."
                ),
                retryable=False,
            )

        try:
            (active_adapter or self.adapter).budget.check_available()
        except ModelAdapterError as exc:
            self.halted = True
            return exc

        return None

    def record_usage(self, in_tok: int, out_tok: int, tot_tok: int) -> None:
        self.input_tokens += max(0, in_tok)
        self.output_tokens += max(0, out_tok)
        self.total_tokens += max(0, tot_tok)
        if (
            self.input_tokens >= self.limits.max_input_tokens
            or self.output_tokens >= self.limits.max_output_tokens
        ):
            self.halted = True


def _verified_claims(claims: list[ClaimRecord]) -> list[ClaimRecord]:
    """Filter strictly to verified claims so unverified/poisoned claims never reach roles."""
    return [c for c in claims if c.support_status == "verified"]


def _build_role_input(
    request: CommitteeRequest,
    role: CommitteeRole,
    verified_claims: list[ClaimRecord],
    prior_arguments: list[AgentArgument],
) -> RoleInput:
    return RoleInput(
        run_id=request.run_id,
        company_id=request.company_id,
        as_of=request.as_of,
        snapshot_id=request.snapshot_id,
        role=role,
        allowed_claims=verified_claims,
        allowed_calc_ids=list(request.allowed_calc_ids),
        allowed_forecast_ids=list(request.allowed_forecast_ids) if role == "cro" else [],
        missing_categories=list(request.missing_categories),
        prior_arguments=prior_arguments,
        prompt_version=request.prompt_version,
    )


def _validate_challenge_compliance(
    challenge: Challenge,
    verified_claims: list[ClaimRecord],
    expected_entity_id: str,
) -> OutputValidationResult:
    """Apply compliance checks (verified claims, entity consistency, injection) to Challenge."""
    claim_map = {c.claim_id: c for c in verified_claims if c.support_status == "verified"}
    violations: list[ValidationViolation] = []
    all_cited = list(
        dict.fromkeys(challenge.challenged_claim_ids + challenge.supporting_claim_ids)
    )

    bad_claims = [cid for cid in all_cited if cid not in claim_map]
    if bad_claims:
        violations.append(
            ValidationViolation(
                code="invalid_claim_citation",
                field="challenged_claim_ids/supporting_claim_ids",
                message=f"Cited claim IDs are not admitted/verified: {bad_claims}",
            )
        )

    cited_claims = [claim_map[cid] for cid in all_cited if cid in claim_map]
    mismatched = [
        c.claim_id
        for c in cited_claims
        if c.claim_type != "macro_fact" and c.entity_id != expected_entity_id
    ]
    if mismatched:
        violations.append(
            ValidationViolation(
                code="entity_mismatch",
                field="challenged_claim_ids/supporting_claim_ids",
                message=f"Cited claims belong to wrong entity: {mismatched}",
            )
        )

    for field_name, text in (
        ("objection", challenge.objection),
        ("response_to_objection_or_revision", challenge.response_to_objection_or_revision),
        ("unresolved_issue", challenge.unresolved_issue),
    ):
        signals = detect_prompt_injection(text)
        if signals:
            violations.append(
                ValidationViolation(
                    code="injection_in_output",
                    field=field_name,
                    message=f"Disallowed instruction/markup pattern: {signals}",
                )
            )

    coverage = len(cited_claims) / len(all_cited) if all_cited else 1.0
    return OutputValidationResult(
        valid=not violations,
        violations=violations,
        cited_claim_ids=all_cited,
        citation_coverage=coverage,
    )


def _adapter_provider_id(adapter: ModelAdapter) -> str:
    return str(getattr(adapter, "provider_id", None) or getattr(adapter, "model_mode", "unknown"))


def _can_attempt_fallback(state: _RunBudgetState, category: str, retryable: bool) -> tuple[bool, bool]:
    """Return (should_continue, use_fallback_provider) for attempt 2."""
    if state.halted or state.retries_used >= state.limits.max_retries_per_run:
        return False, False
    if category in ("auth_or_entitlement", "missing_credentials", "budget_exceeded", "source_rights_denied"):
        return False, False
    if state.allow_provider_fallback and state.fallback_adapter is not None and category in FALLBACK_ELIGIBLE_CATEGORIES:
        return True, True
    if retryable and category in RETRYABLE_CATEGORIES:
        return True, False
    return False, False


def _execute_with_run_retry(
    *,
    stage: CommitteeStage,
    role: CommitteeRole,
    state: _RunBudgetState,
    call_fn: Callable[[ModelAdapter], RoleExecutionResult[T]],
    compliance_fn: Callable[[T], OutputValidationResult],
) -> T | None:
    """Execute a single committee call with at most 1 run-wide retry/fallback."""
    attempt = 1
    use_fallback = False
    while True:
        is_retry = attempt > 1
        active_adapter = state.fallback_adapter if (is_retry and use_fallback and state.fallback_adapter is not None) else state.adapter
        gate_err = state.check_dispatch_allowed(is_retry=is_retry, active_adapter=active_adapter)
        if gate_err is not None:
            state.errors.append(
                CommitteeErrorRecord(
                    stage=stage,
                    role=role,
                    category=gate_err.category,
                    message=gate_err.message,
                    retryable=False,
                    attempt=attempt,
                )
            )
            return None

        if is_retry and use_fallback:
            # Destination-specific rights and fallback quota MUST pass before switching providers.
            if state.fallback_transfer_check is not None:
                try:
                    state.fallback_transfer_check()
                except Exception as exc:
                    state.halted = True
                    state.errors.append(
                        CommitteeErrorRecord(
                            stage=stage,
                            role=role,
                            category="source_rights_denied",
                            message=str(exc)[:300],
                            retryable=False,
                            attempt=attempt,
                        )
                    )
                    return None
            if state.fallback_reserve_fn is not None:
                try:
                    state.fallback_reserve_fn()
                except Exception as exc:
                    state.halted = True
                    cat = getattr(exc, "code", None) or "budget_exceeded"
                    state.errors.append(
                        CommitteeErrorRecord(
                            stage=stage,
                            role=role,
                            category=str(cat),
                            message=str(exc)[:300],
                            retryable=False,
                            attempt=attempt,
                        )
                    )
                    return None

        if is_retry:
            state.retries_used += 1

        # Prevent adapter from performing a hidden extra retry once run-wide retry is spent.
        adapter_has_retries = hasattr(active_adapter, "max_retries")
        orig_adapter_retries = getattr(active_adapter, "max_retries", 0)
        if adapter_has_retries and state.retries_used >= state.limits.max_retries_per_run:
            setattr(active_adapter, "max_retries", 0)

        active_provider = _adapter_provider_id(active_adapter)
        active_model_req = active_adapter.model_id
        fallback_flag = bool(is_retry and use_fallback)
        call_started = state.clock()
        state.total_calls_dispatched += 1
        try:
            res = call_fn(active_adapter)
        except RoleValidationError as exc:
            elapsed_ms = round((state.clock() - call_started) * 1000, 2)
            state.call_records.append(
                CommitteeCallRecord(
                    stage=stage,
                    role=role,
                    attempt=attempt,
                    model_id=active_model_req,
                    model_mode=active_adapter.model_mode,
                    provider_id=active_provider,
                    model_requested=active_model_req,
                    fallback_used=fallback_flag,
                    latency_ms=elapsed_ms,
                    input_tokens=0,
                    output_tokens=0,
                    total_tokens=0,
                    succeeded=False,
                    error_category="validation_failure",
                    error_message=str(exc)[:300],
                )
            )
            state.errors.append(
                CommitteeErrorRecord(
                    stage=stage,
                    role=role,
                    category="validation_failure",
                    message=str(exc)[:300],
                    retryable=True,
                    attempt=attempt,
                )
            )
            should_retry, next_fallback = _can_attempt_fallback(state, "validation_failure", True)
            if should_retry:
                use_fallback = next_fallback
                attempt += 1
                continue
            return None
        except ModelAdapterError as exc:
            elapsed_ms = round((state.clock() - call_started) * 1000, 2)
            state.call_records.append(
                CommitteeCallRecord(
                    stage=stage,
                    role=role,
                    attempt=attempt,
                    model_id=active_model_req,
                    model_mode=active_adapter.model_mode,
                    provider_id=active_provider,
                    model_requested=active_model_req,
                    fallback_used=fallback_flag,
                    latency_ms=elapsed_ms,
                    input_tokens=0,
                    output_tokens=0,
                    total_tokens=0,
                    succeeded=False,
                    error_category=exc.category,
                    error_message=exc.message[:300],
                )
            )
            state.errors.append(
                CommitteeErrorRecord(
                    stage=stage,
                    role=role,
                    category=exc.category,
                    message=exc.message[:300],
                    retryable=exc.retryable,
                    attempt=attempt,
                )
            )
            should_retry, next_fallback = _can_attempt_fallback(state, exc.category, exc.retryable)
            if not should_retry:
                if exc.category in NON_RETRYABLE_CATEGORIES:
                    state.halted = True
                return None
            use_fallback = next_fallback
            attempt += 1
            continue
        finally:
            if adapter_has_retries:
                setattr(active_adapter, "max_retries", orig_adapter_retries)

        call_elapsed_s = state.clock() - call_started
        # Account for any internal retry the adapter itself performed.
        if res.attempts > 1:
            state.retries_used += res.attempts - 1
            state.total_calls_dispatched += res.attempts - 1

        state.record_usage(res.input_tokens, res.output_tokens, res.total_tokens)
        res_provider = getattr(res, "provider_id", active_provider)
        res_model_req = getattr(res, "model_requested", None) or active_model_req

        if call_elapsed_s > state.limits.per_call_deadline_s:
            state.call_records.append(
                CommitteeCallRecord(
                    stage=stage,
                    role=role,
                    attempt=attempt,
                    model_id=res.model_id,
                    model_mode=res.model_mode,
                    provider_id=res_provider,
                    model_requested=res_model_req,
                    fallback_used=fallback_flag,
                    latency_ms=round(call_elapsed_s * 1000, 2),
                    input_tokens=res.input_tokens,
                    output_tokens=res.output_tokens,
                    total_tokens=res.total_tokens,
                    succeeded=False,
                    error_category="timeout",
                    error_message=(
                        f"Call exceeded per-call deadline ({call_elapsed_s:.2f}s > "
                        f"{state.limits.per_call_deadline_s:.2f}s)."
                    ),
                )
            )
            state.errors.append(
                CommitteeErrorRecord(
                    stage=stage,
                    role=role,
                    category="timeout",
                    message="Per-call deadline exceeded.",
                    retryable=True,
                    attempt=attempt,
                )
            )
            should_retry, next_fallback = _can_attempt_fallback(state, "timeout", True)
            if should_retry:
                use_fallback = next_fallback
                attempt += 1
                continue
            return None

        comp_res = compliance_fn(res.output)
        state.validation_results.append(
            RoleValidationSummary(
                stage=stage,
                role=role,
                valid=comp_res.valid,
                citation_coverage=comp_res.citation_coverage,
                violations=list(comp_res.violations),
            )
        )

        if not comp_res.valid:
            msg = "; ".join(f"{v.code}: {v.message}" for v in comp_res.violations)[:300]
            state.call_records.append(
                CommitteeCallRecord(
                    stage=stage,
                    role=role,
                    attempt=attempt,
                    model_id=res.model_id,
                    model_mode=res.model_mode,
                    provider_id=res_provider,
                    model_requested=res_model_req,
                    fallback_used=fallback_flag,
                    latency_ms=res.latency_ms,
                    input_tokens=res.input_tokens,
                    output_tokens=res.output_tokens,
                    total_tokens=res.total_tokens,
                    succeeded=False,
                    error_category="validation_failure",
                    error_message=msg,
                )
            )
            state.errors.append(
                CommitteeErrorRecord(
                    stage=stage,
                    role=role,
                    category="validation_failure",
                    message=msg,
                    retryable=True,
                    attempt=attempt,
                )
            )
            should_retry, next_fallback = _can_attempt_fallback(state, "validation_failure", True)
            if should_retry:
                use_fallback = next_fallback
                attempt += 1
                continue
            return None

        state.normal_calls_completed += 1
        state.call_records.append(
            CommitteeCallRecord(
                stage=stage,
                role=role,
                attempt=attempt,
                model_id=res.model_id,
                model_mode=res.model_mode,
                provider_id=res_provider,
                model_requested=res_model_req,
                fallback_used=fallback_flag,
                latency_ms=res.latency_ms,
                input_tokens=res.input_tokens,
                output_tokens=res.output_tokens,
                total_tokens=res.total_tokens,
                succeeded=True,
            )
        )
        return res.output


def run_research_committee(
    request: CommitteeRequest,
    adapter: ModelAdapter,
    *,
    clock: Callable[[], float] = time.monotonic,
    fallback_adapter: ModelAdapter | None = None,
    allow_provider_fallback: bool = False,
    fallback_transfer_check: Callable[[], None] | None = None,
    fallback_reserve_fn: Callable[[], None] | None = None,
) -> CommitteeResult:
    """Execute the 7-call (3+3+1) bounded research committee for a single company."""
    if fallback_adapter is not None and getattr(adapter, "budget", None) is not None:
        # Enforce one shared token budget tracker across primary and fallback adapters.
        fallback_adapter.budget = adapter.budget
    state = _RunBudgetState(
        limits=request.limits,
        adapter=adapter,
        clock=clock,
        fallback_adapter=fallback_adapter,
        allow_provider_fallback=allow_provider_fallback,
        fallback_transfer_check=fallback_transfer_check,
        fallback_reserve_fn=fallback_reserve_fn,
    )
    verified_claims = _verified_claims(request.allowed_claims)
    allowed_calc_set = set(request.allowed_calc_ids)
    allowed_forecast_set = (
        set(request.allowed_forecast_ids)
        if request.allowed_forecast_ids is not None
        else set(request.allowed_calc_ids)
    )
    allowed_numbers: list[Decimal | int | str] = list(request.allowed_numeric_values)

    initial_arguments: dict[AnalystRole, AgentArgument] = {}
    challenges: list[Challenge] = []
    judge_thesis: JudgeThesis | None = None

    # Round 1: 3 isolated independent analyst calls (empty prior_arguments).
    for role in ANALYST_ROLES:
        if state.halted:
            break
        role_input = _build_role_input(
            request=request,
            role=role,
            verified_claims=verified_claims,
            prior_arguments=[],
        )
        arg = _execute_with_run_retry(
            stage="initial",
            role=role,
            state=state,
            call_fn=lambda active_adp, ri=role_input: run_initial_analysis(ri, active_adp),
            compliance_fn=lambda out: compliance_validate_argument(
                out,
                verified_claims,
                allowed_calc_ids=allowed_calc_set,
                allowed_numeric_values=allowed_numbers,
                expected_entity_id=request.company_id,
            ),
        )
        if arg is not None:
            suffix = hashlib.sha256(f"{request.run_id}:{role}:initial".encode()).hexdigest()[:16]
            arg = arg.model_copy(update={"argument_id": f"arg-{suffix}"})
            initial_arguments[role] = arg

    # Round 2: 3 ring challenges (only if all 3 Round 1 arguments are valid).
    if len(initial_arguments) == len(ANALYST_ROLES) and not state.halted:
        for challenger_role, target_role in RING_CHALLENGE_PAIRS:
            if state.halted:
                break
            target_arg = initial_arguments[target_role]
            role_input = _build_role_input(
                request=request,
                role=challenger_role,
                verified_claims=verified_claims,
                prior_arguments=[target_arg],
            )
            ch = _execute_with_run_retry(
                stage="challenge",
                role=challenger_role,
                state=state,
                call_fn=lambda active_adp, ri=role_input, ta=target_arg: run_cross_examination(
                    ri, ta, active_adp
                ),
                compliance_fn=lambda out: _validate_challenge_compliance(
                    out,
                    verified_claims,
                    expected_entity_id=request.company_id,
                ),
            )
            if ch is None:
                break
            suffix = hashlib.sha256(f"{request.run_id}:{challenger_role}:challenge".encode()).hexdigest()[:16]
            ch = ch.model_copy(update={"challenge_id": f"chg-{suffix}"})
            challenges.append(ch)

    # Round 3: 1 CRO adjudication call (only if all 3 Round 1 + 3 Round 2 succeeded).
    if (
        len(initial_arguments) == len(ANALYST_ROLES)
        and len(challenges) == len(RING_CHALLENGE_PAIRS)
        and not state.halted
    ):
        prior_list = [initial_arguments[r] for r in ANALYST_ROLES]
        cro_input = _build_role_input(
            request=request,
            role="cro",
            verified_claims=verified_claims,
            prior_arguments=prior_list,
        )
        required_challenge_ids = {ch.challenge_id for ch in challenges}
        judge_thesis = _execute_with_run_retry(
            stage="adjudication",
            role="cro",
            state=state,
            call_fn=lambda active_adp: run_adjudication(cro_input, prior_list, challenges, active_adp),
            compliance_fn=lambda out: compliance_validate_thesis(
                out,
                verified_claims,
                required_challenge_ids=required_challenge_ids,
                allowed_forecast_ids=allowed_forecast_set,
                allowed_numeric_values=allowed_numbers,
                expected_entity_id=request.company_id,
            ),
        )

    outcome: CommitteeOutcome
    abstain_reason: str | None = None
    if judge_thesis is not None:
        if (
            judge_thesis.selected_forecast_id is None
            or judge_thesis.status == "abstained"
        ):
            outcome = "abstained"
            abstain_reason = (
                judge_thesis.abstain_reason
                or "CRO abstained from selecting a forecast candidate."
            )
        else:
            outcome = "complete"
    elif initial_arguments or challenges:
        outcome = "partial"
    else:
        outcome = "failed"

    elapsed_s = round(max(0.0, clock() - state.run_started), 4)
    providers_used = {
        rec.provider_id for rec in state.call_records if rec.provider_id != "unknown"
    }
    mixed_provider_execution = len(providers_used) > 1 or any(
        rec.fallback_used for rec in state.call_records
    )
    return CommitteeResult(
        run_id=request.run_id,
        company_id=request.company_id,
        as_of=request.as_of,
        snapshot_id=request.snapshot_id,
        outcome=outcome,
        model_mode=adapter.model_mode,
        model_id=adapter.model_id,
        prompt_version=request.prompt_version,
        initial_arguments=initial_arguments,
        challenges=challenges,
        judge_thesis=judge_thesis,
        validation_results=state.validation_results,
        call_records=state.call_records,
        normal_calls_completed=state.normal_calls_completed,
        retries_used=state.retries_used,
        total_calls_dispatched=state.total_calls_dispatched,
        input_tokens=state.input_tokens,
        output_tokens=state.output_tokens,
        total_tokens=state.total_tokens,
        elapsed_seconds=elapsed_s,
        errors=state.errors,
        abstain_reason=abstain_reason,
        mixed_provider_execution=mixed_provider_execution,
    )
