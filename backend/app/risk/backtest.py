"""Chronological, point-in-time, cost-aware paper portfolio backtest engine (R05, R08)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal, Sequence

from pydantic import Field, model_validator

from backend.app.policy import InstitutionalPolicy, get_policy
from backend.app.quant.forecast import build_deterministic_forecast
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
from backend.app.risk.allocation import (
    CompanyRiskInput,
    calculate_drawdown,
    calculate_fee_paise,
    has_valid_sector,
)
from backend.app.risk.engine import _reduce_risk_off_holdings, evaluate_portfolio
from backend.app.schemas.common import (
    FiniteDecimal,
    Identifier,
    NonEmptyStr,
    Sha256Hex,
    StrictModel,
)
from backend.app.schemas.forecast import Forecast
from backend.app.schemas.risk import DataMode, PortfolioSnapshot, RiskState
from backend.app.sources.import_csv import ImportedPriceBar, TradingCalendarDay

BACKTEST_DISCLOSURE = (
    "Illustrative chronological paper portfolio simulation at historical reference prices; "
    "not an executed trade or investment advice."
)

_RET_QUANT = Decimal("0.000001")


class BacktestCompanySpec(StrictModel):
    """Company metadata and compliance admission flags for chronological backtest simulation."""

    company_id: Identifier
    sector: NonEmptyStr | None = None
    sector_verified: bool = True
    has_admitted_filing_fact: bool = True
    has_admitted_narrative_fact: bool = True
    has_material_contradiction: bool = False
    judge_abstained: bool = False


class BacktestFill(StrictModel):
    """Single deterministic paper share fill at checkpoint close in integer paise."""

    company_id: Identifier
    action: Literal["buy", "sell", "hold"]
    delta_shares: int
    new_shares: int = Field(ge=0)
    price_paise: int = Field(gt=0)
    notional_paise: int = Field(ge=0)
    fee_paise: int = Field(ge=0)


class BacktestStep(StrictModel):
    """Single chronological checkpoint valuation and rebalance record."""

    step_index: int = Field(ge=0)
    checkpoint_date: date
    action: Literal["rebalance", "mark_to_market", "risk_off_reduce", "vetoed", "cash_only"]
    fills: list[BacktestFill] = Field(default_factory=list)
    cash_paise: int = Field(ge=0)
    positions_value_paise: int = Field(ge=0)
    fees_paise: int = Field(ge=0)
    cumulative_fees_paise: int = Field(ge=0)
    nav_paise: int = Field(ge=0)
    peak_paise: int = Field(ge=0)
    drawdown: FiniteDecimal
    risk_state: RiskState
    veto_reasons: list[str] = Field(default_factory=list)
    benchmark_return: FiniteDecimal | None = None
    portfolio_cumulative_return: FiniteDecimal
    forecast_probabilities: dict[Identifier, FiniteDecimal | None] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_step_nav(self) -> BacktestStep:
        if self.nav_paise != self.cash_paise + self.positions_value_paise:
            raise ValueError(
                f"Step {self.step_index} nav_paise ({self.nav_paise}) != "
                f"cash_paise ({self.cash_paise}) + positions_value_paise ({self.positions_value_paise})"
            )
        if not (Decimal("0") <= self.drawdown <= Decimal("1")):
            raise ValueError(f"Step {self.step_index} drawdown ({self.drawdown}) out of [0, 1]")
        return self


class PortfolioBacktestResult(StrictModel):
    """Complete illustrative chronological paper portfolio simulation result."""

    mode: Literal["illustrative_backtest"] = "illustrative_backtest"
    executed: bool = False
    is_synthetic: bool = True
    fixture_label: NonEmptyStr | None = "FICTIONAL_FIXTURE"
    disclosure: NonEmptyStr = BACKTEST_DISCLOSURE
    status: Literal["completed", "abstained"]
    abstain_reason: NonEmptyStr | None = None
    data_mode: DataMode = "fixture"
    benchmark_id: Identifier | None = None
    policy_hash: Sha256Hex
    starting_nav_paise: int = Field(gt=0)
    ending_nav_paise: int | None = None
    final_cash_paise: int | None = None
    final_positions_value_paise: int | None = None
    cumulative_fees_paise: int = Field(default=0, ge=0)
    total_mtm_pnl_paise: int | None = None
    conservation_verified: bool = True
    conservation_discrepancy_paise: int = 0
    portfolio_total_return: FiniteDecimal | None = None
    benchmark_total_return: FiniteDecimal | None = None
    excess_return: FiniteDecimal | None = None
    max_drawdown: FiniteDecimal | None = None
    start_date: date | None = None
    end_date: date | None = None
    checkpoint_count: int = Field(default=0, ge=0)
    risk_off_triggered: bool = False
    steps: list[BacktestStep] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_backtest_contract(self) -> PortfolioBacktestResult:
        if self.executed:
            raise ValueError("Illustrative backtest must always have executed=False")
        if self.conservation_discrepancy_paise != 0 or not self.conservation_verified:
            raise ValueError(
                f"Integer paise conservation failed (discrepancy={self.conservation_discrepancy_paise})"
            )
        if self.status == "abstained":
            if self.abstain_reason is None:
                raise ValueError("Abstained backtest must provide abstain_reason")
            if self.ending_nav_paise is not None or self.portfolio_total_return is not None:
                raise ValueError("Abstained backtest must not fabricate NAV or return metrics")
        else:
            if self.abstain_reason is not None:
                raise ValueError("Completed backtest cannot set abstain_reason")
            if self.ending_nav_paise is None or self.portfolio_total_return is None:
                raise ValueError("Completed backtest requires ending_nav_paise and portfolio_total_return")
            if len(self.steps) < 2:
                raise ValueError("Completed backtest requires at least 2 chronological checkpoints")
        return self


def _q(val: Decimal) -> Decimal:
    return val.quantize(_RET_QUANT, rounding=ROUND_HALF_UP)


def _abstained_backtest(
    *,
    policy: InstitutionalPolicy,
    data_mode: DataMode,
    benchmark_id: str | None,
    abstain_reason: str,
    is_synthetic: bool,
    fixture_label: str | None,
) -> PortfolioBacktestResult:
    return PortfolioBacktestResult(
        is_synthetic=is_synthetic,
        fixture_label=fixture_label,
        status="abstained",
        abstain_reason=abstain_reason,
        data_mode=data_mode,
        benchmark_id=benchmark_id,
        policy_hash=policy.policy_hash,
        starting_nav_paise=policy.starting_nav_paise,
        ending_nav_paise=None,
        final_cash_paise=None,
        final_positions_value_paise=None,
        cumulative_fees_paise=0,
        total_mtm_pnl_paise=None,
        conservation_verified=True,
        conservation_discrepancy_paise=0,
        portfolio_total_return=None,
        benchmark_total_return=None,
        excess_return=None,
        max_drawdown=None,
        start_date=None,
        end_date=None,
        checkpoint_count=0,
        risk_off_triggered=False,
        steps=[],
    )


def _compute_fills(
    prev_qty: dict[str, int],
    new_qty: dict[str, int],
    prices: dict[str, int],
    fee_bps: int,
) -> list[BacktestFill]:
    fills: list[BacktestFill] = []
    for cid in sorted(set(prev_qty.keys()) | set(new_qty.keys())):
        old_q = prev_qty.get(cid, 0)
        new_q = new_qty.get(cid, 0)
        dq = new_q - old_q
        if dq == 0:
            continue
        price = prices[cid]
        notional = abs(dq) * price
        fee = calculate_fee_paise(notional, fee_bps)
        fills.append(
            BacktestFill(
                company_id=cid,
                action="buy" if dq > 0 else "sell",
                delta_shares=dq,
                new_shares=new_q,
                price_paise=price,
                notional_paise=notional,
                fee_paise=fee,
            )
        )
    return fills


def _step_action_label(
    *,
    risk_state: RiskState,
    fills: Sequence[BacktestFill],
    is_mtm_only: bool,
) -> Literal["rebalance", "mark_to_market", "risk_off_reduce", "vetoed", "cash_only"]:
    if risk_state == "vetoed":
        return "vetoed"
    if risk_state == "risk_off_drawdown_latch":
        if any(f.action == "sell" for f in fills):
            return "risk_off_reduce"
        return "mark_to_market" if is_mtm_only else "risk_off_reduce"
    if is_mtm_only:
        return "mark_to_market"
    if risk_state == "cash_only" and not fills:
        return "cash_only"
    return "rebalance"


def execute_portfolio_backtest(
    *,
    run_id: str,
    companies: Sequence[BacktestCompanySpec],
    equity_bars: Sequence[ImportedPriceBar],
    calendar: Sequence[TradingCalendarDay],
    benchmark_bars: Sequence[ImportedPriceBar] | None = None,
    benchmark_id: str | None = None,
    as_of: datetime | None = None,
    policy: InstitutionalPolicy | None = None,
    data_mode: DataMode = "fixture",
    reject_future: bool = True,
    is_synthetic: bool = True,
    fixture_label: str | None = "FICTIONAL_FIXTURE",
) -> PortfolioBacktestResult:
    """Run deterministic point-in-time chronological paper portfolio simulation in integer paise."""
    pol = policy if policy is not None else get_policy()
    as_of_utc = normalize_utc_as_of(as_of)
    use_benchmark = benchmark_bars is not None and benchmark_id is not None
    eff_benchmark_id = benchmark_id if use_benchmark else None

    if not companies:
        return _abstained_backtest(
            policy=pol,
            data_mode=data_mode,
            benchmark_id=eff_benchmark_id,
            abstain_reason="No companies provided for portfolio backtest",
            is_synthetic=is_synthetic,
            fixture_label=fixture_label,
        )

    sorted_specs = sorted(companies, key=lambda c: c.company_id)
    seen_cids: set[str] = set()
    for spec in sorted_specs:
        if spec.company_id in seen_cids:
            raise ValueError(f"Duplicate company_id in backtest specs: {spec.company_id}")
        seen_cids.add(spec.company_id)

    trading_days = extract_trading_days(calendar)
    if not trading_days:
        return _abstained_backtest(
            policy=pol,
            data_mode=data_mode,
            benchmark_id=eff_benchmark_id,
            abstain_reason="Verified trading calendar contains no eligible trading sessions",
            is_synthetic=is_synthetic,
            fixture_label=fixture_label,
        )

    aligned_by_cid: dict[str, AlignedPriceSeries] = {}
    eq_bars_by_cid: dict[str, dict[date, ImportedPriceBar]] = {}
    for spec in sorted_specs:
        comp_bars = [b for b in equity_bars if b.instrument_id == spec.company_id]
        try:
            aligned = align_price_series(
                comp_bars,
                calendar,
                company_id=spec.company_id,
                benchmark_bars=benchmark_bars if use_benchmark else None,
                benchmark_id=eff_benchmark_id,
                as_of=as_of_utc,
                reject_future=reject_future,
                expected_basis=SPLIT_ADJUSTED_BASIS,
            )
        except PriceGapError as exc:
            return _abstained_backtest(
                policy=pol,
                data_mode=data_mode,
                benchmark_id=eff_benchmark_id,
                abstain_reason=f"Aligned price history has missing sessions/gaps: {exc}",
                is_synthetic=is_synthetic,
                fixture_label=fixture_label,
            )
        except QuantError as exc:
            if "No eligible price observations" in str(exc):
                return _abstained_backtest(
                    policy=pol,
                    data_mode=data_mode,
                    benchmark_id=eff_benchmark_id,
                    abstain_reason=str(exc),
                    is_synthetic=is_synthetic,
                    fixture_label=fixture_label,
                )
            raise
        aligned_by_cid[spec.company_id] = aligned
        date_set = set(aligned.dates)
        eq_bars_by_cid[spec.company_id] = {
            b.session_date: b for b in comp_bars if b.session_date in date_set
        }

    common_date_set: set[date] | None = None
    for aligned in aligned_by_cid.values():
        d_set = set(aligned.dates)
        common_date_set = d_set if common_date_set is None else (common_date_set & d_set)

    common_dates = [d for d in trading_days if common_date_set is not None and d in common_date_set]
    if not common_dates:
        return _abstained_backtest(
            policy=pol,
            data_mode=data_mode,
            benchmark_id=eff_benchmark_id,
            abstain_reason="No overlapping trading sessions across backtest universe",
            is_synthetic=is_synthetic,
            fixture_label=fixture_label,
        )

    # Verify contiguity across common_dates
    min_d, max_d = common_dates[0], common_dates[-1]
    expected_window = [d for d in trading_days if min_d <= d <= max_d]
    if len(common_dates) != len(expected_window):
        return _abstained_backtest(
            policy=pol,
            data_mode=data_mode,
            benchmark_id=eff_benchmark_id,
            abstain_reason="Missing overlapping sessions across backtest universe",
            is_synthetic=is_synthetic,
            fixture_label=fixture_label,
        )

    m = len(common_dates)
    if m < pol.min_aligned_closes + 1:
        return _abstained_backtest(
            policy=pol,
            data_mode=data_mode,
            benchmark_id=eff_benchmark_id,
            abstain_reason=(
                f"Insufficient aligned sessions for chronological backtest: "
                f"{m} < {pol.min_aligned_closes + 1} (need warmup + >=1 forward session)"
            ),
            is_synthetic=is_synthetic,
            fixture_label=fixture_label,
        )

    bm_bars_ordered: list[ImportedPriceBar] = []
    bm_close_by_date: dict[date, Decimal] = {}
    if use_benchmark and benchmark_bars is not None:
        first_aligned = next(iter(aligned_by_cid.values()))
        assert first_aligned.benchmark_closes is not None
        bm_close_by_date = dict(zip(first_aligned.dates, first_aligned.benchmark_closes))
        valid_bm_dates = set(first_aligned.dates)
        bm_bars_ordered = sorted(
            (
                b
                for b in benchmark_bars
                if b.instrument_id == eff_benchmark_id and b.session_date in valid_bm_dates
            ),
            key=lambda b: b.session_date,
        )

    start_idx = pol.min_aligned_closes - 1
    last_idx = m - 1
    horizon = pol.forecast_horizon_sessions

    rebalance_indices = list(range(start_idx, last_idx, horizon))
    future_after_last = sum(1 for d in trading_days if d > common_dates[last_idx])
    terminal_is_full_rebalance = (
        (last_idx - start_idx) % horizon == 0
        and future_after_last >= horizon + 1
    )
    if terminal_is_full_rebalance:
        rebalance_indices.append(last_idx)
        checkpoint_indices = rebalance_indices
    else:
        checkpoint_indices = rebalance_indices + [last_idx]

    start_date = common_dates[start_idx]
    end_date = common_dates[last_idx]
    bm_start_close = bm_close_by_date.get(start_date)

    steps: list[BacktestStep] = []
    prev_snapshot: PortfolioSnapshot | None = None
    prev_qty: dict[str, int] = {}
    prev_prices: dict[str, int] = {}
    prev_cash = pol.starting_nav_paise
    cumulative_fees = 0
    total_mtm_pnl = 0
    risk_off_triggered = False

    # Index aligned closes by date per company for O(1) lookup.
    eq_close_by_cid_date: dict[str, dict[date, Decimal]] = {
        cid: dict(zip(al.dates, al.equity_closes)) for cid, al in aligned_by_cid.items()
    }

    for step_idx, cp_idx in enumerate(checkpoint_indices):
        cp_date = common_dates[cp_idx]
        is_terminal_mtm = (not terminal_is_full_rebalance) and (cp_idx == last_idx)

        prices_at_cp: dict[str, int] = {}
        evidence_at_cp: dict[str, str] = {}
        avail_times: list[datetime] = []
        for spec in sorted_specs:
            cid = spec.company_id
            bar = eq_bars_by_cid[cid][cp_date]
            close_dec = eq_close_by_cid_date[cid][cp_date]
            prices_at_cp[cid] = max(1, int((close_dec * Decimal("100")).to_integral_value()))
            evidence_at_cp[cid] = bar.evidence_id
            avail_times.append(bar.available_at)
        if use_benchmark:
            for b in bm_bars_ordered:
                if b.session_date == cp_date:
                    avail_times.append(b.available_at)
                    break

        cp_dt = max(avail_times)
        if as_of_utc is not None and cp_dt > as_of_utc:
            cp_dt = as_of_utc

        mtm_step_pnl = sum(
            prev_qty.get(cid, 0) * (prices_at_cp[cid] - prev_prices[cid])
            for cid in prev_qty
            if prev_qty.get(cid, 0) > 0
        )
        total_mtm_pnl += mtm_step_pnl

        bm_cum_ret: Decimal | None = None
        if bm_start_close is not None and cp_date in bm_close_by_date:
            bm_cum_ret = _q(compute_simple_return(bm_start_close, bm_close_by_date[cp_date]))

        if not is_terminal_mtm:
            # Slice strictly to data available at or before cp_date / cp_dt (zero future leakage).
            bm_slice = (
                [
                    b
                    for b in bm_bars_ordered
                    if b.session_date <= cp_date and b.available_at <= cp_dt
                ]
                if use_benchmark
                else None
            )

            company_inputs: list[CompanyRiskInput] = []
            fc_probs: dict[str, Decimal | None] = {}
            for spec in sorted_specs:
                cid = spec.company_id
                eq_slice = [
                    b
                    for d, b in sorted(eq_bars_by_cid[cid].items())
                    if d <= cp_date and b.available_at <= cp_dt
                ]
                fc: Forecast = build_deterministic_forecast(
                    forecast_id=f"{run_id}_fc_{cid}_{step_idx}",
                    run_id=run_id,
                    company_id=cid,
                    equity_bars=eq_slice,
                    calendar=calendar,
                    benchmark_bars=bm_slice,
                    benchmark_id=eff_benchmark_id,
                    as_of=cp_dt,
                    committed_at=cp_dt,
                    policy=pol,
                )
                fc_probs[cid] = _q(fc.p) if fc.p is not None else None
                company_inputs.append(
                    CompanyRiskInput(
                        company_id=cid,
                        sector=spec.sector,
                        sector_verified=spec.sector_verified,
                        price_paise=prices_at_cp[cid],
                        price_evidence_id=evidence_at_cp[cid],
                        forecast=fc,
                        has_admitted_filing_fact=spec.has_admitted_filing_fact,
                        has_admitted_narrative_fact=spec.has_admitted_narrative_fact,
                        has_material_contradiction=spec.has_material_contradiction,
                        judge_abstained=spec.judge_abstained,
                    )
                )

            eval_res = evaluate_portfolio(
                portfolio_id=f"{run_id}_pf_{step_idx}",
                run_id=run_id,
                company_inputs=company_inputs,
                valuation_at=cp_dt,
                data_mode=data_mode,
                prior_snapshot=prev_snapshot,
                policy=pol,
            )
            snap = eval_res.snapshot
            new_qty = {pos.company_id: pos.quantity for pos in snap.positions}
            new_cash = snap.cash_paise
            step_fees = snap.fees_paise
            new_nav = snap.nav_paise
            new_peak = snap.peak_paise
            new_dd = _q(snap.drawdown)
            new_state = snap.risk_state
            veto_reasons = list(eval_res.veto_reasons)
            prev_snapshot = snap
        else:
            # Terminal valuation step when calendar ends at last_idx or stub < 20 sessions.
            assert prev_snapshot is not None
            fc_probs = {}
            pre_pos_val = sum(
                prev_qty.get(cid, 0) * prices_at_cp[cid]
                for cid in prev_qty
                if prev_qty.get(cid, 0) > 0
            )
            pre_nav = prev_cash + pre_pos_val
            pre_peak = max(prev_snapshot.peak_paise, pre_nav)
            pre_dd = calculate_drawdown(pre_peak, pre_nav)
            latched = (
                prev_snapshot.risk_state == "risk_off_drawdown_latch"
                or pre_dd >= pol.drawdown_latch_threshold
            )
            if latched and pre_pos_val > 0:
                sectors_map = {
                    spec.company_id: spec.sector.strip()
                    for spec in sorted_specs
                    if has_valid_sector(spec.sector, spec.sector_verified)
                    and spec.sector is not None
                }
                new_qty, new_cash, step_fees, _ = _reduce_risk_off_holdings(
                    old_qty=prev_qty,
                    prices=prices_at_cp,
                    sectors=sectors_map,
                    sellable_cids=set(prev_qty.keys()),
                    ineligible_cids=set(),
                    pre_cash_paise=prev_cash,
                    policy=pol,
                )
                pos_val = sum(
                    new_qty.get(cid, 0) * prices_at_cp[cid]
                    for cid in new_qty
                    if new_qty.get(cid, 0) > 0
                )
                new_nav = new_cash + pos_val
                new_peak = max(pre_peak, new_nav)
                new_dd = _q(calculate_drawdown(new_peak, new_nav))
                new_state = "risk_off_drawdown_latch"
            else:
                new_qty = dict(prev_qty)
                new_cash = prev_cash
                step_fees = 0
                new_nav = pre_nav
                new_peak = pre_peak
                new_dd = _q(pre_dd)
                new_state = "risk_off_drawdown_latch" if latched else prev_snapshot.risk_state
            veto_reasons = []

        # Exact per-step integer paise conservation assertion:
        # cash_delta + net_purchase_cost + step_fees == 0
        cash_delta = new_cash - prev_cash
        trade_net = sum(
            (new_qty.get(cid, 0) - prev_qty.get(cid, 0)) * prices_at_cp[cid]
            for cid in set(prev_qty.keys()) | set(new_qty.keys())
        )
        if cash_delta + trade_net + step_fees != 0:
            raise QuantError(
                f"Backtest step {step_idx} conservation violation: "
                f"cash_delta={cash_delta}, trade_net={trade_net}, fees={step_fees}"
            )

        cumulative_fees += step_fees
        fills = _compute_fills(prev_qty, new_qty, prices_at_cp, pol.fee_bps)
        positions_val = new_nav - new_cash
        if new_state == "risk_off_drawdown_latch":
            risk_off_triggered = True

        port_cum_ret = _q(
            Decimal(new_nav - pol.starting_nav_paise) / Decimal(pol.starting_nav_paise)
        )
        steps.append(
            BacktestStep(
                step_index=step_idx,
                checkpoint_date=cp_date,
                action=_step_action_label(
                    risk_state=new_state,
                    fills=fills,
                    is_mtm_only=is_terminal_mtm,
                ),
                fills=fills,
                cash_paise=new_cash,
                positions_value_paise=positions_val,
                fees_paise=step_fees,
                cumulative_fees_paise=cumulative_fees,
                nav_paise=new_nav,
                peak_paise=new_peak,
                drawdown=new_dd,
                risk_state=new_state,
                veto_reasons=veto_reasons,
                benchmark_return=bm_cum_ret,
                portfolio_cumulative_return=port_cum_ret,
                forecast_probabilities=fc_probs,
            )
        )

        prev_qty = new_qty
        prev_prices = prices_at_cp
        prev_cash = new_cash

    final_step = steps[-1]
    discrepancy = (final_step.nav_paise + cumulative_fees) - (
        pol.starting_nav_paise + total_mtm_pnl
    )
    total_ret = _q(
        Decimal(final_step.nav_paise - pol.starting_nav_paise)
        / Decimal(pol.starting_nav_paise)
    )
    bm_total_ret = final_step.benchmark_return
    excess_ret = _q(total_ret - bm_total_ret) if bm_total_ret is not None else None
    max_dd = max((s.drawdown for s in steps), default=Decimal("0"))

    return PortfolioBacktestResult(
        is_synthetic=is_synthetic,
        fixture_label=fixture_label,
        status="completed",
        abstain_reason=None,
        data_mode=data_mode,
        benchmark_id=eff_benchmark_id,
        policy_hash=pol.policy_hash,
        starting_nav_paise=pol.starting_nav_paise,
        ending_nav_paise=final_step.nav_paise,
        final_cash_paise=final_step.cash_paise,
        final_positions_value_paise=final_step.positions_value_paise,
        cumulative_fees_paise=cumulative_fees,
        total_mtm_pnl_paise=total_mtm_pnl,
        conservation_verified=(discrepancy == 0),
        conservation_discrepancy_paise=discrepancy,
        portfolio_total_return=total_ret,
        benchmark_total_return=bm_total_ret,
        excess_return=excess_ret,
        max_drawdown=max_dd,
        start_date=start_date,
        end_date=end_date,
        checkpoint_count=len(steps),
        risk_off_triggered=risk_off_triggered,
        steps=steps,
    )
