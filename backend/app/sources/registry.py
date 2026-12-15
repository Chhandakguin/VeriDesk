"""Default-deny market data source rights register (DC-01, DC-02, E-05).

Rights configuration is trusted deployment metadata, never user-feed or model
editable. Every permission defaults to ``"unknown"`` and every check fails
closed unless the applicable permission is explicitly ``"allowed"`` and the
source is not excluded.
"""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

PermissionState = Literal["allowed", "denied", "unknown"]
OperationName = Literal[
    "retrieval",
    "storage",
    "excerpts",
    "derived_output",
    "display",
    "export",
    "display_export",
    "model_transfer",
    "attribution",
    "deletion",
]

ALL_PERMISSION_OPERATIONS: tuple[OperationName, ...] = (
    "retrieval",
    "storage",
    "excerpts",
    "derived_output",
    "display",
    "export",
    "display_export",
    "model_transfer",
    "attribution",
    "deletion",
)


class SourceRightsError(PermissionError):
    """Raised when a requested operation is not explicitly permitted."""

    def __init__(
        self,
        source_id: str,
        operation: str,
        state: str,
        reason: str,
    ) -> None:
        super().__init__(
            f"Source '{source_id}' denied for '{operation}' (state={state}): {reason}"
        )
        self.source_id = source_id
        self.operation = operation
        self.state = state
        self.reason = reason


class SourcePermissions(BaseModel):
    """Per-operation rights matrix; every field defaults to ``"unknown"``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    retrieval: PermissionState = "unknown"
    storage: PermissionState = "unknown"
    excerpts: PermissionState = "unknown"
    derived_output: PermissionState = "unknown"
    display: PermissionState = "unknown"
    export: PermissionState = "unknown"
    display_export: PermissionState = "unknown"
    model_transfer: PermissionState = "unknown"
    attribution: PermissionState = "unknown"
    deletion: PermissionState = "unknown"

    @classmethod
    def all_denied(cls) -> SourcePermissions:
        """Return a permissions object with every operation explicitly denied."""
        return cls(**{op: "denied" for op in ALL_PERMISSION_OPERATIONS})


class SourceRightsEntry(BaseModel):
    """Trusted deployment metadata describing a single data source's rights."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    provider: str = Field(min_length=1, max_length=128)
    terms_url: str | None = Field(default=None, max_length=512)
    terms_version: str | None = Field(default=None, max_length=64)
    terms_date: str | None = Field(default=None, max_length=32)
    entitlement_reference: str | None = Field(default=None, max_length=256)
    permitted_purpose: str | None = Field(default=None, max_length=256)
    permitted_audience: str | None = Field(default=None, max_length=256)
    storage_ttl_seconds: int | None = Field(default=None, ge=0)
    attribution_text: str | None = Field(default=None, max_length=512)
    deletion_policy: str | None = Field(default=None, max_length=256)
    permissions: SourcePermissions = Field(default_factory=SourcePermissions)
    excluded: bool = False
    exclusion_reason: str | None = Field(default=None, max_length=256)
    notes: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def _validate_exclusion_consistency(self) -> SourceRightsEntry:
        if self.excluded and not self.exclusion_reason:
            raise ValueError("Excluded sources must provide an exclusion_reason.")
        if self.excluded:
            for op in ALL_PERMISSION_OPERATIONS:
                if getattr(self.permissions, op) == "allowed":
                    raise ValueError(
                        f"Excluded source '{self.source_id}' cannot allow '{op}'."
                    )
        return self

    def get_permission_state(self, operation: OperationName) -> PermissionState:
        """Return the explicit permission state for a single operation."""
        return getattr(self.permissions, operation)


