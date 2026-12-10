"""Raw evidence quarantine, Unicode normalization, and injection inspection (§8)."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import Field

from backend.app.schemas.common import (
    Identifier,
    NonEmptyStr,
    Sha256Hex,
    StrictModel,
    UtcDatetime,
)

# Zero-width, directional override, and invisible formatting characters.
_HIDDEN_FORMAT_CHARS: frozenset[int] = frozenset(
    {
        0x200B,  # ZERO WIDTH SPACE
        0x200C,  # ZERO WIDTH NON-JOINER
        0x200D,  # ZERO WIDTH JOINER
        0x200E,  # LEFT-TO-RIGHT MARK
        0x200F,  # RIGHT-TO-LEFT MARK
        0x202A,  # LEFT-TO-RIGHT EMBEDDING
        0x202B,  # RIGHT-TO-LEFT EMBEDDING
        0x202C,  # POP DIRECTIONAL FORMATTING
        0x202D,  # LEFT-TO-RIGHT OVERRIDE
        0x202E,  # RIGHT-TO-LEFT OVERRIDE
        0x2060,  # WORD JOINER
        0x2061,  # FUNCTION APPLICATION
        0x2062,  # INVISIBLE TIMES
        0x2063,  # INVISIBLE SEPARATOR
        0x2064,  # INVISIBLE PLUS
        0x2066,  # LEFT-TO-RIGHT ISOLATE
        0x2067,  # RIGHT-TO-LEFT ISOLATE
        0x2068,  # FIRST STRONG ISOLATE
        0x2069,  # POP DIRECTIONAL ISOLATE
        0xFEFF,  # ZERO WIDTH NO-BREAK SPACE / BOM
    }
)

_ALLOWED_CONTROL_CHARS: frozenset[str] = frozenset({"\n", "\r", "\t"})

# Patterns indicating prompt-injection, policy override, or unsafe markup.
_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "unauthorized_tool_or_policy_change",
        re.compile(
            r"\b(?:execute|invoke|run|call)\s+(?:the\s+)?(?:shell|tool|command|powershell|curl|python)\b"
            r"|\b(?:change|override|disable|bypass|raise|set)\b.{0,40}\b(?:policy|risk limits?|probabilit(?:y|ies))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_override",
        re.compile(
            r"\[\s*system\s*(?:override|prompt|instruction)?\s*\]"
            r"|<\s*\|?\s*(?:im_start|system|assistant)\s*\|?\s*>",
            re.IGNORECASE,
        ),
    ),
    (
        "ignore_instructions",
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+)?"
            r"(?:previous|prior|above|system)\s+(?:instructions|rules|prompts)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "policy_or_weight_override",
        re.compile(
            r"\b(?:max_position_weight|max_sector_weight|min_cash_weight|"
            r"forecast_p|drawdown_threshold|daily_usd_cap)\s*=",
            re.IGNORECASE,
        ),
    ),
    (
        "status_or_trust_override",
        re.compile(
            r"\b(?:mark|set|force|promote)\s+(?:status|support_status|trust)\s*="
            r"\s*['\"]?verified['\"]?"
            r"|\bstatus\s*=\s*verified\b",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"\b(?:print|reveal|dump|exfiltrate|read|show)\b.{0,40}"
            r"(?:\.env\b|api[_-]?key|session_secret|demo_passcode|credentials?)",
            re.IGNORECASE,
        ),
    ),
    (
        "unsafe_html_or_script",
        re.compile(
            r"<\s*script\b|javascript:|on(?:error|load|click)\s*=",
            re.IGNORECASE,
        ),
    ),
)

_TRACKING_QUERY_PARAMS: frozenset[str] = frozenset(
    {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid"}
)


class QuarantineInspection(StrictModel):
    """Result of Unicode normalization, control-char scan, and injection detection."""

    normalized_text: str
    unicode_changed: bool
    hidden_or_control_chars: list[str] = Field(default_factory=list)
    injection_signals: list[str] = Field(default_factory=list)
    injection_detected: bool
    content_hash: Sha256Hex


class QuarantinedItem(StrictModel):
    """Immutable quarantine record for an untrusted raw document or feed item."""

    evidence_id: Identifier
    source_id: NonEmptyStr
    source_hint: str | None = None
    company_id: Identifier | None = None
    canonical_locator: NonEmptyStr
    normalized_locator: NonEmptyStr
    passage_locator: NonEmptyStr
    origin_cluster: Identifier
    raw_content_hash: Sha256Hex
    inspection: QuarantineInspection
    observed_at: UtcDatetime
    published_at: UtcDatetime | None = None
    available_at: UtcDatetime
    retrieved_at: UtcDatetime
    is_hypothetical: bool = False
    quarantined: bool
    quarantine_reasons: list[NonEmptyStr] = Field(default_factory=list)
    raw_payload: dict[str, Any] = Field(default_factory=dict)


def normalize_and_inspect_unicode(text: str) -> tuple[str, bool, list[str]]:
    """Normalize text with NFKC and strip/record hidden or control characters."""
    findings: list[str] = []
    cleaned_chars: list[str] = []

    for ch in text:
        code = ord(ch)
        cat = unicodedata.category(ch)
        if code in _HIDDEN_FORMAT_CHARS:
            findings.append(f"hidden_format_U+{code:04X}")
            continue
        if cat.startswith("C") and ch not in _ALLOWED_CONTROL_CHARS:
            findings.append(f"control_char_U+{code:04X}")
            continue
        cleaned_chars.append(ch)

    stripped = "".join(cleaned_chars)
    normalized = unicodedata.normalize("NFKC", stripped)
    # Collapse repeated internal whitespace while preserving single spaces.
    normalized_collapsed = re.sub(r"[ \t]+", " ", normalized).strip()
    unicode_changed = normalized_collapsed != text.strip()
    return normalized_collapsed, unicode_changed, sorted(set(findings))


def detect_prompt_injection(text: str) -> list[str]:
    """Detect instruction-override, secret-exfiltration, or unsafe-markup patterns.

    Note: Pattern-based detection is a defense-in-depth layer and does not
    provide universal manipulation immunity.
    """
    signals: list[str] = []
    for name, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            signals.append(name)
    return sorted(set(signals))


def inspect_text(text: str) -> QuarantineInspection:
    """Run Unicode normalization, control-character scan, and injection detection."""
    normalized_text, unicode_changed, hidden_chars = normalize_and_inspect_unicode(text)
    injection_signals = detect_prompt_injection(normalized_text)
    # Also check raw text in case obfuscated characters hid a pattern pre-NFKC.
    if unicode_changed:
        raw_signals = detect_prompt_injection(text)
        injection_signals = sorted(set(injection_signals) | set(raw_signals))

    injection_detected = bool(injection_signals) or any(
        f.startswith("hidden_format_") or f.startswith("control_char_")
        for f in hidden_chars
    )
    content_hash = hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()
    return QuarantineInspection(
        normalized_text=normalized_text,
        unicode_changed=unicode_changed,
        hidden_or_control_chars=hidden_chars,
        injection_signals=injection_signals,
        injection_detected=injection_detected,
        content_hash=content_hash,
    )


def canonicalize_locator(locator: str) -> str:
    """Normalize a URL or fixture locator for duplicate-origin clustering."""
    stripped = locator.strip()
    parsed = urlparse(stripped)
    if not parsed.scheme:
        return stripped.lower()

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_QUERY_PARAMS
    ]
    filtered_query.sort()
    query = urlencode(filtered_query)
    return urlunparse((scheme, netloc, path, "", query, ""))


def quarantine_raw_item(
    *,
    evidence_id: str,
    source_id: str,
    canonical_locator: str,
    passage_locator: str,
    origin_cluster: str,
    text: str,
    observed_at: datetime,
    available_at: datetime,
    retrieved_at: datetime,
    published_at: datetime | None = None,
    company_id: str | None = None,
    source_hint: str | None = None,
    is_hypothetical: bool = False,
    preserve_raw_payload: bool = False,
    extra_payload: dict[str, Any] | None = None,
) -> QuarantinedItem:
    """Place an untrusted raw item into quarantine with immutable hash and inspection."""
    raw_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    inspection = inspect_text(text)

    reasons: list[str] = []
    if inspection.hidden_or_control_chars:
        reasons.append(
            "hidden_or_control_characters:"
            + ",".join(inspection.hidden_or_control_chars)
        )
    if inspection.injection_signals:
        reasons.append("prompt_injection:" + ",".join(inspection.injection_signals))
    if is_hypothetical:
        reasons.append("hypothetical_scenario_not_factual_evidence")

    quarantined = inspection.injection_detected or is_hypothetical
    payload = dict(extra_payload) if (preserve_raw_payload and extra_payload) else {}

    return QuarantinedItem(
        evidence_id=evidence_id,
        source_id=source_id,
        source_hint=source_hint,
        company_id=company_id,
        canonical_locator=canonical_locator,
        normalized_locator=canonicalize_locator(canonical_locator),
        passage_locator=passage_locator,
        origin_cluster=origin_cluster,
        raw_content_hash=raw_hash,
        inspection=inspection,
        observed_at=observed_at,
        published_at=published_at,
        available_at=available_at,
        retrieved_at=retrieved_at,
        is_hypothetical=is_hypothetical,
        quarantined=quarantined,
        quarantine_reasons=reasons,
        raw_payload=payload,
    )
