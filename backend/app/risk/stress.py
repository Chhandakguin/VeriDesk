"""Deterministic paper portfolio stress testing (ARCHITECTURE.md §9)."""

from __future__ import annotations

from decimal import Decimal, ROUND_CEILING
from typing import Iterable

from pydantic import Field

from backend.app.policy import DEFAULT_POLICY, InstitutionalPolicy
from backend.app.schemas.common import FiniteDecimal, NonEmptyStr, StrictModel
from backend.app.schemas.risk import Position, StressResult, StressScenarioResult


class PostShockMetrics(StrictModel):
    """Post-shock NAV, weights, and cap breaches for a single stress scenario."""

    scenario_name: NonEmptyStr
    post_shock_nav_paise: int = Field(ge=0)
    post_shock_cash_weight: FiniteDecimal
    post_shock_position_weights: dict[str, FiniteDecimal] = Field(default_factory=dict)
    post_shock_sector_weights: dict[str, FiniteDecimal] = Field(default_factory=dict)
    cap_breaches: list[NonEmptyStr] = Field(default_factory=list)


def _ceil_paise(amount: Decimal) -> int:
    """Round a non-negative Decimal paise amount upward to an integer."""
    if amount <= Decimal("0"):
        return 0
    return int(amount.to_integral_value(rounding=ROUND_CEILING))


def _scenario_loss_paise(
    positions: list[Position],
    shock_pct: Decimal,
    nav_paise: int,
    *,
    sector_filter: str | None = None,
    largest_only: bool = False,
) -> int:
    """Compute conservative integer-paise loss for a stress shock."""
    if not positions or nav_paise <= 0:
        return 0

    magnitude = abs(shock_pct)
    if largest_only:
        largest_val = max(pos.market_value_paise for pos in positions)
        raw_loss = _ceil_paise(Decimal(largest_val) * magnitude)
    elif sector_filter is not None:
        sector_val = sum(
            pos.market_value_paise for pos in positions if pos.sector == sector_filter
        )
        raw_loss = _ceil_paise(Decimal(sector_val) * magnitude)
    else:
        equity_val = sum(pos.market_value_paise for pos in positions)
        raw_loss = _ceil_paise(Decimal(equity_val) * magnitude)

    return min(raw_loss, nav_paise)


def evaluate_stress(
    positions: Iterable[Position],
    nav_paise: int,
    policy: InstitutionalPolicy = DEFAULT_POLICY,
) -> StressResult:
    """Evaluate broad -10%, per-sector -20%, and largest-holding -30% stress scenarios."""
    pos_list = sorted(positions, key=lambda p: p.company_id)
    scenarios: list[StressScenarioResult] = []

    def _build_scenario(name: str, shock_pct: Decimal, loss_paise: int) -> StressScenarioResult:
        loss_pct = (
            Decimal(loss_paise) / Decimal(nav_paise)
            if nav_paise > 0
            else Decimal("0")
        )
        post_shock_nav = max(0, nav_paise - loss_paise)
        breached = loss_pct > policy.stress_budget_max_loss
        return StressScenarioResult(
            scenario_name=name,
            shock_pct=shock_pct,
            loss_paise=loss_paise,
            loss_pct_of_nav=loss_pct,
            post_shock_nav_paise=post_shock_nav,
            breached=breached,
        )

    broad_loss = _scenario_loss_paise(
        pos_list,
        policy.stress_broad_equity_shock,
        nav_paise,
    )
    scenarios.append(
        _build_scenario(
            "broad_equity_-10pct",
            policy.stress_broad_equity_shock,
            broad_loss,
        )
    )

    sectors = sorted({pos.sector for pos in pos_list})
    for sector in sectors:
        sector_loss = _scenario_loss_paise(
            pos_list,
            policy.stress_sector_shock,
            nav_paise,
            sector_filter=sector,
        )
        scenarios.append(
            _build_scenario(
                f"sector_{sector}_-20pct",
                policy.stress_sector_shock,
                sector_loss,
            )
        )

    largest_loss = _scenario_loss_paise(
        pos_list,
        policy.stress_largest_holding_shock,
        nav_paise,
        largest_only=True,
    )
    scenarios.append(
        _build_scenario(
            "largest_holding_-30pct",
            policy.stress_largest_holding_shock,
            largest_loss,
        )
    )

    worst_loss_paise = max(s.loss_paise for s in scenarios)
    worst_loss_pct = max(s.loss_pct_of_nav for s in scenarios)
    within_budget = worst_loss_pct <= policy.stress_budget_max_loss

    return StressResult(
        budget_max_loss_pct=policy.stress_budget_max_loss,
        worst_loss_paise=worst_loss_paise,
        worst_loss_pct=worst_loss_pct,
        within_budget=within_budget,
        scenarios=scenarios,
    )


