"""Deterministic long-only paper portfolio allocation and drawdown controls (§9)."""

from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from pydantic import Field

from backend.app.policy import DEFAULT_POLICY, InstitutionalPolicy
from backend.app.schemas.agents import JudgeThesis
from backend.app.schemas.common import Identifier, StrictModel
from backend.app.schemas.forecast import Forecast
from backend.app.schemas.risk import Position

_UNKNOWN_SECTORS: frozenset[str] = frozenset(
    {"unknown", "n/a", "na", "none", "unclassified"}
)


class CompanyRiskInput(StrictModel):
    """Server-assembled company inputs for deterministic Risk Department evaluation."""

    company_id: Identifier
    sector: str | None = None
    sector_verified: bool = True
    price_paise: int | None = None
    price_evidence_id: Identifier | None = None
    forecast: Forecast | None = None
    has_admitted_filing_fact: bool = False
    has_admitted_narrative_fact: bool = False
    has_material_contradiction: bool = False
    judge_abstained: bool = False
    judge_thesis: JudgeThesis | None = None


def calculate_fee_paise(notional_paise: int, fee_bps: int) -> int:
    """Compute simulated per-side fee in integer paise, rounded upward."""
    if notional_paise <= 0 or fee_bps <= 0:
        return 0
    fee_exact = Decimal(notional_paise) * Decimal(fee_bps) / Decimal(10_000)
    return int(fee_exact.to_integral_value(rounding=ROUND_CEILING))


def calculate_drawdown(peak_paise: int, nav_paise: int) -> Decimal:
    """Compute portfolio drawdown (peak - nav) / peak bounded in [0, 1]."""
    if peak_paise <= 0 or nav_paise >= peak_paise:
        return Decimal("0")
    if nav_paise <= 0:
        return Decimal("1")
    return Decimal(peak_paise - nav_paise) / Decimal(peak_paise)


def has_valid_sector(sector: str | None, sector_verified: bool = True) -> bool:
    """Return True if sector is known, non-empty, and verified."""
    if not sector_verified or sector is None:
        return False
    cleaned = sector.strip()
    if not cleaned:
        return False
    return cleaned.lower() not in _UNKNOWN_SECTORS


def has_valid_price(
    price_paise: int | None,
    price_evidence_id: str | None,
) -> bool:
    """Return True if reference price is strictly positive and linked to evidence."""
    return (
        price_paise is not None
        and price_paise > 0
        and price_evidence_id is not None
    )


def check_eligibility(
    item: CompanyRiskInput,
    policy: InstitutionalPolicy = DEFAULT_POLICY,
) -> list[str]:
    """Return deterministic rejection reasons for a candidate company (empty = eligible)."""
    reasons: list[str] = []

    if item.judge_abstained:
        reasons.append("judge_abstained")
    if item.judge_thesis is not None:
        if (
            item.judge_thesis.status != "valid"
            or item.judge_thesis.selected_forecast_id is None
        ):
            reasons.append("judge_abstained_or_invalid")
        elif (
            item.forecast is not None
            and item.judge_thesis.selected_forecast_id != item.forecast.forecast_id
        ):
            reasons.append("judge_forecast_mismatch")

    if item.forecast is None:
        reasons.append("missing_forecast")
    else:
        if item.forecast.company_id != item.company_id:
            reasons.append("forecast_company_mismatch")
        if item.forecast.status == "abstained":
            reasons.append("forecast_abstained")
        elif item.forecast.status not in ("committed", "resolved"):
            reasons.append(f"forecast_status_{item.forecast.status}")
        elif (
            item.forecast.p is None
            or item.forecast.p <= policy.min_eligibility_probability
        ):
            reasons.append("probability_below_threshold")

    if not has_valid_sector(item.sector, item.sector_verified):
        reasons.append("unknown_or_unverified_sector")

    if not has_valid_price(item.price_paise, item.price_evidence_id):
        reasons.append("invalid_or_missing_price")

    if not item.has_admitted_filing_fact:
        reasons.append("missing_admitted_filing_fact")
    if not item.has_admitted_narrative_fact:
        reasons.append("missing_admitted_narrative_fact")
    if item.has_material_contradiction:
        reasons.append("material_contradiction")

    return reasons


