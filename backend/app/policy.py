"""Institutional quant and paper risk policy v1 (server-locked, immutable)."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.schemas.common import FiniteDecimal, NonEmptyStr, canonical_sha256


class InstitutionalPolicy(BaseModel):
    """Frozen institutional policy v1; cannot be mutated or overridden by agents."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_version: NonEmptyStr = "v1"
    starting_nav_paise: int = Field(default=10_000_000, gt=0)
    max_position_weight: FiniteDecimal = Decimal("0.20")
    max_sector_weight: FiniteDecimal = Decimal("0.35")
    min_cash_weight: FiniteDecimal = Decimal("0.20")
    target_position_weight: FiniteDecimal = Decimal("0.15")
    min_eligibility_probability: FiniteDecimal = Decimal("0.55")
    fee_bps: int = Field(default=10, ge=0, le=1000)
    drawdown_latch_threshold: FiniteDecimal = Decimal("0.10")
    risk_off_max_equity_weight: FiniteDecimal = Decimal("0.40")
    stress_budget_max_loss: FiniteDecimal = Decimal("0.08")
    stress_broad_equity_shock: FiniteDecimal = Decimal("-0.10")
    stress_sector_shock: FiniteDecimal = Decimal("-0.20")
    stress_largest_holding_shock: FiniteDecimal = Decimal("-0.30")
    forecast_horizon_sessions: int = Field(default=20, gt=0)
    min_forecast_blocks: int = Field(default=12, ge=1)
    min_aligned_closes: int = Field(default=241, ge=2)
    max_trailing_years: int = Field(default=5, ge=1)
    laplace_alpha: int = Field(default=1, ge=0)
    laplace_beta: int = Field(default=2, ge=1)
    allow_agent_policy_edit: bool = False

    @model_validator(mode="after")
    def _validate_policy_invariants(self) -> InstitutionalPolicy:
        if self.allow_agent_policy_edit:
            raise ValueError("Agents are never permitted to edit institutional policy")

        unit_weights = (
            ("max_position_weight", self.max_position_weight),
            ("max_sector_weight", self.max_sector_weight),
            ("min_cash_weight", self.min_cash_weight),
            ("target_position_weight", self.target_position_weight),
            ("min_eligibility_probability", self.min_eligibility_probability),
            ("drawdown_latch_threshold", self.drawdown_latch_threshold),
            ("risk_off_max_equity_weight", self.risk_off_max_equity_weight),
            ("stress_budget_max_loss", self.stress_budget_max_loss),
        )
        for name, val in unit_weights:
            if not (Decimal("0") < val <= Decimal("1")):
                raise ValueError(f"{name} ({val}) must be in (0, 1]")

        if self.target_position_weight > self.max_position_weight:
            raise ValueError(
                "target_position_weight cannot exceed max_position_weight"
            )
        if self.max_position_weight > self.max_sector_weight:
            raise ValueError(
                "max_position_weight cannot exceed max_sector_weight"
            )
        if self.min_cash_weight >= Decimal("1"):
            raise ValueError("min_cash_weight must be < 1")

        shocks = (
            ("stress_broad_equity_shock", self.stress_broad_equity_shock),
            ("stress_sector_shock", self.stress_sector_shock),
            ("stress_largest_holding_shock", self.stress_largest_holding_shock),
        )
        for name, shock in shocks:
            if not (Decimal("-1") <= shock < Decimal("0")):
                raise ValueError(f"{name} ({shock}) must be in [-1, 0)")

        expected_closes = self.min_forecast_blocks * self.forecast_horizon_sessions + 1
        if self.min_aligned_closes != expected_closes:
            raise ValueError(
                f"min_aligned_closes ({self.min_aligned_closes}) must equal "
                f"min_forecast_blocks * forecast_horizon_sessions + 1 ({expected_closes})"
            )

        return self

    @property
    def policy_hash(self) -> str:
        """Return canonical SHA-256 hash of all policy fields."""
        return canonical_sha256(self.model_dump(mode="python"))


DEFAULT_POLICY = InstitutionalPolicy()


def get_policy() -> InstitutionalPolicy:
    """Return the locked v1 institutional policy singleton."""
    return DEFAULT_POLICY
