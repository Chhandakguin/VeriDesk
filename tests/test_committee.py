"""Offline tests for 7-call committee orchestration, limits, and outcomes (TASK 010).

Consumes ZERO live Gemini API quota.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from backend.app.agents.adapter import (
    ModelAdapterError,
    MockModelAdapter,
    TokenBudgetTracker,
)
from backend.app.agents.prompts import PROMPT_VERSION
from backend.app.orchestration.committee import (
    CommitteeLimits,
    CommitteeRequest,
    run_research_committee,
)
from backend.app.schemas.agents import AgentArgument, Challenge, JudgeThesis
from backend.app.schemas.evidence import ClaimRecord


def _sample_claims() -> list[ClaimRecord]:
    return [
        ClaimRecord(
            claim_id="CLM-001",
            entity_id="COMP-SYN-01",
            claim_type="filing_fact",
            proposition="Synthetic revenue grew 12% YoY in FY26Q2.",
            value="12",
            unit="PERCENT",
            period="FY26Q2",
            basis="consolidated",
            support_status="verified",
        ),
        ClaimRecord(
            claim_id="CLM-002",
            entity_id="COMP-SYN-01",
            claim_type="narrative_fact",
            proposition="Deduplicated news cluster notes supplier concentration.",
            support_status="verified",
        ),
        ClaimRecord(
            claim_id="CLM-003",
            entity_id="COMP-SYN-01",
            claim_type="calculation",
            proposition="20-session outperformance probability is 0.60 across 14 blocks.",
            value="0.60",
            unit="RATIO",
            period="2026-12-10",
            basis="split_adjusted_price_vs_benchmark",
            support_status="verified",
            formula_version="laplace_v1",
            operand_ids=["CLM-001"],
        ),
        ClaimRecord(
            claim_id="CLM-UNV-99",
            entity_id="COMP-SYN-01",
            claim_type="narrative_fact",
            proposition="Unverified rumor of regulatory raid.",
            support_status="suspicious",
        ),
    ]


def _make_request(
    *,
    claims: list[ClaimRecord] | None = None,
    limits: CommitteeLimits | None = None,
) -> CommitteeRequest:
    return CommitteeRequest(
        run_id="RUN-010",
        company_id="COMP-SYN-01",
        as_of=date(2026, 12, 10),
        snapshot_id="SNAP-010",
        allowed_claims=claims if claims is not None else _sample_claims(),
        allowed_calc_ids=["FCST-001"],
        allowed_forecast_ids=["FCST-001"],
        missing_categories=[],
        allowed_numeric_values=[Decimal("12"), Decimal("0.60"), 14, 20],
        prompt_version=PROMPT_VERSION,
        limits=limits or CommitteeLimits(),
    )


def _grounded_factory(
    *,
    cro_abstain: bool = False,
    override_fn: Any = None,
):
    """Build a deterministic grounded response_factory for MockModelAdapter."""
    call_seq = {"n": 0}

    def factory(schema_cls: type[Any], prompt: str, context: dict[str, Any] | None):
        call_seq["n"] += 1
        idx = call_seq["n"]
        ctx = context or {}
        if override_fn is not None:
            custom = override_fn(idx, schema_cls, prompt, ctx)
            if custom is not None:
                return custom

        role_input = ctx.get("role_input")
        role = getattr(role_input, "role", "fundamental")

        if schema_cls is AgentArgument:
            if role == "fundamental":
                return AgentArgument(
                    argument_id="arg-fundamental-001",
                    role="fundamental",
                    phase="initial",
                    stance="support",
                    supporting_claim_ids=["CLM-001"],
                    opposing_claim_ids=[],
                    calculation_ids=[],
                    inference="[MOCK:fundamental] Revenue grew 12% YoY in FY26Q2.",
                    uncertainty=["Margin sustainability beyond FY26Q2 not disclosed."],
                    invalidation_conditions=["Restatement of FY26Q2 consolidated revenue."],
                    status="valid",
                )
            if role == "market":
                return AgentArgument(
                    argument_id="arg-market-001",
                    role="market",
                    phase="initial",
                    stance="mixed",
                    supporting_claim_ids=["CLM-001"],
                    opposing_claim_ids=["CLM-002"],
                    calculation_ids=[],
                    inference="[MOCK:market] Deduplicated coverage notes supplier concentration.",
                    uncertainty=["Single origin cluster limits narrative breadth."],
                    invalidation_conditions=["Confirmed supplier disruption."],
                    status="valid",
                )
            return AgentArgument(
                argument_id="arg-quantitative-001",
                role="quantitative",
                phase="initial",
                stance="support",
                supporting_claim_ids=["CLM-003"],
                opposing_claim_ids=[],
                calculation_ids=["FCST-001"],
                inference="[MOCK:quantitative] Laplace probability is 0.60 over 14 blocks.",
                uncertainty=["Finite 14-block sample carries estimation variance."],
                invalidation_conditions=["Benchmark basis change or missing closes."],
                status="valid",
            )

        if schema_cls is Challenge:
            target = ctx["target_argument"]
            target_claims = list(target.supporting_claim_ids) + list(target.opposing_claim_ids)
            challenged = target_claims[:1] or ["CLM-001"]
            supporting = [c.claim_id for c in role_input.allowed_claims if c.claim_id not in challenged][:1]
            return Challenge(
                challenge_id=f"chg-{role}-001",
                challenger_role=role,
                target_argument_id=target.argument_id,
                challenged_claim_ids=challenged,
                objection=f"[MOCK:{role}] Challenges completeness of {target.argument_id}.",
                supporting_claim_ids=supporting,
                response_to_objection_or_revision=(
                    f"[MOCK:{role}] Retains bounded stance pending cross-role corroboration."
                ),
                unresolved_issue="Supplier concentration materiality remains open.",
            )

        if schema_cls is JudgeThesis:
            challenges = ctx.get("challenges") or []
            ch_ids = [ch.challenge_id for ch in challenges]
            return JudgeThesis(
                run_id=role_input.run_id,
                conflict_resolutions=[
                    "Balanced fundamental revenue growth against market supplier risk."
                ],
                addressed_challenge_ids=ch_ids,
                remaining_disagreement=["Supplier concentration vs 0.60 quantitative edge."],
                thesis_inference=(
                    "[MOCK:cro] Verified filing growth of 12% and 0.60 forecast edge support thesis."
                    if not cro_abstain
                    else "[MOCK:cro] Abstaining due to unresolved supplier concentration risk."
                ),
                accepted_claim_ids=["CLM-001", "CLM-002", "CLM-003"],
                selected_forecast_id=None if cro_abstain else "FCST-001",
                abstain_reason="Unresolved supplier concentration risk." if cro_abstain else None,
                status="abstained" if cro_abstain else "valid",
            )

        raise AssertionError(f"Unexpected schema {schema_cls}")

    return factory


def test_T_FR04_04_seven_call_committee_complete_outcome() -> None:
    """Committee runs exact 3+3+1=7 calls with MockModelAdapter and returns complete."""
    adapter = MockModelAdapter(response_factory=_grounded_factory())
    result = run_research_committee(_make_request(), adapter)

    assert result.outcome == "complete"
    assert result.model_mode == "mock"
    assert result.normal_calls_completed == 7
    assert result.retries_used == 0
    assert result.total_calls_dispatched == 7
    assert len(result.initial_arguments) == 3
    assert len(result.challenges) == 3
    assert result.judge_thesis is not None
    assert result.judge_thesis.selected_forecast_id == "FCST-001"
    assert len(result.validation_results) == 7
    assert all(v.valid for v in result.validation_results)
    assert result.errors == []


def test_T_FR04_05_cro_abstention_yields_abstained_outcome() -> None:
    """Explicit CRO abstention on a complete 7-call run yields outcome='abstained'."""
    adapter = MockModelAdapter(response_factory=_grounded_factory(cro_abstain=True))
    result = run_research_committee(_make_request(), adapter)

    assert result.outcome == "abstained"
    assert result.normal_calls_completed == 7
    assert result.total_calls_dispatched == 7
    assert result.judge_thesis is not None
    assert result.judge_thesis.selected_forecast_id is None
    assert result.abstain_reason == "Unresolved supplier concentration risk."


def test_T_FR06_02_unverified_claims_excluded_and_unsupported_citation_rejected() -> None:
    """Suspicious claims never enter RoleInput; citing ungrounded numbers fails compliance."""
    seen_claim_ids: list[str] = []

    def override(idx: int, schema_cls: type[Any], prompt: str, ctx: dict[str, Any]):
        del prompt
        if idx == 1:
            ri = ctx["role_input"]
            seen_claim_ids.extend(c.claim_id for c in ri.allowed_claims)
            # Inject an ungrounded number (999) into inference on first attempt.
            return AgentArgument(
                argument_id="arg-fundamental-bad",
                role="fundamental",
                phase="initial",
                stance="support",
                supporting_claim_ids=["CLM-001"],
                opposing_claim_ids=[],
                calculation_ids=[],
                inference="[MOCK:fundamental] Revenue grew 999% YoY.",
                uncertainty=[],
                invalidation_conditions=[],
                status="valid",
            )
        return None

    adapter = MockModelAdapter(response_factory=_grounded_factory(override_fn=override))
    result = run_research_committee(_make_request(), adapter)

    # Suspicious CLM-UNV-99 was filtered before reaching RoleInput.
    assert "CLM-UNV-99" not in seen_claim_ids
    # First attempt failed compliance validation, 1 retry recovered it -> 8 total calls.
    assert result.outcome == "complete"
    assert result.retries_used == 1
    assert result.normal_calls_completed == 7
    assert result.total_calls_dispatched == 8
    assert any(not v.valid for v in result.validation_results)


def test_T_NFR09_01_run_wide_retry_cap_is_one_not_per_agent() -> None:
    """After 1 retry is consumed in Round 1, a second failure in Round 2 is NOT retried."""

    def override(idx: int, schema_cls: type[Any], prompt: str, ctx: dict[str, Any]):
        del schema_cls, prompt, ctx
        if idx == 1:
            raise ModelAdapterError(
                category="transient_server_error",
                message="Simulated 503 on call 1.",
                status_code=503,
                retryable=True,
            )
        if idx == 5:
            # Round 2 first challenge fails after retry cap is already exhausted.
            raise ModelAdapterError(
                category="transient_server_error",
                message="Simulated 503 on Round 2.",
                status_code=503,
                retryable=True,
            )
        return None

    adapter = MockModelAdapter(response_factory=_grounded_factory(override_fn=override))
    result = run_research_committee(_make_request(), adapter)

    assert result.retries_used == 1
    assert result.total_calls_dispatched == 5
    assert result.outcome == "partial"
    assert len(result.initial_arguments) == 3
    assert len(result.challenges) == 0
    assert result.judge_thesis is None


def test_T_NFR09_02_token_budget_exhaustion_stops_dispatch() -> None:
    """Exhausting input or output token budget halts further committee dispatch."""
    limits = CommitteeLimits(max_input_tokens=600, max_output_tokens=7000)
    budget = TokenBudgetTracker(max_input_tokens=600, max_output_tokens=7000)
    adapter = MockModelAdapter(
        budget=budget,
        response_factory=_grounded_factory(),
        simulated_input_tokens=250,
        simulated_output_tokens=100,
    )
    result = run_research_committee(_make_request(limits=limits), adapter)

    # Call 1: 250, Call 2: 500, Call 3: 750 -> exceeds 600 on Call 3, halting further dispatch.
    assert result.outcome == "partial"
    assert result.total_calls_dispatched == 3
    assert len(result.initial_arguments) == 2
    assert len(result.challenges) == 0
    assert result.judge_thesis is None
    assert any(err.category == "budget_exceeded" for err in result.errors)


def test_T_NFR09_03_run_deadline_and_per_call_deadline_stop_dispatch() -> None:
    """Exceeding 120s run deadline or 20s per-call deadline halts dispatch cleanly."""
    # 1) Run deadline exceeded after 2 calls.
    ticks = iter([0.0, 1.0, 2.0, 50.0, 51.0, 121.0])
    adapter = MockModelAdapter(response_factory=_grounded_factory())
    result = run_research_committee(
        _make_request(limits=CommitteeLimits(run_deadline_s=120.0)),
        adapter,
        clock=lambda: next(ticks, 121.0),
    )

    assert result.outcome == "partial"
    assert result.total_calls_dispatched == 2
    assert any(err.category == "timeout" for err in result.errors)

    # 2) Per-call deadline exceeded (>20s) on every call -> 1 retry used, all fail -> failed.
    slow_ticks = iter(
        [0.0, 0.0, 0.0, 25.0, 25.0, 25.0, 50.0, 50.0, 50.0, 75.0, 75.0, 75.0, 100.0, 100.0]
    )
    adapter2 = MockModelAdapter(response_factory=_grounded_factory())
    result2 = run_research_committee(
        _make_request(limits=CommitteeLimits(per_call_deadline_s=20.0)),
        adapter2,
        clock=lambda: next(slow_ticks, 100.0),
    )

    assert result2.outcome == "failed"
    assert result2.retries_used == 1
    assert result2.total_calls_dispatched == 4
    assert result2.judge_thesis is None


def test_T_NFR09_04_non_retryable_error_on_first_call_yields_failed() -> None:
    """Non-retryable credential/auth error on call 1 halts immediately with outcome='failed'."""

    def override(idx: int, schema_cls: type[Any], prompt: str, ctx: dict[str, Any]):
        del idx, schema_cls, prompt, ctx
        raise ModelAdapterError(
            category="auth_or_entitlement",
            message="Invalid API key.",
            status_code=401,
            retryable=False,
        )

    adapter = MockModelAdapter(response_factory=_grounded_factory(override_fn=override))
    result = run_research_committee(_make_request(), adapter)

    assert result.outcome == "failed"
    assert result.total_calls_dispatched == 1
    assert result.retries_used == 0
    assert result.initial_arguments == {}
    assert result.challenges == []
    assert result.judge_thesis is None


def test_T_FR06_03_cro_cannot_select_unauthorized_forecast_id() -> None:
    """CRO selecting a forecast ID outside allowed_forecast_ids is rejected."""

    def override(idx: int, schema_cls: type[Any], prompt: str, ctx: dict[str, Any]):
        del idx, prompt
        if schema_cls is JudgeThesis:
            ri = ctx["role_input"]
            challenges = ctx["challenges"]
            return JudgeThesis(
                run_id=ri.run_id,
                conflict_resolutions=["Resolved"],
                addressed_challenge_ids=[c.challenge_id for c in challenges],
                remaining_disagreement=[],
                thesis_inference="[MOCK:cro] Selected unauthorized forecast.",
                accepted_claim_ids=["CLM-001"],
                selected_forecast_id="FCST-INVENTED-999",
                abstain_reason=None,
                status="valid",
            )
        return None

    adapter = MockModelAdapter(response_factory=_grounded_factory(override_fn=override))
    result = run_research_committee(_make_request(), adapter)

    assert result.outcome == "partial"
    assert result.judge_thesis is None
    assert result.retries_used == 1
    assert any(err.category == "validation_failure" for err in result.errors)