def compute_target_weights(
    eligible_items: list[CompanyRiskInput],
    policy: InstitutionalPolicy = DEFAULT_POLICY,
    scale: Decimal = Decimal("1"),
) -> dict[str, Decimal]:
    """Compute capped target weights for eligible companies before integer share flooring."""
    if not eligible_items or scale <= Decimal("0"):
        return {}

    base_weight = min(policy.target_position_weight, policy.max_position_weight) * scale
    weights: dict[str, Decimal] = {
        item.company_id: base_weight
        for item in sorted(eligible_items, key=lambda x: x.company_id)
    }

    # Enforce per-sector concentration cap proportionally.
    sector_groups: dict[str, list[str]] = {}
    for item in eligible_items:
        assert item.sector is not None
        sector_groups.setdefault(item.sector, []).append(item.company_id)

    for sector_cids in sector_groups.values():
        sector_sum = sum((weights[cid] for cid in sector_cids), Decimal("0"))
        if sector_sum > policy.max_sector_weight and sector_sum > Decimal("0"):
            factor = policy.max_sector_weight / sector_sum
            for cid in sector_cids:
                weights[cid] = weights[cid] * factor

    # Enforce minimum cash floor proportionally across all eligible targets.
    max_equity_weight = Decimal("1") - policy.min_cash_weight
    total_weight = sum(weights.values(), Decimal("0"))
    if total_weight > max_equity_weight and total_weight > Decimal("0"):
        factor = max_equity_weight / total_weight
        for cid in weights:
            weights[cid] = weights[cid] * factor

    return weights


def settle_trades(
    old_qty: dict[str, int],
    new_qty: dict[str, int],
    prices: dict[str, int],
    pre_cash_paise: int,
    fee_bps: int,
) -> tuple[int, int]:
    """Compute post-trade (cash_paise, total_fees_paise) from old and new quantities."""
    cash = pre_cash_paise
    total_fees = 0

    for cid in sorted(set(old_qty.keys()) | set(new_qty.keys())):
        old_q = old_qty.get(cid, 0)
        new_q = new_qty.get(cid, 0)
        if new_q == old_q:
            continue
        price = prices[cid]
        if new_q < old_q:
            proceeds = (old_q - new_q) * price
            fee = calculate_fee_paise(proceeds, fee_bps)
            cash += proceeds - fee
            total_fees += fee
        else:
            cost = (new_q - old_q) * price
            fee = calculate_fee_paise(cost, fee_bps)
            cash -= cost + fee
            total_fees += fee

    return cash, total_fees


