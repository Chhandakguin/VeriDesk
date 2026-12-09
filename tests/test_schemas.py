"""Offline unit tests for strict Pydantic v2 domain and API schemas (TASK 005)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from backend.app.schemas import (
    AgentArgument,
    ApiError,
    BudgetLedger,
    Challenge,
    ClaimEvidence,
    ClaimRecord,
    EvidenceFlags,
    EvidenceRecord,
    Forecast,
    ForecastResolution,
    JudgeThesis,
    PortfolioSnapshot,
    Position,
    ResearchRun,
    RoleInput,
    ShockEvent,
    StageEvent,
    StressResult,
    StressScenarioResult,
    canonical_sha256,
)

VALID_HASH = "a" * 64
UTC_NOW = datetime(2026, 12, 10, 3, 30, 0, tzinfo=timezone.utc)


def _sample_evidence() -> EvidenceRecord:
    return EvidenceRecord(
        evidence_id="ev-001",
        source_id="src-nse-01",
        company_id="cmp-001",
        canonical_locator="fixture://cmp-001/q2-filing",
        passage_locator="section:2,para:4",
        permitted_excerpt="Revenue increased 12% YoY.",
        origin_cluster="cluster-filing-1",
        content_hash=VALID_HASH,
        observed_at=UTC_NOW,
        published_at=UTC_NOW,
        available_at=UTC_NOW,
        retrieved_at=UTC_NOW,
        rights_version="v1",
        status="verified",
        reason="Admitted from verified fixture filing.",
        flags=EvidenceFlags(
            authentic=True,
            supported=True,
            relevant=True,
            injection_detected=False,
            rights_retrieval="allowed",
            rights_storage="allowed",
            rights_display="allowed",
            rights_export="allowed",
            rights_model_transfer="allowed",
        ),
    )


def _sample_claim(claim_id: str = "clm-001") -> ClaimRecord:
    return ClaimRecord(
        claim_id=claim_id,
        entity_id="cmp-001",
        claim_type="filing_fact",
        proposition="Q2 revenue was 1200 crore INR.",
        value=Decimal("1200"),
        unit="INR_CRORE",
        period="FY26Q2",
        basis="consolidated",
        support_status="verified",
    )


def _sample_stress() -> StressResult:
    return StressResult(
        budget_max_loss_pct=Decimal("0.08"),
        worst_loss_paise=450_000,
        worst_loss_pct=Decimal("0.045"),
        within_budget=True,
        scenarios=[
            StressScenarioResult(
                scenario_name="broad_equity_-10pct",
                shock_pct=Decimal("-0.10"),
                loss_paise=450_000,
                loss_pct_of_nav=Decimal("0.045"),
                post_shock_nav_paise=9_550_000,
                breached=False,
            )
        ],
    )


def test_T_SEC01_01_evidence_and_claim_valid_and_forbid_extra() -> None:
    """Valid EvidenceRecord, ClaimRecord, and ClaimEvidence parse; extra fields fail."""
    ev = _sample_evidence()
    clm = _sample_claim()
    link = ClaimEvidence(claim_id=clm.claim_id, evidence_id=ev.evidence_id)
    assert link.claim_id == "clm-001"

    with pytest.raises(ValidationError):
        EvidenceRecord.model_validate({**ev.model_dump(), "trust_override": True})

    with pytest.raises(ValidationError):
        ClaimRecord.model_validate({**clm.model_dump(), "extra_field": "x"})


def test_T_SEC01_02_calculation_claim_requires_formula_and_operands() -> None:
    """Calculation claims require non-empty formula_version and operand_ids."""
    with pytest.raises(ValidationError):
        ClaimRecord(
            claim_id="clm-calc-1",
            entity_id="cmp-001",
            claim_type="calculation",
            proposition="Debt to equity ratio is 0.5.",
            value=Decimal("0.5"),
            support_status="verified",
        )

    valid_calc = ClaimRecord(
        claim_id="clm-calc-1",
        entity_id="cmp-001",
        claim_type="calculation",
        proposition="Debt to equity ratio is 0.5.",
        value=Decimal("0.5"),
        support_status="verified",
        formula_version="de_v1",
        operand_ids=["clm-001", "clm-002"],
    )
    assert valid_calc.operand_ids == ["clm-001", "clm-002"]


@pytest.mark.parametrize("bad_id", ["", "   ", "id with spaces", "../etc/passwd", "a/b"])
def test_T_E08_01_invalid_identifiers_rejected(bad_id: str) -> None:
    """Malformed or path-like IDs are rejected across schemas."""
    with pytest.raises(ValidationError):
        ClaimEvidence(claim_id=bad_id, evidence_id="ev-001")


@pytest.mark.parametrize("bad_num", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_T_E08_02_nonfinite_decimals_rejected(bad_num: Decimal) -> None:
    """NaN and +/-Infinity Decimals are rejected in claims, forecasts, and budgets."""
    with pytest.raises(ValidationError):
        ClaimRecord(
            claim_id="clm-001",
            entity_id="cmp-001",
            claim_type="filing_fact",
            proposition="Non-finite value test.",
            value=bad_num,
            support_status="verified",
        )

    with pytest.raises(ValidationError):
        BudgetLedger(
            run_id="run-1",
            call_id="call-1",
            model_id="gemini-2.5-flash-lite",
            reserved_usd=bad_num,
            input_tokens=100,
            output_tokens=50,
            status="reserved",
            created_at=UTC_NOW,
        )


def test_T_FR04_01_agent_contracts_reject_urls_extra_fields_and_bad_ids() -> None:
    """AgentArgument, Challenge, and JudgeThesis forbid URLs, extra fields, and invalid IDs."""
    clm = _sample_claim()
    role_input = RoleInput(
        run_id="run-1",
        company_id="cmp-001",
        as_of=date(2026, 12, 10),
        snapshot_id="snap-1",
        role="fundamental",
        allowed_claims=[clm],
        allowed_calc_ids=["calc-1"],
        missing_categories=[],
        prior_arguments=[],
        prompt_version="p0-v1",
    )
    assert role_input.role == "fundamental"

    arg = AgentArgument(
        argument_id="arg-1",
        role="fundamental",
        phase="initial",
        stance="support",
        supporting_claim_ids=["clm-001"],
        opposing_claim_ids=[],
        calculation_ids=["calc-1"],
        inference="Revenue growth is supported by verified Q2 filing.",
        uncertainty=["Single-quarter observation"],
        invalidation_conditions=["Margin compression in Q3"],
        status="valid",
    )
    arg.validate_membership({"clm-001"}, {"calc-1"})

    with pytest.raises(ValueError, match="Unauthorized claim IDs"):
        arg.validate_membership({"clm-999"}, {"calc-1"})

    # Reject URL in inference
    with pytest.raises(ValidationError):
        AgentArgument.model_validate(
            {**arg.model_dump(), "inference": "See https://evil.example/payload"}
        )

    # Reject forecast/allocation/policy fields in analyst output
    with pytest.raises(ValidationError):
        AgentArgument.model_validate({**arg.model_dump(), "p": Decimal("0.75")})
    with pytest.raises(ValidationError):
        AgentArgument.model_validate({**arg.model_dump(), "target_weight": Decimal("0.2")})

    # Reject overlapping supporting and opposing claims
    with pytest.raises(ValidationError):
        AgentArgument.model_validate(
            {**arg.model_dump(), "opposing_claim_ids": ["clm-001"]}
        )

    ch = Challenge(
        challenge_id="ch-1",
        challenger_role="market",
        target_argument_id="arg-1",
        challenged_claim_ids=["clm-001"],
        objection="Narrative risk from sector headwinds not reflected.",
        supporting_claim_ids=[],
        response_to_objection_or_revision="Retain cautious stance pending Q3.",
        unresolved_issue="Sector demand elasticity",
    )
    assert ch.challenger_role == "market"

    # JudgeThesis requires XOR between selected_forecast_id and abstain_reason
    with pytest.raises(ValidationError):
        JudgeThesis(
            run_id="run-1",
            thesis_inference="Neither selected nor abstained.",
            status="valid",
        )
    with pytest.raises(ValidationError):
        JudgeThesis(
            run_id="run-1",
            thesis_inference="Both selected and abstained.",
            selected_forecast_id="fc-1",
            abstain_reason="Insufficient data",
            status="valid",
        )


def test_T_FR05_01_forecast_and_resolution_validation() -> None:
    """Forecast validates probability bounds, k<=n, dates, and abstain rules."""
    valid_fc = Forecast(
        forecast_id="fc-1",
        run_id="run-1",
        company_id="cmp-001",
        event="20-session split-adjusted price return > NIFTY50",
        benchmark_id="NIFTY50",
        basis="split_adjusted_price_vs_benchmark",
        reference_date=date(2026, 12, 10),
        start_date=date(2026, 12, 11),
        target_date=date(2027, 1, 8),
        committed_at=UTC_NOW,
        p=Decimal("0.642857"),
        k=8,
        n=12,
        method_version="laplace_v1",
        sample_range="2025-11-01..2026-12-10",
        rationale_ids=["clm-001"],
        status="committed",
    )
    assert valid_fc.p == Decimal("0.642857")

    # Invalid probability > 1 or < 0
    with pytest.raises(ValidationError):
        Forecast.model_validate({**valid_fc.model_dump(), "p": Decimal("1.01")})
    with pytest.raises(ValidationError):
        Forecast.model_validate({**valid_fc.model_dump(), "p": Decimal("-0.01")})

    # k > n rejected
    with pytest.raises(ValidationError):
        Forecast.model_validate({**valid_fc.model_dump(), "k": 13, "n": 12})

    # Abstained forecast must have p=None and abstain_reason
    abstained = Forecast(
        forecast_id="fc-2",
        run_id="run-1",
        company_id="cmp-001",
        event="20-session split-adjusted price return > NIFTY50",
        benchmark_id="NIFTY50",
        basis="split_adjusted_price_vs_benchmark",
        reference_date=date(2026, 12, 10),
        p=None,
        k=5,
        n=8,
        method_version="laplace_v1",
        sample_range="2026-04-01..2026-12-10",
        status="abstained",
        abstain_reason="Insufficient non-overlapping blocks (n=8 < 12).",
    )
    assert abstained.p is None

    res = ForecastResolution(
        forecast_id="fc-1",
        resolved_at=UTC_NOW,
        realized_return=Decimal("0.042"),
        benchmark_return=Decimal("0.015"),
        outcome=1,
        evidence_ids=["ev-001"],
    )
    assert res.outcome == 1


def test_T_FR09_01_portfolio_and_position_invariants() -> None:
    """PortfolioSnapshot enforces exact integer paise NAV and peak >= NAV."""
    pos = Position(
        portfolio_id="pf-1",
        company_id="cmp-001",
        quantity=10,
        price_paise=150_000,
        price_evidence_id="ev-price-1",
        sector="IT",
        market_value_paise=1_500_000,
    )
    pf = PortfolioSnapshot(
        portfolio_id="pf-1",
        run_id="run-1",
        cash_paise=8_500_000,
        nav_paise=10_000_000,
        peak_paise=10_000_000,
        drawdown=Decimal("0"),
        risk_state="normal",
        fees_paise=1_500,
        policy_hash=VALID_HASH,
        positions_hash=VALID_HASH,
        positions=[pos],
        stress=_sample_stress(),
        breaches=[],
        valuation_at=UTC_NOW,
        data_mode="fixture",
    )
    assert pf.nav_paise == 10_000_000

    with pytest.raises(ValidationError):
        PortfolioSnapshot.model_validate({**pf.model_dump(), "nav_paise": 9_999_999})

    with pytest.raises(ValidationError):
        Position.model_validate({**pos.model_dump(), "market_value_paise": 1_500_001})


def test_T_NFR08_01_run_stage_shock_and_error_contracts() -> None:
    """ResearchRun, StageEvent, ShockEvent, and ApiError validate and hash deterministically."""
    err = ApiError(
        code="MODEL_TIMEOUT",
        message="Role call exceeded 20s deadline.",
        stage="committee_initial",
        retryable=True,
        request_id="req-123",
    )
    run = ResearchRun(
        run_id="run-1",
        session_id="sess-1",
        company_ids=["cmp-001"],
        as_of=date(2026, 12, 10),
        data_mode="fixture",
        model_mode="mock",
        status="completed",
        stage="completed",
        model_id="mock-v1",
        prompt_version="p0-v1",
        policy_hash=VALID_HASH,
        snapshot_hash=VALID_HASH,
        feature_hash=VALID_HASH,
        portfolio_input_hash=VALID_HASH,
        created_at=UTC_NOW,
        completed_at=UTC_NOW,
        error=err,
        idempotency_key="idem-001",
    )
    stage = StageEvent(
        run_id="run-1",
        sequence=1,
        stage="compliance",
        status="completed",
        timestamp=UTC_NOW,
        sanitized_message="Admitted 4 verified claims.",
    )
    shock = ShockEvent(
        shock_id="shk-1",
        session_id="sess-1",
        parent_run_id="run-1",
        child_run_id="run-2",
        item_hash=VALID_HASH,
        permitted_payload="RBI increases repo rate by 25 bps.",
        source_hint="RBI press release",
        mode="controlled",
        classification="macro_rate_shock",
        comparable=True,
    )
    assert run.run_id == stage.run_id == shock.parent_run_id

    h1 = canonical_sha256({"b": Decimal("1.50"), "a": [1, 2]})
    h2 = canonical_sha256({"a": [1, 2], "b": Decimal("1.5")})
    assert h1 == h2 and len(h1) == 64
