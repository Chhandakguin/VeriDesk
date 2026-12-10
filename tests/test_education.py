"""Tests for deterministic Investor Education brief rendering (TASK 015B)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from backend.app.education.brief import render_investor_brief
from backend.app.schemas.agents import AgentArgument, JudgeThesis
from backend.app.schemas.forecast import Forecast
from backend.app.schemas.risk import PortfolioSnapshot, StressResult, StressScenarioResult
from backend.app.schemas.runs import ApiError, ResearchRun


def _make_run(status: str = "completed") -> ResearchRun:
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    return ResearchRun(
        run_id="run_edu_1",
        session_id="sess_edu_1",
        company_ids=["comp_alpha"],
        as_of=date(2026, 12, 10),
        data_mode="fixture",
        model_mode="mock",
        model_id="mock-v1",
        prompt_version="v1",
        policy_hash="a" * 64,
        snapshot_hash="b" * 64,
        feature_hash="c" * 64,
        portfolio_input_hash="d" * 64,
        status=status,
        stage="completed" if status == "completed" else ("failed" if status == "failed" else "judge"),
        created_at=now,
        idempotency_key="idem_edu_1",
        error=ApiError(
            code="err_test",
            message="Simulated failure",
            stage="judge",
            retryable=True,
            request_id="req_edu_1",
        )
        if status == "failed"
        else None,
    )


def _make_portfolio(risk_state: str = "normal") -> PortfolioSnapshot:
    return PortfolioSnapshot(
        portfolio_id="port_1",
        run_id="run_edu_1",
        cash_paise=10000000,
        nav_paise=10000000,
        peak_paise=10000000,
        drawdown=Decimal("0"),
        risk_state=risk_state,
        fees_paise=0,
        policy_hash="a" * 64,
        positions_hash="e" * 64,
        valuation_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
        data_mode="fixture",
        positions=[],
        stress=StressResult(
            budget_max_loss_pct=Decimal("0.08"),
            worst_loss_paise=0,
            worst_loss_pct=Decimal("0"),
            within_budget=True,
            scenarios=[
                StressScenarioResult(
                    scenario_name="all_equities_down_10pct",
                    shock_pct=Decimal("-0.10"),
                    loss_paise=0,
                    loss_pct_of_nav=Decimal("0"),
                    post_shock_nav_paise=10000000,
                    breached=False,
                )
            ],
        ),
    )


def _make_forecast(status: str = "committed", p: str | None = "0.6429") -> Forecast:
    return Forecast(
        forecast_id="fc_1",
        run_id="run_edu_1",
        company_id="comp_alpha",
        event="20-session outperformance vs benchmark",
        benchmark_id="bench_idx",
        basis="split_adjusted_price_vs_benchmark",
        reference_date=date(2026, 11, 1),
        start_date=date(2026, 11, 2) if status != "abstained" else None,
        target_date=date(2026, 11, 30) if status != "abstained" else None,
        p=Decimal(p) if p is not None else None,
        k=8 if status != "abstained" else 0,
        n=12 if status != "abstained" else 5,
        method_version="laplace_non_overlapping_v1",
        sample_range="2025-01-01..2026-11-01",
        status=status,
        abstain_reason="Insufficient non-overlapping blocks (5 < 12)" if status == "abstained" else None,
    )


def test_brief_complete_includes_grounded_fields_and_glossary() -> None:
    bundle = {
        "run": _make_run("completed"),
        "manifest": {"evidence_decisions": [{"evidence_id": "ev_1", "status": "verified"}]},
        "run_claims": [{"claim_id": "cl_1", "reason": "admitted_verified_fact"}],
        "arguments": [
            AgentArgument(
                argument_id="arg_1",
                role="fundamental",
                phase="initial",
                stance="support",
                supporting_claim_ids=["cl_1"],
                inference="Revenue grew steadily with clean cash conversion.",
                uncertainty=["Margin durability in Q4"],
                invalidation_conditions=["Gross margin falls below 20%"],
                status="valid",
            ),
            AgentArgument(
                argument_id="arg_2",
                role="market",
                phase="challenge",
                stance="oppose",
                supporting_claim_ids=["cl_1"],
                inference="Sector multiple already prices in growth.",
                uncertainty=["Peer valuation compression"],
                invalidation_conditions=["Peer re-rating"],
                status="valid",
            ),
        ],
        "thesis": JudgeThesis(
            run_id="run_edu_1",
            conflict_resolutions=["Weighed cash conversion over multiple"],
            addressed_challenge_ids=["arg_2"],
            remaining_disagreement=["Valuation sensitivity"],
            thesis_inference="Admitted filings support moderate positive thesis.",
            accepted_claim_ids=["cl_1"],
            selected_forecast_id="fc_1",
            status="valid",
        ),
        "forecasts": [_make_forecast("committed", "0.6429")],
        "portfolio": _make_portfolio("normal"),
    }
    brief = render_investor_brief(bundle)
    assert brief["outcome_classification"] == "risk_vetoed"  # 0 positions despite p > 0.55
    assert "Admitted filings support moderate positive thesis." in brief["what_is_known"]
    assert "Valuation sensitivity" in brief["what_remains_uncertain"]
    assert "Sector multiple already prices in growth." in brief["strongest_opposing_view"]
    assert "Gross margin falls below 20%" in brief["invalidation_conditions"]
    assert "p = (8 + 1) / (12 + 2) = 64.3%" in brief["forecast_explanation"]
    assert brief["supporting_claim_ids"] == ["cl_1"]
    assert brief["supporting_evidence_ids"] == ["ev_1"]
    assert len(brief["glossary"]) >= 5


def test_brief_distinguishes_abstained_ineligible_vetoed_partial_failed() -> None:
    base = {
        "manifest": {"evidence_decisions": []},
        "run_claims": [],
        "arguments": [],
        "thesis": None,
    }
    abstained = render_investor_brief({
        **base,
        "run": _make_run("completed"),
        "forecasts": [_make_forecast("abstained", None)],
        "portfolio": _make_portfolio("normal"),
    })
    assert abstained["outcome_classification"] == "forecast_abstained"
    assert "ABSTAINED" in abstained["forecast_explanation"]

    ineligible = render_investor_brief({
        **base,
        "run": _make_run("completed"),
        "forecasts": [_make_forecast("committed", "0.5000")],
        "portfolio": _make_portfolio("normal"),
    })
    assert ineligible["outcome_classification"] == "portfolio_ineligible"
    assert "NOT a forecast abstention" in ineligible["forecast_explanation"]

    vetoed = render_investor_brief({
        **base,
        "run": _make_run("completed"),
        "forecasts": [_make_forecast("committed", "0.6429")],
        "portfolio": _make_portfolio("vetoed"),
    })
    assert vetoed["outcome_classification"] == "risk_vetoed"
    assert "vetoed" in vetoed["portfolio_explanation"]

    partial = render_investor_brief({
        **base,
        "run": _make_run("partial"),
        "forecasts": [],
        "portfolio": None,
    })
    assert partial["outcome_classification"] == "partial"

    failed = render_investor_brief({
        **base,
        "run": _make_run("failed"),
        "forecasts": [],
        "portfolio": None,
    })
    assert failed["outcome_classification"] == "failed"
    assert "Simulated failure" in failed["what_is_known"]


def test_brief_separates_verified_facts_and_labels_interpretations() -> None:
    bundle = {
        "run": _make_run("completed"),
        "manifest": {
            "evidence_decisions": [{"evidence_id": "ev_1", "status": "verified"}],
            "quant_summary": {
                "aligned_sessions": 260,
                "latest_session": "2026-12-04",
                "total_return": "0.1250",
            },
        },
        "run_claims": [
            {
                "claim_id": "cl_rev",
                "reason": "admitted_verified_fact",
                "proposition": "Consolidated revenue in FY2026-Q2 was 1420.50 INR crore.",
            }
        ],
        "arguments": [
            AgentArgument(
                argument_id="arg_opp",
                role="market",
                phase="challenge",
                stance="oppose",
                supporting_claim_ids=["cl_rev"],
                inference="Sector multiple already prices in growth.",
                status="valid",
            )
        ],
        "thesis": JudgeThesis(
            run_id="run_edu_1",
            conflict_resolutions=["Weighed filings over sentiment"],
            addressed_challenge_ids=["arg_opp"],
            remaining_disagreement=["Valuation sensitivity"],
            thesis_inference="Admitted filings support moderate positive thesis.",
            accepted_claim_ids=["cl_rev"],
            selected_forecast_id="fc_1",
            status="valid",
        ),
        "forecasts": [_make_forecast("committed", "0.6429")],
        "portfolio": _make_portfolio("normal"),
    }
    brief = render_investor_brief(bundle)
    assert "Verified facts: Consolidated revenue in FY2026-Q2 was 1420.50 INR crore." in brief["what_is_known"]
    assert "Validated calculations:" in brief["what_is_known"]
    assert "CRO interpretation: Admitted filings support moderate positive thesis." in brief["what_is_known"]
    assert "Analyst interpretation (market/challenge): Sector multiple already prices in growth." in brief["strongest_opposing_view"]
