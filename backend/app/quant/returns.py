"""Deterministic price alignment, point-in-time filtering, and return metrics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Iterable, Sequence

from backend.app.sources.import_csv import ImportedPriceBar, TradingCalendarDay

SPLIT_ADJUSTED_BASIS = "split_adjusted_price"


class QuantError(ValueError):
    """Raised when quantitative inputs violate integrity, finiteness, or PIT rules."""


class PriceGapError(QuantError):
    """Raised when aligned price series has missing trading sessions."""


@dataclass(frozen=True)
class AlignedPriceSeries:
    """Validated, calendar-aligned split-adjusted price series."""

    instrument_id: str
    benchmark_id: str | None
    basis: str
    dates: tuple[date, ...]
    equity_closes: tuple[Decimal, ...]
    benchmark_closes: tuple[Decimal, ...] | None
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class ReturnSummary:
    """Deterministic return and drawdown summary over an aligned price series."""

    instrument_id: str
    benchmark_id: str | None
    session_count: int
    start_date: date
    end_date: date
    total_return: Decimal
    benchmark_total_return: Decimal | None
    trailing_horizon_return: Decimal | None
    benchmark_trailing_horizon_return: Decimal | None
    max_drawdown: Decimal
    mean_daily_return: Decimal
    daily_volatility: Decimal


def require_finite_decimal(value: object, name: str = "value") -> Decimal:
    """Convert to Decimal and reject NaN, sNaN, and +/-Infinity."""
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, bool) or value is None:
        raise QuantError(f"{name} must be a finite numeric value, got {value!r}")
    else:
        try:
            dec = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise QuantError(f"{name} is not a valid Decimal: {value!r}") from exc
    if not dec.is_finite():
        raise QuantError(f"{name} must be finite (NaN/Inf rejected), got {value!r}")
    return dec


def require_positive_decimal(value: object, name: str = "value") -> Decimal:
    """Validate that a numeric value is a finite Decimal strictly greater than zero."""
    dec = require_finite_decimal(value, name=name)
    if dec <= Decimal("0"):
        raise QuantError(f"{name} must be > 0, got {dec}")
    return dec


def normalize_utc_as_of(as_of: datetime | None) -> datetime | None:
    """Validate timezone-aware as_of datetime and normalize to UTC."""
    if as_of is None:
        return None
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise QuantError("as_of must be a timezone-aware UTC datetime")
    return as_of.astimezone(timezone.utc)


def extract_trading_days(
    calendar: Sequence[TradingCalendarDay],
    *,
    exchange: str | None = None,
) -> list[date]:
    """Extract sorted eligible trading dates from a verified trading calendar."""
    seen: set[tuple[str, date]] = set()
    trading_days: list[date] = []
    for day in calendar:
        if exchange is not None and day.exchange != exchange:
            continue
        key = (day.exchange, day.session_date)
        if key in seen:
            raise QuantError(
                f"Duplicate calendar entry for ({day.exchange}, {day.session_date.isoformat()})"
            )
        seen.add(key)
        if day.is_trading_day:
            trading_days.append(day.session_date)
    trading_days.sort()
    return trading_days


def _validate_and_index_bars(
    bars: Iterable[ImportedPriceBar],
    *,
    instrument_id: str,
    trading_days_set: set[date],
    expected_basis: str,
    as_of_utc: datetime | None,
    reject_future: bool,
) -> tuple[dict[date, ImportedPriceBar], str]:
    """Validate PIT, finiteness, basis, and calendar membership for one instrument."""
    by_date: dict[date, ImportedPriceBar] = {}
    observed_currency: str | None = None

    for bar in bars:
        if bar.instrument_id != instrument_id:
            continue

        if bar.basis != expected_basis:
            raise QuantError(
                f"Incompatible price basis for '{instrument_id}' on {bar.session_date}: "
                f"expected '{expected_basis}', got '{bar.basis}'"
            )

        if observed_currency is None:
            observed_currency = bar.currency
        elif bar.currency != observed_currency:
            raise QuantError(
                f"Inconsistent currency for '{instrument_id}': "
                f"'{bar.currency}' vs '{observed_currency}'"
            )

        require_positive_decimal(
            bar.adjusted_close_decimal,
            name=f"{instrument_id}[{bar.session_date}].adjusted_close_decimal",
        )
        if bar.close_paise <= 0:
            raise QuantError(
                f"{instrument_id}[{bar.session_date}].close_paise must be > 0"
            )

        if bar.available_at.tzinfo is None or bar.available_at.utcoffset() is None:
            raise QuantError(
                f"{instrument_id}[{bar.session_date}].available_at must be timezone-aware UTC"
            )
        avail_utc = bar.available_at.astimezone(timezone.utc)

        if as_of_utc is not None and (
            avail_utc > as_of_utc or bar.session_date > as_of_utc.date()
        ):
            if reject_future:
                raise QuantError(
                    f"Future data leakage rejected for '{instrument_id}' on "
                    f"{bar.session_date.isoformat()} (available_at={avail_utc.isoformat()}, "
                    f"as_of={as_of_utc.isoformat()})"
                )
            continue

        if bar.session_date not in trading_days_set:
            raise QuantError(
                f"Session date {bar.session_date.isoformat()} for '{instrument_id}' "
                f"is not an eligible trading day in verified calendar"
            )

        if bar.session_date in by_date:
            raise QuantError(
                f"Duplicate price observation for '{instrument_id}' on "
                f"{bar.session_date.isoformat()}"
            )
        by_date[bar.session_date] = bar

    if not by_date:
        raise QuantError(f"No eligible price observations found for '{instrument_id}'")
    return by_date, observed_currency or "INR"


def _check_contiguous_sessions(
    dates_present: set[date],
    ordered_trading_days: Sequence[date],
    instrument_id: str,
) -> list[date]:
    """Verify no missing trading sessions between earliest and latest observed dates."""
    min_d = min(dates_present)
    max_d = max(dates_present)
    expected_window = [d for d in ordered_trading_days if min_d <= d <= max_d]
    missing = [d for d in expected_window if d not in dates_present]
    if missing:
        sample = ", ".join(d.isoformat() for d in missing[:5])
        raise PriceGapError(
            f"Missing {len(missing)} trading session(s) for '{instrument_id}' "
            f"between {min_d.isoformat()} and {max_d.isoformat()} (e.g. {sample})"
        )
    return expected_window


def align_price_series(
    equity_bars: Sequence[ImportedPriceBar],
    calendar: Sequence[TradingCalendarDay],
    *,
    company_id: str,
    benchmark_bars: Sequence[ImportedPriceBar] | None = None,
    benchmark_id: str | None = None,
    as_of: datetime | None = None,
    reject_future: bool = True,
    expected_basis: str = SPLIT_ADJUSTED_BASIS,
) -> AlignedPriceSeries:
    """Align equity (and optional benchmark) prices by verified trading calendar."""
    as_of_utc = normalize_utc_as_of(as_of)
    ordered_trading_days = extract_trading_days(calendar)
    if not ordered_trading_days:
        raise QuantError("Verified trading calendar contains no eligible trading days")
    trading_days_set = set(ordered_trading_days)

    eq_by_date, eq_currency = _validate_and_index_bars(
        equity_bars,
        instrument_id=company_id,
        trading_days_set=trading_days_set,
        expected_basis=expected_basis,
        as_of_utc=as_of_utc,
        reject_future=reject_future,
    )
    eq_window = _check_contiguous_sessions(
        set(eq_by_date.keys()), ordered_trading_days, company_id
    )

    if benchmark_bars is None or benchmark_id is None:
        return AlignedPriceSeries(
            instrument_id=company_id,
            benchmark_id=None,
            basis=expected_basis,
            dates=tuple(eq_window),
            equity_closes=tuple(eq_by_date[d].adjusted_close_decimal for d in eq_window),
            benchmark_closes=None,
            evidence_ids=tuple(eq_by_date[d].evidence_id for d in eq_window),
        )

    bm_by_date, bm_currency = _validate_and_index_bars(
        benchmark_bars,
        instrument_id=benchmark_id,
        trading_days_set=trading_days_set,
        expected_basis=expected_basis,
        as_of_utc=as_of_utc,
        reject_future=reject_future,
    )
    if bm_currency != eq_currency:
        raise QuantError(
            f"Currency mismatch between '{company_id}' ({eq_currency}) "
            f"and benchmark '{benchmark_id}' ({bm_currency})"
        )
    _check_contiguous_sessions(
        set(bm_by_date.keys()), ordered_trading_days, benchmark_id
    )

    common_start = max(eq_window[0], min(bm_by_date.keys()))
    common_end = min(eq_window[-1], max(bm_by_date.keys()))
    common_dates = [
        d for d in ordered_trading_days if common_start <= d <= common_end
    ]
    if not common_dates:
        raise PriceGapError(
            f"No overlapping trading sessions between '{company_id}' and '{benchmark_id}'"
        )

    for d in common_dates:
        if d not in eq_by_date or d not in bm_by_date:
            raise PriceGapError(
                f"Unaligned trading session {d.isoformat()} between "
                f"'{company_id}' and '{benchmark_id}'"
            )

    evidence_ids = [eq_by_date[d].evidence_id for d in common_dates] + [
        bm_by_date[d].evidence_id for d in common_dates
    ]
    return AlignedPriceSeries(
        instrument_id=company_id,
        benchmark_id=benchmark_id,
        basis=expected_basis,
        dates=tuple(common_dates),
        equity_closes=tuple(eq_by_date[d].adjusted_close_decimal for d in common_dates),
        benchmark_closes=tuple(bm_by_date[d].adjusted_close_decimal for d in common_dates),
        evidence_ids=tuple(evidence_ids),
    )


def compute_simple_return(start_price: Decimal, end_price: Decimal) -> Decimal:
    """Compute exact Decimal simple return (end_price - start_price) / start_price."""
    p0 = require_positive_decimal(start_price, name="start_price")
    p1 = require_positive_decimal(end_price, name="end_price")
    return (p1 - p0) / p0


def compute_log_return(start_price: Decimal, end_price: Decimal) -> Decimal:
    """Compute Decimal natural log return ln(end_price / start_price)."""
    p0 = require_positive_decimal(start_price, name="start_price")
    p1 = require_positive_decimal(end_price, name="end_price")
    return (p1 / p0).ln()


def compute_max_drawdown(closes: Sequence[Decimal]) -> Decimal:
    """Compute peak-to-trough maximum drawdown as a non-negative Decimal fraction."""
    if not closes:
        raise QuantError("Cannot compute max drawdown on empty close series")
    peak = require_positive_decimal(closes[0], name="closes[0]")
    max_dd = Decimal("0")
    for idx, raw_close in enumerate(closes[1:], start=1):
        price = require_positive_decimal(raw_close, name=f"closes[{idx}]")
        if price > peak:
            peak = price
        else:
            dd = (peak - price) / peak
            if dd > max_dd:
                max_dd = dd
    return max_dd


def compute_return_summary(
    aligned: AlignedPriceSeries,
    *,
    horizon_sessions: int = 20,
) -> ReturnSummary:
    """Compute deterministic total, trailing-horizon, drawdown, and volatility stats."""
    if horizon_sessions <= 0:
        raise QuantError(f"horizon_sessions must be > 0, got {horizon_sessions}")
    n = len(aligned.equity_closes)
    if n < 2:
        raise QuantError(
            f"At least 2 aligned sessions required for return summary, got {n}"
        )

    eq = aligned.equity_closes
    total_ret = compute_simple_return(eq[0], eq[-1])

    bm_total_ret: Decimal | None = None
    bm_trailing_ret: Decimal | None = None
    if aligned.benchmark_closes is not None:
        bm = aligned.benchmark_closes
        bm_total_ret = compute_simple_return(bm[0], bm[-1])
        if n >= horizon_sessions + 1:
            bm_trailing_ret = compute_simple_return(bm[-1 - horizon_sessions], bm[-1])

    eq_trailing_ret: Decimal | None = None
    if n >= horizon_sessions + 1:
        eq_trailing_ret = compute_simple_return(eq[-1 - horizon_sessions], eq[-1])

    daily_returns = [compute_simple_return(eq[i - 1], eq[i]) for i in range(1, n)]
    count = Decimal(len(daily_returns))
    mean_ret = sum(daily_returns, Decimal("0")) / count

    if len(daily_returns) >= 2:
        sq_diff = sum(
            ((r - mean_ret) * (r - mean_ret) for r in daily_returns),
            Decimal("0"),
        )
        variance = sq_diff / Decimal(len(daily_returns) - 1)
        vol = variance.sqrt()
    else:
        vol = Decimal("0")

    return ReturnSummary(
        instrument_id=aligned.instrument_id,
        benchmark_id=aligned.benchmark_id,
        session_count=n,
        start_date=aligned.dates[0],
        end_date=aligned.dates[-1],
        total_return=total_ret,
        benchmark_total_return=bm_total_ret,
        trailing_horizon_return=eq_trailing_ret,
        benchmark_trailing_horizon_return=bm_trailing_ret,
        max_drawdown=compute_max_drawdown(eq),
        mean_daily_return=mean_ret,
        daily_volatility=vol,
    )
