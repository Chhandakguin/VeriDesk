"""Deterministic 20-trading-session forecast engine (ARCHITECTURE.md §9)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Sequence

from backend.app.policy import InstitutionalPolicy, get_policy
from backend.app.quant.returns import (
    AlignedPriceSeries,
    PriceGapError,
    QuantError,
    SPLIT_ADJUSTED_BASIS,
    align_price_series,
    compute_simple_return,
    extract_trading_days,
    normalize_utc_as_of,
)
from backend.app.schemas.forecast import Forecast, ForecastBasis
from backend.app.sources.import_csv import ImportedPriceBar, TradingCalendarDay

FORECAST_METHOD_VERSION = "laplace-20d-v1"


@dataclass(frozen=True)
class ForecastBlock:
    """Single non-overlapping 20-session evaluation block."""

    start_date: date
    end_date: date
    equity_return: Decimal
    benchmark_return: Decimal | None
    success: bool


def _subtract_years(anchor: date, years: int) -> date:
    """Subtract calendar years safely (clamping Feb 29 to Feb 28 on non-leap years)."""
    target_year = anchor.year - years
    try:
        return anchor.replace(year=target_year)
    except ValueError:
        return anchor.replace(year=target_year, day=28)


def _slice_trailing_window(
    aligned: AlignedPriceSeries,
    max_trailing_years: int,
) -> AlignedPriceSeries:
    """Restrict aligned series to the fixed trailing max_trailing_years window."""
    reference_date = aligned.dates[-1]
    cutoff = _subtract_years(reference_date, max_trailing_years)
    start_idx = 0
    for idx, d in enumerate(aligned.dates):
        if d >= cutoff:
            start_idx = idx
            break
    return AlignedPriceSeries(
        instrument_id=aligned.instrument_id,
        benchmark_id=aligned.benchmark_id,
        basis=aligned.basis,
        dates=aligned.dates[start_idx:],
        equity_closes=aligned.equity_closes[start_idx:],
        benchmark_closes=(
            aligned.benchmark_closes[start_idx:]
            if aligned.benchmark_closes is not None
            else None
        ),
        evidence_ids=aligned.evidence_ids,
    )


def evaluate_non_overlapping_blocks(
    aligned: AlignedPriceSeries,
    *,
    horizon_sessions: int = 20,
) -> list[ForecastBlock]:
    """Build non-overlapping horizon_sessions blocks anchored backwards from last close."""
    if horizon_sessions <= 0:
        raise QuantError(f"horizon_sessions must be > 0, got {horizon_sessions}")

    m = len(aligned.dates)
    n_blocks = (m - 1) // horizon_sessions
    if n_blocks <= 0:
        return []

    anchor_start = (m - 1) - (n_blocks * horizon_sessions)
    blocks: list[ForecastBlock] = []
    for block_idx in range(n_blocks):
        i0 = anchor_start + block_idx * horizon_sessions
        i1 = i0 + horizon_sessions
        eq_ret = compute_simple_return(
            aligned.equity_closes[i0], aligned.equity_closes[i1]
        )
        if aligned.benchmark_closes is not None:
            bm_ret = compute_simple_return(
                aligned.benchmark_closes[i0], aligned.benchmark_closes[i1]
            )
            # Ties fail strictly: eq_ret == bm_ret -> False
            success = eq_ret > bm_ret
        else:
            bm_ret = None
            # Ties fail strictly: eq_ret == 0 -> False
            success = eq_ret > Decimal("0")

        blocks.append(
            ForecastBlock(
                start_date=aligned.dates[i0],
                end_date=aligned.dates[i1],
                equity_return=eq_ret,
                benchmark_return=bm_ret,
                success=success,
            )
        )
    return blocks


def _resolve_future_horizon_dates(
    trading_days: Sequence[date],
    reference_date: date,
    horizon_sessions: int,
) -> tuple[date, date] | None:
    """Resolve (start_date, target_date) from verified future calendar, or None."""
    future_days = [d for d in trading_days if d > reference_date]
    if len(future_days) < horizon_sessions + 1:
        return None
    start_date = future_days[0]
    target_date = future_days[horizon_sessions]
    return start_date, target_date


def _make_abstained_forecast(
    *,
    forecast_id: str,
    run_id: str,
    company_id: str,
    event: str,
    benchmark_id: str | None,
    basis: ForecastBasis,
    reference_date: date,
    k: int,
    n: int,
    method_version: str,
    sample_range: str,
    abstain_reason: str,
    rationale_ids: Sequence[str],
    committed_at: datetime | None,
) -> Forecast:
    return Forecast(
        forecast_id=forecast_id,
        run_id=run_id,
        company_id=company_id,
        event=event,
        benchmark_id=benchmark_id,
        basis=basis,
        reference_date=reference_date,
        start_date=None,
        target_date=None,
        committed_at=committed_at,
        p=None,
        k=k,
        n=n,
        method_version=method_version,
        sample_range=sample_range,
        rationale_ids=list(rationale_ids),
        status="abstained",
        abstain_reason=abstain_reason,
    )


def build_deterministic_forecast(
    *,
    forecast_id: str,
    run_id: str,
    company_id: str,
    equity_bars: Sequence[ImportedPriceBar],
    calendar: Sequence[TradingCalendarDay],
    benchmark_bars: Sequence[ImportedPriceBar] | None = None,
    benchmark_id: str | None = None,
    as_of: datetime | None = None,
    committed_at: datetime | None = None,
    policy: InstitutionalPolicy | None = None,
    method_version: str = FORECAST_METHOD_VERSION,
    rationale_ids: Sequence[str] | None = None,
) -> Forecast:
    """Compute a deterministic 20-session Forecast or explicit abstention."""
    pol = policy if policy is not None else get_policy()
    as_of_utc = normalize_utc_as_of(as_of)
    committed_utc = normalize_utc_as_of(committed_at)

    use_benchmark = benchmark_bars is not None and benchmark_id is not None
    basis: ForecastBasis = (
        "split_adjusted_price_vs_benchmark"
        if use_benchmark
        else "split_adjusted_absolute_positive_price"
    )
    eff_benchmark_id = benchmark_id if use_benchmark else None
    event = (
        f"{company_id} split-adjusted price return strictly exceeds {eff_benchmark_id} "
        f"over {pol.forecast_horizon_sessions} trading sessions"
        if use_benchmark
        else f"{company_id} split-adjusted absolute price return strictly exceeds 0 "
        f"over {pol.forecast_horizon_sessions} trading sessions"
    )

    trading_days = extract_trading_days(calendar)
    if not trading_days:
        fallback_ref = as_of_utc.date() if as_of_utc is not None else date.min
        return _make_abstained_forecast(
            forecast_id=forecast_id,
            run_id=run_id,
            company_id=company_id,
            event=event,
            benchmark_id=eff_benchmark_id,
            basis=basis,
            reference_date=fallback_ref,
            k=0,
            n=0,
            method_version=method_version,
            sample_range="unavailable",
            abstain_reason="Verified trading calendar contains no eligible trading sessions",
            rationale_ids=rationale_ids or (),
            committed_at=committed_utc,
        )

    try:
        aligned = align_price_series(
            equity_bars,
            calendar,
            company_id=company_id,
            benchmark_bars=benchmark_bars if use_benchmark else None,
            benchmark_id=eff_benchmark_id,
            as_of=as_of_utc,
            reject_future=True,
            expected_basis=SPLIT_ADJUSTED_BASIS,
        )
    except PriceGapError as exc:
        comp_dates = sorted(
            b.session_date for b in equity_bars if b.instrument_id == company_id
        )
        ref_date = comp_dates[-1] if comp_dates else trading_days[-1]
        sample_rng = (
            f"{comp_dates[0].isoformat()}..{comp_dates[-1].isoformat()}"
            if comp_dates
            else "unavailable"
        )
        return _make_abstained_forecast(
            forecast_id=forecast_id,
            run_id=run_id,
            company_id=company_id,
            event=event,
            benchmark_id=eff_benchmark_id,
            basis=basis,
            reference_date=ref_date,
            k=0,
            n=0,
            method_version=method_version,
            sample_range=sample_rng,
            abstain_reason=f"Aligned price history has missing sessions/gaps: {exc}",
            rationale_ids=rationale_ids or (),
            committed_at=committed_utc,
        )

    windowed = _slice_trailing_window(aligned, pol.max_trailing_years)
    reference_date = windowed.dates[-1]
    blocks = evaluate_non_overlapping_blocks(
        windowed, horizon_sessions=pol.forecast_horizon_sessions
    )
    n = len(blocks)
    k = sum(1 for b in blocks if b.success)
    sample_range = (
        f"{blocks[0].start_date.isoformat()}..{blocks[-1].end_date.isoformat()}"
        if blocks
        else f"{windowed.dates[0].isoformat()}..{windowed.dates[-1].isoformat()}"
    )
    rat_ids = list(rationale_ids) if rationale_ids is not None else []

    if n < pol.min_forecast_blocks:
        return _make_abstained_forecast(
            forecast_id=forecast_id,
            run_id=run_id,
            company_id=company_id,
            event=event,
            benchmark_id=eff_benchmark_id,
            basis=basis,
            reference_date=reference_date,
            k=k,
            n=n,
            method_version=method_version,
            sample_range=sample_range,
            abstain_reason=(
                f"Insufficient non-overlapping {pol.forecast_horizon_sessions}-session "
                f"blocks: {n} < {pol.min_forecast_blocks} "
                f"(aligned closes={len(windowed.dates)}, required>={pol.min_aligned_closes})"
            ),
            rationale_ids=rat_ids,
            committed_at=committed_utc,
        )

    future_dates = _resolve_future_horizon_dates(
        trading_days, reference_date, pol.forecast_horizon_sessions
    )
    if future_dates is None:
        future_count = sum(1 for d in trading_days if d > reference_date)
        return _make_abstained_forecast(
            forecast_id=forecast_id,
            run_id=run_id,
            company_id=company_id,
            event=event,
            benchmark_id=eff_benchmark_id,
            basis=basis,
            reference_date=reference_date,
            k=k,
            n=n,
            method_version=method_version,
            sample_range=sample_range,
            abstain_reason=(
                f"Insufficient future trading calendar sessions after "
                f"{reference_date.isoformat()}: need {pol.forecast_horizon_sessions + 1}, "
                f"found {future_count}"
            ),
            rationale_ids=rat_ids,
            committed_at=committed_utc,
        )

    start_date, target_date = future_dates
    p = Decimal(k + pol.laplace_alpha) / Decimal(n + pol.laplace_beta)

    return Forecast(
        forecast_id=forecast_id,
        run_id=run_id,
        company_id=company_id,
        event=event,
        benchmark_id=eff_benchmark_id,
        basis=basis,
        reference_date=reference_date,
        start_date=start_date,
        target_date=target_date,
        committed_at=committed_utc,
        p=p,
        k=k,
        n=n,
        method_version=method_version,
        sample_range=sample_range,
        rationale_ids=rat_ids,
        status="committed",
        abstain_reason=None,
    )
