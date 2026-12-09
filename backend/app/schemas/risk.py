"""Paper portfolio, position, stress test, and risk state schemas (§9, §11)."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator

from backend.app.schemas.common import (
    FiniteDecimal,
    Identifier,
    NonEmptyStr,
    Sha256Hex,
    StrictModel,
    UtcDatetime,
)

RiskState = Literal["normal", "risk_off_drawdown_latch", "cash_only", "vetoed"]
DataMode = Literal["real", "fixture"]
ModelMode = Literal["live", "mock"]


class Position(StrictModel):
    """Integer-share paper equity holding valued in integer paise."""

    portfolio_id: Identifier
    company_id: Identifier
    quantity: int = Field(ge=0)
    price_paise: int = Field(gt=0)
    price_evidence_id: Identifier
    sector: NonEmptyStr
    market_value_paise: int = Field(ge=0)

    @model_validator(mode="after")
    def _validate_market_value(self) -> Position:
        expected = self.quantity * self.price_paise
        if self.market_value_paise != expected:
            raise ValueError(
                f"market_value_paise ({self.market_value_paise}) != "
                f"quantity * price_paise ({expected})"
            )
        return self


class StressScenarioResult(StrictModel):
    """Single deterministic stress scenario outcome."""

    scenario_name: NonEmptyStr
    shock_pct: FiniteDecimal
    loss_paise: int = Field(ge=0)
    loss_pct_of_nav: FiniteDecimal
    post_shock_nav_paise: int = Field(ge=0)
    breached: bool

    @model_validator(mode="after")
    def _validate_stress_bounds(self) -> StressScenarioResult:
        if not (Decimal("-1") <= self.shock_pct < Decimal("0")):
            raise ValueError(f"shock_pct ({self.shock_pct}) must be in [-1, 0)")
        if not (Decimal("0") <= self.loss_pct_of_nav <= Decimal("1")):
            raise ValueError(
                f"loss_pct_of_nav ({self.loss_pct_of_nav}) must be in [0, 1]"
            )
        return self


class StressResult(StrictModel):
    """Aggregate stress test evaluation against the 8% worst-case NAV budget."""

    budget_max_loss_pct: FiniteDecimal
    worst_loss_paise: int = Field(ge=0)
    worst_loss_pct: FiniteDecimal
    within_budget: bool
    scenarios: list[StressScenarioResult] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_worst_loss(self) -> StressResult:
        if not (Decimal("0") < self.budget_max_loss_pct <= Decimal("1")):
            raise ValueError("budget_max_loss_pct must be in (0, 1]")
        if not (Decimal("0") <= self.worst_loss_pct <= Decimal("1")):
            raise ValueError("worst_loss_pct must be in [0, 1]")
        return self


class PortfolioSnapshot(StrictModel):
    """Immutable paper portfolio valuation snapshot in integer paise."""

    portfolio_id: Identifier
    run_id: Identifier
    prior_portfolio_id: Identifier | None = None
    cash_paise: int = Field(ge=0)
    nav_paise: int = Field(ge=0)
    peak_paise: int = Field(ge=0)
    drawdown: FiniteDecimal
    risk_state: RiskState
    fees_paise: int = Field(ge=0)
    policy_hash: Sha256Hex
    positions_hash: Sha256Hex
    positions: list[Position] = Field(default_factory=list)
    stress: StressResult
    breaches: list[NonEmptyStr] = Field(default_factory=list)
    valuation_at: UtcDatetime
    data_mode: DataMode

    @model_validator(mode="after")
    def _validate_nav_and_peak(self) -> PortfolioSnapshot:
        if not (Decimal("0") <= self.drawdown <= Decimal("1")):
            raise ValueError(f"drawdown ({self.drawdown}) must be in [0, 1]")
        positions_total = sum(pos.market_value_paise for pos in self.positions)
        expected_nav = self.cash_paise + positions_total
        if self.nav_paise != expected_nav:
            raise ValueError(
                f"nav_paise ({self.nav_paise}) != cash_paise + positions ({expected_nav})"
            )
        if self.peak_paise < self.nav_paise:
            raise ValueError(
                f"peak_paise ({self.peak_paise}) cannot be less than nav_paise ({self.nav_paise})"
            )
        return self
