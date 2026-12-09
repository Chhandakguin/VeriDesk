"""Deterministic financial ratio calculations using Decimal arithmetic."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Sequence

from backend.app.quant.returns import QuantError, require_finite_decimal
from backend.app.schemas.evidence import ClaimRecord

DEFAULT_RATIO_QUANT = Decimal("0.0001")


def compute_ratio(
    numerator: Decimal,
    denominator: Decimal,
    *,
    name: str = "ratio",
    quantize_exp: Decimal | None = DEFAULT_RATIO_QUANT,
) -> Decimal:
    """Compute exact Decimal ratio, rejecting non-finite operands or zero denominator."""
    num = require_finite_decimal(numerator, name=f"{name}.numerator")
    den = require_finite_decimal(denominator, name=f"{name}.denominator")
    if den == Decimal("0"):
        raise QuantError(f"{name}: division by zero")
    result = num / den
    if quantize_exp is not None:
        result = result.quantize(quantize_exp, rounding=ROUND_HALF_UP)
    return result


def compute_ebitda_margin(
    ebitda: Decimal,
    revenue: Decimal,
    *,
    as_percent: bool = True,
) -> Decimal:
    """Compute EBITDA margin as percent (default) or decimal fraction."""
    rev = require_finite_decimal(revenue, name="revenue")
    if rev <= Decimal("0"):
        raise QuantError(f"ebitda_margin: revenue must be > 0, got {rev}")
    raw = compute_ratio(ebitda, rev, name="ebitda_margin", quantize_exp=None)
    if as_percent:
        raw = raw * Decimal("100")
    return raw.quantize(DEFAULT_RATIO_QUANT, rounding=ROUND_HALF_UP)


def compute_debt_to_equity(total_debt: Decimal, total_equity: Decimal) -> Decimal:
    """Compute debt-to-equity ratio; requires strictly positive equity and non-negative debt."""
    debt = require_finite_decimal(total_debt, name="total_debt")
    equity = require_finite_decimal(total_equity, name="total_equity")
    if debt < Decimal("0"):
        raise QuantError(f"debt_to_equity: total_debt cannot be negative ({debt})")
    if equity <= Decimal("0"):
        raise QuantError(f"debt_to_equity: total_equity must be > 0 ({equity})")
    return compute_ratio(debt, equity, name="debt_to_equity")


def compute_return_on_equity(
    net_income: Decimal,
    shareholders_equity: Decimal,
    *,
    as_percent: bool = True,
) -> Decimal:
    """Compute return on equity (ROE) as percent or decimal fraction."""
    equity = require_finite_decimal(shareholders_equity, name="shareholders_equity")
    if equity <= Decimal("0"):
        raise QuantError(f"roe: shareholders_equity must be > 0 ({equity})")
    raw = compute_ratio(net_income, equity, name="roe", quantize_exp=None)
    if as_percent:
        raw = raw * Decimal("100")
    return raw.quantize(DEFAULT_RATIO_QUANT, rounding=ROUND_HALF_UP)


def compute_price_to_earnings(price: Decimal, eps: Decimal) -> Decimal:
    """Compute P/E multiple; requires positive price and strictly positive EPS."""
    px = require_finite_decimal(price, name="price")
    earnings = require_finite_decimal(eps, name="eps")
    if px <= Decimal("0"):
        raise QuantError(f"price_to_earnings: price must be > 0 ({px})")
    if earnings <= Decimal("0"):
        raise QuantError(f"price_to_earnings: eps must be > 0 ({earnings})")
    return compute_ratio(px, earnings, name="price_to_earnings")


def compute_yoy_growth(
    current_value: Decimal,
    prior_value: Decimal,
    *,
    as_percent: bool = True,
) -> Decimal:
    """Compute period-over-period growth (current - prior) / abs(prior)."""
    curr = require_finite_decimal(current_value, name="current_value")
    prev = require_finite_decimal(prior_value, name="prior_value")
    if prev == Decimal("0"):
        raise QuantError("yoy_growth: prior_value cannot be zero")
    raw = (curr - prev) / abs(prev)
    if as_percent:
        raw = raw * Decimal("100")
    return raw.quantize(DEFAULT_RATIO_QUANT, rounding=ROUND_HALF_UP)


def build_calculation_claim(
    *,
    claim_id: str,
    entity_id: str,
    proposition: str,
    value: Decimal,
    unit: str,
    formula_version: str,
    operand_ids: Sequence[str],
    period: str | None = None,
    basis: str | None = None,
) -> ClaimRecord:
    """Construct a validated ClaimRecord of type 'calculation' with explicit operands."""
    finite_val = require_finite_decimal(value, name=f"claim[{claim_id}].value")
    if not operand_ids:
        raise QuantError(f"Calculation claim '{claim_id}' requires at least one operand_id")
    return ClaimRecord(
        claim_id=claim_id,
        entity_id=entity_id,
        claim_type="calculation",
        proposition=proposition,
        value=finite_val,
        unit=unit,
        period=period,
        basis=basis,
        support_status="verified",
        formula_version=formula_version,
        operand_ids=list(operand_ids),
    )
