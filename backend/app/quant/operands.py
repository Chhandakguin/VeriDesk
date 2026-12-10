"""Typed financial operand identification, compatibility validation, and ratio selection."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
from typing import Literal, Sequence

from backend.app.quant.ratios import (
    build_calculation_claim,
    compute_debt_to_equity,
    compute_ebitda_margin,
    compute_price_to_earnings,
    compute_return_on_equity,
)
from backend.app.quant.returns import QuantError
from backend.app.schemas.evidence import ClaimRecord

CALCULATION_METHOD_VERSION = "ratios_v2"

MetricKind = Literal[
    "revenue",
    "ebitda",
    "ebitda_margin",
    "pat",
    "eps",
    "share_count",
    "total_debt",
    "total_equity",
    "debt_to_equity",
    "roe",
    "pe_ratio",
]

UnitCategory = Literal["monetary", "percent", "ratio", "per_share", "share_count"]


@dataclass(frozen=True)
class ParsedUnit:
    """Normalized unit classification, currency, and exact Decimal scale factor."""

    category: UnitCategory
    currency: str | None
    scale: Decimal


@dataclass(frozen=True)
class TypedOperand:
    """Validated numeric claim operand with explicit metric and accounting metadata."""

    claim: ClaimRecord
    metric: MetricKind
    value: Decimal
    unit_category: UnitCategory
    currency: str | None
    scale: Decimal
    period: str
    basis: str

    @property
    def scaled_value(self) -> Decimal:
        """Return value normalized to the base unit of its category/currency."""
        return self.value * self.scale


@dataclass(frozen=True)
class FinancialRatioSelection:
    """Deterministic calculation claims, retained reported ratios, and withheld items."""

    calculation_claims: list[ClaimRecord]
    reported_ratios: dict[str, str]
    withheld_calculations: list[str]


_UNIT_TABLE: dict[str, ParsedUnit] = {
    "INR_CRORE": ParsedUnit("monetary", "INR", Decimal("10000000")),
    "INR_LAKH": ParsedUnit("monetary", "INR", Decimal("100000")),
    "INR_MILLION": ParsedUnit("monetary", "INR", Decimal("1000000")),
    "INR": ParsedUnit("monetary", "INR", Decimal("1")),
    "USD_BILLION": ParsedUnit("monetary", "USD", Decimal("1000000000")),
    "USD_MILLION": ParsedUnit("monetary", "USD", Decimal("1000000")),
    "USD": ParsedUnit("monetary", "USD", Decimal("1")),
    "PERCENT": ParsedUnit("percent", None, Decimal("1")),
    "PCT": ParsedUnit("percent", None, Decimal("1")),
    "%": ParsedUnit("percent", None, Decimal("1")),
    "RATIO": ParsedUnit("ratio", None, Decimal("1")),
    "MULTIPLE": ParsedUnit("ratio", None, Decimal("1")),
    "X": ParsedUnit("ratio", None, Decimal("1")),
    "TIMES": ParsedUnit("ratio", None, Decimal("1")),
    "INR_PER_SHARE": ParsedUnit("per_share", "INR", Decimal("1")),
    "INR/SHARE": ParsedUnit("per_share", "INR", Decimal("1")),
    "PER_SHARE": ParsedUnit("per_share", "INR", Decimal("1")),
    "USD_PER_SHARE": ParsedUnit("per_share", "USD", Decimal("1")),
    "USD/SHARE": ParsedUnit("per_share", "USD", Decimal("1")),
    "SHARES": ParsedUnit("share_count", None, Decimal("1")),
    "COUNT": ParsedUnit("share_count", None, Decimal("1")),
    "CRORE_SHARES": ParsedUnit("share_count", None, Decimal("10000000")),
    "SHARES_CRORE": ParsedUnit("share_count", None, Decimal("10000000")),
    "LAKH_SHARES": ParsedUnit("share_count", None, Decimal("100000")),
    "SHARES_LAKH": ParsedUnit("share_count", None, Decimal("100000")),
    "MILLION_SHARES": ParsedUnit("share_count", None, Decimal("1000000")),
    "SHARES_MILLION": ParsedUnit("share_count", None, Decimal("1000000")),
}

_NON_MONETARY_RE = re.compile(
    r"\b(margin|ratio|percent|percentage|growth|yoy|multiple|per\s+share|eps|roe|d/e)\b|%"
)
_EBITDA_MARGIN_RE = re.compile(r"\bebitda\s+margin\b")
_DEBT_TO_EQUITY_RE = re.compile(r"\b(debt[\s-]+to[\s-]+equity|debt[\s/]+equity|d/e)\b")
_ROE_RE = re.compile(r"\b(return\s+on\s+equity|roe)\b")
_PE_RE = re.compile(r"\b(price[\s-]+to[\s-]+earnings|p/e\s+ratio|pe\s+ratio|p/e)\b")
_EPS_RE = re.compile(r"\b(earnings\s+per\s+share|diluted\s+eps|basic\s+eps|eps)\b")
_SHARE_COUNT_RE = re.compile(
    r"\b(weighted\s+average\s+shares|diluted\s+shares|basic\s+shares|shares\s+outstanding|share\s+count|number\s+of\s+shares)\b"
)
_REVENUE_RE = re.compile(
    r"\b(revenue\s+from\s+operations|total\s+revenue|operating\s+revenue|net\s+revenue|revenue|net\s+sales|sales)\b"
)
_EBITDA_RE = re.compile(r"\bebitda\b")
_PAT_RE = re.compile(r"\b(profit\s+after\s+tax|net\s+profit|net\s+income|pat)\b")
_DEBT_RE = re.compile(r"\b(total\s+debt|gross\s+debt|total\s+borrowings|borrowings|debt)\b")
_NET_CASH_RE = re.compile(r"\bnet\s+cash\b")
_EQUITY_RE = re.compile(
    r"\b(total\s+equity|shareholders'?\s+equity|stockholders'?\s+equity|net\s+worth|equity)\b"
)
_GROWTH_RE = re.compile(r"\b(growth|yoy|margin)\b")


def parse_unit(unit: str | None) -> ParsedUnit | None:
    """Parse a claim unit string into a normalized ParsedUnit, or None if unknown."""
    if not unit:
        return None
    normalized = re.sub(r"\s+", "_", unit.strip().upper())
    return _UNIT_TABLE.get(normalized)


def _to_finite_decimal(raw: object) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        dec = raw if isinstance(raw, Decimal) else Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not dec.is_finite():
        return None
    return dec


def identify_operand(claim: ClaimRecord, *, company_id: str) -> TypedOperand | None:
    """Identify a verified filing claim as a typed financial operand, or return None."""
    if claim.entity_id != company_id:
        return None
    if claim.claim_type != "filing_fact" or claim.support_status != "verified":
        return None
    dec_val = _to_finite_decimal(claim.value)
    if dec_val is None:
        return None
    parsed_unit = parse_unit(claim.unit)
    if parsed_unit is None:
        return None

    prop = claim.proposition.lower()
    period = (claim.period or "").strip().upper()
    basis = (claim.basis or "").strip().lower()
    metric: MetricKind | None = None
    unit_category = parsed_unit.category

    if _EBITDA_MARGIN_RE.search(prop) and parsed_unit.category in ("percent", "ratio"):
        metric = "ebitda_margin"
    elif _DEBT_TO_EQUITY_RE.search(prop) and parsed_unit.category in ("ratio", "percent"):
        metric = "debt_to_equity"
    elif _ROE_RE.search(prop) and parsed_unit.category in ("percent", "ratio"):
        metric = "roe"
    elif _PE_RE.search(prop) and parsed_unit.category == "ratio":
        metric = "pe_ratio"
    elif _EPS_RE.search(prop) and not _GROWTH_RE.search(prop):
        if parsed_unit.category == "per_share" or (
            parsed_unit.category == "monetary" and parsed_unit.scale == Decimal("1")
        ):
            metric = "eps"
            unit_category = "per_share"
    elif _SHARE_COUNT_RE.search(prop) and parsed_unit.category == "share_count":
        metric = "share_count"
    elif parsed_unit.category == "monetary" and not _NON_MONETARY_RE.search(prop):
        if _REVENUE_RE.search(prop):
            metric = "revenue"
        elif _EBITDA_RE.search(prop):
            metric = "ebitda"
        elif _PAT_RE.search(prop):
            metric = "pat"
        elif _DEBT_RE.search(prop) and not _NET_CASH_RE.search(prop):
            metric = "total_debt"
        elif _EQUITY_RE.search(prop):
            metric = "total_equity"

    if metric is None:
        return None

    return TypedOperand(
        claim=claim,
        metric=metric,
        value=dec_val,
        unit_category=unit_category,
        currency=parsed_unit.currency,
        scale=parsed_unit.scale,
        period=period,
        basis=basis,
    )


def _are_compatible_operands(
    left: TypedOperand,
    right: TypedOperand,
    *,
    require_same_currency: bool = True,
) -> bool:
    """Validate distinct claim identity, fiscal period, accounting basis, and currency."""
    if left.claim.claim_id == right.claim.claim_id:
        return False
    if not left.period or not right.period or left.period != right.period:
        return False
    if not left.basis or not right.basis or left.basis != right.basis:
        return False
    if require_same_currency:
        if not left.currency or not right.currency or left.currency != right.currency:
            return False
    return True


def _select_compatible_pair(
    operands: Sequence[TypedOperand],
    numerator_metric: MetricKind,
    denominator_metric: MetricKind,
    *,
    require_same_currency: bool = True,
) -> tuple[TypedOperand, TypedOperand] | None:
    """Select the first compatible (numerator, denominator) pair with distinct claim_ids."""
    nums = [op for op in operands if op.metric == numerator_metric]
    dens = [op for op in operands if op.metric == denominator_metric]
    for num in nums:
        for den in dens:
            if _are_compatible_operands(
                num, den, require_same_currency=require_same_currency
            ):
                return num, den
    return None


def select_and_compute_ratios(
    *,
    admitted_claims: Sequence[ClaimRecord],
    company_id: str,
    latest_close_inr: Decimal,
    price_currency: str = "INR",
    id_factory: callable | None = None,
) -> FinancialRatioSelection:
    """Identify typed operands, compute valid ratios, retain reported ratios, and withhold invalid ones."""
    operands = [
        op
        for claim in admitted_claims
        if (op := identify_operand(claim, company_id=company_id)) is not None
    ]

    reported_ratios: dict[str, str] = {}
    for metric in ("ebitda_margin", "debt_to_equity", "roe", "pe_ratio"):
        match = next((op for op in operands if op.metric == metric), None)
        if match is not None:
            reported_ratios[metric] = match.claim.claim_id

    calc_claims: list[ClaimRecord] = []
    withheld: list[str] = []

    def _next_id() -> str:
        if id_factory is not None:
            return str(id_factory())
        return f"calc_{company_id}_{len(calc_claims) + 1}"

    # 1. EBITDA margin
    ebitda_pair = _select_compatible_pair(operands, "ebitda", "revenue")
    if ebitda_pair is not None:
        ebitda_op, rev_op = ebitda_pair
        try:
            val = compute_ebitda_margin(ebitda_op.scaled_value, rev_op.scaled_value)
            calc_claims.append(
                build_calculation_claim(
                    claim_id=_next_id(),
                    entity_id=company_id,
                    proposition=f"Computed EBITDA margin for {company_id}",
                    value=val,
                    unit="PERCENT",
                    period=rev_op.period,
                    basis=rev_op.basis,
                    formula_version="ebitda_margin_v2",
                    operand_ids=[ebitda_op.claim.claim_id, rev_op.claim.claim_id],
                )
            )
        except QuantError:
            withheld.append("ebitda_margin")
    else:
        withheld.append("ebitda_margin")

    # 2. Debt-to-equity ratio
    de_pair = _select_compatible_pair(operands, "total_debt", "total_equity")
    if de_pair is not None:
        debt_op, equity_op = de_pair
        try:
            val = compute_debt_to_equity(debt_op.scaled_value, equity_op.scaled_value)
            calc_claims.append(
                build_calculation_claim(
                    claim_id=_next_id(),
                    entity_id=company_id,
                    proposition=f"Computed debt-to-equity ratio for {company_id}",
                    value=val,
                    unit="RATIO",
                    period=debt_op.period,
                    basis=debt_op.basis,
                    formula_version="debt_to_equity_v2",
                    operand_ids=[debt_op.claim.claim_id, equity_op.claim.claim_id],
                )
            )
        except QuantError:
            withheld.append("debt_to_equity")
    else:
        withheld.append("debt_to_equity")

    # 3. Return on equity (ROE)
    roe_pair = _select_compatible_pair(operands, "pat", "total_equity")
    if roe_pair is not None:
        pat_op, equity_op = roe_pair
        try:
            val = compute_return_on_equity(pat_op.scaled_value, equity_op.scaled_value)
            calc_claims.append(
                build_calculation_claim(
                    claim_id=_next_id(),
                    entity_id=company_id,
                    proposition=f"Computed return on equity for {company_id}",
                    value=val,
                    unit="PERCENT",
                    period=pat_op.period,
                    basis=pat_op.basis,
                    formula_version="roe_v2",
                    operand_ids=[pat_op.claim.claim_id, equity_op.claim.claim_id],
                )
            )
        except QuantError:
            withheld.append("roe")
    else:
        withheld.append("roe")

    # 4. Price-to-earnings (P/E): requires explicit EPS or (PAT + share_count)
    eps_op = next(
        (
            op
            for op in operands
            if op.metric == "eps"
            and op.currency == price_currency
            and op.value > Decimal("0")
        ),
        None,
    )
    if eps_op is not None:
        try:
            pe_val = compute_price_to_earnings(latest_close_inr, eps_op.scaled_value)
            calc_claims.append(
                build_calculation_claim(
                    claim_id=_next_id(),
                    entity_id=company_id,
                    proposition=f"Computed price-to-earnings ratio at reference close for {company_id}",
                    value=pe_val,
                    unit="MULTIPLE",
                    period=eps_op.period or None,
                    basis="split_adjusted_price",
                    formula_version="pe_eps_v2",
                    operand_ids=[eps_op.claim.claim_id],
                )
            )
        except QuantError:
            withheld.append("pe_ratio")
    else:
        pat_shares_pair = _select_compatible_pair(
            operands, "pat", "share_count", require_same_currency=False
        )
        if (
            pat_shares_pair is not None
            and pat_shares_pair[0].currency == price_currency
            and pat_shares_pair[0].scaled_value > Decimal("0")
            and pat_shares_pair[1].scaled_value > Decimal("0")
        ):
            pat_op, shares_op = pat_shares_pair
            try:
                derived_eps = pat_op.scaled_value / shares_op.scaled_value
                pe_val = compute_price_to_earnings(latest_close_inr, derived_eps)
                calc_claims.append(
                    build_calculation_claim(
                        claim_id=_next_id(),
                        entity_id=company_id,
                        proposition=f"Computed price-to-earnings ratio from PAT and shares at reference close for {company_id}",
                        value=pe_val,
                        unit="MULTIPLE",
                        period=pat_op.period,
                        basis="split_adjusted_price",
                        formula_version="pe_from_pat_shares_v2",
                        operand_ids=[pat_op.claim.claim_id, shares_op.claim.claim_id],
                    )
                )
            except QuantError:
                withheld.append("pe_ratio")
        else:
            withheld.append("pe_ratio")

    return FinancialRatioSelection(
        calculation_claims=calc_claims,
        reported_ratios=reported_ratios,
        withheld_calculations=withheld,
    )
