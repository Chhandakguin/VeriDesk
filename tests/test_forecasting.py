"""Offline tests for deterministic 20-session forecast engine (TASK 008)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from backend.app.quant import (
    QuantError,
    build_deterministic_forecast,
    evaluate_non_overlapping_blocks,
)
from backend.app.quant.returns import AlignedPriceSeries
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


def _build_series_for_block_outcomes(
    trading_days: list[date],
    outcomes: list[str],
    *,
    leading_extra: int = 0,
) -> tuple[list[ImportedPriceBar], list[ImportedPriceBar]]:
    """Create 20-session blocks with exact outcomes ('win', 'lose', 'tie')."""
    total_closes = leading_extra + len(outcomes) * 20 + 1
    assert len(trading_days) >= total_closes

    eq_prices = [Decimal("100.00")] * total_closes
    bm_prices = [Decimal("100.00")] * total_closes

    for idx, outcome in enumerate(outcomes):
        start_i = leading_extra + idx * 20
        end_i = start_i + 20
        base_eq = eq_prices[start_i]
        base_bm = bm_prices[start_i]

        if outcome == "win":
            next_eq = base_eq * Decimal("1.05")
            next_bm = base_bm * Decimal("1.02")
        elif outcome == "lose":
            next_eq = base_eq * Decimal("1.01")
            next_bm = base_bm * Decimal("1.03")
        elif outcome == "tie":
            # Identical 20-session return -> tie must fail
            next_eq = base_eq * Decimal("1.02")
            next_bm = base_bm * Decimal("1.02")
        else:
            raise ValueError(outcome)

        for j in range(start_i + 1, end_i + 1):
            eq_prices[j] = next_eq if j == end_i else base_eq
            bm_prices[j] = next_bm if j == end_i else base_bm

    eq_bars = [
        _make_bar("CO_SYNTH", trading_days[i], eq_prices[i])
        for i in range(total_closes)
    ]
    bm_bars = [
        _make_bar("BM_SYNTH", trading_days[i], bm_prices[i])
        for i in range(total_closes)
    ]
    return eq_bars, bm_bars


def test_T_FR05_05_known_k_n_exact_laplace_p_and_ties_fail() -> None:
    # 12 blocks + 21 future trading sessions = 241 + 21 = 262 trading days
    cal = _make_calendar(date(2025, 1, 1), 270)
    trading_days = [d.session_date for d in cal]

    # 8 wins, 2 losses, 2 ties -> k must be 8 (ties fail!), n = 12, p = (8+1)/(12+2) = 9/14
    outcomes = ["win"] * 8 + ["lose"] * 2 + ["tie"] * 2
    eq_bars, bm_bars = _build_series_for_block_outcomes(
        trading_days, outcomes, leading_extra=4
    )

    forecast = build_deterministic_forecast(
        forecast_id="fc_test_01",
        run_id="run_test_01",
        company_id="CO_SYNTH",
        equity_bars=eq_bars,
        calendar=cal,
        benchmark_bars=bm_bars,
        benchmark_id="BM_SYNTH",
    )
    assert forecast.status == "committed"
    assert forecast.basis == "split_adjusted_price_vs_benchmark"
    assert forecast.k == 8
    assert forecast.n == 12
    assert forecast.p == Decimal("9") / Decimal("14")
    assert forecast.reference_date == eq_bars[-1].session_date
    assert forecast.start_date is not None and forecast.target_date is not None
    assert forecast.reference_date < forecast.start_date < forecast.target_date

    # Verify start_date is 1st future trading day and target_date is 20 sessions later
    ref_idx = trading_days.index(forecast.reference_date)
    assert forecast.start_date == trading_days[ref_idx + 1]
    assert forecast.target_date == trading_days[ref_idx + 21]


def test_T_FR05_06_absolute_positive_return_when_benchmark_missing_and_zero_ties_fail() -> None:
    cal = _make_calendar(date(2025, 1, 1), 270)
    trading_days = [d.session_date for d in cal]

    # Build 241 closes: 7 strictly positive blocks, 5 flat (0% return -> ties fail!)
    prices = [Decimal("100")] * 241
    for b in range(7):
        end_i = (b + 1) * 20
        for j in range(end_i, 241):
            prices[j] = prices[j] + Decimal("5")

    eq_bars = [_make_bar("CO_ABS", trading_days[i], prices[i]) for i in range(241)]
    forecast = build_deterministic_forecast(
        forecast_id="fc_abs_01",
        run_id="run_abs_01",
        company_id="CO_ABS",
        equity_bars=eq_bars,
        calendar=cal,
        benchmark_bars=None,
        benchmark_id=None,
    )
    assert forecast.status == "committed"
    assert forecast.basis == "split_adjusted_absolute_positive_price"
    assert forecast.benchmark_id is None
    assert forecast.k == 7
    assert forecast.n == 12
    assert forecast.p == Decimal("8") / Decimal("14")


def test_T_FR05_07_abstains_on_short_sample_gaps_and_missing_future_calendar() -> None:
    cal = _make_calendar(date(2025, 1, 1), 280)
    trading_days = [d.session_date for d in cal]

    # 1. Short sample: 240 closes -> 11 blocks (< 12)
    eq_short = [_make_bar("CO_SHORT", trading_days[i], Decimal("100") + Decimal(i)) for i in range(240)]
    bm_short = [_make_bar("BM_SYNTH", trading_days[i], Decimal("200") + Decimal(i)) for i in range(240)]
    fc_short = build_deterministic_forecast(
        forecast_id="fc_short",
        run_id="run_short",
        company_id="CO_SHORT",
        equity_bars=eq_short,
        calendar=cal,
        benchmark_bars=bm_short,
        benchmark_id="BM_SYNTH",
    )
    assert fc_short.status == "abstained"
    assert fc_short.p is None
    assert fc_short.n == 11
    assert fc_short.abstain_reason is not None
    assert "Insufficient non-overlapping" in fc_short.abstain_reason

    # 2. Gaps in price history -> abstained
    eq_gapped = [_make_bar("CO_GAP", trading_days[i], Decimal("100") + Decimal(i)) for i in range(242) if i != 50]
    bm_full = [_make_bar("BM_SYNTH", trading_days[i], Decimal("200") + Decimal(i)) for i in range(242)]
    fc_gap = build_deterministic_forecast(
        forecast_id="fc_gap",
        run_id="run_gap",
        company_id="CO_GAP",
        equity_bars=eq_gapped,
        calendar=cal,
        benchmark_bars=bm_full,
        benchmark_id="BM_SYNTH",
    )
    assert fc_gap.status == "abstained"
    assert fc_gap.p is None
    assert fc_gap.abstain_reason is not None
    assert "gaps" in fc_gap.abstain_reason.lower()

    # 3. Missing future trading calendar -> abstained
    cal_no_future = cal[:241]  # Exactly 241 days, 0 future days after reference_date
    eq_241 = [_make_bar("CO_NOFUT", trading_days[i], Decimal("100") + Decimal(i)) for i in range(241)]
    bm_241 = [_make_bar("BM_SYNTH", trading_days[i], Decimal("200") + Decimal(i)) for i in range(241)]
    fc_nofut = build_deterministic_forecast(
        forecast_id="fc_nofut",
        run_id="run_nofut",
        company_id="CO_NOFUT",
        equity_bars=eq_241,
        calendar=cal_no_future,
        benchmark_bars=bm_241,
        benchmark_id="BM_SYNTH",
    )
    assert fc_nofut.status == "abstained"
    assert fc_nofut.p is None
    assert fc_nofut.n == 12
    assert fc_nofut.abstain_reason is not None
    assert "future trading calendar" in fc_nofut.abstain_reason.lower()


def test_T_FR05_08_rejects_non_finite_and_future_leakage_in_forecast() -> None:
    cal = _make_calendar(date(2025, 1, 1), 265)
    trading_days = [d.session_date for d in cal]
    eq_bars = [_make_bar("CO_TEST", trading_days[i], Decimal("100")) for i in range(241)]
    bm_bars = [_make_bar("BM_SYNTH", trading_days[i], Decimal("100")) for i in range(241)]

    # Future leakage against as_of
    as_of = datetime(
        trading_days[230].year,
        trading_days[230].month,
        trading_days[230].day,
        18,
        0,
        0,
        tzinfo=timezone.utc,
    )
    with pytest.raises(QuantError, match="Future data leakage"):
        build_deterministic_forecast(
            forecast_id="fc_leak",
            run_id="run_leak",
            company_id="CO_TEST",
            equity_bars=eq_bars,
            calendar=cal,
            benchmark_bars=bm_bars,
            benchmark_id="BM_SYNTH",
            as_of=as_of,
        )

    # Non-finite bar
    eq_nan = list(eq_bars)
    eq_nan[10] = ImportedPriceBar.model_construct(
        source_id="fictional_fixture",
        instrument_id="CO_TEST",
        session_date=trading_days[10],
        available_at=datetime(2025, 1, 15, 10, 30, tzinfo=timezone.utc),
        retrieved_at=datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc),
        close_paise=10000,
        adjusted_close_decimal=Decimal("NaN"),
        basis="split_adjusted_price",
        currency="INR",
        exchange="FICTIONAL_NSE",
        is_synthetic=True,
        fixture_label="FICTIONAL_FIXTURE",
        canonical_locator="csv://synthetic.csv",
        passage_locator="row:11",
        content_hash="0" * 64,
        evidence_id="ev_nan",
    )
    with pytest.raises(QuantError, match="finite"):
        build_deterministic_forecast(
            forecast_id="fc_nan",
            run_id="run_nan",
            company_id="CO_TEST",
            equity_bars=eq_nan,
            calendar=cal,
            benchmark_bars=bm_bars,
            benchmark_id="BM_SYNTH",
        )


def test_T_FR05_09_fixture_bundle_forecasts_are_deterministic() -> None:
    bundle = load_fixture_bundle(FIXTURES_DIR)
    as_of = datetime(2026, 12, 4, 18, 0, 0, tzinfo=timezone.utc)
    benchmark_id = bundle.companies.benchmark.benchmark_id

    for company in bundle.companies.companies:
        fc1 = build_deterministic_forecast(
            forecast_id=f"fc_{company.company_id}",
            run_id="run_det_1",
            company_id=company.company_id,
            equity_bars=bundle.prices.bars,
            calendar=bundle.calendar,
            benchmark_bars=bundle.benchmark.bars,
            benchmark_id=benchmark_id,
            as_of=as_of,
        )
        fc2 = build_deterministic_forecast(
            forecast_id=f"fc_{company.company_id}",
            run_id="run_det_1",
            company_id=company.company_id,
            equity_bars=bundle.prices.bars,
            calendar=bundle.calendar,
            benchmark_bars=bundle.benchmark.bars,
            benchmark_id=benchmark_id,
            as_of=as_of,
        )
        assert fc1 == fc2
        assert fc1.status == "committed"
        assert fc1.n >= 12
        assert fc1.p == Decimal(fc1.k + 1) / Decimal(fc1.n + 2)
        assert fc1.benchmark_id == benchmark_id
        assert fc1.start_date is not None and fc1.target_date is not None


def test_T_FR05_10_backward_anchoring_shares_boundary_only() -> None:
    cal = _make_calendar(date(2025, 1, 1), 45)
    dates = tuple(d.session_date for d in cal[:43])  # 43 closes -> 2 blocks, first 2 unused
    eq = tuple(Decimal("100") + Decimal(i) for i in range(43))
    aligned = AlignedPriceSeries(
        instrument_id="CO_ANCHOR",
        benchmark_id=None,
        basis="split_adjusted_price",
        dates=dates,
        equity_closes=eq,
        benchmark_closes=None,
        evidence_ids=("ev1",),
    )
    blocks = evaluate_non_overlapping_blocks(aligned, horizon_sessions=20)
    assert len(blocks) == 2
    assert blocks[0].start_date == dates[2]
    assert blocks[0].end_date == dates[22]
    assert blocks[1].start_date == dates[22]
    assert blocks[1].end_date == dates[42]
