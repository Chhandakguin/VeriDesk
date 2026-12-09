"""Shared Pydantic v2 base types, validators, and canonical hashing helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import math
import re
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
URL_SCHEME_PATTERN = re.compile(r"(?:https?|ftp|file)://", re.IGNORECASE)


def validate_identifier(value: str) -> str:
    """Validate an opaque server/domain identifier without whitespace or path chars."""
    if not ID_PATTERN.fullmatch(value):
        raise ValueError(
            f"Invalid identifier '{value}': must match {ID_PATTERN.pattern}"
        )
    return value


def validate_non_empty(value: str) -> str:
    """Reject empty or whitespace-only strings."""
    if not value.strip():
        raise ValueError("String value must not be empty or whitespace-only")
    return value


def validate_no_urls(value: str) -> str:
    """Reject arbitrary URLs inside model-facing or model-generated text fields."""
    if URL_SCHEME_PATTERN.search(value):
        raise ValueError("Arbitrary URLs are not permitted in this field")
    return value


def validate_finite_float(value: float) -> float:
    """Reject NaN and +/-Infinity for float values."""
    if not math.isfinite(value):
        raise ValueError("Float value must be finite (NaN/Inf rejected)")
    return value


def validate_finite_decimal(value: Decimal) -> Decimal:
    """Reject NaN, sNaN, and +/-Infinity for Decimal values."""
    if not value.is_finite():
        raise ValueError("Decimal value must be finite (NaN/Inf rejected)")
    return value


def validate_utc_datetime(value: datetime) -> datetime:
    """Require timezone-aware datetimes and normalize to UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Datetime must be timezone-aware (UTC ISO-8601)")
    return value.astimezone(timezone.utc)


def _normalize_for_hash(obj: Any) -> Any:
    """Normalize nested values deterministically for canonical SHA-256 hashing."""
    if isinstance(obj, Decimal):
        if not obj.is_finite():
            raise ValueError("Cannot hash non-finite Decimal")
        return format(obj.normalize(), "f")
    if isinstance(obj, BaseModel):
        return _normalize_for_hash(obj.model_dump(mode="python"))
    if isinstance(obj, dict):
        return {str(k): _normalize_for_hash(obj[k]) for k in sorted(obj.keys())}
    if isinstance(obj, (list, tuple)):
        return [_normalize_for_hash(item) for item in obj]
    return obj


def canonical_sha256(payload: Any) -> str:
    """Compute canonical SHA-256 hex digest over sorted keys and normalized typed values."""
    normalized = _normalize_for_hash(payload)
    encoded = json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


Identifier = Annotated[str, AfterValidator(validate_identifier)]
NonEmptyStr = Annotated[str, AfterValidator(validate_non_empty)]
NoUrlStr = Annotated[str, AfterValidator(validate_non_empty), AfterValidator(validate_no_urls)]
FiniteFloat = Annotated[float, AfterValidator(validate_finite_float)]
FiniteDecimal = Annotated[Decimal, AfterValidator(validate_finite_decimal)]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
UtcDatetime = Annotated[datetime, AfterValidator(validate_utc_datetime)]


class StrictModel(BaseModel):
    """Base schema rejecting unknown fields and validating assignments."""

    model_config = ConfigDict(extra="forbid")
