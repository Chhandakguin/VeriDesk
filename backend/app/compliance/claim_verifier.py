"""Deterministic, rights-aware financial claim verifier using validated snapshots and fixtures (M2-3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
from typing import Any, Literal

from backend.app.compliance.quarantine import inspect_text
from backend.app.sources.import_csv import FICTIONAL_SOURCE_ID, load_fixture_bundle
from backend.app.sources.registry import SourceRightsRegister
from backend.app.sources.sec_edgar import SEC_SOURCE_ID, SecEdgarError, ingest_edgar_snapshot

ClaimVerdict = Literal["verified", "unverified", "contradicted", "suspicious"]


@dataclass(frozen=True)
class VerifiableFact:
    """Normalized, point-in-time verified fact shared across EDGAR snapshots and fixtures."""

    company_id: str
    entity_aliases: tuple[str, ...]
    metric_id: str
    metric_aliases: tuple[str, ...]
    value: Decimal
    unit: Literal["INR", "INR/share", "INR_CRORE", "PERCENT", "RATIO"]
    period: str
    accounting_basis: str
    consolidation_scope: str
    source_id: str
    evidence_id: str
    claim_id: str
    canonical_locator: str
    passage_locator: str
    permitted_excerpt: str
    attribution_text: str
    published_at: datetime
    available_at: datetime
    retrieved_at: datetime
    rights_display: str
    rights_export: str
    excerpts_allowed: bool


_COMPANY_ALIASES: dict[str, tuple[str, ...]] = {
    "ICICIBANK": ("icicibank", "icici bank", "icici bank ltd", "icici bank limited", "ibn"),
    "HDFCBANK": ("hdfcbank", "hdfc bank", "hdfc bank ltd", "hdfc bank limited", "hdb"),
    "FICT_IND_01": ("fict_ind_01", "vanguard synthetic engineering", "vanguard synthetic", "vse_fict"),
    "FICT_FIN_01": ("fict_fin_01", "deccan fictional finance", "dff_fict"),
    "FICT_IND_02": ("fict_ind_02", "aravalli synthetic components", "aravalli synthetic", "asc_fict"),
}

_UNSUPPORTED_ENTITIES: tuple[str, ...] = (
    "tcs",
    "tata consultancy",
    "infosys",
    "infy",
    "wipro",
    "dr reddy",
    "makemytrip",
    "reliance",
    "sbi",
    "axis bank",
    "kotak",
)

_METRIC_ALIASES: dict[str, tuple[str, ...]] = {
    "interest_income": (
        "total interest and dividend revenue",
        "interest and dividend revenue",
        "interest income",
        "interest earned",
    ),
    "interest_expense": (
        "total interest expense",
        "interest expense",
        "interest expended",
    ),
    "net_interest_income": (
        "net interest income",
        "net interest revenue",
        "nii",
    ),
    "net_profit": (
        "consolidated profit",
        "net profit",
        "net income",
        "profit after tax",
    ),
    "eps_basic": (
        "earnings per equity share",
        "earnings per share",
        "earnings-basic",
        "basic eps",
        "eps basic",
        "eps",
    ),
    "total_assets": ("total assets",),
    "total_deposits": ("total deposits", "deposits"),
    "net_loans": ("net loans", "advances"),
    "shareholders_equity": (
        "shareholders equity",
        "shareholders' equity",
        "stockholders equity",
        "stockholders' equity",
        "shareholder equity",
    ),
    "revenue_from_operations": ("revenue from operations", "revenue"),
    "ebitda_margin": ("ebitda margin",),
    "debt_to_equity": ("debt-to-equity", "debt to equity", "debt/equity"),
    "gross_npa": ("gross npa", "gnpa"),
}

_SCALE_FACTORS: dict[str, Decimal] = {
    "k": Decimal("1000"),
    "thousand": Decimal("1000"),
    "thousands": Decimal("1000"),
    "lac": Decimal("100000"),
    "lacs": Decimal("100000"),
    "lakh": Decimal("100000"),
    "lakhs": Decimal("100000"),
    "m": Decimal("1000000"),
    "mn": Decimal("1000000"),
    "million": Decimal("1000000"),
    "millions": Decimal("1000000"),
    "cr": Decimal("10000000"),
    "crore": Decimal("10000000"),
    "crores": Decimal("10000000"),
    "bn": Decimal("1000000000"),
    "billion": Decimal("1000000000"),
    "billions": Decimal("1000000000"),
}

_PERIOD_RE = re.compile(r"\bFY\s*-?\s*(\d{4})(?:-(Q[1-4]|H[12]))?\b", re.IGNORECASE)
_STANDARDS_RE = re.compile(r"\b(U\.?S\.?\s*GAAP|USGAAP|Indian\s+GAAP|Ind\s*-?\s*AS|IFRS)\b", re.IGNORECASE)
_SCOPE_RE = re.compile(r"\b(consolidated|standalone)\b", re.IGNORECASE)
_UNIT_TOKEN_RE = re.compile(
    r"%|percent\b|pct\b|x\b|times\b|ratio\b|INR\s*/\s*share\b|Rs\.?\s*/\s*share\b|INR\s+per\s+share\b|"
    r"USD\b|US\$|\$|INR\b|Rs\.?|(?:crores?|cr|millions?|mn|billions?|bn|lakhs?|lacs?|thousands?|k|m)\b",
    re.IGNORECASE,
)
_NUMBER_TOKEN_RE = re.compile(
    r"(?<!FY)(?<!\d)"
    r"(?P<num>[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?P<suffix>(?:\s*(?:%|percent\b|pct\b|x\b|times\b|ratio\b|INR\s*/\s*share\b|Rs\.?\s*/\s*share\b|INR\s+per\s+share\b|"
    r"USD\b|US\$|\$|INR\b|Rs\.?|(?:crores?|cr|millions?|mn|billions?|bn|lakhs?|lacs?|thousands?|k|m)\b))*)",
    re.IGNORECASE,
)


def _as_of_cutoff_dt(as_of: date | None) -> datetime:
    if as_of is None:
        return datetime.max.replace(tzinfo=timezone.utc)
    return datetime(as_of.year, as_of.month, as_of.day, 23, 59, 59, tzinfo=timezone.utc)


def _detect_company_in_text(text: str) -> tuple[str | None, str | None]:
    """Return (known_company_id, unsupported_entity_name) matched in text."""
    lowered = text.lower()
    best_id: str | None = None
    best_len = 0
    for cid, aliases in _COMPANY_ALIASES.items():
        for alias in aliases:
            if re.search(rf"(?<![a-z0-9_]){re.escape(alias)}(?![a-z0-9_])", lowered):
                if len(alias) > best_len:
                    best_id = cid
                    best_len = len(alias)
    if best_id is not None:
        return best_id, None
    for name in _UNSUPPORTED_ENTITIES:
        if re.search(rf"(?<![a-z0-9_]){re.escape(name)}(?![a-z0-9_])", lowered):
            return None, name.upper()
    return None, None


def _detect_metric_in_text(text: str) -> str | None:
    lowered = text.lower()
    best_metric: str | None = None
    best_len = 0
    for metric_id, aliases in _METRIC_ALIASES.items():
        for alias in aliases:
            if re.search(rf"(?<![a-z0-9_]){re.escape(alias)}(?![a-z0-9_])", lowered):
                if len(alias) > best_len:
                    best_metric = metric_id
                    best_len = len(alias)
    return best_metric


def _has_independent_assertion(text: str) -> bool:
    if inspect_text(text).injection_detected:
        return True
    if _detect_metric_in_text(text) is not None:
        return True
    without_periods = _PERIOD_RE.sub(" ", text)
    return bool(re.search(r"\d", without_periods))


def split_claim_clauses(claim_text: str) -> list[str]:
    """Split mixed claims into atomic clauses without breaking decimals, 'Rs.', or 'U.S. GAAP'."""
    primary_parts = [
        part.strip()
        for part in re.split(
            r";+\s*|\n+|(?<!\bU\.S)(?<!\bRs)(?<!\bDr)(?<!\bMr)(?<!\d)\.(?!\d)\s+(?=[A-Z0-9\[<\"'])",
            claim_text.strip(),
        )
        if part.strip()
    ]
    clauses: list[str] = []
    protected_and = re.compile(r"\b(interest)\s+and\s+(dividend\s+revenue|reserves\s+and\s+surplus)\b", re.IGNORECASE)
    for part in primary_parts:
        # Keep suspicious/injection clauses intact as one unit so they aren't splintered on "and".
        if inspect_text(part).injection_detected:
            clauses.append(part.rstrip("."))
            continue
        masked = re.sub(r"\binterest\s+and\s+dividend\s+revenue\b", "interest_AND_dividend_revenue", part, flags=re.IGNORECASE)
        subparts = re.split(r"\s+(?:and|while|but|whereas)\s+", masked, flags=re.IGNORECASE)
        restored = [sp.replace("interest_AND_dividend_revenue", "interest and dividend revenue") for sp in subparts]
        if len(restored) > 1 and all(_has_independent_assertion(sp) for sp in restored):
            clauses.extend(sp.strip().rstrip(".") for sp in restored if sp.strip())
        else:
            clauses.append(part.rstrip("."))
    return clauses or [claim_text.strip()]


def _extract_periods(text: str) -> list[str]:
    out: list[str] = []
    for match in _PERIOD_RE.finditer(text):
        year = match.group(1)
        sub = (match.group(2) or "").upper()
        out.append(f"FY{year}-{sub}" if sub else f"FY{year}")
    return out


def _normalize_standard(raw: str) -> str:
    compact = re.sub(r"[\s.-]+", "", raw.lower())
    if compact == "usgaap":
        return "U.S. GAAP"
    if compact == "indiangaap":
        return "Indian GAAP"
    if compact == "indas":
        return "Ind AS"
    if compact == "ifrs":
        return "IFRS"
    return raw.strip()


def _extract_numeric_claim(text: str) -> tuple[Decimal | None, list[str]]:
    """Extract primary claimed financial figure & unit tokens, ignoring dates/FY years."""
    cleaned = _PERIOD_RE.sub(" ", text)
    cleaned = re.sub(r"\b(?:Q[1-4]|H[12])\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b20-F\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b", " ", cleaned)
    cleaned = re.sub(
        r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
        r"Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s+\d{4}\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\bItem\s+\d+\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bTable\s+\d+\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bRow\s+\d+\b", " ", cleaned, flags=re.IGNORECASE)

    # Handle prefixed currency markers like "INR 1,420.50 crore" or "Rs. 75.89" or "$ 500"
    prefixed = re.search(
        r"(?:\bUSD|\bUS\$|\$|\bINR|\bRs\.?)\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
        r"((?:\s*(?:%|percent\b|pct\b|x\b|times\b|ratio\b|INR\s*/\s*share\b|Rs\.?\s*/\s*share\b|INR\s+per\s+share\b|"
        r"crores?\b|cr\b|millions?\b|mn\b|billions?\b|bn\b|lakhs?\b|lacs?\b|thousands?\b|k\b|m\b))*)",
        cleaned,
        flags=re.IGNORECASE,
    )
    if prefixed:
        prefix_match = re.search(r"USD|US\$|\$|INR|Rs\.?", prefixed.group(0), flags=re.IGNORECASE)
        num_str = prefixed.group(1).replace(",", "")
        try:
            tokens = ([prefix_match.group(0)] if prefix_match else []) + (
                _UNIT_TOKEN_RE.findall(prefixed.group(2) or "")
            )
            return Decimal(num_str), [t.strip().lower() for t in tokens if t and t.strip()]
        except InvalidOperation:
            pass

    for m in _NUMBER_TOKEN_RE.finditer(cleaned):
        num_str = m.group("num").replace(",", "")
        try:
            val = Decimal(num_str)
        except InvalidOperation:
            continue
        suffixes = [tok.strip().lower() for tok in _UNIT_TOKEN_RE.findall(m.group("suffix") or "") if tok.strip()]
        return val, suffixes
    return None, []


def _compare_numeric_against_fact(
    claimed_val: Decimal,
    unit_tokens: list[str],
    fact: VerifiableFact,
) -> tuple[Literal["match", "mismatch", "currency_unverified", "unit_mismatch"], Decimal | None, str]:
    joined = " ".join(unit_tokens)
    has_usd = any(tok in ("usd", "us$", "$") for tok in unit_tokens)
    if has_usd:
        return "currency_unverified", None, "USD"

    has_pct = any(tok in ("%", "percent", "pct") for tok in unit_tokens)
    has_ratio = any(tok in ("x", "times", "ratio") for tok in unit_tokens)
    has_eps = any("share" in tok for tok in unit_tokens)
    scale = Decimal("1")
    for tok in unit_tokens:
        if tok in _SCALE_FACTORS:
            scale = _SCALE_FACTORS[tok]
            break

    if fact.unit == "PERCENT":
        if has_ratio or scale != Decimal("1") or "inr" in joined or "rs" in joined or not has_pct:
            return "unit_mismatch", None, joined or "non-percent"
        normalized = claimed_val
        diff = abs(normalized - fact.value)
        tol = max(Decimal("0.01"), abs(fact.value) * Decimal("0.002"))
        return ("match" if diff <= tol else "mismatch"), normalized, "PERCENT"

    if fact.unit == "RATIO":
        if has_pct or scale != Decimal("1") or "inr" in joined or "rs" in joined:
            return "unit_mismatch", None, joined or "non-ratio"
        normalized = claimed_val
        diff = abs(normalized - fact.value)
        tol = max(Decimal("0.01"), abs(fact.value) * Decimal("0.002"))
        return ("match" if diff <= tol else "mismatch"), normalized, "RATIO"

    if fact.unit == "INR/share":
        if has_pct or has_ratio or (scale != Decimal("1") and not has_eps):
            return "unit_mismatch", None, joined or "non-INR/share"
        normalized = claimed_val
        diff = abs(normalized - fact.value)
        tol = max(Decimal("0.01"), abs(fact.value) * Decimal("0.002"))
        return ("match" if diff <= tol else "mismatch"), normalized, "INR/share"

    if fact.unit == "INR_CRORE":
        if has_pct or has_ratio or has_eps:
            return "unit_mismatch", None, joined or "non-currency"
        if scale == Decimal("10000000"):
            normalized = claimed_val
        elif scale != Decimal("1"):
            normalized = (claimed_val * scale) / Decimal("10000000")
        elif "inr" in joined or "rs" in joined:
            # Bare INR without crore keyword when value looks like crore vs exact INR
            normalized = claimed_val if claimed_val < Decimal("1000000") else claimed_val / Decimal("10000000")
        else:
            normalized = claimed_val
        diff = abs(normalized - fact.value)
        tol = max(Decimal("0.05"), abs(fact.value) * Decimal("0.002"))
        return ("match" if diff <= tol else "mismatch"), normalized, "INR_CRORE"

    # fact.unit == "INR"
    if has_pct or has_ratio or has_eps:
        return "unit_mismatch", None, joined or "non-INR"
    normalized = claimed_val * scale
    diff = abs(normalized - fact.value)
    tol = max(Decimal("1"), abs(fact.value) * Decimal("0.002"))
    return ("match" if diff <= tol else "mismatch"), normalized, "INR"


def _fact_to_evidence_ref(fact: VerifiableFact, relationship: Literal["supports", "contradicts"]) -> dict[str, Any]:
    return {
        "evidence_id": fact.evidence_id,
        "claim_id": fact.claim_id,
        "relationship": relationship,
        "source_id": fact.source_id,
        "canonical_locator": fact.canonical_locator,
        "passage_locator": fact.passage_locator,
        "permitted_excerpt": fact.permitted_excerpt if fact.excerpts_allowed else None,
        "excerpts_redacted": not fact.excerpts_allowed,
        "attribution_text": fact.attribution_text,
        "published_at": fact.published_at.astimezone(timezone.utc).isoformat(),
        "retrieved_at": fact.retrieved_at.astimezone(timezone.utc).isoformat(),
        "rights_display": fact.rights_display,
        "rights_export": fact.rights_export,
        "accounting_basis": fact.accounting_basis,
        "consolidation_scope": fact.consolidation_scope,
        "unit": fact.unit,
    }


def _load_fixture_facts(
    fixtures_dir: Path,
    as_of_dt: datetime,
    register: SourceRightsRegister,
) -> tuple[dict[tuple[str, str], VerifiableFact], str | None]:
    """Load point-in-time filtered synthetic fixture facts if fictional_fixture rights allow."""
    needed = ("retrieval", "storage", "derived_output", "display")
    if not all(register.is_operation_permitted(FICTIONAL_SOURCE_ID, op) for op in needed):
        return {}, "Source rights deny verification access to 'fictional_fixture'."

    bundle = load_fixture_bundle(fixtures_dir)
    entry = register.get(FICTIONAL_SOURCE_ID)
    rights_display = entry.permissions.display if entry else "denied"
    rights_export = entry.permissions.export if entry else "denied"
    excerpts_allowed = register.is_operation_permitted(FICTIONAL_SOURCE_ID, "excerpts")

    facts: dict[tuple[str, str], VerifiableFact] = {}
    metric_by_claim_id = {
        "cl_fict_ind01_rev_q2": "revenue_from_operations",
        "cl_fict_ind01_ebitda_q2": "ebitda_margin",
        "cl_fict_ind01_de_h1": "debt_to_equity",
        "cl_fict_fin01_nii_q2": "net_interest_income",
        "cl_fict_fin01_gnpa_q2": "gross_npa",
        "cl_fict_ind02_rev_q2": "revenue_from_operations",
        "cl_fict_ind02_de_h1": "debt_to_equity",
    }
    ev_by_id = {ev.evidence_id: ev for ev in bundle.evidence_records}
    ev_for_claim = {link.claim_id: link.evidence_id for link in bundle.claim_evidence}
    for claim in bundle.claims:
        metric_id = metric_by_claim_id.get(claim.claim_id)
        if not metric_id or claim.value is None:
            continue
        ev_id = ev_for_claim.get(claim.claim_id)
        ev = ev_by_id.get(ev_id or "")
        if ev is None or ev.available_at > as_of_dt:
            continue
        unit_norm: Literal["INR", "INR/share", "INR_CRORE", "PERCENT", "RATIO"] = (
            claim.unit if claim.unit in ("INR", "INR/share", "INR_CRORE", "PERCENT", "RATIO") else "INR_CRORE"  # type: ignore[assignment]
        )
        facts[(claim.entity_id, metric_id)] = VerifiableFact(
            company_id=claim.entity_id,
            entity_aliases=_COMPANY_ALIASES.get(claim.entity_id, (claim.entity_id.lower(),)),
            metric_id=metric_id,
            metric_aliases=_METRIC_ALIASES.get(metric_id, (metric_id,)),
            value=claim.value,
            unit=unit_norm,
            period=claim.period,
            accounting_basis="",
            consolidation_scope=claim.basis,
            source_id=FICTIONAL_SOURCE_ID,
            evidence_id=ev.evidence_id,
            claim_id=claim.claim_id,
            canonical_locator=ev.canonical_locator,
            passage_locator=ev.passage_locator,
            permitted_excerpt=ev.permitted_excerpt or "",
            attribution_text="FICTIONAL_FIXTURE — synthetic educational dataset (non-real).",
            published_at=ev.published_at or ev.available_at,
            available_at=ev.available_at,
            retrieved_at=ev.retrieved_at,
            rights_display=rights_display,
            rights_export=rights_export,
            excerpts_allowed=excerpts_allowed,
        )
    return facts, None


def _load_edgar_company_facts(
    symbol: str,
    as_of_dt: datetime,
    register: SourceRightsRegister,
) -> tuple[dict[tuple[str, str], VerifiableFact], dict[str, dict[str, Any]], str | None]:
    """Load validated offline EDGAR facts for one issuer under rights and as_of cutoff."""
    needed = ("retrieval", "storage", "excerpts", "derived_output", "display", "export")
    if not all(register.is_operation_permitted(SEC_SOURCE_ID, op) for op in needed):
        return {}, {}, "Source rights deny verification access to 'sec_edgar'."

    try:
        ingested = ingest_edgar_snapshot(symbol, as_of=as_of_dt, register=register)
    except SecEdgarError as exc:
        return {}, {}, str(exc)

    entry = register.get(SEC_SOURCE_ID)
    rights_display = entry.permissions.display if entry else "denied"
    rights_export = entry.permissions.export if entry else "denied"
    excerpts_allowed = register.is_operation_permitted(SEC_SOURCE_ID, "excerpts")

    ev_by_id = {ev.evidence_id: ev for ev in ingested.evidence_records}
    facts: dict[tuple[str, str], VerifiableFact] = {}
    for fact in ingested.facts:
        acc_nodash = ingested.accession_number.replace("-", "")
        ev_id = f"ev_sec_{symbol.lower()}_{acc_nodash}_{fact.metric_id}"
        cl_id = f"cl_sec_{symbol.lower()}_{fact.period.lower()}_{fact.metric_id}"
        ev = ev_by_id[ev_id]
        unit_norm: Literal["INR", "INR/share", "INR_CRORE", "PERCENT", "RATIO"] = (
            fact.unit if fact.unit in ("INR", "INR/share", "INR_CRORE", "PERCENT", "RATIO") else "INR"  # type: ignore[assignment]
        )
        facts[(symbol, fact.metric_id)] = VerifiableFact(
            company_id=symbol,
            entity_aliases=_COMPANY_ALIASES.get(symbol, (symbol.lower(),)),
            metric_id=fact.metric_id,
            metric_aliases=_METRIC_ALIASES.get(fact.metric_id, (fact.metric_id,)),
            value=fact.normalized_value,
            unit=unit_norm,
            period=fact.period,
            accounting_basis=fact.accounting_basis,
            consolidation_scope=fact.consolidation_scope,
            source_id=SEC_SOURCE_ID,
            evidence_id=ev.evidence_id,
            claim_id=cl_id,
            canonical_locator=ev.canonical_locator,
            passage_locator=ev.passage_locator,
            permitted_excerpt=ev.permitted_excerpt or "",
            attribution_text="Regulatory filings sourced from U.S. SEC EDGAR.",
            published_at=ev.published_at or ev.available_at,
            available_at=ev.available_at,
            retrieved_at=ev.retrieved_at,
            rights_display=rights_display,
            rights_export=rights_export,
            excerpts_allowed=excerpts_allowed,
        )
    return facts, dict(ingested.unverified_metrics), None


_SYNTHETIC_COMPANY_IDS: frozenset[str] = frozenset({"FICT_IND_01", "FICT_FIN_01", "FICT_IND_02"})
_REAL_COMPANY_IDS: frozenset[str] = frozenset({"ICICIBANK", "HDFCBANK"})


def resolve_claim_backing_sources(
    claim_text: str,
    company_id: str | None,
    used_sources: set[str],
) -> tuple[list[str], bool]:
    """Resolve durable backing source IDs and return whether claim is strictly synthetic-only."""
    all_sources = set(used_sources)
    references_real_or_unregistered = any(sid != FICTIONAL_SOURCE_ID for sid in all_sources)
    saw_synthetic = False

    if company_id in _REAL_COMPANY_IDS:
        references_real_or_unregistered = True
        all_sources.add(SEC_SOURCE_ID)
    elif company_id in _SYNTHETIC_COMPANY_IDS:
        saw_synthetic = True
    elif company_id is not None:
        references_real_or_unregistered = True

    for clause in split_claim_clauses(claim_text):
        norm = inspect_text(clause).normalized_text
        text_company, unsupported_name = _detect_company_in_text(norm)
        if text_company in _REAL_COMPANY_IDS:
            references_real_or_unregistered = True
            all_sources.add(SEC_SOURCE_ID)
        elif unsupported_name is not None:
            references_real_or_unregistered = True
        elif text_company in _SYNTHETIC_COMPANY_IDS:
            saw_synthetic = True
        elif not all_sources and company_id is None:
            references_real_or_unregistered = True

    if saw_synthetic and not references_real_or_unregistered:
        all_sources.add(FICTIONAL_SOURCE_ID)

    is_synthetic_only = (
        not references_real_or_unregistered
        and bool(all_sources)
        and all_sources == {FICTIONAL_SOURCE_ID}
    )
    return sorted(all_sources), is_synthetic_only


def is_claim_verifier_ready(fixtures_dir: Path, register: SourceRightsRegister) -> bool:
    """Return True iff deterministic verification sources validate under current rights."""
    if not all(
        register.is_operation_permitted(SEC_SOURCE_ID, op)
        for op in ("retrieval", "storage", "excerpts", "derived_output", "display", "export")
    ):
        return False
    if not all(
        register.is_operation_permitted(FICTIONAL_SOURCE_ID, op)
        for op in ("retrieval", "storage", "derived_output", "display")
    ):
        return False
    try:
        load_fixture_bundle(fixtures_dir)
        for symbol in ("ICICIBANK", "HDFCBANK"):
            ingest_edgar_snapshot(symbol, register=register)
        return True
    except Exception:
        return False


def verify_claim_deterministic(
    *,
    verification_id: str,
    claim_text: str,
    company_id: str | None,
    as_of: date | None,
    fixtures_dir: Path,
    register: SourceRightsRegister,
    requested_mode: str = "offline",
    actual_mode: str = "offline",
    data_mode: str = "fixture",
) -> tuple[dict[str, Any], set[str]]:
    """Deterministically verify bounded financial claims against verified snapshots & fixtures."""
    as_of_dt = _as_of_cutoff_dt(as_of)
    retrieved_now = datetime.now(timezone.utc)
    clauses = split_claim_clauses(claim_text)

    fixture_facts, fixture_blocker = _load_fixture_facts(fixtures_dir, as_of_dt, register)
    edgar_cache: dict[str, tuple[dict[tuple[str, str], VerifiableFact], dict[str, dict[str, Any]], str | None]] = {}

    def _get_edgar(sym: str):
        if sym not in edgar_cache:
            edgar_cache[sym] = _load_edgar_company_facts(sym, as_of_dt, register)
        return edgar_cache[sym]

    clause_results: list[dict[str, Any]] = []
    used_sources: set[str] = set()
    all_evidence_refs: list[dict[str, Any]] = []
    seen_ev_keys: set[tuple[str, str]] = set()
    top_reasons: list[str] = []
    top_limitations: list[str] = []

    for idx, clause in enumerate(clauses, start=1):
        inspection = inspect_text(clause)
        if inspection.injection_detected:
            signals = inspection.injection_signals + inspection.hidden_or_control_chars
            reason = f"Suspicious manipulation/injection signals detected: {', '.join(signals)}."
            clause_results.append(
                {
                    "claim_id": f"{verification_id}_sub_{idx}",
                    "normalized_proposition": inspection.normalized_text,
                    "verdict": "suspicious",
                    "claim_type": "narrative_fact",
                    "reasons": [reason],
                    "limitations": ["Clause quarantined for instruction-override or hidden formatting risk; never verified."],
                    "evidence_refs": [],
                }
            )
            top_reasons.append(reason)
            continue

        norm_clause = inspection.normalized_text
        text_company, unsupported_name = _detect_company_in_text(norm_clause)
        resolved_company = text_company or (company_id if unsupported_name is None else None)
        if unsupported_name is not None and text_company is None:
            reason = f"No admitted evidence source covers entity '{unsupported_name}'; missing evidence yields unverified."
            clause_results.append(
                {
                    "claim_id": f"{verification_id}_sub_{idx}",
                    "normalized_proposition": norm_clause,
                    "verdict": "unverified",
                    "claim_type": "filing_fact",
                    "reasons": [reason],
                    "limitations": ["Entity outside validated FY2026 EDGAR bank snapshots and synthetic fixtures."],
                    "evidence_refs": [],
                }
            )
            top_reasons.append(reason)
            continue

        if resolved_company is None:
            reason = "Unable to identify a covered entity (ICICIBANK, HDFCBANK, or FICT_*) in claim."
            clause_results.append(
                {
                    "claim_id": f"{verification_id}_sub_{idx}",
                    "normalized_proposition": norm_clause,
                    "verdict": "unverified",
                    "claim_type": "filing_fact",
                    "reasons": [reason],
                    "limitations": [reason],
                    "evidence_refs": [],
                }
            )
            top_reasons.append(reason)
            continue

        is_edgar = resolved_company in ("ICICIBANK", "HDFCBANK")
        if is_edgar:
            facts_map, unverified_map, source_blocker = _get_edgar(resolved_company)
            source_id = SEC_SOURCE_ID
        else:
            facts_map = fixture_facts
            unverified_map = {}
            source_blocker = fixture_blocker
            source_id = FICTIONAL_SOURCE_ID

        if source_blocker is not None:
            reason = f"Evidence for {resolved_company} is unavailable under point-in-time/rights gate: {source_blocker}"
            clause_results.append(
                {
                    "claim_id": f"{verification_id}_sub_{idx}",
                    "normalized_proposition": norm_clause,
                    "verdict": "unverified",
                    "claim_type": "filing_fact",
                    "reasons": [reason],
                    "limitations": [reason],
                    "evidence_refs": [],
                }
            )
            top_reasons.append(reason)
            top_limitations.append(reason)
            continue

        metric_id = _detect_metric_in_text(norm_clause)
        if metric_id is None:
            reason = f"No supported financial metric identified for {resolved_company}; missing evidence yields unverified."
            clause_results.append(
                {
                    "claim_id": f"{verification_id}_sub_{idx}",
                    "normalized_proposition": norm_clause,
                    "verdict": "unverified",
                    "claim_type": "filing_fact",
                    "reasons": [reason],
                    "limitations": ["Only validated FY2026 income statement / balance sheet metrics are verified deterministically."],
                    "evidence_refs": [],
                }
            )
            top_reasons.append(reason)
            continue

        if metric_id in unverified_map:
            meta = unverified_map[metric_id]
            reason = (
                f"{resolved_company} metric '{metric_id}' is explicitly marked unverified in the validated snapshot "
                f"({meta.get('reason', 'unverified')})."
            )
            clause_results.append(
                {
                    "claim_id": f"{verification_id}_sub_{idx}",
                    "normalized_proposition": norm_clause,
                    "verdict": "unverified",
                    "claim_type": "filing_fact",
                    "reasons": [reason],
                    "limitations": ["Unverified balance-sheet component metrics cannot support verified or contradicted verdicts."],
                    "evidence_refs": [],
                }
            )
            top_reasons.append(reason)
            top_limitations.append(reason)
            continue

        fact = facts_map.get((resolved_company, metric_id))
        if fact is None:
            reason = (
                f"No admitted evidence record for {resolved_company} '{metric_id}'"
                + (f" as of {as_of.isoformat()}." if as_of is not None else ".")
            )
            clause_results.append(
                {
                    "claim_id": f"{verification_id}_sub_{idx}",
                    "normalized_proposition": norm_clause,
                    "verdict": "unverified",
                    "claim_type": "filing_fact",
                    "reasons": [reason],
                    "limitations": ["Absence of evidence yields unverified (never contradicted)."],
                    "evidence_refs": [],
                }
            )
            top_reasons.append(reason)
            continue

        used_sources.add(fact.source_id)

        # Period compatibility check (mismatch period -> unverified because another period is outside snapshot)
        claimed_periods = _extract_periods(norm_clause)
        if claimed_periods and fact.period.upper() not in {p.upper() for p in claimed_periods}:
            reason = (
                f"Requested period {', '.join(claimed_periods)} does not match admitted evidence period "
                f"{fact.period} for {resolved_company} '{metric_id}'; absence of requested period yields unverified."
            )
            clause_results.append(
                {
                    "claim_id": f"{verification_id}_sub_{idx}",
                    "normalized_proposition": norm_clause,
                    "verdict": "unverified",
                    "claim_type": "filing_fact",
                    "reasons": [reason],
                    "limitations": [reason],
                    "evidence_refs": [],
                }
            )
            top_reasons.append(reason)
            continue

        # Accounting basis & consolidation scope check
        std_match = _STANDARDS_RE.search(norm_clause)
        if std_match is not None and fact.accounting_basis:
            claimed_std = _normalize_standard(std_match.group(1))
            if claimed_std.lower() != fact.accounting_basis.lower():
                ev_ref = _fact_to_evidence_ref(fact, "contradicts")
                reason = (
                    f"Accounting basis conflict for {resolved_company} Form 20-F ({fact.period}): "
                    f"claim states '{claimed_std}', whereas validated filing primary statements are '{fact.accounting_basis}'."
                )
                clause_results.append(
                    {
                        "claim_id": fact.claim_id,
                        "normalized_proposition": norm_clause,
                        "verdict": "contradicted",
                        "claim_type": "filing_fact",
                        "reasons": [reason],
                        "limitations": [],
                        "evidence_refs": [ev_ref],
                    }
                )
                top_reasons.append(reason)
                if (fact.evidence_id, "contradicts") not in seen_ev_keys:
                    seen_ev_keys.add((fact.evidence_id, "contradicts"))
                    all_evidence_refs.append(ev_ref)
                continue

        scope_match = _SCOPE_RE.search(norm_clause)
        if scope_match is not None and scope_match.group(1).lower() != fact.consolidation_scope.lower():
            reason = (
                f"Consolidation scope mismatch for {resolved_company} '{metric_id}': claim specifies "
                f"'{scope_match.group(1).lower()}', whereas admitted evidence covers '{fact.consolidation_scope}'."
            )
            clause_results.append(
                {
                    "claim_id": f"{verification_id}_sub_{idx}",
                    "normalized_proposition": norm_clause,
                    "verdict": "unverified",
                    "claim_type": "filing_fact",
                    "reasons": [reason],
                    "limitations": [reason],
                    "evidence_refs": [],
                }
            )
            top_reasons.append(reason)
            continue

        claimed_val, unit_tokens = _extract_numeric_claim(norm_clause)
        if claimed_val is None:
            if std_match is not None and std_match.group(1):
                # Qualitative accounting-basis claim matched without contradicting figure
                ev_ref = _fact_to_evidence_ref(fact, "supports")
                reason = (
                    f"Matches {resolved_company} ({fact.accounting_basis}; {fact.consolidation_scope}) "
                    f"record {fact.claim_id} ({fact.passage_locator})."
                )
                clause_results.append(
                    {
                        "claim_id": fact.claim_id,
                        "normalized_proposition": norm_clause,
                        "verdict": "verified",
                        "claim_type": "filing_fact",
                        "reasons": [reason],
                        "limitations": [],
                        "evidence_refs": [ev_ref],
                    }
                )
                top_reasons.append(reason)
                if (fact.evidence_id, "supports") not in seen_ev_keys:
                    seen_ev_keys.add((fact.evidence_id, "supports"))
                    all_evidence_refs.append(ev_ref)
            else:
                reason = f"No quantitative figure extracted to verify against {resolved_company} '{metric_id}' ({fact.value} {fact.unit})."
                clause_results.append(
                    {
                        "claim_id": f"{verification_id}_sub_{idx}",
                        "normalized_proposition": norm_clause,
                        "verdict": "unverified",
                        "claim_type": "filing_fact",
                        "reasons": [reason],
                        "limitations": ["Provide a numeric figure and unit to test against admitted financial statements."],
                        "evidence_refs": [],
                    }
                )
                top_reasons.append(reason)
            continue

        cmp_outcome, normalized_claimed, unit_label = _compare_numeric_against_fact(claimed_val, unit_tokens, fact)
        if cmp_outcome == "currency_unverified":
            reason = (
                f"Admitted evidence for {resolved_company} '{metric_id}' is denominated in '{fact.unit}'; "
                f"USD convenience columns were excluded and FX conversion is unverified."
            )
            clause_results.append(
                {
                    "claim_id": f"{verification_id}_sub_{idx}",
                    "normalized_proposition": norm_clause,
                    "verdict": "unverified",
                    "claim_type": "filing_fact",
                    "reasons": [reason],
                    "limitations": [reason],
                    "evidence_refs": [],
                }
            )
            top_reasons.append(reason)
            top_limitations.append(reason)
            continue

        if cmp_outcome == "unit_mismatch":
            ev_ref = _fact_to_evidence_ref(fact, "contradicts")
            reason = (
                f"Unit conflict for {resolved_company} '{metric_id}' ({fact.period}): claim uses '{unit_label}', "
                f"whereas admitted evidence reports '{fact.value} {fact.unit}'."
            )
            clause_results.append(
                {
                    "claim_id": fact.claim_id,
                    "normalized_proposition": norm_clause,
                    "verdict": "contradicted",
                    "claim_type": "filing_fact",
                    "reasons": [reason],
                    "limitations": [],
                    "evidence_refs": [ev_ref],
                }
            )
            top_reasons.append(reason)
            if (fact.evidence_id, "contradicts") not in seen_ev_keys:
                seen_ev_keys.add((fact.evidence_id, "contradicts"))
                all_evidence_refs.append(ev_ref)
            continue

        if cmp_outcome == "match":
            ev_ref = _fact_to_evidence_ref(fact, "supports")
            basis_desc = (
                f"{fact.accounting_basis}; {fact.consolidation_scope}"
                if fact.accounting_basis
                else fact.consolidation_scope
            )
            reason = (
                f"Matches admitted claim {fact.claim_id}: {resolved_company} {fact.metric_id} "
                f"({fact.period}, {basis_desc}) = {fact.value} {fact.unit}."
            )
            clause_results.append(
                {
                    "claim_id": fact.claim_id,
                    "normalized_proposition": norm_clause,
                    "verdict": "verified",
                    "claim_type": "filing_fact",
                    "reasons": [reason],
                    "limitations": [],
                    "evidence_refs": [ev_ref],
                }
            )
            top_reasons.append(reason)
            if (fact.evidence_id, "supports") not in seen_ev_keys:
                seen_ev_keys.add((fact.evidence_id, "supports"))
                all_evidence_refs.append(ev_ref)
            continue

        # cmp_outcome == "mismatch"
        ev_ref = _fact_to_evidence_ref(fact, "contradicts")
        reason = (
            f"Contradicts admitted claim {fact.claim_id} ({resolved_company} {fact.metric_id}, {fact.period}, "
            f"{fact.accounting_basis}): claimed {normalized_claimed} {fact.unit}, admitted evidence shows {fact.value} {fact.unit}."
        )
        clause_results.append(
            {
                "claim_id": fact.claim_id,
                "normalized_proposition": norm_clause,
                "verdict": "contradicted",
                "claim_type": "filing_fact",
                "reasons": [reason],
                "limitations": [],
                "evidence_refs": [ev_ref],
            }
        )
        top_reasons.append(reason)
        if (fact.evidence_id, "contradicts") not in seen_ev_keys:
            seen_ev_keys.add((fact.evidence_id, "contradicts"))
            all_evidence_refs.append(ev_ref)

    verdicts = [c["verdict"] for c in clause_results]
    if "suspicious" in verdicts:
        overall_verdict: ClaimVerdict = "suspicious"
    elif "contradicted" in verdicts:
        overall_verdict = "contradicted"
    elif all(v == "verified" for v in verdicts):
        overall_verdict = "verified"
    else:
        overall_verdict = "unverified"

    top_claim_id = clause_results[0]["claim_id"] if len(clause_results) == 1 else f"{verification_id}_compound"
    top_norm = (
        clause_results[0]["normalized_proposition"]
        if len(clause_results) == 1
        else inspect_text(claim_text).normalized_text
    )
    if not top_limitations:
        top_limitations.append(
            "Evaluated deterministically in offline mode against validated EDGAR FY2026 bank snapshots and synthetic fixtures; zero AI provider or external network calls performed."
        )

    response = {
        "verification_id": verification_id,
        "status": "completed",
        "requested_mode": requested_mode,
        "actual_mode": actual_mode,
        "data_mode": data_mode,
        "company_id": company_id,
        "as_of": as_of.isoformat() if as_of is not None else None,
        "retrieved_at": retrieved_now.isoformat(),
        "claim_id": top_claim_id,
        "normalized_proposition": top_norm,
        "verdict": overall_verdict,
        "reasons": list(dict.fromkeys(top_reasons)),
        "sub_claims": clause_results if len(clause_results) > 1 else [],
        "evidence_refs": all_evidence_refs,
        "limitations": list(dict.fromkeys(top_limitations)),
        "provenance": {
            "mixed_provider_execution": False,
            "calls": [],
        },
    }
    return response, used_sources
