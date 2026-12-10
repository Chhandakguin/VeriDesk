"""Offline unit tests for deterministic financial ratios and return calculations (TASK 008)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from backend.app.quant import (
    CALCULATION_METHOD_VERSION,
    PriceGapError,
    QuantError,
    align_price_series,
    build_calculation_claim,
    compute_debt_to_equity,
    compute_ebitda_margin,
    compute_log_return,
    compute_max_drawdown,
    compute_price_to_earnings,
    compute_ratio,
    compute_return_on_equity,
    compute_return_summary,
    compute_simple_return,
    compute_yoy_growth,
    select_and_compute_ratios,
)
from backend.app.schemas.evidence import ClaimRecord
from backend.app.sources.import_csv import (
    ImportedPriceBar,
    TradingCalendarDay,
    load_fixture_bundle,
)

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


def _make_calendar(start: date, count: int) -> list[TradingCalendarDay]:
    days: list[TradingCalendarDay] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(
                TradingCalendarDay(
                    session_date=cur,
                    exchange="FICTIONAL_NSE",
                    is_trading_day=True,
                    session_type="regular",
                    is_synthetic=True,
                    fixture_label="FICTIONAL_FIXTURE",
                )
            )
        cur += timedelta(days=1)
    return days


def _make_bar(
    instrument_id: str,
    session_date: date,
    price: Decimal,
    *,
    basis: str = "split_adjusted_price",
    available_at: datetime | None = None,
) -> ImportedPriceBar:
    avail = available_at or datetime(
        session_date.year,
        session_date.month,
        session_date.day,
        10,
        30,
        0,
        tzinfo=timezone.utc,
    )
    paise = int((price * Decimal("100")).to_integral_value())
    return ImportedPriceBar(
        source_id="fictional_fixture",
        instrument_id=instrument_id,
        session_date=session_date,
        available_at=avail,
        retrieved_at=datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc),
        close_paise=max(paise, 1),
        adjusted_close_decimal=price,
        basis=basis,
        currency="INR",
        exchange="FICTIONAL_NSE",
        is_synthetic=True,
        fixture_label="FICTIONAL_FIXTURE",
        canonical_locator="csv://synthetic.csv",
        passage_locator="row:1",
        content_hash="0" * 64,
        evidence_id=f"ev_{instrument_id}_{session_date.isoformat()}",
    )


def test_T_FR05_01_financial_ratios_decimal_precision_and_guards() -> None:
    assert compute_ratio(Decimal("1"), Decimal("3")) == Decimal("0.3333")
    assert compute_ebitda_margin(Decimal("275.537"), Decimal("1420.50")) == Decimal("19.3972")
    assert compute_debt_to_equity(Decimal("280"), Decimal("1000")) == Decimal("0.2800")
    assert compute_return_on_equity(Decimal("150"), Decimal("1000")) == Decimal("15.0000")
    assert compute_price_to_earnings(Decimal("1200"), Decimal("48")) == Decimal("25.0000")
    assert compute_yoy_growth(Decimal("114.2"), Decimal("100")) == Decimal("14.2000")

    with pytest.raises(QuantError, match="division by zero"):
        compute_ratio(Decimal("10"), Decimal("0"))
    with pytest.raises(QuantError, match="finite"):
        compute_ratio(Decimal("NaN"), Decimal("10"))
    with pytest.raises(QuantError, match="finite"):
        compute_ratio(Decimal("Infinity"), Decimal("10"))
    with pytest.raises(QuantError, match="negative"):
        compute_debt_to_equity(Decimal("-1"), Decimal("100"))
    with pytest.raises(QuantError, match="must be > 0"):
        compute_price_to_earnings(Decimal("100"), Decimal("0"))


def test_T_FR05_02_build_calculation_claim_requires_operands() -> None:
    claim = build_calculation_claim(
        claim_id="cl_calc_ind01_ebitda_margin",
        entity_id="FICT_IND_01",
        proposition="Computed EBITDA margin",
        value=Decimal("19.4000"),
        unit="PERCENT",
        formula_version="ebitda_margin_v1",
        operand_ids=["cl_fict_ind01_ebitda_q2", "cl_fict_ind01_rev_q2"],
        period="FY2026-Q2",
        basis="consolidated",
    )
    assert claim.claim_type == "calculation"
    assert claim.formula_version == "ebitda_margin_v1"
    assert len(claim.operand_ids) == 2

    with pytest.raises(QuantError, match="operand_id"):
        build_calculation_claim(
            claim_id="cl_calc_empty",
            entity_id="FICT_IND_01",
            proposition="Missing operands",
            value=Decimal("1"),
            unit="RATIO",
            formula_version="v1",
            operand_ids=[],
        )


def test_T_FR05_03_returns_and_fixture_alignment() -> None:
    bundle = load_fixture_bundle(FIXTURES_DIR)
    as_of = datetime(2026, 12, 4, 18, 0, 0, tzinfo=timezone.utc)

    for company in bundle.companies.companies:
        aligned = align_price_series(
            bundle.prices.bars,
            bundle.calendar,
            company_id=company.company_id,
            benchmark_bars=bundle.benchmark.bars,
            benchmark_id=bundle.companies.benchmark.benchmark_id,
            as_of=as_of,
        )
        assert len(aligned.dates) >= 241
        assert aligned.benchmark_closes is not None
        summary = compute_return_summary(aligned, horizon_sessions=20)
        assert summary.session_count == len(aligned.dates)
        assert summary.trailing_horizon_return is not None
        assert summary.benchmark_trailing_horizon_return is not None
        assert summary.max_drawdown >= Decimal("0")

    assert compute_simple_return(Decimal("100"), Decimal("125")) == Decimal("0.25")
    assert compute_log_return(Decimal("100"), Decimal("100")) == Decimal("0")
    assert compute_max_drawdown([Decimal("100"), Decimal("120"), Decimal("90"), Decimal("110")]) == Decimal("0.25")


def test_T_FR05_04_reject_non_finite_incompatible_basis_gaps_and_future_leakage() -> None:
    cal = _make_calendar(date(2026, 1, 1), 5)
    dates = [d.session_date for d in cal]

    # 1. Non-finite value (constructed bypassing Pydantic to test defense-in-depth)
    nan_bar = ImportedPriceBar.model_construct(
        source_id="fictional_fixture",
        instrument_id="TEST_CO",
        session_date=dates[0],
        available_at=datetime(2026, 1, 1, 10, 30, tzinfo=timezone.utc),
        retrieved_at=datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
        close_paise=10000,
        adjusted_close_decimal=Decimal("NaN"),
        basis="split_adjusted_price",
        currency="INR",
        exchange="FICTIONAL_NSE",
        is_synthetic=True,
        fixture_label="FICTIONAL_FIXTURE",
        canonical_locator="csv://synthetic.csv",
        passage_locator="row:1",
        content_hash="0" * 64,
        evidence_id="ev_nan",
    )
    with pytest.raises(QuantError, match="finite"):
        align_price_series([nan_bar], cal, company_id="TEST_CO")

    # 2. Incompatible price basis
    bad_basis_bars = [
        _make_bar("TEST_CO", dates[0], Decimal("100"), basis="split_adjusted_price"),
        _make_bar("TEST_CO", dates[1], Decimal("101"), basis="unadjusted_price"),
    ]
    with pytest.raises(QuantError, match="Incompatible price basis"):
        align_price_series(bad_basis_bars, cal, company_id="TEST_CO")

    # 3. Missing session / gap
    gapped_bars = [
        _make_bar("TEST_CO", dates[0], Decimal("100")),
        _make_bar("TEST_CO", dates[2], Decimal("102")),
    ]
    with pytest.raises(PriceGapError, match="Missing 1 trading session"):
        align_price_series(gapped_bars, cal, company_id="TEST_CO")

    # 4. Future data leakage
    future_bars = [
        _make_bar("TEST_CO", dates[0], Decimal("100")),
        _make_bar(
            "TEST_CO",
            dates[1],
            Decimal("101"),
            available_at=datetime(2026, 1, 2, 18, 0, tzinfo=timezone.utc),
        ),
    ]
    cutoff = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    with pytest.raises(QuantError, match="Future data leakage"):
        align_price_series(future_bars, cal, company_id="TEST_CO", as_of=cutoff)


def _make_filing_claim(
    *,
    claim_id: str,
    entity_id: str = "FICT_IND_01",
    proposition: str,
    value: str,
    unit: str,
    period: str | None = "FY2026-Q2",
    basis: str | None = "consolidated",
) -> ClaimRecord:
    return ClaimRecord(
        claim_id=claim_id,
        entity_id=entity_id,
        claim_type="filing_fact",
        proposition=proposition,
        value=Decimal(value),
        unit=unit,
        period=period,
        basis=basis,
        support_status="verified",
    )


def test_F1_rejects_ebitda_margin_percentage_as_ebitda_amount() -> None:
    rev = _make_filing_claim(
        claim_id="cl_rev",
        proposition="FICT_IND_01 consolidated revenue from operations for FY2026-Q2 was 1420.50 INR crore",
        value="1420.50",
        unit="INR_CRORE",
    )
    ebitda_margin = _make_filing_claim(
        claim_id="cl_ebitda_margin",
        proposition="FICT_IND_01 consolidated EBITDA margin for FY2026-Q2 was 19.40 percent",
        value="19.40",
        unit="PERCENT",
    )
    sel = select_and_compute_ratios(
        admitted_claims=[rev, ebitda_margin],
        company_id="FICT_IND_01",
        latest_close_inr=Decimal("1200"),
    )
    assert sel.calculation_claims == []
    assert sel.reported_ratios == {"ebitda_margin": "cl_ebitda_margin"}
    assert "ebitda_margin" in sel.withheld_calculations

    # Valid monetary EBITDA amount with matching period/basis/currency computes accurately
    ebitda_amt = _make_filing_claim(
        claim_id="cl_ebitda_amt",
        proposition="FICT_IND_01 consolidated EBITDA for FY2026-Q2 was 275.54 INR crore",
        value="275.54",
        unit="INR_CRORE",
    )
    sel_valid = select_and_compute_ratios(
        admitted_claims=[rev, ebitda_amt],
        company_id="FICT_IND_01",
        latest_close_inr=Decimal("1200"),
    )
    assert len(sel_valid.calculation_claims) == 1
    calc = sel_valid.calculation_claims[0]
    assert calc.formula_version == "ebitda_margin_v2"
    assert calc.value == Decimal("19.3974")
    assert calc.operand_ids == ["cl_ebitda_amt", "cl_rev"]


def test_F1_rejects_debt_to_equity_self_operand_and_incompatible_metadata() -> None:
    de_ratio = _make_filing_claim(
        claim_id="cl_de_ratio",
        proposition="FICT_IND_01 consolidated debt-to-equity ratio as of FY2026-H1 was 0.28 ratio",
        value="0.28",
        unit="RATIO",
        period="FY2026-H1",
    )
    sel = select_and_compute_ratios(
        admitted_claims=[de_ratio],
        company_id="FICT_IND_01",
        latest_close_inr=Decimal("1200"),
    )
    assert sel.calculation_claims == []
    assert sel.reported_ratios == {"debt_to_equity": "cl_de_ratio"}
    assert "debt_to_equity" in sel.withheld_calculations

    # Mismatched period or basis must be withheld
    debt_h1 = _make_filing_claim(
        claim_id="cl_debt_h1",
        proposition="FICT_IND_01 consolidated total debt as of FY2026-H1 was 280.00 INR crore",
        value="280.00",
        unit="INR_CRORE",
        period="FY2026-H1",
        basis="consolidated",
    )
    equity_q2 = _make_filing_claim(
        claim_id="cl_eq_q2",
        proposition="FICT_IND_01 consolidated total equity as of FY2026-Q2 was 1000.00 INR crore",
        value="1000.00",
        unit="INR_CRORE",
        period="FY2026-Q2",
        basis="consolidated",
    )
    equity_h1_standalone = _make_filing_claim(
        claim_id="cl_eq_h1_sa",
        proposition="FICT_IND_01 standalone total equity as of FY2026-H1 was 1000.00 INR crore",
        value="1000.00",
        unit="INR_CRORE",
        period="FY2026-H1",
        basis="standalone",
    )
    sel_mismatch = select_and_compute_ratios(
        admitted_claims=[debt_h1, equity_q2, equity_h1_standalone],
        company_id="FICT_IND_01",
        latest_close_inr=Decimal("1200"),
    )
    assert sel_mismatch.calculation_claims == []

    # Compatible debt + equity computes 0.2800 with distinct operand_ids
    equity_h1_cons = _make_filing_claim(
        claim_id="cl_eq_h1_cons",
        proposition="FICT_IND_01 consolidated total equity as of FY2026-H1 was 1000.00 INR crore",
        value="1000.00",
        unit="INR_CRORE",
        period="FY2026-H1",
        basis="consolidated",
    )
    sel_match = select_and_compute_ratios(
        admitted_claims=[debt_h1, equity_h1_cons],
        company_id="FICT_IND_01",
        latest_close_inr=Decimal("1200"),
    )
    assert len(sel_match.calculation_claims) == 1
    calc = sel_match.calculation_claims[0]
    assert calc.formula_version == "debt_to_equity_v2"
    assert calc.value == Decimal("0.2800")
    assert len(set(calc.operand_ids)) == 2


def test_F1_rejects_pat_as_eps_and_computes_pe_only_with_eps_or_shares() -> None:
    pat = _make_filing_claim(
        claim_id="cl_pat",
        proposition="FICT_IND_01 consolidated profit after tax for FY2026-Q2 was 150.00 INR crore",
        value="150.00",
        unit="INR_CRORE",
    )
    sel_pat_only = select_and_compute_ratios(
        admitted_claims=[pat],
        company_id="FICT_IND_01",
        latest_close_inr=Decimal("1200"),
    )
    assert sel_pat_only.calculation_claims == []
    assert "pe_ratio" in sel_pat_only.withheld_calculations

    # Explicit EPS claim enables P/E
    eps = _make_filing_claim(
        claim_id="cl_eps",
        proposition="FICT_IND_01 consolidated diluted EPS for FY2026-Q2 was 48.00 INR per share",
        value="48.00",
        unit="INR_PER_SHARE",
    )
    sel_eps = select_and_compute_ratios(
        admitted_claims=[pat, eps],
        company_id="FICT_IND_01",
        latest_close_inr=Decimal("1200"),
    )
    assert len(sel_eps.calculation_claims) == 1
    assert sel_eps.calculation_claims[0].formula_version == "pe_eps_v2"
    assert sel_eps.calculation_claims[0].value == Decimal("25.0000")
    assert sel_eps.calculation_claims[0].operand_ids == ["cl_eps"]

    # PAT + share count derives EPS and computes P/E
    shares = _make_filing_claim(
        claim_id="cl_shares",
        proposition="FICT_IND_01 consolidated weighted average shares for FY2026-Q2 was 3.125 crore shares",
        value="3.125",
        unit="CRORE_SHARES",
    )
    sel_shares = select_and_compute_ratios(
        admitted_claims=[pat, shares],
        company_id="FICT_IND_01",
        latest_close_inr=Decimal("1200"),
    )
    assert len(sel_shares.calculation_claims) == 1
    assert sel_shares.calculation_claims[0].formula_version == "pe_from_pat_shares_v2"
    assert sel_shares.calculation_claims[0].value == Decimal("25.0000")
    assert sel_shares.calculation_claims[0].operand_ids == ["cl_pat", "cl_shares"]


def test_F1_existing_fixtures_do_not_produce_erroneous_ratios() -> None:
    bundle = load_fixture_bundle(FIXTURES_DIR)
    assert CALCULATION_METHOD_VERSION == "ratios_v2"

    for company in bundle.companies.companies:
        claims = [
            c.model_copy(update={"support_status": "verified"})
            for c in bundle.claims
            if c.entity_id == company.company_id
        ]
        sel = select_and_compute_ratios(
            admitted_claims=claims,
            company_id=company.company_id,
            latest_close_inr=Decimal("1000"),
        )
        assert sel.calculation_claims == []
        if company.company_id == "FICT_IND_01":
            assert sel.reported_ratios == {
                "ebitda_margin": "cl_fict_ind01_ebitda_q2",
                "debt_to_equity": "cl_fict_ind01_de_h1",
            }
        elif company.company_id == "FICT_IND_02":
            assert sel.reported_ratios == {"debt_to_equity": "cl_fict_ind02_de_h1"}