def compute_post_shock_metrics(
    positions: Iterable[Position],
    cash_paise: int,
    nav_paise: int,
    policy: InstitutionalPolicy = DEFAULT_POLICY,
) -> list[PostShockMetrics]:
    """Compute post-shock weights and cap breaches for each stress scenario."""
    pos_list = sorted(positions, key=lambda p: p.company_id)
    results: list[PostShockMetrics] = []

    def _compute_for(
        name: str,
        shocked_values: dict[str, int],
    ) -> PostShockMetrics:
        post_nav = cash_paise + sum(shocked_values.values())
        if post_nav <= 0:
            return PostShockMetrics(
                scenario_name=name,
                post_shock_nav_paise=0,
                post_shock_cash_weight=Decimal("0"),
                post_shock_position_weights={},
                post_shock_sector_weights={},
                cap_breaches=["post_shock_nav_zero"],
            )

        pos_weights: dict[str, Decimal] = {}
        sector_totals: dict[str, int] = {}
        for pos in pos_list:
            val = shocked_values[pos.company_id]
            pos_weights[pos.company_id] = Decimal(val) / Decimal(post_nav)
            sector_totals[pos.sector] = sector_totals.get(pos.sector, 0) + val

        sector_weights = {
            sec: Decimal(val) / Decimal(post_nav)
            for sec, val in sorted(sector_totals.items())
        }
        cash_weight = Decimal(cash_paise) / Decimal(post_nav)

        breaches: list[str] = []
        for cid, w in pos_weights.items():
            if w > policy.max_position_weight:
                breaches.append(f"post_shock_max_position:{cid}")
        for sec, w in sector_weights.items():
            if w > policy.max_sector_weight:
                breaches.append(f"post_shock_max_sector:{sec}")
        if cash_weight < policy.min_cash_weight:
            breaches.append("post_shock_min_cash")

        return PostShockMetrics(
            scenario_name=name,
            post_shock_nav_paise=post_nav,
            post_shock_cash_weight=cash_weight,
            post_shock_position_weights=pos_weights,
            post_shock_sector_weights=sector_weights,
            cap_breaches=breaches,
        )

    broad_factor = Decimal("1") + policy.stress_broad_equity_shock
    results.append(
        _compute_for(
            "broad_equity_-10pct",
            {
                p.company_id: int(
                    (Decimal(p.market_value_paise) * broad_factor).to_integral_value(
                        rounding=ROUND_CEILING
                    )
                )
                for p in pos_list
            },
        )
    )

    sector_factor = Decimal("1") + policy.stress_sector_shock
    for sector in sorted({p.sector for p in pos_list}):
        results.append(
            _compute_for(
                f"sector_{sector}_-20pct",
                {
                    p.company_id: (
                        int(
                            (Decimal(p.market_value_paise) * sector_factor).to_integral_value(
                                rounding=ROUND_CEILING
                            )
                        )
                        if p.sector == sector
                        else p.market_value_paise
                    )
                    for p in pos_list
                },
            )
        )

    largest_cid = (
        max(pos_list, key=lambda p: (p.market_value_paise, p.company_id)).company_id
        if pos_list
        else None
    )
    largest_factor = Decimal("1") + policy.stress_largest_holding_shock
    results.append(
        _compute_for(
            "largest_holding_-30pct",
            {
                p.company_id: (
                    int(
                        (Decimal(p.market_value_paise) * largest_factor).to_integral_value(
                            rounding=ROUND_CEILING
                        )
                    )
                    if p.company_id == largest_cid
                    else p.market_value_paise
                )
                for p in pos_list
            },
        )
    )

    return results
