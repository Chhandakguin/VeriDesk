"""Deterministic Paper Portfolio and Risk Department engine (§9, §11)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field

from backend.app.policy import DEFAULT_POLICY, InstitutionalPolicy
from backend.app.records.hashing import hash_portfolio_inputs, hash_positions
from backend.app.risk.allocation import (
    CompanyRiskInput,
    build_positions,
    calculate_drawdown,
    check_eligibility,
    compute_target_weights,
    desired_quantities_from_weights,
    execute_deterministic_rebalance,
    find_cap_breaches,
    has_valid_price,
    has_valid_sector,
    settle_trades,
)
from backend.app.risk.stress import PostShockMetrics, compute_post_shock_metrics, evaluate_stress
from backend.app.schemas.common import Identifier, NonEmptyStr, Sha256Hex, StrictModel
from backend.app.schemas.risk import DataMode, PortfolioSnapshot, Position, RiskState, StressResult

ILLUSTRATIVE_DISCLOSURE = (
    "Illustrative static paper portfolio allocation at reference prices; "
    "not an executed trade, backtest, or investment advice."
)


class RiskEvaluationResult(StrictModel):
    """Complete Risk Department output wrapping strict PortfolioSnapshot and audit metadata."""

    snapshot: PortfolioSnapshot
    portfolio_input_hash: Sha256Hex
    mode: Literal["illustrative_static"] = "illustrative_static"
    executed: bool = False
    disclosure: NonEmptyStr = ILLUSTRATIVE_DISCLOSURE
    eligible_company_ids: list[Identifier] = Field(default_factory=list)
    rejected_reasons: dict[Identifier, list[str]] = Field(default_factory=dict)
    veto_reasons: list[str] = Field(default_factory=list)
    post_shock_metrics: list[PostShockMetrics] = Field(default_factory=list)


def _reduce_risk_off_holdings(
    old_qty: dict[str, int],
    prices: dict[str, int],
    sectors: dict[str, str],
    sellable_cids: set[str],
    ineligible_cids: set[str],
    pre_cash_paise: int,
    policy: InstitutionalPolicy,
) -> tuple[dict[str, int], int, int, list[str]]:
    """Sell ineligible holdings and reduce equity exposure to <= risk_off_max_equity_weight."""
    final_qty = dict(old_qty)
    for cid in sorted(ineligible_cids & sellable_cids):
        final_qty[cid] = 0

    while True:
        cash_paise, fees_paise = settle_trades(
            old_qty, final_qty, prices, pre_cash_paise, policy.fee_bps
        )
        breaches = find_cap_breaches(
            final_qty,
            prices,
            sectors,
            cash_paise,
            policy,
            risk_off_latched=True,
        )
        if not breaches:
            return final_qty, cash_paise, fees_paise, []

        reducible = [
            cid for cid in sorted(sellable_cids) if final_qty.get(cid, 0) > 0
        ]
        if not reducible:
            return final_qty, cash_paise, fees_paise, breaches

        target_cid = max(
            reducible,
            key=lambda c: (final_qty[c] * prices[c], c),
        )
        final_qty[target_cid] -= 1


def evaluate_portfolio(
    *,
    portfolio_id: str,
    run_id: str,
    company_inputs: list[CompanyRiskInput],
    valuation_at: datetime,
    data_mode: DataMode = "fixture",
    prior_snapshot: PortfolioSnapshot | None = None,
    policy: InstitutionalPolicy = DEFAULT_POLICY,
    is_partial_run: bool = False,
    veto_reason: str | None = None,
) -> RiskEvaluationResult:
    """Evaluate eligibility, caps, drawdown latch, and 8% stress budget deterministically."""
    seen_cids: set[str] = set()
    for item in company_inputs:
        if item.company_id in seen_cids:
            raise ValueError(f"Duplicate company_id in risk inputs: {item.company_id}")
        seen_cids.add(item.company_id)

    sorted_inputs = sorted(company_inputs, key=lambda item: item.company_id)
    prior_id = prior_snapshot.portfolio_id if prior_snapshot is not None else None
    pre_cash = (
        prior_snapshot.cash_paise
        if prior_snapshot is not None
        else policy.starting_nav_paise
    )

    portfolio_input_hash = hash_portfolio_inputs(
        company_ids=[item.company_id for item in sorted_inputs],
        policy_hash=policy.policy_hash,
        prior_portfolio_id=prior_id,
        cash_paise=pre_cash,
    )

    old_qty: dict[str, int] = {}
    prices: dict[str, int] = {}
    price_evidence_ids: dict[str, str] = {}
    sectors: dict[str, str] = {}
    sellable_cids: set[str] = set()
    stale_breaches: list[str] = []

    if prior_snapshot is not None:
        for pos in prior_snapshot.positions:
            old_qty[pos.company_id] = pos.quantity
            prices[pos.company_id] = pos.price_paise
            price_evidence_ids[pos.company_id] = pos.price_evidence_id
            sectors[pos.company_id] = pos.sector

    for item in sorted_inputs:
        if has_valid_price(item.price_paise, item.price_evidence_id):
            assert item.price_paise is not None and item.price_evidence_id is not None
            prices[item.company_id] = item.price_paise
            price_evidence_ids[item.company_id] = item.price_evidence_id
            sellable_cids.add(item.company_id)
        elif old_qty.get(item.company_id, 0) > 0:
            stale_breaches.append(f"stale_or_missing_price:{item.company_id}")

        if has_valid_sector(item.sector, item.sector_verified):
            assert item.sector is not None
            sectors[item.company_id] = item.sector.strip()

    pre_positions_val = sum(
        old_qty[cid] * prices[cid] for cid in old_qty if old_qty[cid] > 0
    )
    pre_nav = pre_cash + pre_positions_val
    pre_peak = (
        max(prior_snapshot.peak_paise, pre_nav)
        if prior_snapshot is not None
        else max(policy.starting_nav_paise, pre_nav)
    )
    pre_drawdown = calculate_drawdown(pre_peak, pre_nav)
    prior_latched = (
        prior_snapshot is not None
        and prior_snapshot.risk_state == "risk_off_drawdown_latch"
    )
    risk_off_latched = prior_latched or (
        pre_drawdown >= policy.drawdown_latch_threshold
    )

    rejected_reasons: dict[str, list[str]] = {}
    eligible_items: list[CompanyRiskInput] = []
    for item in sorted_inputs:
        reasons = check_eligibility(item, policy)
        rejected_reasons[item.company_id] = reasons
        if not reasons:
            eligible_items.append(item)

    eligible_cids = [item.company_id for item in eligible_items]
    ineligible_cids = {
        item.company_id for item in sorted_inputs if rejected_reasons[item.company_id]
    }

    veto_reasons: list[str] = []
    if veto_reason is not None and veto_reason.strip():
        veto_reasons.append(veto_reason.strip())
    if is_partial_run:
        veto_reasons.append("partial_run_no_new_allocation")

    final_qty: dict[str, int]
    cash_paise: int
    fees_paise: int
    cap_breaches: list[str]
    stress: StressResult
    positions: list[Position]
    risk_state: RiskState

    if veto_reasons:
        final_qty = dict(old_qty)
        cash_paise = pre_cash
        fees_paise = 0
        positions = build_positions(
            portfolio_id, final_qty, prices, price_evidence_ids, sectors
        )
        stress = evaluate_stress(positions, pre_nav, policy)
        cap_breaches = find_cap_breaches(
            final_qty,
            prices,
            sectors,
            cash_paise,
            policy,
            risk_off_latched=risk_off_latched,
        )
        risk_state = "vetoed"
    elif risk_off_latched:
        final_qty, cash_paise, fees_paise, cap_breaches = _reduce_risk_off_holdings(
            old_qty=old_qty,
            prices=prices,
            sectors=sectors,
            sellable_cids=sellable_cids,
            ineligible_cids=ineligible_cids,
            pre_cash_paise=pre_cash,
            policy=policy,
        )
        positions = build_positions(
            portfolio_id, final_qty, prices, price_evidence_ids, sectors
        )
        nav_paise = cash_paise + sum(p.market_value_paise for p in positions)
        stress = evaluate_stress(positions, nav_paise, policy)
        risk_state = "risk_off_drawdown_latch"
    else:
        buyable_cids = set(eligible_cids)
        scale = Decimal("1")
        best_attempt: tuple[dict[str, int], int, int, list[str], list[Position], StressResult] | None = None

        for _ in range(25):
            weights = compute_target_weights(eligible_items, policy, scale=scale)
            desired_qty = desired_quantities_from_weights(weights, prices, pre_nav)
            for cid in old_qty:
                if cid not in desired_qty:
                    desired_qty[cid] = 0

            cand_qty, cand_cash, cand_fees, cand_breaches = execute_deterministic_rebalance(
                old_qty=old_qty,
                desired_qty=desired_qty,
                prices=prices,
                sectors=sectors,
                sellable_cids=sellable_cids,
                buyable_cids=buyable_cids,
                pre_cash_paise=pre_cash,
                policy=policy,
                risk_off_latched=False,
            )
            cand_positions = build_positions(
                portfolio_id, cand_qty, prices, price_evidence_ids, sectors
            )
            cand_nav = cand_cash + sum(p.market_value_paise for p in cand_positions)
            cand_stress = evaluate_stress(cand_positions, cand_nav, policy)
            best_attempt = (
                cand_qty,
                cand_cash,
                cand_fees,
                cand_breaches,
                cand_positions,
                cand_stress,
            )

            if cand_stress.within_budget:
                break

            if cand_stress.worst_loss_pct > Decimal("0"):
                ratio = policy.stress_budget_max_loss / cand_stress.worst_loss_pct
                next_scale = scale * ratio * Decimal("0.98")
                if next_scale >= scale:
                    next_scale = scale * Decimal("0.95")
                scale = next_scale
            else:
                break

            if scale <= Decimal("0.0001"):
                break

        assert best_attempt is not None
        final_qty, cash_paise, fees_paise, cap_breaches, positions, stress = best_attempt

        if not stress.within_budget:
            veto_reasons.append("stress_budget_exceeded")
            final_qty = dict(old_qty)
            cash_paise = pre_cash
            fees_paise = 0
            positions = build_positions(
                portfolio_id, final_qty, prices, price_evidence_ids, sectors
            )
            stress = evaluate_stress(positions, pre_nav, policy)
            cap_breaches = find_cap_breaches(
                final_qty, prices, sectors, cash_paise, policy, risk_off_latched=False
            )
            risk_state = "vetoed"
        elif not positions:
            risk_state = "cash_only"
        else:
            risk_state = "normal"

    nav_paise = cash_paise + sum(p.market_value_paise for p in positions)
    peak_paise = max(pre_peak, nav_paise)
    drawdown = calculate_drawdown(peak_paise, nav_paise)

    all_breaches = sorted(
        set(
            stale_breaches
            + cap_breaches
            + [f"risk_veto:{reason}" for reason in veto_reasons]
        )
    )
    post_shock = compute_post_shock_metrics(positions, cash_paise, nav_paise, policy)

    snapshot = PortfolioSnapshot(
        portfolio_id=portfolio_id,
        run_id=run_id,
        prior_portfolio_id=prior_id,
        cash_paise=cash_paise,
        nav_paise=nav_paise,
        peak_paise=peak_paise,
        drawdown=drawdown,
        risk_state=risk_state,
        fees_paise=fees_paise,
        policy_hash=policy.policy_hash,
        positions_hash=hash_positions(positions),
        positions=positions,
        stress=stress,
        breaches=all_breaches,
        valuation_at=valuation_at,
        data_mode=data_mode,
    )

    return RiskEvaluationResult(
        snapshot=snapshot,
        portfolio_input_hash=portfolio_input_hash,
        eligible_company_ids=eligible_cids,
        rejected_reasons=rejected_reasons,
        veto_reasons=veto_reasons,
        post_shock_metrics=post_shock,
    )
