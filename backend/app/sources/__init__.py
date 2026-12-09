"""Default-deny source rights register and provenance helpers (TASK 004)."""

from backend.app.sources.registry import (
    ALL_PERMISSION_OPERATIONS,
    OperationName,
    PermissionState,
    SourcePermissions,
    SourceRightsEntry,
    SourceRightsError,
    SourceRightsRegister,
    get_default_register,
)

__all__ = [
    "ALL_PERMISSION_OPERATIONS",
    "OperationName",
    "PermissionState",
    "SourcePermissions",
    "SourceRightsEntry",
    "SourceRightsError",
    "SourceRightsRegister",
    "get_default_register",
]
