"""Orchestration package for bounded multi-agent research committee execution."""

from backend.app.orchestration.budget import (
    CONSERVATIVE_APP_INPUT_TPM,
    CONSERVATIVE_APP_RPD,
    CONSERVATIVE_APP_RPM,
    ApplicationBudgetGate,
    BudgetExhaustedError,
    BudgetSnapshot,
)
from backend.app.orchestration.committee import (
    DEFAULT_MAX_INPUT_TOKENS,
    DEFAULT_MAX_NORMAL_CALLS,
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MAX_RETRIES_PER_RUN,
    DEFAULT_PER_CALL_DEADLINE_S,
    DEFAULT_RUN_DEADLINE_S,
    CommitteeCallRecord,
    CommitteeErrorRecord,
    CommitteeLimits,
    CommitteeOutcome,
    CommitteeRequest,
    CommitteeResult,
    RoleValidationSummary,
    run_research_committee,
)

__all__ = [
    "DEFAULT_MAX_INPUT_TOKENS",
    "DEFAULT_MAX_NORMAL_CALLS",
    "DEFAULT_MAX_OUTPUT_TOKENS",
    "DEFAULT_MAX_RETRIES_PER_RUN",
    "DEFAULT_PER_CALL_DEADLINE_S",
    "DEFAULT_RUN_DEADLINE_S",
    "CommitteeCallRecord",
    "CommitteeErrorRecord",
    "CommitteeLimits",
    "CommitteeOutcome",
    "CommitteeRequest",
    "CommitteeResult",
    "RoleValidationSummary",
    "run_research_committee",
    "ApplicationBudgetGate",
    "BudgetExhaustedError",
    "BudgetSnapshot",
    "CONSERVATIVE_APP_RPM",
    "CONSERVATIVE_APP_INPUT_TPM",
    "CONSERVATIVE_APP_RPD",
]
