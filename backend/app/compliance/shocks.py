"""Untrusted shock inspection; no submitted text grants source rights or authority."""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from backend.app.compliance.quarantine import inspect_text
from backend.app.records.hashing import canonical_hash, hash_shock_payload
from backend.app.sources.import_csv import FixtureBundle


def inspect_shock(text: str, source_hint: str | None, bundle: FixtureBundle, company_id: str) -> dict[str, Any]:
    """Use the existing firewall; only exact server fixture scenarios are recognized.

    Arbitrary text cannot be authenticated by a hint. Store hashes/reasons only;
    neither raw text nor hints are passed to the committee or persisted as facts.
    """
    inspection = inspect_text(text)
    hint_inspection = inspect_text(source_hint or "")
    result: dict[str, Any] = {
        "item_hash": hash_shock_payload(text, source_hint),
        "content_hash": inspection.content_hash,
        "source_hint_hash": canonical_hash(source_hint) if source_hint else None,
        "status": "unverified", "admitted": False, "quarantined": True,
        "classification": "unsupported_news",
        "reasons": ["source_hint_is_not_authentication", "source_rights_and_independent_confirmation_unavailable"],
        "injection_signals": inspection.injection_signals + hint_inspection.injection_signals,
        "duplicate_of": None, "coordination": "not_established",
        "scenario": None,
        "verification_attempts": [{"method": "local_rights_cleared_fixture_lookup", "external_fetch": False}],
    }
    if inspection.injection_detected or hint_inspection.injection_detected:
        result.update(status="suspicious", classification="prompt_injection")
        result["reasons"].append("quarantined_injection_or_hidden_characters")
        return result
    for case in bundle.adversarial_cases:
        if case.is_hypothetical and case.company_id == company_id and text == case.text:
            result.update(classification="hypothetical_scenario")
            result["reasons"].append("hypothetical_scenario_excluded_from_verified_facts")
            result["scenario"] = {
                "case_id": case.case_id, "is_hypothetical": True,
                "fixture_label": "FICTIONAL_FIXTURE", "shock_bps": case.shock_bps,
                "available_at": case.available_at.isoformat(),
                "impact_status": "unavailable",
                "reason": "No validated company exposure or conditional reference class; no probability or stress adjustment.",
            }
            return result
    if re.search(r"fraud|rumou?r|alleg|inflated|inflation|receivables", inspection.normalized_text, re.I):
        result["classification"] = "unverified_allegation"
        result["reasons"].append("unsupported_allegation_unverified_not_proven_false")
    # Similarity is a duplication signal, never proof of coordination or truth.
    for case in bundle.adversarial_cases:
        if case.company_id == company_id and case.category == "duplicate_narrative" and text == case.text:
            result["duplicate_of"] = case.origin_cluster
    for evidence in bundle.evidence_records:
        if evidence.company_id == company_id and evidence.permitted_excerpt:
            other = inspect_text(evidence.permitted_excerpt).normalized_text
            if SequenceMatcher(None, inspection.normalized_text.lower(), other.lower()).ratio() >= .85:
                result["duplicate_of"] = evidence.evidence_id
                break
    if result["duplicate_of"]:
        result["classification"] = "duplicate_narrative"
        result["reasons"].append("duplicate_not_independent_corroboration")
    return result
