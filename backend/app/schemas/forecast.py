"""Deterministic forecast commitment and resolution schemas (§9, §11)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator

from backend.app.schemas.common import (
    FiniteDecimal,
    Identifier,
    NonEmptyStr,
    StrictModel,
    UtcDatetime,
)

ForecastBasis = Literal[
    "split_adjusted_price_vs_benchmark",
    "split_adjusted_absolute_positive_price",
]
ForecastStatus = Literal["committed", "abstained", "resolved", "invalid"]


class Forecast(StrictModel):
    """Explicit 20-trading-session forecast candidate or abstention."""

    forecast_id: Identifier
    run_id: Identifier
    company_id: Identifier
    event: NonEmptyStr
    benchmark_id: Identifier | None = None
    basis: ForecastBasis
    reference_date: date
    start_date: date | None = None
    target_date: date | None = None
    committed_at: UtcDatetime | None = None
    p: FiniteDecimal | None = None
    k: int = Field(ge=0)
    n: int = Field(ge=0)
    method_version: NonEmptyStr
    sample_range: NonEmptyStr
    rationale_ids: list[Identifier] = Field(default_factory=list)
    status: ForecastStatus
    abstain_reason: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_forecast_contract(self) -> Forecast:
        if self.k > self.n:
            raise ValueError(f"Successes k ({self.k}) cannot exceed blocks n ({self.n})")

        if self.p is not None and not (Decimal("0") <= self.p <= Decimal("1")):
            raise ValueError(f"Probability p ({self.p}) must be in [0, 1]")

        if (
            self.basis == "split_adjusted_price_vs_benchmark"
            and self.status != "abstained"
            and self.benchmark_id is None
        ):
            raise ValueError(
                "benchmark_id is required for benchmark-relative forecast basis"
            )

        if self.status == "abstained":
            if self.p is not None:
                raise ValueError("Abstained forecast must have p=None")
            if self.abstain_reason is None:
                raise ValueError("Abstained forecast must provide abstain_reason")
        elif self.status in ("committed", "resolved"):
            if self.p is None:
                raise ValueError(f"{self.status} forecast must have a valid probability p")
            if self.abstain_reason is not None:
                raise ValueError(f"{self.status} forecast cannot set abstain_reason")
            if self.start_date is None or self.target_date is None:
                raise ValueError(
                    f"{self.status} forecast requires explicit start_date and target_date"
                )
            if not (self.reference_date <= self.start_date < self.target_date):
                raise ValueError(
                    "Dates must satisfy reference_date <= start_date < target_date"
                )

        return self


class ForecastResolution(StrictModel):
    """Append-only resolution record for a committed forecast."""

    forecast_id: Identifier
    resolved_at: UtcDatetime
    realized_return: FiniteDecimal
    benchmark_return: FiniteDecimal | None = None
    outcome: Literal[0, 1]
    evidence_ids: list[Identifier] = Field(min_length=1)
