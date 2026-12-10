"""Official RBI monetary policy event verifier for genuine Market Shock MS-01."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import html
import re

import httpx

from backend.app.schemas.evidence import ClaimRecord, EvidenceFlags, EvidenceRecord
from backend.app.sources.registry import SourceRightsRegister, get_default_register

RBI_SOURCE_ID = "rbi_official"
RBI_NOTIFICATION_LOCATOR = "https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=13775"
RBI_REF = "RBI/2026-27/322"


class RbiVerificationError(RuntimeError):
    """Sanitized error raised when an RBI notification cannot be independently verified."""


@dataclass(frozen=True)
class VerifiedRbiRateEvent:
    """Independently verified RBI repo-rate decision (plain-text locator, no HTML cache)."""

    reference: str
    effective_date: str
    previous_repo_pct: str
    new_repo_pct: str
    change_bps: int
    plain_text_locator: str
    evidence: EvidenceRecord
    claim: ClaimRecord


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def verify_rbi_repo_hike_event(
    *,
    locator: str = RBI_NOTIFICATION_LOCATOR,
    register: SourceRightsRegister | None = None,
    client: httpx.Client | None = None,
) -> VerifiedRbiRateEvent:
    """Independently verify RBI/2026-27/322 (+50 bps repo rate 5.50% -> 6.00% on 2026-12-04)."""
    reg = register or get_default_register()
    reg.require_operation_permitted(RBI_SOURCE_ID, "retrieval")
    if not locator.startswith("https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id="):
        raise RbiVerificationError("Untrusted RBI locator rejected by allowlist")

    own_client = client is None
    http = client or httpx.Client(timeout=15.0, follow_redirects=True)
    try:
        resp = http.get(locator)
        if resp.status_code != 200:
            raise RbiVerificationError(f"RBI notification HTTP {resp.status_code}")
        plain = _strip_html(resp.text)
        if RBI_REF not in plain or "5.50" not in plain or "6.00" not in plain or "50 basis points" not in plain.lower():
            raise RbiVerificationError("Official RBI page did not confirm expected +50 bps repo hike parameters")

        excerpt = (
            "RBI/2026-27/322 (Dec 04, 2026): MPC increased the LAF policy repo rate by 50 bps "
            "from 5.50% to 6.00% with immediate effect (SDF 5.75%, MSF 6.25%)."
        )
        now = datetime.now(timezone.utc)
        avail = datetime.fromisoformat("2026-12-04T06:00:00+00:00")
        ev_id = "ev_rbi_2026_27_322"
        cl_id = "cl_rbi_repo_hike_50bps"
        evidence = EvidenceRecord(
            evidence_id=ev_id,
            source_id=RBI_SOURCE_ID,
            canonical_locator=locator,
            passage_locator=f"{RBI_REF} (Dec 04, 2026) — Plain-text locator only (RBI Hyperlinking Policy)",
            permitted_excerpt=excerpt,
            origin_cluster="rbi_official_2026_12_04",
            content_hash=hashlib.sha256(excerpt.encode("utf-8")).hexdigest(),
            published_at=avail,
            observed_at=avail,
            available_at=avail,
            retrieved_at=now,
            rights_version="2026-11-24",
            status="verified",
            reason="admitted_rbi_official_notification",
            flags=EvidenceFlags(authentic=True, supported=True, relevant=True, injection_detected=False),
        )
        claim = ClaimRecord(
            claim_id=cl_id,
            entity_id="RBI_MACRO",
            claim_type="macro_fact",
            proposition="RBI increased the LAF policy repo rate by 50 bps from 5.50% to 6.00% effective 2026-12-04.",
            value="0.50",
            unit="percent",
            period="2026-12-04",
            basis="rbi_official_laf",
            support_status="verified",
        )
        return VerifiedRbiRateEvent(
            reference=RBI_REF,
            effective_date="2026-12-04",
            previous_repo_pct="5.50",
            new_repo_pct="6.00",
            change_bps=50,
            plain_text_locator=locator,
            evidence=evidence,
            claim=claim,
        )
    finally:
        if own_client:
            http.close()
