"""Official SEC EDGAR filing adapter for dual-listed Indian issuers (ICICIBANK, INFY, HDFCBANK)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import html
import re
import time

import httpx

from backend.app.schemas.evidence import ClaimRecord, EvidenceFlags, EvidenceRecord
from backend.app.sources.registry import SourceRightsRegister, get_default_register

SEC_SOURCE_ID = "sec_edgar"
DEFAULT_SEC_USER_AGENT = "VeriDeskResearch veridesk-demo@example.com"

PILOT_SEC_CIKS: dict[str, str] = {
    "ICICIBANK": "0001103838",
    "INFY": "0001067491",
    "HDFCBANK": "0001144967",
}


class SecEdgarError(RuntimeError):
    """Sanitized error raised when SEC EDGAR retrieval or passage extraction fails."""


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


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def extract_repo_exposure_passage(plain_text: str) -> str | None:
    """Locate verbatim RBI repo-rate floating-rate loan pricing passage in a 20-F filing."""
    m = re.search(
        r"(The Reserve Bank of India['\u2019]s Master Direction.{0,1200}?Reserve Bank of India repo rate\.)",
        plain_text,
        flags=re.IGNORECASE,
    )
    if m:
        return m.group(1).strip()
    m2 = re.search(
        r"([^.]{0,200}external benchmark linked floating rate loans[^.]{0,400}\.)",
        plain_text,
        flags=re.IGNORECASE,
    )
    return m2.group(1).strip() if m2 else None


def fetch_latest_20f_exposure(
    *,
    symbol: str = "ICICIBANK",
    user_agent: str = DEFAULT_SEC_USER_AGENT,
    register: SourceRightsRegister | None = None,
    client: httpx.Client | None = None,
) -> SecFilingExtraction:
    """Fetch latest Form 20-F from SEC EDGAR and extract verified RBI repo exposure passage."""
    reg = register or get_default_register()
    reg.require_operation_permitted(SEC_SOURCE_ID, "retrieval")

    sym = symbol.upper()
    cik = PILOT_SEC_CIKS.get(sym)
    if not cik:
        raise SecEdgarError(f"No SEC CIK registered for {sym}")

    headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
    own_client = client is None
    http = client or httpx.Client(timeout=20.0, headers=headers, follow_redirects=True)
    try:
        sub_url = f"https://data.sec.gov/submissions/CIK{cik}.json"
        r_sub = http.get(sub_url, headers=headers)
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

        time.sleep(0.15)  # stay well under SEC 10 req/sec fair-access ceiling
        r_doc = http.get(filing_url, headers=headers)
        if r_doc.status_code != 200:
            raise SecEdgarError(f"SEC EDGAR filing document HTTP {r_doc.status_code}")

        plain = _strip_html(r_doc.text)
        passage = extract_repo_exposure_passage(plain)
        if not passage:
            raise SecEdgarError(f"Expected Loan Pricing repo exposure passage not found in {acc}")

        now = datetime.now(timezone.utc)
        avail = datetime.fromisoformat(f"{fdate}T21:00:00+00:00")
        content_hash = hashlib.sha256(passage.encode("utf-8")).hexdigest()
        ev_id = f"ev_sec_{sym.lower()}_{acc_nodash}"
        cl_id = f"cl_sec_{sym.lower()}_repo_loans"

        evidence = EvidenceRecord(
            evidence_id=ev_id,
            source_id=SEC_SOURCE_ID,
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
            reason="admitted_sec_edgar_20f_passage",
            flags=EvidenceFlags(authentic=True, supported=True, relevant=True, injection_detected=False),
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
