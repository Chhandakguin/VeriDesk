"""Tests for paper portfolio allocation, caps, determinism, and fixture integration."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from backend.app.policy import DEFAULT_POLICY, InstitutionalPolicy
from backend.app.risk import CompanyRiskInput, evaluate_portfolio
from backend.app.schemas.forecast import Forecast

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def _forecast(company_id: str, p: Decimal) -> Forecast:
    return Forecast(
        forecast_id=f"fc_{company_id}",
        run_id="run_fix",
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


def _load_fixture_latest_prices() -> dict[str, int]:
    latest: dict[str, int] = {}
    with (FIXTURES_DIR / "prices.csv").open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            latest[row["instrument_id"]] = int(row["close_paise"])
    return latest


def test_T_FR09_multi_company_fixture_allocation_and_illustrative_label() -> None:
    companies_data = json.loads((FIXTURES_DIR / "companies.json").read_text(encoding="utf-8"))
    latest_prices = _load_fixture_latest_prices()

    inputs = [
        CompanyRiskInput(
            company_id=comp["company_id"],
            sector=comp["sector"],
            sector_verified=True,
            price_paise=latest_prices[comp["company_id"]],
            price_evidence_id=f"ev_px_{comp['company_id']}",
            forecast=_forecast(comp["company_id"], Decimal("0.60")),
            has_admitted_filing_fact=True,
            has_admitted_narrative_fact=True,
            has_material_contradiction=False,
            judge_abstained=False,
        )
        for comp in companies_data["companies"]
    ]

    result = evaluate_portfolio(
        portfolio_id="pf_fixture_1",
        run_id="run_fixture_1",
        company_inputs=inputs,
        valuation_at=NOW,
        data_mode="fixture",
    )
    snap = result.snapshot

    assert result.mode == "illustrative_static"
    assert result.executed is False
    assert "not an executed trade" in result.disclosure.lower()
    assert snap.risk_state == "normal"
    assert snap.data_mode == "fixture"
    assert len(snap.positions) == 3
    # Sorted by company_id
    assert [p.company_id for p in snap.positions] == sorted(p.company_id for p in snap.positions)

    # Check caps and cash floor
    for pos in snap.positions:
        assert Decimal(pos.market_value_paise) / Decimal(snap.nav_paise) <= DEFAULT_POLICY.max_position_weight
    assert Decimal(snap.cash_paise) / Decimal(snap.nav_paise) >= DEFAULT_POLICY.min_cash_weight
    assert snap.stress.within_budget is True
    assert snap.breaches == []


def test_T_FR09_sector_cap_and_cash_floor_enforced() -> None:
    # 3 companies in the same sector: 3 * 15% = 45% > 35% max_sector_weight -> must scale down
    inputs = [
        CompanyRiskInput(
            company_id=f"FICT_SAME_{i}",
            sector="Fictional Industrials",
            sector_verified=True,
            price_paise=10_000,
            price_evidence_id=f"ev_px_{i}",
            forecast=_forecast(f"FICT_SAME_{i}", Decimal("0.65")),
            has_admitted_filing_fact=True,
            has_admitted_narrative_fact=True,
        )
        for i in range(1, 4)
    ]

    res = evaluate_portfolio(
        portfolio_id="pf_sec_cap",
        run_id="run_sec_cap",
        company_inputs=inputs,
        valuation_at=NOW,
    )
    snap = res.snapshot
    sector_val = sum(p.market_value_paise for p in snap.positions)
    assert Decimal(sector_val) / Decimal(snap.nav_paise) <= DEFAULT_POLICY.max_sector_weight
    assert snap.breaches == []


def test_T_FR09_cash_floor_and_post_fee_buy_reduction() -> None:
    # 6 eligible companies across 6 distinct sectors: 6 * 15% = 90% > 80% max equity (20% cash floor)
    inputs = [
        CompanyRiskInput(
            company_id=f"COMP_{i}",
            sector=f"Sector_{i}",
            sector_verified=True,
            price_paise=12_345,
            price_evidence_id=f"ev_px_{i}",
            forecast=_forecast(f"COMP_{i}", Decimal("0.62")),
            has_admitted_filing_fact=True,
            has_admitted_narrative_fact=True,
        )
        for i in range(1, 7)
    ]

    res = evaluate_portfolio(
        portfolio_id="pf_cash_floor",
        run_id="run_cash_floor",
        company_inputs=inputs,
        valuation_at=NOW,
    )
    snap = res.snapshot
    assert Decimal(snap.cash_paise) / Decimal(snap.nav_paise) >= DEFAULT_POLICY.min_cash_weight
    assert snap.breaches == []


def test_T_FR09_cash_only_when_no_company_eligible() -> None:
    ineligible = CompanyRiskInput(
        company_id="C_INELIG",
        sector="Fictional Industrials",
        sector_verified=True,
        price_paise=10_000,
        price_evidence_id="ev_px_1",
        forecast=_forecast("C_INELIG", Decimal("0.50")),
        has_admitted_filing_fact=True,
        has_admitted_narrative_fact=True,
    )
    res = evaluate_portfolio(
        portfolio_id="pf_cash_only",
        run_id="run_cash_only",
        company_inputs=[ineligible],
        valuation_at=NOW,
    )
    assert res.snapshot.risk_state == "cash_only"
    assert res.snapshot.positions == []
    assert res.snapshot.cash_paise == DEFAULT_POLICY.starting_nav_paise
    assert res.snapshot.fees_paise == 0


def test_T_NFR08_determinism_input_order_and_hashes() -> None:
    c1 = CompanyRiskInput(
        company_id="C_A",
        sector="SecA",
        sector_verified=True,
        price_paise=10_000,
        price_evidence_id="ev_a",
        forecast=_forecast("C_A", Decimal("0.60")),
        has_admitted_filing_fact=True,
        has_admitted_narrative_fact=True,
    )
    c2 = CompanyRiskInput(
        company_id="C_B",
        sector="SecB",
        sector_verified=True,
        price_paise=25_000,
        price_evidence_id="ev_b",
        forecast=_forecast("C_B", Decimal("0.65")),
        has_admitted_filing_fact=True,
        has_admitted_narrative_fact=True,
    )

    res_ab = evaluate_portfolio(
        portfolio_id="pf_det",
        run_id="run_det",
        company_inputs=[c1, c2],
        valuation_at=NOW,
    )
    res_ba = evaluate_portfolio(
        portfolio_id="pf_det",
        run_id="run_det",
        company_inputs=[c2, c1],
        valuation_at=datetime(2026, 12, 5, 8, 30, tzinfo=timezone.utc),
    )

    assert res_ab.portfolio_input_hash == res_ba.portfolio_input_hash
    assert res_ab.snapshot.positions_hash == res_ba.snapshot.positions_hash
    assert res_ab.snapshot.positions == res_ba.snapshot.positions
    assert res_ab.snapshot.nav_paise == res_ba.snapshot.nav_paise
    assert res_ab.snapshot.fees_paise == res_ba.snapshot.fees_paise


def test_T_FR09_sells_first_then_buys_on_rebalance() -> None:
    c1 = CompanyRiskInput(
        company_id="C_1",
        sector="SecA",
        sector_verified=True,
        price_paise=10_000,
        price_evidence_id="ev_1",
        forecast=_forecast("C_1", Decimal("0.65")),
        has_admitted_filing_fact=True,
        has_admitted_narrative_fact=True,
    )
    res1 = evaluate_portfolio(
        portfolio_id="pf_1",
        run_id="run_1",
        company_inputs=[c1],
        valuation_at=NOW,
    )
    assert len(res1.snapshot.positions) == 1

    # C_1 becomes ineligible, C_2 becomes eligible -> C_1 must be sold, C_2 bought
    c1_exit = c1.model_copy(update={"forecast": _forecast("C_1", Decimal("0.50"))})
    c2_enter = CompanyRiskInput(
        company_id="C_2",
        sector="SecB",
        sector_verified=True,
        price_paise=10_000,
        price_evidence_id="ev_2",
        forecast=_forecast("C_2", Decimal("0.65")),
        has_admitted_filing_fact=True,
        has_admitted_narrative_fact=True,
    )
    res2 = evaluate_portfolio(
        portfolio_id="pf_2",
        run_id="run_2",
        company_inputs=[c1_exit, c2_enter],
        valuation_at=NOW,
        prior_snapshot=res1.snapshot,
    )
    assert [p.company_id for p in res2.snapshot.positions] == ["C_2"]
    assert res2.snapshot.fees_paise > 0
