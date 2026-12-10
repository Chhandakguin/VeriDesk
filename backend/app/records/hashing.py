"""Deterministic canonical SHA-256 semantic hashing helpers."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timezone
from typing import Any

from pydantic import BaseModel

from backend.app.schemas.common import canonical_sha256
from backend.app.schemas.risk import Position

DEFAULT_VOLATILE_KEYS: frozenset[str] = frozenset(
    {
        "checked_at",
        "committed_at",
        "completed_at",
        "created_at",
        "observed_at",
        "resolved_at",
        "retrieved_at",
        "timestamp",
        "valuation_at",
    }
)


def _strip_volatile_and_normalize(
    obj: Any,
    exclude_keys: frozenset[str],
) -> Any:
    """Recursively normalize values and strip volatile timestamp fields."""
    if isinstance(obj, BaseModel):
        return _strip_volatile_and_normalize(
            obj.model_dump(mode="python"),
            exclude_keys,
        )
    if isinstance(obj, dict):
        return {
            str(key): _strip_volatile_and_normalize(obj[key], exclude_keys)
            for key in sorted(obj.keys(), key=str)
            if str(key) not in exclude_keys
        }
    if isinstance(obj, (set, frozenset)):
        normalized_items = [
            _strip_volatile_and_normalize(item, exclude_keys) for item in obj
        ]
        return sorted(normalized_items, key=repr)
    if isinstance(obj, (list, tuple)):
        return [_strip_volatile_and_normalize(item, exclude_keys) for item in obj]
    if isinstance(obj, datetime):
        dt = obj.astimezone(timezone.utc) if obj.tzinfo else obj.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    if isinstance(obj, date):
        return obj.isoformat()
    return obj


def canonical_hash(
    payload: Any,
    *,
    exclude_keys: frozenset[str] = DEFAULT_VOLATILE_KEYS,
) -> str:
    """Compute canonical SHA-256 hex digest excluding volatile timestamps."""
    normalized = _strip_volatile_and_normalize(payload, exclude_keys)
    return canonical_sha256(normalized)


def hash_snapshot(
    claim_ids: Iterable[str],
    price_ids: Iterable[str],
    extra: dict[str, Any] | None = None,
) -> str:
    """Compute deterministic snapshot hash over sorted unique claim and price IDs."""
    payload: dict[str, Any] = {
        "claim_ids": sorted(set(claim_ids)),
        "price_ids": sorted(set(price_ids)),
    }
    if extra is not None:
        payload["extra"] = extra
    return canonical_hash(payload)


def hash_features(features: dict[str, Any]) -> str:
    """Compute deterministic semantic hash over normalized feature values."""
    return canonical_hash(features)


def hash_portfolio_inputs(
    company_ids: Iterable[str],
    policy_hash: str,
    prior_portfolio_id: str | None = None,
    cash_paise: int | None = None,
) -> str:
    """Compute deterministic hash over portfolio construction inputs."""
    payload = {
        "cash_paise": cash_paise,
        "company_ids": sorted(set(company_ids)),
        "policy_hash": policy_hash,
        "prior_portfolio_id": prior_portfolio_id,
    }
    return canonical_hash(payload)


def hash_positions(positions: Iterable[Position]) -> str:
    """Compute deterministic hash over sorted paper positions."""
    sorted_positions = sorted(positions, key=lambda pos: pos.company_id)
    normalized = [
        {
            "company_id": pos.company_id,
            "market_value_paise": pos.market_value_paise,
            "price_evidence_id": pos.price_evidence_id,
            "price_paise": pos.price_paise,
            "quantity": pos.quantity,
            "sector": pos.sector,
        }
        for pos in sorted_positions
    ]
    return canonical_hash(normalized)


def hash_shock_payload(
    permitted_payload: str,
    source_hint: str | None = None,
) -> str:
    """Compute deterministic hash over normalized shock text and optional source hint."""
    payload = {
        "permitted_payload": permitted_payload.strip(),
        "source_hint": source_hint.strip() if source_hint is not None else None,
    }
    return canonical_hash(payload)


def semantic_forecast(forecast: Any) -> dict[str, Any] | None:
    """Numerical event contract, excluding per-run identity and prose references."""
    if forecast is None:
        return None
    return forecast.model_dump(mode="json", exclude={"forecast_id", "run_id", "committed_at", "rationale_ids"})


def semantic_portfolio(portfolio: Any) -> dict[str, Any] | None:
    """Actual numerical allocation/risk/stress, independent of version identifiers."""
    if portfolio is None:
        return None
    data = portfolio.model_dump(mode="json", exclude={"portfolio_id", "run_id", "prior_portfolio_id", "valuation_at"})
    for pos in data["positions"]:
        pos.pop("portfolio_id", None)
    return data
