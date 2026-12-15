"""Paper Portfolio and Risk Department public exports."""

from backend.app.risk.allocation import (
    CompanyRiskInput,
    calculate_drawdown,
    calculate_fee_paise,
    check_eligibility,
    compute_target_weights,
)
from backend.app.risk.backtest import (
    BACKTEST_DISCLOSURE,
    BacktestCompanySpec,
    BacktestFill,
    BacktestStep,
    PortfolioBacktestResult,
    execute_portfolio_backtest,
)
from backend.app.risk.engine import (
    ILLUSTRATIVE_DISCLOSURE,
    RiskEvaluationResult,
    evaluate_portfolio,
)
from backend.app.risk.stress import (
    PostShockMetrics,
    compute_post_shock_metrics,
    evaluate_stress,
)

__all__ = [
    "BACKTEST_DISCLOSURE",
    "BacktestCompanySpec",
    "BacktestFill",
    "BacktestStep",
    "CompanyRiskInput",
    "ILLUSTRATIVE_DISCLOSURE",
    "PortfolioBacktestResult",
    "PostShockMetrics",
    "RiskEvaluationResult",
    "calculate_drawdown",
    "calculate_fee_paise",
    "check_eligibility",
    "compute_post_shock_metrics",
    "compute_target_weights",
    "evaluate_portfolio",
    "evaluate_stress",
    "execute_portfolio_backtest",
]
