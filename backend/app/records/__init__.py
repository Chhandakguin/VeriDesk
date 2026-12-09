"""Research Records department: SQLite persistence, hashing, and migrations."""

from backend.app.records.db import connect, run_migrations, transaction
from backend.app.records.hashing import (
    DEFAULT_VOLATILE_KEYS,
    canonical_hash,
    hash_features,
    hash_portfolio_inputs,
    hash_positions,
    hash_shock_payload,
    hash_snapshot,
)
from backend.app.records.repository import (
    TERMINAL_RUN_STATUSES,
    IdempotencyConflictError,
    ImmutabilityError,
    RecordNotFoundError,
    RecordsError,
    ResearchRepository,
    SessionIsolationError,
)

__all__ = [
    "DEFAULT_VOLATILE_KEYS",
    "IdempotencyConflictError",
    "ImmutabilityError",
    "RecordNotFoundError",
    "RecordsError",
    "ResearchRepository",
    "SessionIsolationError",
    "TERMINAL_RUN_STATUSES",
    "canonical_hash",
    "connect",
    "hash_features",
    "hash_portfolio_inputs",
    "hash_positions",
    "hash_shock_payload",
    "hash_snapshot",
    "run_migrations",
    "transaction",
]
