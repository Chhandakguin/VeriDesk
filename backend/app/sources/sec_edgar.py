"""Official SEC EDGAR offline-first snapshot loader and bounded adapter."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
import hashlib
import html
import json
from pathlib import Path
import re
import threading
import time
from typing import Any, Literal

import httpx

from backend.app.schemas.evidence import ClaimRecord, EvidenceFlags, EvidenceRecord, RightsFlag
from backend.app.sources.registry import SourceRightsRegister, get_default_register

SEC_SOURCE_ID = "sec_edgar"
DEFAULT_SEC_USER_AGENT = "VeriDeskResearch veridesk-demo@example.com"
MAX_SEC_RESPONSE_BYTES = 15_000_000
SEC_MIN_INTERVAL_SECONDS = 1.05
DEFAULT_EDGAR_SNAPSHOTS_DIR = Path(__file__).resolve().parent.parent.parent.parent / "fixtures" / "edgar"
# Reviewed canonical LF release pin for fixtures/edgar/manifest.json.
TRUSTED_EDGAR_MANIFEST_SHA256 = "97d9f5814c1beb1abb31e3e80b51f19bf97d67b0f7b3786b57842a71fe00dfba"


def _canonical_lf_sha256(raw_bytes: bytes) -> str:
    """Compute SHA-256 over canonical LF bytes so CRLF and LF checkouts match Git blobs identically."""
    return hashlib.sha256(raw_bytes.replace(b"\r\n", b"\n")).hexdigest()

_PLACEHOLDER_EMAIL_DOMAINS = (
    "example.com",
    "example.org",
    "example.net",
    "localhost",
    "invalid",
    "test.local",
)

PILOT_SEC_CIKS: dict[str, str] = {
    "ICICIBANK": "0001103838",
    "INFY": "0001067491",
    "HDFCBANK": "0001144967",
}


@dataclass(frozen=True)
class VerifiedSecIssuer:
    """Verified dual-listed issuer identity separating US ADS vs Indian domestic ticker."""

    company_id: str
    entity_name: str
    cik: str
    ads_ticker: str
    ads_exchange: str
    domestic_ticker: str
    domestic_exchange: str
    isin: str
    accounting_basis: str


VERIFIED_SEC_ISSUERS: dict[str, VerifiedSecIssuer] = {
    "ICICIBANK": VerifiedSecIssuer(
        company_id="ICICIBANK",
        entity_name="ICICI BANK LTD",
        cik="0001103838",
        ads_ticker="IBN",
        ads_exchange="NYSE",
        domestic_ticker="ICICIBANK",
        domestic_exchange="NSE",
        isin="INE090A01021",
        accounting_basis="Indian GAAP",
    ),
    "HDFCBANK": VerifiedSecIssuer(
        company_id="HDFCBANK",
        entity_name="HDFC BANK LTD",
        cik="0001144967",
        ads_ticker="HDB",
        ads_exchange="NYSE",
        domestic_ticker="HDFCBANK",
        domestic_exchange="NSE",
        isin="INE040A01034",
        accounting_basis="U.S. GAAP",
    ),
}


class SecEdgarError(RuntimeError):
    """Sanitized error raised when SEC EDGAR retrieval, validation, or parsing fails."""


class SecRateLimiter:
    """Process-wide thread-safe rate limiter enforcing <= 1 SEC request/second."""

    def __init__(self, min_interval_s: float = SEC_MIN_INTERVAL_SECONDS) -> None:
        self.min_interval_s = min_interval_s
        self._lock = threading.Lock()
        self._last_request_mono: float | None = None

    def wait_for_slot(self, *, sleep_fn=time.sleep, clock_fn=time.monotonic) -> float:
        """Wait if needed so consecutive SEC requests are >= min_interval_s apart."""
        with self._lock:
            now = clock_fn()
            waited = 0.0
            if self._last_request_mono is not None:
                elapsed = now - self._last_request_mono
                if elapsed < self.min_interval_s:
                    waited = self.min_interval_s - elapsed
                    sleep_fn(waited)
                    now = clock_fn()
            self._last_request_mono = now
            return waited


GLOBAL_SEC_RATE_LIMITER = SecRateLimiter()


def validate_sec_user_agent(user_agent: str | None, *, require_real_contact: bool = True) -> str:
    """Validate SEC EDGAR User-Agent contains descriptive app name and contact email."""
    ua = (user_agent or "").strip()
    if not ua:
        raise SecEdgarError("SEC User-Agent with real contact identification is required.")
    email_match = re.search(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", ua)
    if not email_match:
        raise SecEdgarError("SEC User-Agent must include a valid contact email address.")
    if require_real_contact:
        domain = email_match.group(1).split("@", 1)[1].lower()
        if any(domain == bad or domain.endswith(f".{bad}") for bad in _PLACEHOLDER_EMAIL_DOMAINS):
            raise SecEdgarError(
                f"SEC User-Agent contact domain '{domain}' is a placeholder; configure real contact identification."
            )
    return ua


def _validate_sec_url(url: str) -> str:
    if not (url.startswith("https://www.sec.gov/") or url.startswith("https://data.sec.gov/")):
        raise SecEdgarError(f"Rejected non-SEC EDGAR URL origin: '{url}'")
    return url


def _bounded_sec_get(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    *,
    rate_limiter: SecRateLimiter | None = None,
    deadline: float | None = None,
) -> httpx.Response:
    _validate_sec_url(url)
    limiter = rate_limiter or GLOBAL_SEC_RATE_LIMITER
    deadline = deadline if deadline is not None else time.monotonic() + 20.0
    limiter.wait_for_slot()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SecEdgarError("SEC EDGAR total deadline exceeded before request")
    with client.stream(url=url, method="GET", headers=headers, follow_redirects=False,
                       timeout=min(remaining, 20.0)) as resp:
        if resp.status_code in (301, 302, 303, 307, 308):
            raise SecEdgarError(f"SEC EDGAR unexpected redirect HTTP {resp.status_code} rejected")
        chunks: list[bytes] = []
        size = 0
        for chunk in resp.iter_bytes():  # decompressed bytes
            if time.monotonic() >= deadline:
                raise SecEdgarError("SEC EDGAR total deadline exceeded while reading")
            size += len(chunk)
            if size > MAX_SEC_RESPONSE_BYTES:
                raise SecEdgarError("SEC EDGAR response exceeded bounded size cap")
            chunks.append(chunk)
        return httpx.Response(resp.status_code, headers=resp.headers, content=b"".join(chunks), request=resp.request)


@dataclass(frozen=True)
class SecFilingExtraction:
    """Verified SEC EDGAR filing metadata, evidence record, and canonical claim."""

    symbol: str
    cik: str
    form: str
    accession_number: str
    filing_date: str
    canonical_url: str
    evidence: EvidenceRecord
    claim: ClaimRecord


@dataclass(frozen=True)
class ExtractedFinancialFact:
    """Normalized independently validated financial figure from a Form 20-F snapshot."""

    company_id: str
    metric_id: str
    label: str
    raw_value: Decimal
    scale_factor: Decimal
    normalized_value: Decimal
    unit: str
    currency: str
    period: str
    period_start: str | None
    period_end: str
    period_type: Literal["duration", "instant"]
    accounting_basis: str
    consolidation_scope: str
    table_index: int
    row_index: int
    raw_row_excerpt: str
    excerpt_sha256: str
    difference_inr: str | None = None
    reconciliation_reason: str = ""


@dataclass(frozen=True)
class SecSnapshotIngestionResult:
    """Complete verified offline Form 20-F snapshot ingestion output for one issuer."""

    issuer: VerifiedSecIssuer
    accession_number: str
    filing_date: str
    report_date: str
    available_at: datetime
    canonical_url: str
    snapshot_sha256: str
    facts: list[ExtractedFinancialFact]
    evidence_records: list[EvidenceRecord]
    claims: list[ClaimRecord]
    unverified_metrics: dict[str, dict[str, Any]] = field(default_factory=dict)
    unverified_claims: list[ClaimRecord] = field(default_factory=list)


def ingest_edgar_snapshot(
    symbol: str,
    *,
    as_of: datetime | date | None = None,
    target_year: int = 2026,
    snapshots_dir: Path | None = None,
    register: SourceRightsRegister | None = None,
) -> SecSnapshotIngestionResult:
    """Load and verify a promoted, hash-pinned offline SEC EDGAR JSON snapshot."""
    sym = symbol.upper()
    issuer = VERIFIED_SEC_ISSUERS.get(sym)
    if issuer is None:
        raise SecEdgarError(f"Unverified or unsupported SEC EDGAR issuer '{sym}'.")

    reg = register or get_default_register()
    reg.require_operations_permitted(
        SEC_SOURCE_ID,
        ("retrieval", "storage", "excerpts", "derived_output", "display", "export"),
    )

    base_dir = snapshots_dir or DEFAULT_EDGAR_SNAPSHOTS_DIR
    manifest_path = base_dir / "manifest.json"
    if not manifest_path.is_file():
        raise SecEdgarError(f"EDGAR snapshot manifest not found at '{manifest_path}'.")
    manifest_bytes = manifest_path.read_bytes()
    if _canonical_lf_sha256(manifest_bytes) != TRUSTED_EDGAR_MANIFEST_SHA256:
        raise SecEdgarError("EDGAR manifest SHA-256 mismatch against trusted release pin")
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    meta = (manifest.get("filings") or {}).get(sym)
    if not isinstance(meta, dict):
        raise SecEdgarError(f"No pinned EDGAR snapshot entry for '{sym}'.")

    if meta.get("cik") != issuer.cik or meta.get("isin") != issuer.isin:
        raise SecEdgarError(f"Issuer identity mismatch in EDGAR manifest for '{sym}'.")

    available_at = datetime.fromisoformat(str(meta["available_at"])).astimezone(timezone.utc)
    if as_of is not None:
        as_of_dt = (
            datetime(as_of.year, as_of.month, as_of.day, 23, 59, 59, tzinfo=timezone.utc)
            if isinstance(as_of, date) and not isinstance(as_of, datetime)
            else (as_of.replace(tzinfo=timezone.utc) if as_of.tzinfo is None else as_of.astimezone(timezone.utc))
        )
        if available_at > as_of_dt:
            raise SecEdgarError(
                f"SEC Form 20-F ({meta['accession_number']}, available {available_at.isoformat()}) "
                f"is unavailable_for_as_of_cutoff {as_of_dt.isoformat()}."
            )

    snap_name = str(meta["snapshot_file"])
    if Path(snap_name).name != snap_name or not snap_name.endswith(".json"):
        raise SecEdgarError("EDGAR snapshot path is not a trusted local JSON filename")
    snap_file = base_dir / snap_name
    if not snap_file.is_file():
        raise SecEdgarError(f"EDGAR snapshot file missing: '{snap_file.name}'.")
    raw_bytes = snap_file.read_bytes()
    actual_sha = _canonical_lf_sha256(raw_bytes)
    expected_sha = str(meta.get("snapshot_sha256") or "")
    if actual_sha != expected_sha:
        raise SecEdgarError(
            f"EDGAR snapshot SHA-256 mismatch for '{sym}': expected {expected_sha}, got {actual_sha}."
        )

    snap_payload = json.loads(raw_bytes.decode("utf-8"))
    snap_issuer = snap_payload.get("issuer") or {}
    if (
        snap_issuer.get("cik") != issuer.cik
        or snap_issuer.get("isin") != issuer.isin
        or snap_issuer.get("accounting_basis") != issuer.accounting_basis
    ):
        raise SecEdgarError(f"EDGAR snapshot issuer/basis provenance mismatch for '{sym}'.")

    consolidation_scope = str(snap_issuer.get("consolidation_scope") or "Consolidated")
    fm = snap_payload.get("filing_metadata") or {}
    acc = str(fm.get("accessionNumber") or meta["accession_number"])
    acc_nodash = acc.replace("-", "")
    canonical_url = str(fm.get("canonical_url") or meta["canonical_url"])
    filing_date = str(fm.get("filingDate") or meta["filing_date"])
    report_date = str(fm.get("reportDate") or meta["report_date"])
    retrieved_at = available_at
    published_at = available_at
    flags = _rights_flags_from_register(reg, SEC_SOURCE_ID)

    reconciled_metrics = snap_payload.get("reconciled_metrics") or {}
    if not isinstance(reconciled_metrics, dict) or not reconciled_metrics:
        raise SecEdgarError(f"No reconciled_metrics found in '{sym}' snapshot.")

    facts: list[ExtractedFinancialFact] = []
    evidence_records: list[EvidenceRecord] = []
    claims: list[ClaimRecord] = []
    unverified_metrics: dict[str, dict[str, Any]] = {}
    unverified_claims: list[ClaimRecord] = []

    target_period = f"FY{target_year}"
    for metric_id, m_obj in reconciled_metrics.items():
        if not isinstance(m_obj, dict):
            continue
        if m_obj.get("period") != target_period:
            continue
        status = m_obj.get("status")
        if status != "verified":
            unverified_metrics[metric_id] = m_obj
            unverified_claims.append(
                ClaimRecord(
                    claim_id=f"cl_sec_{sym.lower()}_{target_period.lower()}_{metric_id}",
                    entity_id=sym,
                    claim_type="filing_fact",
                    proposition=(
                        f"{issuer.entity_name} {metric_id} for {target_period} is marked unverified: "
                        f"{m_obj.get('reason', 'ambiguous_or_unreconciled')}."
                    ),
                    value=None,
                    unit=str(m_obj.get("unit") or "INR"),
                    period=str(m_obj.get("period_end") or target_period),
                    basis=f"{issuer.accounting_basis}; {consolidation_scope}",
                    support_status="unverified",
                )
            )
            continue

        src_row = m_obj.get("detailed") or m_obj.get("selected")
        if not isinstance(src_row, dict):
            raise SecEdgarError(f"Missing table/row provenance for verified metric '{metric_id}' in '{sym}'.")

        raw_val = Decimal(str(src_row["raw_value"]))
        scale_factor = Decimal(str(src_row["scale"]))
        normalized_value = Decimal(str(src_row["normalized_value"]))
        unit = str(m_obj["unit"])
        currency = str(m_obj["currency"])
        period_start = m_obj.get("period_start")
        period_end = str(m_obj["period_end"])
        period_type = str(m_obj["period_type"])
        raw_excerpt = str(src_row["raw_row"])[:1000]
        excerpt_sha = str(src_row["raw_row_sha256"])
        if hashlib.sha256(str(src_row["raw_row"]).encode("utf-8")).hexdigest() != excerpt_sha:
            raise SecEdgarError(f"Row provenance hash mismatch for '{sym}.{metric_id}'.")

        fact = ExtractedFinancialFact(
            company_id=sym,
            metric_id=metric_id,
            label=str(src_row["row_label"]),
            raw_value=raw_val,
            scale_factor=scale_factor,
            normalized_value=normalized_value,
            unit=unit,
            currency=currency,
            period=target_period,
            period_start=str(period_start) if period_start is not None else None,
            period_end=period_end,
            period_type=period_type,  # type: ignore[arg-type]
            accounting_basis=issuer.accounting_basis,
            consolidation_scope=consolidation_scope,
            table_index=int(src_row["table_index"]),
            row_index=int(src_row["row_index"]),
            raw_row_excerpt=raw_excerpt,
            excerpt_sha256=excerpt_sha,
            difference_inr=str(m_obj["difference_inr"]) if m_obj.get("difference_inr") is not None else None,
            reconciliation_reason=str(m_obj.get("reason") or ""),
        )
        facts.append(fact)

        ev_id = f"ev_sec_{sym.lower()}_{acc_nodash}_{metric_id}"
        cl_id = f"cl_sec_{sym.lower()}_{target_period.lower()}_{metric_id}"
        evidence_records.append(
            EvidenceRecord(
                evidence_id=ev_id,
                source_id=SEC_SOURCE_ID,
                company_id=sym,
                canonical_locator=canonical_url,
                passage_locator=(
                    f"Form 20-F ({acc}, accepted {available_at.isoformat()}) — "
                    f"Table {fact.table_index}, Row {fact.row_index} ({fact.label})"
                ),
                permitted_excerpt=fact.raw_row_excerpt,
                origin_cluster=f"sec_edgar_{issuer.cik}_{acc_nodash}",
                content_hash=fact.excerpt_sha256,
                observed_at=published_at,
                published_at=published_at,
                available_at=available_at,
                retrieved_at=retrieved_at,
                rights_version="2026-11-20",
                status="verified",
                reason=f"m2_1a_reconciled:{fact.reconciliation_reason}",
                flags=flags,
            )
        )
        period_desc = (
            f"{fact.period_start}..{fact.period_end}"
            if fact.period_start
            else f"as_of_{fact.period_end}"
        )
        claims.append(
            ClaimRecord(
                claim_id=cl_id,
                entity_id=sym,
                claim_type="filing_fact",
                proposition=(
                    f"{issuer.entity_name} ({issuer.ads_exchange}: {issuer.ads_ticker} / "
                    f"{issuer.domestic_exchange}: {issuer.domestic_ticker}) {fact.label} "
                    f"for {fact.period} ({period_desc}) was {fact.normalized_value} {fact.unit}."
                ),
                value=fact.normalized_value,
                unit=fact.unit,
                period=period_desc,
                basis=f"{issuer.accounting_basis}; {consolidation_scope}",
                support_status="verified",
            )
        )

    if not facts:
        raise SecEdgarError(f"No verified FY{target_year} financial facts found in '{sym}' snapshot.")

    return SecSnapshotIngestionResult(
        issuer=issuer,
        accession_number=acc,
        filing_date=filing_date,
        report_date=report_date,
        available_at=available_at,
        canonical_url=canonical_url,
        snapshot_sha256=actual_sha,
        facts=facts,
        evidence_records=evidence_records,
        claims=claims,
        unverified_metrics=unverified_metrics,
        unverified_claims=unverified_claims,
    )


def _rights_flags_from_register(reg: SourceRightsRegister, source_id: str) -> EvidenceFlags:
    """Build explicit EvidenceFlags from the active SourceRightsRegister entry."""
    entry = reg.get(source_id)
    perms = entry.permissions if entry is not None else None
    return EvidenceFlags(
        authentic=True,
        supported=True,
        relevant=True,
        injection_detected=False,
        rights_retrieval=perms.retrieval if perms is not None else "unknown",
        rights_storage=perms.storage if perms is not None else "unknown",
        rights_display=perms.display if perms is not None else "unknown",
        rights_export=perms.export if perms is not None else "unknown",
        rights_model_transfer=perms.model_transfer if perms is not None else "unknown",
    )


def _strip_html(raw_html: str) -> str:
    """Strip scripts, styles, and tags into normalized whitespace text."""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw_html)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def extract_repo_exposure_passage(plain_text: str) -> str | None:
    """Locate the RBI external benchmark / repo-rate loan pricing passage."""
    patterns = (
        r"(?i)The\s+Reserve\s+Bank\s+of\s+India[^.]{0,300}repo\s+rate[^.]{0,200}\.",
        r"(?i)external\s+benchmark[^.]{0,200}repo\s+rate[^.]{0,200}\.",
    )
    for pat in patterns:
        match = re.search(pat, plain_text)
        if match:
            return match.group(0).strip()
    return None


def fetch_latest_20f_exposure(
    *,
    symbol: str = "ICICIBANK",
    user_agent: str | None = None,
    register: SourceRightsRegister | None = None,
    client: httpx.Client | None = None,
    rate_limiter: SecRateLimiter | None = None,
) -> SecFilingExtraction:
    """Extract loan-pricing passage via injected test client; blocks live runtime SEC requests."""
    reg = register or get_default_register()
    reg.require_operation_permitted(SEC_SOURCE_ID, "retrieval")

    sym = symbol.upper()
    cik = PILOT_SEC_CIKS.get(sym)
    if not cik:
        raise SecEdgarError(f"No SEC CIK registered for {sym}")

    if client is None:
        validate_sec_user_agent(user_agent, require_real_contact=True)
        raise SecEdgarError("Live SEC network requests are disabled in offline-first runtime; use approved EDGAR snapshots.")
    resolved_ua = (
        validate_sec_user_agent(user_agent, require_real_contact=True)
        if user_agent is not None
        else DEFAULT_SEC_USER_AGENT
    )

    headers = {"User-Agent": resolved_ua, "Accept-Encoding": "gzip, deflate"}
    own_client = client is None
    http = client or httpx.Client(timeout=20.0, headers=headers, follow_redirects=False)
    try:
        sub_url = f"https://data.sec.gov/submissions/CIK{cik}.json"
        deadline = time.monotonic() + 20.0
        r_sub = _bounded_sec_get(http, sub_url, headers, rate_limiter=rate_limiter, deadline=deadline)
        if r_sub.status_code != 200:
            raise SecEdgarError(f"SEC EDGAR submissions HTTP {r_sub.status_code}")
        recent = r_sub.json().get("filings", {}).get("recent", {})
        forms = recent.get("form") or []
        accs = recent.get("accessionNumber") or []
        dates = recent.get("filingDate") or []
        docs = recent.get("primaryDocument") or []

        idx = next((i for i, f in enumerate(forms) if f == "20-F"), None)
        if idx is None:
            raise SecEdgarError(f"No Form 20-F found in recent SEC filings for {sym}")

        acc = str(accs[idx])
        fdate = str(dates[idx])
        doc = str(docs[idx])
        acc_nodash = acc.replace("-", "")
        cik_int = str(int(cik))
        filing_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{doc}"

        r_doc = _bounded_sec_get(http, filing_url, headers, rate_limiter=rate_limiter, deadline=deadline)
        if r_doc.status_code != 200:
            raise SecEdgarError(f"SEC EDGAR filing document HTTP {r_doc.status_code}")

        plain = _strip_html(r_doc.text)
        passage = extract_repo_exposure_passage(plain)
        if not passage:
            raise SecEdgarError(f"Expected Loan Pricing repo exposure passage not found in {acc}")

        now = datetime.now(timezone.utc)
        avail = datetime.combine(date.fromisoformat(fdate) + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
        content_hash = hashlib.sha256(passage.encode("utf-8")).hexdigest()
        ev_id = f"ev_sec_{sym.lower()}_{acc_nodash}"
        cl_id = f"cl_sec_{sym.lower()}_repo_loans"

        evidence = EvidenceRecord(
            evidence_id=ev_id,
            source_id=SEC_SOURCE_ID,
            company_id=sym,
            canonical_locator=filing_url,
            passage_locator=f"Form 20-F ({acc}, filed {fdate}) — Loan Pricing",
            permitted_excerpt=passage[:1000],
            origin_cluster=f"sec_edgar_{cik}_{acc_nodash}",
            content_hash=content_hash,
            published_at=avail,
            observed_at=avail,
            available_at=avail,
            retrieved_at=now,
            rights_version="2026-11-20",
            status="verified",
            reason="admitted_sec_edgar_20f_passage; availability conservatively inferred from filing date",
            flags=_rights_flags_from_register(reg, SEC_SOURCE_ID),
        )
        claim = ClaimRecord(
            claim_id=cl_id,
            entity_id=sym,
            claim_type="filing_fact",
            proposition=f"{sym} Form 20-F ({fdate}) links external-benchmark floating-rate retail/MSME loans to the RBI repo rate (reset at least quarterly).",
            value=None,
            unit="text",
            period=f"FY{fdate[:4]}",
            basis="consolidated_20f",
            support_status="verified",
        )
        return SecFilingExtraction(
            symbol=sym,
            cik=cik,
            form="20-F",
            accession_number=acc,
            filing_date=fdate,
            canonical_url=filing_url,
            evidence=evidence,
            claim=claim,
        )
    finally:
        if own_client:
            http.close()
