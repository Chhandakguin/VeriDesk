"""Tests for stress testing (-10% broad, -20% sector, -30% largest) and 8% budget."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from backend.app.policy import DEFAULT_POLICY, InstitutionalPolicy
from backend.app.risk import CompanyRiskInput, compute_post_shock_metrics, evaluate_portfolio, evaluate_stress
from backend.app.schemas.forecast import Forecast
from backend.app.schemas.risk import Position

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def _forecast(company_id: str, p: Decimal = Decimal("0.65")) -> Forecast:
    return Forecast(
        forecast_id=f"fc_{company_id}",
        run_id="run_stress",
        company_id=company_id,
        event="20-session outperformance vs FICT_IDX_50",
        benchmark_id="FICT_IDX_50",
        basis="split_adjusted_price_vs_benchmark",
        reference_date=date(2026, 12, 4),
        start_date=date(2026, 12, 7),
        target_date=date(2027, 1, 5),
        p=p,
        k=8,
        n=12,
        method_version="v1",
        sample_range="2025-12-01..2026-12-04",
        status="committed",
    )


def test_T_FR10_stress_scenarios_and_post_shock_metrics() -> None:
    positions = [
        Position(
            portfolio_id="pf_1",
            company_id="C1",
            quantity=200,
            price_paise=10_000,
            price_evidence_id="ev_1",
            sector="SecA",
            market_value_paise=2_000_000,
        ),
        Position(
            portfolio_id="pf_1",
            company_id="C2",
            quantity=150,
            price_paise=10_000,
            price_evidence_id="ev_2",
            sector="SecA",
            market_value_paise=1_500_000,
        ),
        Position(
            portfolio_id="pf_1",
            company_id="C3",
            quantity=100,
            price_paise=10_000,
            price_evidence_id="ev_3",
            sector="SecB",
            market_value_paise=1_000_000,
        ),
    ]
    nav = 10_000_000
    cash = 5_500_000

    stress = evaluate_stress(positions, nav, DEFAULT_POLICY)
    names = {s.scenario_name: s for s in stress.scenarios}
    assert "broad_equity_-10pct" in names
    assert "sector_SecA_-20pct" in names
    assert "sector_SecB_-20pct" in names
    assert "largest_holding_-30pct" in names

    # Broad -10% on 4,500,000 = 450,000 (4.5%)
    assert names["broad_equity_-10pct"].loss_paise == 450_000
    # SecA -20% on 3,500,000 = 700,000 (7.0%)
    assert names["sector_SecA_-20pct"].loss_paise == 700_000
    # Largest holding (C1=2,000,000) -30% = 600,000 (6.0%)
    assert names["largest_holding_-30pct"].loss_paise == 600_000

    assert stress.worst_loss_paise == 700_000
    assert stress.worst_loss_pct == Decimal("0.07")
    assert stress.within_budget is True

    metrics = compute_post_shock_metrics(positions, cash, nav, DEFAULT_POLICY)
    assert len(metrics) == len(stress.scenarios)


def test_T_FR10_stress_empty_portfolio() -> None:
    stress = evaluate_stress([], 10_000_000, DEFAULT_POLICY)
    assert stress.worst_loss_paise == 0
    assert stress.worst_loss_pct == Decimal("0")
    assert stress.within_budget is True


def test_T_FR10_stress_budget_triggers_proportional_target_reduction() -> None:
    # Tighter stress budget (4%) with 15% target position -> largest -30% would be 4.5% > 4%
    # Engine must proportionally reduce targets so final portfolio is <= 4% stress loss!
    tight_policy = InstitutionalPolicy(stress_budget_max_loss=Decimal("0.04"))
    c1 = CompanyRiskInput(
        company_id="C1",
        sector="SecA",
        sector_verified=True,
        price_paise=10_000,
        price_evidence_id="ev_1",
        forecast=_forecast("C1"),
        has_admitted_filing_fact=True,
        has_admitted_narrative_fact=True,
    )
    res = evaluate_portfolio(
        portfolio_id="pf_tight",
        run_id="run_tight",
        company_inputs=[c1],
        valuation_at=NOW,
        policy=tight_policy,
    )
    snap = res.snapshot
    assert snap.risk_state == "normal"
    assert snap.stress.within_budget is True
    assert snap.stress.worst_loss_pct <= Decimal("0.04")
    assert len(snap.positions) == 1
    assert snap.positions[0].quantity < 150


def test_T_FR10_irreducible_stress_budget_breach_vetoes() -> None:
    # Prior snapshot holds 15% of C1 with stale price (missing current price -> cannot sell),
    # and tight stress budget of 3% (largest -30% = 4.5% > 3%) -> must veto!
    c1 = CompanyRiskInput(
        company_id="C1",
        sector="SecA",
        sector_verified=True,
        price_paise=10_000,
        price_evidence_id="ev_1",
        forecast=_forecast("C1"),
        has_admitted_filing_fact=True,
        has_admitted_narrative_fact=True,
    )
    res1 = evaluate_portfolio(
        portfolio_id="pf_1",
        run_id="run_1",
        company_inputs=[c1],
        valuation_at=NOW,
    )

    tight_policy = InstitutionalPolicy(stress_budget_max_loss=Decimal("0.03"))
    c1_stale = c1.model_copy(update={"price_paise": None})
    res2 = evaluate_portfolio(
        portfolio_id="pf_2",
        run_id="run_2",
        company_inputs=[c1_stale],
        valuation_at=NOW,
        prior_snapshot=res1.snapshot,
        policy=tight_policy,
    )
    assert res2.snapshot.risk_state == "vetoed"
    assert "stress_budget_exceeded" in res2.veto_reasons
    assert "risk_veto:stress_budget_exceeded" in res2.snapshot.breaches