def max_affordable_buy_qty(
    available_cash_paise: int,
    price_paise: int,
    fee_bps: int,
    desired_buy_qty: int,
) -> int:
    """Return maximum integer shares <= desired_buy_qty affordable after fees."""
    if available_cash_paise <= 0 or price_paise <= 0 or desired_buy_qty <= 0:
        return 0
    upper = min(desired_buy_qty, available_cash_paise // price_paise)
    while upper > 0:
        cost = upper * price_paise
        fee = calculate_fee_paise(cost, fee_bps)
        if cost + fee <= available_cash_paise:
            return upper
        upper -= 1
    return 0


def find_cap_breaches(
    quantities: dict[str, int],
    prices: dict[str, int],
    sectors: dict[str, str],
    cash_paise: int,
    policy: InstitutionalPolicy = DEFAULT_POLICY,
    *,
    risk_off_latched: bool = False,
) -> list[str]:
    """Identify any position, sector, cash floor, or risk-off exposure breaches."""
    positions_val = sum(
        quantities.get(cid, 0) * prices[cid] for cid in quantities if quantities.get(cid, 0) > 0
    )
    nav_paise = cash_paise + positions_val
    if nav_paise <= 0:
        return ["non_positive_nav"] if cash_paise <= 0 else []

    breaches: list[str] = []
    for cid in sorted(quantities):
        qty = quantities[cid]
        if qty <= 0:
            continue
        weight = Decimal(qty * prices[cid]) / Decimal(nav_paise)
        if weight > policy.max_position_weight:
            breaches.append(f"max_position_exceeded:{cid}")

    sector_totals: dict[str, int] = {}
    for cid, qty in quantities.items():
        if qty <= 0:
            continue
        sec = sectors[cid]
        sector_totals[sec] = sector_totals.get(sec, 0) + qty * prices[cid]
    for sec in sorted(sector_totals):
        sec_weight = Decimal(sector_totals[sec]) / Decimal(nav_paise)
        if sec_weight > policy.max_sector_weight:
            breaches.append(f"max_sector_exceeded:{sec}")

    cash_weight = Decimal(cash_paise) / Decimal(nav_paise)
    if cash_weight < policy.min_cash_weight:
        breaches.append("min_cash_breached")

    if risk_off_latched:
        equity_weight = Decimal(positions_val) / Decimal(nav_paise)
        if equity_weight > policy.risk_off_max_equity_weight:
            breaches.append("risk_off_equity_exceeded")

    return breaches


def execute_deterministic_rebalance(
    old_qty: dict[str, int],
    desired_qty: dict[str, int],
    prices: dict[str, int],
    sectors: dict[str, str],
    sellable_cids: set[str],
    buyable_cids: set[str],
    pre_cash_paise: int,
    policy: InstitutionalPolicy = DEFAULT_POLICY,
    *,
    risk_off_latched: bool = False,
) -> tuple[dict[str, int], int, int, list[str]]:
    """Execute sells first, then buys, then deterministic buy reductions until valid."""
    all_cids = sorted(set(old_qty.keys()) | set(desired_qty.keys()))
    final_qty: dict[str, int] = dict(old_qty)

    # 1. Sell reductions first (deterministic company_id order).
    for cid in all_cids:
        old_q = old_qty.get(cid, 0)
        des_q = desired_qty.get(cid, 0)
        if cid in sellable_cids and des_q < old_q:
            final_qty[cid] = max(0, des_q)

    cash_after_sells, _ = settle_trades(
        old_qty, final_qty, prices, pre_cash_paise, policy.fee_bps
    )

    # 2. Buys toward caps using available cash (deterministic company_id order).
    available_cash = cash_after_sells
    for cid in all_cids:
        old_q = old_qty.get(cid, 0)
        des_q = desired_qty.get(cid, 0)
        if cid in buyable_cids and des_q > old_q:
            want_buy = des_q - old_q
            affordable = max_affordable_buy_qty(
                available_cash, prices[cid], policy.fee_bps, want_buy
            )
            if affordable > 0:
                cost = affordable * prices[cid]
                fee = calculate_fee_paise(cost, policy.fee_bps)
                available_cash -= cost + fee
                final_qty[cid] = old_q + affordable

    # 3. Validate post-fee caps & cash; deterministically reduce buys if violated.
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
            risk_off_latched=risk_off_latched,
        )
        if not breaches:
            return final_qty, cash_paise, fees_paise, []

        reducible = [
            cid
            for cid in all_cids
            if cid in buyable_cids and final_qty.get(cid, 0) > old_qty.get(cid, 0)
        ]
        if not reducible:
            return final_qty, cash_paise, fees_paise, breaches

        # Prioritize reducing the specific violating position or sector first.
        target_cid: str | None = None
        for breach in breaches:
            if breach.startswith("max_position_exceeded:"):
                cid = breach.split(":", 1)[1]
                if cid in reducible:
                    target_cid = cid
                    break
            elif breach.startswith("max_sector_exceeded:"):
                sec = breach.split(":", 1)[1]
                sec_reducible = [c for c in reducible if sectors[c] == sec]
                if sec_reducible:
                    target_cid = max(
                        sec_reducible,
                        key=lambda c: (final_qty[c] * prices[c], c),
                    )
                    break

        if target_cid is None:
            target_cid = max(
                reducible,
                key=lambda c: (final_qty[c] * prices[c], c),
            )

        final_qty[target_cid] -= 1


def build_positions(
    portfolio_id: str,
    quantities: dict[str, int],
    prices: dict[str, int],
    price_evidence_ids: dict[str, str],
    sectors: dict[str, str],
) -> list[Position]:
    """Build sorted Position models for all nonzero holdings."""
    positions: list[Position] = []
    for cid in sorted(quantities):
        qty = quantities[cid]
        if qty <= 0:
            continue
        price = prices[cid]
        positions.append(
            Position(
                portfolio_id=portfolio_id,
                company_id=cid,
                quantity=qty,
                price_paise=price,
                price_evidence_id=price_evidence_ids[cid],
                sector=sectors[cid],
                market_value_paise=qty * price,
            )
        )
    return positions


def desired_quantities_from_weights(
    weights: dict[str, Decimal],
    prices: dict[str, int],
    nav_paise: int,
) -> dict[str, int]:
    """Floor target weights into integer share quantities."""
    if nav_paise <= 0:
        return {cid: 0 for cid in weights}
    result: dict[str, int] = {}
    for cid in sorted(weights):
        price = prices[cid]
        if price <= 0:
            result[cid] = 0
            continue
        target_paise = weights[cid] * Decimal(nav_paise)
        result[cid] = int(
            (target_paise / Decimal(price)).to_integral_value(rounding=ROUND_FLOOR)
        )
    return result
