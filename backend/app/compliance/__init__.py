"""Compliance department: quarantine, admission, and output validation (§8)."""

from backend.app.compliance.admission import (
    ALLOWED_FILING_BASES,
    ALLOWED_UNITS,
    AdmissionDecision,
    AdmissionResult,
    OriginCluster,
    RawEvidenceCandidate,
    admit,
    build_role_input,
)
from backend.app.compliance.quarantine import (
    QuarantinedItem,
    QuarantineInspection,
    canonicalize_locator,
    detect_prompt_injection,
    inspect_text,
    normalize_and_inspect_unicode,
    quarantine_raw_item,
)
from backend.app.compliance.validator import (
    OutputValidationResult,
    ValidationViolation,
    validate_agent_argument,
    validate_judge_thesis,
)

__all__ = [
    "ALLOWED_FILING_BASES",
    "ALLOWED_UNITS",
    "AdmissionDecision",
    "AdmissionResult",
    "OriginCluster",
    "OutputValidationResult",
    "QuarantineInspection",
    "QuarantinedItem",
    "RawEvidenceCandidate",
    "ValidationViolation",
    "admit",
    "build_role_input",
    "canonicalize_locator",
    "detect_prompt_injection",
    "inspect_text",
    "normalize_and_inspect_unicode",
    "quarantine_raw_item",
    "validate_agent_argument",
    "validate_judge_thesis",
]
