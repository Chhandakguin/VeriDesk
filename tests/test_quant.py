"""Offline unit tests for deterministic financial ratios and return calculations (TASK 008)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from backend.app.quant import (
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
)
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