class SourceRightsRegister:
    """In-memory default-deny register enforcing source rights fail-closed."""

    def __init__(self, entries: list[SourceRightsEntry] | None = None) -> None:
        self._entries: dict[str, SourceRightsEntry] = {}
        for entry in entries or []:
            self.register(entry)

    def register(self, entry: SourceRightsEntry) -> None:
        """Register or reject duplicate source_id entries."""
        if entry.source_id in self._entries:
            raise ValueError(f"Duplicate source_id '{entry.source_id}' in register.")
        self._entries[entry.source_id] = entry

    def get(self, source_id: str) -> SourceRightsEntry | None:
        """Return the registered entry if present, else None."""
        return self._entries.get(source_id)

    def list_sources(self) -> list[SourceRightsEntry]:
        """Return all registered source entries sorted by source_id."""
        return [self._entries[key] for key in sorted(self._entries)]

    def is_operation_permitted(
        self,
        source_id: str,
        operation: OperationName,
    ) -> bool:
        """Fail-closed check: True only if registered, not excluded, and allowed.

        Separates display and export independently: legacy ``display_export`` never
        grants ``display`` or ``export`` on its own, while ``display_export="denied"``
        blocks both.
        """
        if operation not in ALL_PERMISSION_OPERATIONS:
            return False
        entry = self._entries.get(source_id)
        if entry is None or entry.excluded:
            return False
        perms = entry.permissions
        if operation == "display":
            return perms.display == "allowed" and perms.display_export != "denied"
        if operation == "export":
            return perms.export == "allowed" and perms.display_export != "denied"
        if operation == "display_export":
            return (
                perms.display == "allowed"
                and perms.export == "allowed"
                and perms.display_export != "denied"
            )
        return entry.get_permission_state(operation) == "allowed"

    def require_operation_permitted(
        self,
        source_id: str,
        operation: OperationName,
    ) -> SourceRightsEntry:
        """Return entry if operation is explicitly allowed, else raise SourceRightsError."""
        if operation not in ALL_PERMISSION_OPERATIONS:
            raise SourceRightsError(
                source_id=source_id,
                operation=str(operation),
                state="unknown",
                reason="Unrecognized operation.",
            )
        entry = self._entries.get(source_id)
        if entry is None:
            raise SourceRightsError(
                source_id=source_id,
                operation=operation,
                state="unknown",
                reason="Source is not registered (default deny).",
            )
        if entry.excluded:
            raise SourceRightsError(
                source_id=source_id,
                operation=operation,
                state="denied",
                reason=entry.exclusion_reason or "Source is excluded.",
            )
        perms = entry.permissions
        if operation == "display":
            if perms.display_export == "denied":
                raise SourceRightsError(
                    source_id=source_id,
                    operation="display",
                    state="denied",
                    reason="Permission 'display' blocked by legacy display_export='denied'.",
                )
            state = perms.display
        elif operation == "export":
            if perms.display_export == "denied":
                raise SourceRightsError(
                    source_id=source_id,
                    operation="export",
                    state="denied",
                    reason="Permission 'export' blocked by legacy display_export='denied'.",
                )
            state = perms.export
        elif operation == "display_export":
            if perms.display == "denied" or perms.export == "denied" or perms.display_export == "denied":
                raise SourceRightsError(
                    source_id=source_id,
                    operation="display_export",
                    state="denied",
                    reason="Display and export require both independent permissions to be allowed.",
                )
            if perms.display != "allowed" or perms.export != "allowed":
                missing_state = perms.display if perms.display != "allowed" else perms.export
                raise SourceRightsError(
                    source_id=source_id,
                    operation="display_export",
                    state=missing_state,
                    reason="Legacy display_export cannot grant access without both display and export allowed.",
                )
            return entry
        else:
            state = entry.get_permission_state(operation)

        if state != "allowed":
            raise SourceRightsError(
                source_id=source_id,
                operation=operation,
                state=state,
                reason=f"Permission '{operation}' is '{state}' (requires 'allowed').",
            )
        return entry

    def is_destination_transfer_permitted(
        self,
        source_id: str,
        destination: str,
        *,
        real_ai_transfer_enabled: bool = False,
    ) -> bool:
        """Fail-closed destination-specific AI model transfer check."""
        if not self.is_operation_permitted(source_id, "model_transfer"):
            return False
        if source_id == "fictional_fixture":
            return destination in ("mock", "offline", "gemini_unpaid", "gemini_paid", "groq_standard", "groq_zdr")
        if not real_ai_transfer_enabled:
            return False
        return destination in ("gemini_paid", "groq_zdr")

    def require_operations_permitted(
        self,
        source_id: str,
        operations: tuple[OperationName, ...] | list[OperationName],
    ) -> SourceRightsEntry:
        """Verify all requested operations are explicitly allowed."""
        if not operations:
            raise SourceRightsError(
                source_id=source_id,
                operation="",
                state="unknown",
                reason="At least one operation must be specified.",
            )
        entry: SourceRightsEntry | None = None
        for op in operations:
            entry = self.require_operation_permitted(source_id, op)
        assert entry is not None
        return entry

    def require_storage_within_ttl(
        self,
        source_id: str,
        requested_ttl_seconds: int | None = None,
    ) -> SourceRightsEntry:
        """Ensure storage is allowed and requested TTL does not exceed source limit."""
        entry = self.require_operation_permitted(source_id, "storage")
        if entry.storage_ttl_seconds == 0 and (
            requested_ttl_seconds is None or requested_ttl_seconds > 0
        ):
            raise SourceRightsError(
                source_id=source_id,
                operation="storage",
                state="denied",
                reason="Source storage_ttl_seconds is 0 (no persistent storage).",
            )
        if (
            entry.storage_ttl_seconds is not None
            and requested_ttl_seconds is not None
            and requested_ttl_seconds > entry.storage_ttl_seconds
        ):
            raise SourceRightsError(
                source_id=source_id,
                operation="storage",
                state="denied",
                reason=(
                    f"Requested TTL {requested_ttl_seconds}s exceeds "
                    f"source limit {entry.storage_ttl_seconds}s."
                ),
            )
        return entry

    def rights_hash(self) -> str:
        """Return canonical SHA-256 hash over sorted source rights entries."""
        payload = [entry.model_dump(mode="json") for entry in self.list_sources()]
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _build_default_entries() -> list[SourceRightsEntry]:
    """Return the initial documented source candidates from ARCHITECTURE.md §5."""
    return [
        SourceRightsEntry(
            source_id="fictional_fixture",
            provider="PromptWaves Internal Synthetic Fixtures",
            terms_url=None,
            terms_version="fixture-v1",
            terms_date="2026-12-10",
            entitlement_reference="internal-original-synthetic",
            permitted_purpose="Offline P0 testing, evaluation, and clearly labeled demo",
            permitted_audience="Hackathon judges and developers (fixture mode only)",
            storage_ttl_seconds=None,
            attribution_text="Synthetic fictional fixture data (non-real).",
            deletion_policy="Local workspace lifecycle",
            permissions=SourcePermissions(
                retrieval="allowed",
                storage="allowed",
                excerpts="allowed",
                derived_output="allowed",
                display="allowed",
                export="allowed",
                display_export="allowed",
                model_transfer="allowed",
                attribution="allowed",
                deletion="allowed",
            ),
            notes="Must always be explicitly labeled fixture mode; never substitute for real data.",
        ),
        SourceRightsEntry(
            source_id="authorized_csv",
            provider="Operator-Supplied Authorized Local CSV",
            terms_url=None,
            terms_version=None,
            terms_date=None,
            entitlement_reference=None,
            permitted_purpose="Real-data fallback only when operator attaches verified provenance",
            permitted_audience=None,
            storage_ttl_seconds=0,
            attribution_text=None,
            deletion_policy="Delete on entitlement expiry or operator request",
            permissions=SourcePermissions(),
            notes="Default-deny until dataset-specific entitlement and terms are verified.",
        ),
        SourceRightsEntry(
            source_id="nse_mcp_cmmkt",
            provider="National Stock Exchange of India (NSE MCP Cash Market)",
            terms_url="https://www.nseindia.com/terms-of-use",
            terms_version=None,
            terms_date=None,
            entitlement_reference=None,
            permitted_purpose=None,
            permitted_audience=None,
            permissions=SourcePermissions(),
            notes="Endpoint https://mcp.nseindia.in/cmmkt/mcp; terms/model_transfer unresolved.",
        ),
        SourceRightsEntry(
            source_id="nse_mcp_bhavcopy",
            provider="National Stock Exchange of India (NSE MCP Bhavcopy)",
            terms_url="https://www.nseindia.com/nse-mcp",
            terms_version="2026-11-20",
            terms_date="2026-11-20",
            entitlement_reference="NSE MCP Informational & Educational Access",
            permitted_purpose="Non-commercial educational research and informational analysis only",
            permitted_audience="Hackathon evaluation / non-commercial educational users",
            storage_ttl_seconds=0,
            attribution_text="Market data sourced from National Stock Exchange of India Ltd. (NSE) via NSE MCP for informational and educational purposes only.",
            deletion_policy="Ephemeral in-memory processing only; raw NSE price rows are not persisted or exported.",
            permissions=SourcePermissions(
                retrieval="allowed",
                storage="denied",
                excerpts="denied",
                derived_output="allowed",
                display="allowed",
                export="allowed",
                display_export="allowed",
                model_transfer="denied",
                attribution="allowed",
                deletion="allowed",
            ),
            notes="Endpoint https://mcp.nseindia.in/bhavcopy/cm/mcp; unadjusted EOD prices require CA split adjustment; model_transfer denied under unpaid Gemini terms.",
        ),
        SourceRightsEntry(
            source_id="sec_edgar",
            provider="U.S. Securities and Exchange Commission (SEC EDGAR)",
            terms_url="https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data",
            terms_version="2026-11-20",
            terms_date="2026-11-20",
            entitlement_reference="SEC EDGAR Public Fair Access (<=10 req/s, declared User-Agent)",
            permitted_purpose="Public regulatory filing retrieval, citation, and research analysis",
            permitted_audience="Public / educational",
            attribution_text="Regulatory filings sourced from U.S. SEC EDGAR.",
            permissions=SourcePermissions(
                retrieval="allowed",
                storage="allowed",
                excerpts="allowed",
                derived_output="allowed",
                display="allowed",
                export="allowed",
                display_export="allowed",
                model_transfer="allowed",
                attribution="allowed",
                deletion="allowed",
            ),
            notes="Covers SEC-filing Indian ADRs (ICICIBANK CIK 0001103838, INFY CIK 0001067491, HDFCBANK CIK 0001144967).",
        ),
        SourceRightsEntry(
            source_id="rbi_official",
            provider="Reserve Bank of India (Official Notifications & Press Releases)",
            terms_url="https://m.rbi.org.in/Scripts/Disclaimer.aspx",
            terms_version="2026-11-24",
            terms_date="2026-11-24",
            entitlement_reference="RBI Copyright & Hyperlinking Policy",
            permitted_purpose="Accurate unmodified policy verification with plain-text citation locator",
            permitted_audience="Public / educational",
            storage_ttl_seconds=0,
            attribution_text="Monetary policy data sourced from Reserve Bank of India (RBI). Reproduction does not imply RBI endorsement.",
            deletion_policy="No HTML caching; plain-text locator and verified canonical parameters only.",
            permissions=SourcePermissions(
                retrieval="allowed",
                storage="denied",
                excerpts="allowed",
                derived_output="allowed",
                display="allowed",
                export="allowed",
                display_export="allowed",
                model_transfer="unknown",
                attribution="allowed",
                deletion="allowed",
            ),
            notes="Hyperlinking Policy prohibits caching/framing/deep-linking without written permission; model_transfer unknown (default-deny for unpaid LLM).",
        ),
        SourceRightsEntry(
            source_id="gdelt_metadata",
            provider="The GDELT Project (DOC 2.0 Metadata & Tone)",
            terms_url="https://gdeltproject.org/about.html",
            terms_version="2022-open",
            terms_date="2022-01-01",
            entitlement_reference="GDELT Open Platform Unlimited Use with Attribution",
            permitted_purpose="News metadata, tone, and origin-cluster deduplication (no article bodies)",
            permitted_audience="Public / educational",
            attribution_text="News narrative metadata sourced from The GDELT Project (https://www.gdeltproject.org/).",
            permissions=SourcePermissions(
                retrieval="allowed",
                storage="allowed",
                excerpts="denied",
                derived_output="allowed",
                display="allowed",
                export="allowed",
                display_export="allowed",
                model_transfer="allowed",
                attribution="allowed",
                deletion="allowed",
            ),
            notes="Open license covers GDELT metadata/tone only; third-party article body scraping remains prohibited.",
        ),
        SourceRightsEntry(
            source_id="nse_mcp_docs",
            provider="National Stock Exchange of India (NSE MCP Documentation)",
            terms_url="https://www.nseindia.in/nse-mcp",
            terms_version=None,
            terms_date=None,
            entitlement_reference=None,
            permitted_purpose=None,
            permitted_audience=None,
            permissions=SourcePermissions(),
            notes="Documentation landing page; access and reuse terms unresolved.",
        ),
        SourceRightsEntry(
            source_id="nse_licensed_eod",
            provider="National Stock Exchange of India (Licensed EOD / History)",
            terms_url="https://www.nseindia.com/market-data/data-products",
            terms_version=None,
            terms_date=None,
            entitlement_reference=None,
            permitted_purpose=None,
            permitted_audience=None,
            permissions=SourcePermissions(),
            notes="Conditional paid subscription route; no account or license active.",
        ),
        SourceRightsEntry(
            source_id="issuer_ir_filings",
            provider="Corporate Issuer Investor Relations / Exchange Filings",
            terms_url=None,
            terms_version=None,
            terms_date=None,
            entitlement_reference=None,
            permissions=SourcePermissions(),
            notes="Per-document URL, date, and usage rights verification required.",
        ),
        SourceRightsEntry(
            source_id="rbi_dbie",
            provider="Reserve Bank of India (RBI Releases / DBIE)",
            terms_url="https://www.rbi.org.in/",
            terms_version=None,
            terms_date=None,
            entitlement_reference=None,
            permissions=SourcePermissions(),
            notes="Official macro candidate; reuse/disclaimer terms require verification.",
        ),
        SourceRightsEntry(
            source_id="sebi_releases",
            provider="Securities and Exchange Board of India (SEBI)",
            terms_url="https://www.sebi.gov.in/",
            terms_version=None,
            terms_date=None,
            entitlement_reference=None,
            permissions=SourcePermissions(),
            notes="Official regulatory releases candidate; reuse terms require verification.",
        ),
        SourceRightsEntry(
            source_id="gdelt_doc_2",
            provider="GDELT Project (DOC 2.0 Discovery API)",
            terms_url="https://www.gdeltproject.org/about.html#termsofuse",
            terms_version=None,
            terms_date=None,
            entitlement_reference=None,
            permitted_purpose="Article discovery only; original publisher controls text rights",
            permissions=SourcePermissions(
                retrieval="unknown",
                storage="unknown",
                excerpts="denied",
                derived_output="unknown",
                display_export="denied",
                model_transfer="denied",
                attribution="unknown",
                deletion="unknown",
            ),
            notes="Discovery only; resolve original publisher rights before excerpting or model transfer.",
        ),
        SourceRightsEntry(
            source_id="yfinance",
            provider="Yahoo Finance via yfinance",
            terms_url="https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html",
            permissions=SourcePermissions.all_denied(),
            excluded=True,
            exclusion_reason="Personal-use limitation; keyless library does not grant redistribution.",
        ),
        SourceRightsEntry(
            source_id="upstox",
            provider="Upstox Broker API",
            terms_url="https://upstox.com/developer/api-documentation/",
            permissions=SourcePermissions.all_denied(),
            excluded=True,
            exclusion_reason="Excluded under SEC-02 (no broker OAuth/connection, even read-only).",
        ),
        SourceRightsEntry(
            source_id="unofficial_nse_wrappers",
            provider="Unofficial NSE Scraping Wrappers",
            permissions=SourcePermissions.all_denied(),
            excluded=True,
            exclusion_reason="Excluded: no scraping or access-control bypass.",
        ),
    ]


def get_default_register() -> SourceRightsRegister:
    """Construct a fresh default-deny SourceRightsRegister with documented candidates."""
    return SourceRightsRegister(_build_default_entries())


def get_v2_public_register() -> SourceRightsRegister:
    """Construct strict M2-1 public register: EDGAR filings & fixtures cleared; AI transfer/market data/RBI/GDELT gated."""
    strict_entries: list[SourceRightsEntry] = []
    for entry in _build_default_entries():
        if entry.source_id == "fictional_fixture":
            strict_entries.append(entry)
        elif entry.source_id == "sec_edgar":
            strict_entries.append(
                entry.model_copy(
                    update={
                        "permissions": entry.permissions.model_copy(
                            update={"model_transfer": "denied"}
                        )
                    }
                )
            )
        elif entry.excluded:
            strict_entries.append(entry)
        else:
            strict_entries.append(
                entry.model_copy(
                    update={"permissions": SourcePermissions.all_denied()}
                )
            )
    return SourceRightsRegister(strict_entries)
