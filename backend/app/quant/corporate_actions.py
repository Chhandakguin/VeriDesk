"""Deterministic backward corporate-action adjustment for NSE unadjusted EOD closes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Sequence

from backend.app.quant.returns import QuantError

CORPORATE_ACTION_METHOD_VERSION = "nse-ca-backward-v1"


class AmbiguousCorporateActionError(QuantError):
    """Raised when a corporate action factor cannot be deterministically applied."""


@dataclass(frozen=True)
class CorporateActionEvent:
    """Normalized NSE corporate action event."""

    symbol: str
    ex_date: date
    action_type: str
    purpose: str
    adjustment_factor: Decimal


@dataclass(frozen=True)
class AdjustedPricePoint:
    """Price point preserving both unadjusted close (valuation) and split-adjusted close (returns)."""

    session_date: date
    unadjusted_close: Decimal
    adjusted_close: Decimal
    cumulative_factor: Decimal


def parse_corporate_action_events(symbol: str, raw_actions: Sequence[dict]) -> list[CorporateActionEvent]:
    """Parse NSE MCP get_corporate_actions records into typed CorporateActionEvent items."""
    events: list[CorporateActionEvent] = []
    for item in raw_actions:
        ex_raw = str(item.get("exDate") or "").strip()
        action_type = str(item.get("actionType") or "").strip().upper()
        purpose = str(item.get("purpose") or "").strip()
        factor_raw = item.get("adjustmentFactor")
        if not ex_raw or not action_type:
            raise AmbiguousCorporateActionError("Corporate action missing exDate or actionType")
        try:
            ex_dt = date.fromisoformat(ex_raw)
            factor = Decimal(str(factor_raw))
        except (ValueError, InvalidOperation) as exc:
            raise AmbiguousCorporateActionError(f"Invalid corporate action date/factor: {item}") from exc
        if not factor.is_finite() or factor <= 0:
            raise AmbiguousCorporateActionError(f"Non-positive corporate action factor: {factor}")
        if action_type in ("SPLIT", "BONUS") and factor == Decimal("1"):
            # Split/bonus with factor 1.0 indicates missing ratio metadata unless explicitly no-op
            if any(tok in purpose.upper() for tok in ("SPLIT", "BONUS", "FV", "SUB-DIV")):
                raise AmbiguousCorporateActionError(f"Ambiguous split/bonus factor=1.0 for '{purpose}'")
        if action_type not in ("DIVIDEND", "SPLIT", "BONUS", "AGM", "EGM", "INTEREST"):
            if factor != Decimal("1"):
                raise AmbiguousCorporateActionError(f"Unsupported price-affecting actionType '{action_type}'")
        events.append(
            CorporateActionEvent(
                symbol=symbol.upper(),
                ex_date=ex_dt,
                action_type=action_type,
                purpose=purpose,
                adjustment_factor=factor,
            )
        )
    return sorted(events, key=lambda e: e.ex_date)


def apply_backward_adjustments(
    closes_by_date: Sequence[tuple[date, Decimal]],
    events: Sequence[CorporateActionEvent],
) -> list[AdjustedPricePoint]:
    """Apply deterministic backward split/bonus adjustments (prices strictly prior to ex_date)."""
    split_bonus = [e for e in events if e.action_type in ("SPLIT", "BONUS") and e.adjustment_factor != Decimal("1")]
    out: list[AdjustedPricePoint] = []
    for session_dt, raw_close in sorted(closes_by_date, key=lambda x: x[0]):
        if not raw_close.is_finite() or raw_close <= 0:
            raise QuantError(f"Invalid close {raw_close} on {session_dt}")
        cum_factor = Decimal("1")
        for ev in split_bonus:
            if session_dt < ev.ex_date:
                cum_factor *= ev.adjustment_factor
        adj_close = (raw_close * cum_factor).quantize(Decimal("0.0001"))
        out.append(
            AdjustedPricePoint(
                session_date=session_dt,
                unadjusted_close=raw_close,
                adjusted_close=adj_close,
                cumulative_factor=cum_factor,
            )
        )
    return out
