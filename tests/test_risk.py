"""Tests for eligibility boundaries, fees, drawdown latch, and risk vetoes."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from backend.app.policy import DEFAULT_POLICY, InstitutionalPolicy
from backend.app.risk import (
    CompanyRiskInput,
    calculate_drawdown,
    calculate_fee_paise,
    check_eligibility,
    evaluate_portfolio,
)
from backend.app.schemas.agents import JudgeThesis
from backend.app.schemas.forecast import Forecast

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def _make_forecast(
    company_id: str,
    *,
    p: Decimal | None = Decimal("0.60"),
    status: str = "committed",
    forecast_id: str | None = None,
) -> Forecast:
    fid = forecast_id or f"fc_{company_id}"
    if status == "abstained":
        return Forecast(
            forecast_id=fid,
            run_id="run_1",
            company_id=company_id,
            event="20-session outperformance vs FICT_IDX_50",
            benchmark_id="FICT_IDX_50",
            basis="split_adjusted_price_vs_benchmark",
            reference_date=date(2026, 12, 4),
            p=None,
            k=0,
            n=5,
            method_version="v1",
            sample_range="2025-12-01..2026-12-04",
            status="abstained",
            abstain_reason="insufficient_blocks",
        )
    return Forecast(
        forecast_id=fid,
        run_id="run_1",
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
        status=status,  # type: ignore[arg-type]
    )


def _eligible_input(
    company_id: str = "FICT_IND_01",
    *,
    sector: str | None = "Fictional Industrials",
    price_paise: int | None = 10_000,
    p: Decimal = Decimal("0.60"),
) -> CompanyRiskInput:
    return CompanyRiskInput(
        company_id=company_id,
        sector=sector,
        sector_verified=True,
        price_paise=price_paise,
        price_evidence_id=f"ev_px_{company_id}",
        forecast=_make_forecast(company_id, p=p),
        has_admitted_filing_fact=True,
        has_admitted_narrative_fact=True,
        has_material_contradiction=False,
        judge_abstained=False,
    )


def test_T_FR09_probability_exact_boundary() -> None:
    at_boundary = _eligible_input("C_BOUNDARY", p=Decimal("0.55"))
    above_boundary = _eligible_input("C_ABOVE", p=Decimal("0.5501"))

    assert "probability_below_threshold" in check_eligibility(at_boundary, DEFAULT_POLICY)
    assert check_eligibility(above_boundary, DEFAULT_POLICY) == []


def test_T_FR09_eligibility_rejections() -> None:
    abstained = _eligible_input("C_ABS")
    abstained = abstained.model_copy(
        update={"forecast": _make_forecast("C_ABS", status="abstained")}
    )
    assert "forecast_abstained" in check_eligibility(abstained, DEFAULT_POLICY)

    unknown_sec = _eligible_input("C_SEC", sector="unknown")
    assert "unknown_or_unverified_sector" in check_eligibility(unknown_sec, DEFAULT_POLICY)

    unverified_sec = _eligible_input("C_UNV").model_copy(update={"sector_verified": False})
    assert "unknown_or_unverified_sector" in check_eligibility(unverified_sec, DEFAULT_POLICY)

    zero_price = _eligible_input("C_ZERO", price_paise=0)
    assert "invalid_or_missing_price" in check_eligibility(zero_price, DEFAULT_POLICY)

    neg_price = _eligible_input("C_NEG", price_paise=-500)
    assert "invalid_or_missing_price" in check_eligibility(neg_price, DEFAULT_POLICY)

    no_filing = _eligible_input("C_FIL").model_copy(update={"has_admitted_filing_fact": False})
    assert "missing_admitted_filing_fact" in check_eligibility(no_filing, DEFAULT_POLICY)

    no_narr = _eligible_input("C_NAR").model_copy(update={"has_admitted_narrative_fact": False})
    assert "missing_admitted_narrative_fact" in check_eligibility(no_narr, DEFAULT_POLICY)

    contradiction = _eligible_input("C_CON").model_copy(update={"has_material_contradiction": True})
    assert "material_contradiction" in check_eligibility(contradiction, DEFAULT_POLICY)

    judge_abs = _eligible_input("C_JABS").model_copy(
        update={
            "judge_thesis": JudgeThesis(
                run_id="run_1",
                thesis_inference="Insufficient corroborated evidence.",
                abstain_reason="missing_corroboration",
                status="abstained",
            )
        }
    )
    assert "judge_abstained_or_invalid" in check_eligibility(judge_abs, DEFAULT_POLICY)


def test_T_FR10_fee_rounding_upward_paise() -> None:
    assert calculate_fee_paise(0, 10) == 0
    assert calculate_fee_paise(100_000, 10) == 100
    # 105 * 10 / 10000 = 0.105 -> ceil = 1 paisa
    assert calculate_fee_paise(105, 10) == 1
    # 10_001 * 10 / 10000 = 10.001 -> ceil = 11 paise
    assert calculate_fee_paise(10_001, 10) == 11


def test_T_FR11_drawdown_latch_blocks_buys_reduces_to_40pct_and_never_resets() -> None:
    # Step 1: Build an initial portfolio with 2 positions across 2 sectors (~30% equity)
    # Using a policy with target 0.20 and max_position 0.25? No, use DEFAULT_POLICY (15% each = 30%, or 3 companies = 45%)
    c1 = _eligible_input("C1", sector="SecA", price_paise=10_000, p=Decimal("0.62"))
    c2 = _eligible_input("C2", sector="SecB", price_paise=10_000, p=Decimal("0.62"))
    c3 = _eligible_input("C3", sector="SecC", price_paise=10_000, p=Decimal("0.62"))

    res1 = evaluate_portfolio(
        portfolio_id="pf_1",
        run_id="run_1",
        company_inputs=[c1, c2, c3],
        valuation_at=NOW,
    )
    snap1 = res1.snapshot
    assert snap1.risk_state == "normal"
    assert len(snap1.positions) == 3  # ~45% equity total (15% each)

    # Step 2: Simulate price drop causing >= 10% drawdown from peak (10,000,000 -> <= 9,000,000)
    # Equity is ~4,500,000 (450 shares total at 10,000). If prices drop to 7,000 (-30%),
    # equity drops by ~1,350,000 -> NAV ~8,645,500 -> drawdown ~13.5% >= 10%!
    c1_drop = _eligible_input("C1", sector="SecA", price_paise=7_000, p=Decimal("0.65"))
    c2_drop = _eligible_input("C2", sector="SecB", price_paise=7_000, p=Decimal("0.65"))
    c3_drop = _eligible_input("C3", sector="SecC", price_paise=7_000, p=Decimal("0.65"))
    # Even if a 4th eligible company appears, risk-off must block new purchases!
    c4_new = _eligible_input("C4", sector="SecD", price_paise=10_000, p=Decimal("0.70"))

    res2 = evaluate_portfolio(
        portfolio_id="pf_2",
        run_id="run_2",
        company_inputs=[c1_drop, c2_drop, c3_drop, c4_new],
        valuation_at=NOW,
        prior_snapshot=snap1,
    )
    snap2 = res2.snapshot
    assert snap2.risk_state == "risk_off_drawdown_latch"
    assert snap2.drawdown >= Decimal("0.10")
    # C4 must NOT be bought
    assert all(p.company_id != "C4" for p in snap2.positions)
    # Equity must be reduced to <= 40% of NAV
    equity_val = sum(p.market_value_paise for p in snap2.positions)
    assert Decimal(equity_val) / Decimal(snap2.nav_paise) <= DEFAULT_POLICY.risk_off_max_equity_weight

    # Step 3: Prices recover above peak, but latch must NOT reset within same portfolio lineage!
    c1_rec = _eligible_input("C1", sector="SecA", price_paise=20_000, p=Decimal("0.70"))
    c4_rec = _eligible_input("C4", sector="SecD", price_paise=10_000, p=Decimal("0.70"))
    res3 = evaluate_portfolio(
        portfolio_id="pf_3",
        run_id="run_3",
        company_inputs=[c1_rec, c4_rec],
        valuation_at=NOW,
        prior_snapshot=snap2,
    )
    snap3 = res3.snapshot
    assert snap3.risk_state == "risk_off_drawdown_latch"
    assert all(p.company_id != "C4" for p in snap3.positions)


def test_T_SEC02_independent_risk_veto_and_partial_run() -> None:
    c1 = _eligible_input("C1", sector="SecA", price_paise=10_000)

    partial_res = evaluate_portfolio(
        portfolio_id="pf_partial",
        run_id="run_partial",
        company_inputs=[c1],
        valuation_at=NOW,
        is_partial_run=True,
    )
    assert partial_res.snapshot.risk_state == "vetoed"
    assert partial_res.snapshot.positions == []
    assert partial_res.snapshot.cash_paise == DEFAULT_POLICY.starting_nav_paise
    assert "partial_run_no_new_allocation" in partial_res.veto_reasons

    vetoed_res = evaluate_portfolio(
        portfolio_id="pf_veto",
        run_id="run_veto",
        company_inputs=[c1],
        valuation_at=NOW,
        veto_reason="compliance_hold",
    )
    assert vetoed_res.snapshot.risk_state == "vetoed"
    assert vetoed_res.snapshot.positions == []
    assert "risk_veto:compliance_hold" in vetoed_res.snapshot.breaches


def test_T_FR11_stale_price_on_existing_holding_reports_breach_no_fictitious_fill() -> None:
    c1 = _eligible_input("C1", sector="SecA", price_paise=10_000)
    res1 = evaluate_portfolio(
        portfolio_id="pf_1",
        run_id="run_1",
        company_inputs=[c1],
        valuation_at=NOW,
    )
    assert len(res1.snapshot.positions) == 1
    orig_qty = res1.snapshot.positions[0].quantity

    # Next run: C1 has missing price (None); must not invent a fill or sell it
    c1_stale = _eligible_input("C1", sector="SecA", price_paise=None)
    res2 = evaluate_portfolio(
        portfolio_id="pf_2",
        run_id="run_2",
        company_inputs=[c1_stale],
        valuation_at=NOW,
        prior_snapshot=res1.snapshot,
    )
    assert "stale_or_missing_price:C1" in res2.snapshot.breaches
    assert len(res2.snapshot.positions) == 1
    assert res2.snapshot.positions[0].quantity == orig_qty
    assert res2.snapshot.fees_paise == 0


def test_T_FR11_drawdown_helper_bounds() -> None:
    assert calculate_drawdown(10_000_000, 10_500_000) == Decimal("0")
    assert calculate_drawdown(10_000_000, 9_000_000) == Decimal("0.1")
    assert calculate_drawdown(10_000_000, 0) == Decimal("1")
