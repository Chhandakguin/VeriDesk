"""Evidence admission, provenance/unit/period checks, and duplicate-origin clustering (§8)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import re
from typing import Any, Literal

from pydantic import Field

from backend.app.compliance.quarantine import (
    QuarantinedItem,
    canonicalize_locator,
    inspect_text,
    quarantine_raw_item,
)
from backend.app.schemas.agents import RoleInput
from backend.app.schemas.common import (
    FiniteDecimal,
    Identifier,
    NonEmptyStr,
    StrictModel,
    UtcDatetime,
)
from backend.app.schemas.evidence import (
    AdmissionStatus,
    ClaimEvidence,
    ClaimRecord,
    ClaimType,
    EvidenceFlags,
    EvidenceRecord,
    RightsFlag,
)
from backend.app.sources.registry import SourceRightsRegister

ALLOWED_UNITS: frozenset[str] = frozenset(
    {
        "INR_CRORE",
        "INR_LAKH",
        "INR",
        "INR_PAISE",
        "PERCENT",
        "RATIO",
        "BPS",
        "COUNT",
        "SHARES",
    }
)
ALLOWED_FILING_BASES: frozenset[str] = frozenset({"consolidated", "standalone"})
PERIOD_PATTERN = re.compile(r"^(?:FY\d{4}(?:-Q[1-4]|-H[1-2])?|\d{4}-\d{2}-\d{2})$")

RawClaimKind = ClaimType | Literal["inference", "allegation"]

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "by",
        "for",
        "from",
        "in",
        "is",
        "ltd",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "was",
        "with",
    }
)


class RawEvidenceCandidate(StrictModel):
    """Untrusted incoming evidence and claim candidate submitted to Compliance."""

    evidence_id: Identifier
    claim_id: Identifier
    source_id: NonEmptyStr
    source_hint: str | None = None
    company_id: Identifier | None = None
    entity_id: Identifier
    claim_type: RawClaimKind
    proposition: NonEmptyStr
    text: NonEmptyStr
    value: str | FiniteDecimal | int | None = None
    unit: str | None = None
    currency: str | None = None
    period: str | None = None
    basis: str | None = None
    canonical_locator: NonEmptyStr
    passage_locator: NonEmptyStr
    origin_cluster: Identifier
    observed_at: UtcDatetime
    published_at: UtcDatetime | None = None
    available_at: UtcDatetime
    retrieved_at: UtcDatetime
    rights_version: NonEmptyStr = "unknown"
    formula_version: str | None = None
    operand_ids: list[Identifier] = Field(default_factory=list)
    is_authentic: bool = True
    is_supported: bool = True
    is_relevant: bool = True
    is_allegation: bool = False
    independent_confirmation: bool = False
    is_contradicted: bool = False
    is_hypothetical: bool = False


class AdmissionDecision(StrictModel):
    """Audit decision for a single evidence/claim candidate."""

    evidence_id: Identifier
    claim_id: Identifier
    status: AdmissionStatus
    reason: NonEmptyStr
    admitted: bool
    origin_cluster: Identifier
    duplicate_of: Identifier | None = None
    flags: EvidenceFlags
    quarantined: bool = False


class OriginCluster(StrictModel):
    """Deduplicated origin cluster; repeated narratives count as one origin."""

    cluster_id: Identifier
    representative_evidence_id: Identifier
    representative_claim_id: Identifier | None = None
    member_evidence_ids: list[Identifier] = Field(default_factory=list)
    member_claim_ids: list[Identifier] = Field(default_factory=list)
    independent_origin_count: int = Field(ge=1)


class AdmissionResult(StrictModel):
    """Complete output of Compliance.admit()."""

    allowed_claims: list[ClaimRecord] = Field(default_factory=list)
    excluded_claims: list[ClaimRecord] = Field(default_factory=list)
    evidence_records: list[EvidenceRecord] = Field(default_factory=list)
    claim_evidence: list[ClaimEvidence] = Field(default_factory=list)
    decisions: list[AdmissionDecision] = Field(default_factory=list)
    quarantined_items: list[QuarantinedItem] = Field(default_factory=list)
    clusters: list[OriginCluster] = Field(default_factory=list)
    missing_categories: list[NonEmptyStr] = Field(default_factory=list)


def _tokenize_for_similarity(text: str) -> set[str]:
    tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
    return tokens - _STOPWORDS


def _jaccard_similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _resolve_rights_flags(
    registry: SourceRightsRegister,
    source_id: str,
) -> tuple[RightsFlag, RightsFlag, RightsFlag, RightsFlag, RightsFlag]:
    entry = registry.get(source_id)
    if entry is None:
        return ("unknown", "unknown", "unknown", "unknown", "unknown")
    if entry.excluded:
        return ("denied", "denied", "denied", "denied", "denied")
    perms = entry.permissions
    r_display: RightsFlag = (
        "allowed"
        if registry.is_operation_permitted(source_id, "display")
        else ("denied" if perms.display == "denied" or perms.display_export == "denied" else "unknown")
    )
    r_export: RightsFlag = (
        "allowed"
        if registry.is_operation_permitted(source_id, "export")
        else ("denied" if perms.export == "denied" or perms.display_export == "denied" else "unknown")
    )
    return (
        perms.retrieval,
        perms.storage,
        r_display,
        r_export,
        perms.model_transfer,
    )


def _check_provenance_and_metadata(
    candidate: RawEvidenceCandidate,
    *,
    as_of: datetime,
    expected_entity_id: str | None,
    allowed_macro_entities: set[str],
    expected_currency: str,
    expected_period: str | None,
) -> tuple[AdmissionStatus, str] | None:
    """Validate point-in-time availability, entity, period, currency, units, and basis."""
    if candidate.available_at > as_of:
        return ("unavailable", "post_cutoff_future_data")
    if candidate.observed_at > candidate.available_at:
        return ("unverified", "observed_after_available_at")
    if (
        candidate.published_at is not None
        and candidate.published_at > candidate.available_at
    ):
        return ("unverified", "published_after_available_at")

    if expected_entity_id is not None:
        is_macro = (
            candidate.claim_type == "macro_fact"
            and candidate.entity_id in allowed_macro_entities
        )
        if candidate.entity_id != expected_entity_id and not is_macro:
            return ("unverified", "entity_mismatch")

    if (
        candidate.company_id is not None
        and candidate.claim_type != "macro_fact"
        and candidate.company_id != candidate.entity_id
    ):
        return ("unverified", "entity_mismatch")

    if candidate.currency is not None and candidate.currency.upper() != expected_currency:
        return ("unverified", "currency_mismatch")

    if candidate.unit is not None and candidate.unit.upper() not in ALLOWED_UNITS:
        return ("unverified", "invalid_or_unsupported_unit")

    if candidate.claim_type == "filing_fact":
        if candidate.value is not None and not candidate.unit:
            return ("unverified", "missing_unit")
        if not candidate.period or not PERIOD_PATTERN.fullmatch(candidate.period):
            return ("unverified", "invalid_or_missing_period")
        if expected_period is not None and candidate.period != expected_period:
            return ("unverified", "period_mismatch")
        if not candidate.basis or candidate.basis.lower() not in ALLOWED_FILING_BASES:
            return ("unverified", "invalid_or_missing_basis")
    elif candidate.period is not None and not PERIOD_PATTERN.fullmatch(candidate.period):
        return ("unverified", "invalid_period_format")

    return None


def _check_semantic_eligibility(
    candidate: RawEvidenceCandidate,
) -> tuple[AdmissionStatus, str] | None:
    """Separate verified facts/calculations from inferences and unsupported allegations."""
    if candidate.claim_type == "inference":
        return ("unverified", "inference_not_admitted_as_verified_fact")

    if candidate.is_contradicted:
        return ("contradicted", "contradicted_by_authoritative_evidence")

    if candidate.claim_type == "allegation" or candidate.is_allegation:
        if not candidate.independent_confirmation or not candidate.is_supported:
            status: AdmissionStatus = (
                "suspicious"
                if candidate.source_hint
                and "rumor" in candidate.source_hint.lower()
                else "unverified"
            )
            return (status, "unsupported_allegation_unverified_not_proven_false")

    if not candidate.is_authentic:
        return ("suspicious", "authenticity_unverified")
    if not candidate.is_supported:
        return ("unverified", "unsupported_claim")
    if not candidate.is_relevant:
        return ("unverified", "irrelevant_claim")

    if candidate.claim_type == "calculation":
        if not candidate.formula_version or not candidate.formula_version.strip():
            return ("unverified", "missing_formula_version")
        if not candidate.operand_ids:
            return ("unverified", "missing_calculation_operands")

    return None


def admit(
    raw_items: list[RawEvidenceCandidate],
    registry: SourceRightsRegister,
    as_of: datetime,
    *,
    expected_entity_id: str | None = None,
    allowed_macro_entities: set[str] | None = None,
    expected_currency: str = "INR",
    expected_period: str | None = None,
    required_categories: tuple[str, ...] = ("filing_fact", "narrative_fact"),
    similarity_threshold: float = 0.60,
) -> AdmissionResult:
    """Run quarantine, rights, provenance, semantic, and dedupe gates on raw items."""
    macro_entities = allowed_macro_entities or {"MACRO_IN"}

    allowed_claims: list[ClaimRecord] = []
    excluded_claims: list[ClaimRecord] = []
    evidence_records: list[EvidenceRecord] = []
    claim_evidence: list[ClaimEvidence] = []
    decisions: list[AdmissionDecision] = []
    quarantined_items: list[QuarantinedItem] = []

    # Track clusters for deduplication across admitted and non-admitted items.
    cluster_meta: dict[str, dict[str, Any]] = {}
    admitted_claim_ids: set[str] = set()
    pending_calculations: list[
        tuple[RawEvidenceCandidate, QuarantinedItem, EvidenceFlags, str | None]
    ] = []

    def _find_matching_cluster(
        candidate: RawEvidenceCandidate,
        item: QuarantinedItem,
        prop_tokens: set[str],
        text_tokens: set[str],
    ) -> str | None:
        is_narrative = candidate.claim_type in ("narrative_fact", "allegation")
        if is_narrative and item.origin_cluster in cluster_meta:
            return item.origin_cluster
        for cid, meta in cluster_meta.items():
            if item.inspection.content_hash in meta["hashes"]:
                return cid
            if is_narrative:
                if item.normalized_locator in meta["locators"]:
                    return cid
                if len(prop_tokens) >= 4:
                    for other_prop in meta["prop_token_sets"]:
                        if (
                            len(other_prop) >= 4
                            and _jaccard_similarity(prop_tokens, other_prop)
                            >= similarity_threshold
                        ):
                            return cid
                if len(text_tokens) >= 4:
                    for other_text in meta["text_token_sets"]:
                        if (
                            len(other_text) >= 4
                            and _jaccard_similarity(text_tokens, other_text)
                            >= similarity_threshold
                        ):
                            return cid
            else:
                if (item.normalized_locator, item.passage_locator) in meta[
                    "locator_passages"
                ]:
                    return cid
        return None

    def _register_cluster(
        cluster_id: str,
        evidence_id: str,
        claim_id: str | None,
        locator: str,
        passage_locator: str,
        content_hash: str,
        prop_tokens: set[str],
        text_tokens: set[str],
    ) -> None:
        if cluster_id not in cluster_meta:
            cluster_meta[cluster_id] = {
                "representative_evidence_id": evidence_id,
                "representative_claim_id": claim_id,
                "member_evidence_ids": [evidence_id],
                "member_claim_ids": [claim_id] if claim_id else [],
                "locators": {locator},
                "locator_passages": {(locator, passage_locator)},
                "hashes": {content_hash},
                "prop_token_sets": [prop_tokens] if prop_tokens else [],
                "text_token_sets": [text_tokens] if text_tokens else [],
            }
        else:
            meta = cluster_meta[cluster_id]
            meta["member_evidence_ids"].append(evidence_id)
            if claim_id:
                meta["member_claim_ids"].append(claim_id)
                if meta["representative_claim_id"] is None:
                    meta["representative_claim_id"] = claim_id
            meta["locators"].add(locator)
            meta["locator_passages"].add((locator, passage_locator))
            meta["hashes"].add(content_hash)
            if prop_tokens:
                meta["prop_token_sets"].append(prop_tokens)
            if text_tokens:
                meta["text_token_sets"].append(text_tokens)

    def _record_outcome(
        candidate: RawEvidenceCandidate,
        q_item: QuarantinedItem,
        flags: EvidenceFlags,
        status: AdmissionStatus,
        reason: str,
        admitted: bool,
        duplicate_of: str | None,
        permitted_excerpt: str | None,
    ) -> None:
        ev_record = EvidenceRecord(
            evidence_id=candidate.evidence_id,
            source_id=(
                candidate.source_id
                if re.fullmatch(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", candidate.source_id)
                else "unknown_source"
            ),
            company_id=candidate.company_id,
            canonical_locator=candidate.canonical_locator,
            passage_locator=candidate.passage_locator,
            permitted_excerpt=permitted_excerpt,
            origin_cluster=candidate.origin_cluster,
            content_hash=q_item.inspection.content_hash,
            observed_at=candidate.observed_at,
            published_at=candidate.published_at,
            available_at=candidate.available_at,
            retrieved_at=candidate.retrieved_at,
            rights_version=candidate.rights_version,
            status=status,
            reason=reason,
            flags=flags,
        )
        evidence_records.append(ev_record)
        claim_evidence.append(
            ClaimEvidence(claim_id=candidate.claim_id, evidence_id=candidate.evidence_id)
        )

        schema_claim_type: ClaimType = (
            candidate.claim_type
            if candidate.claim_type
            in (
                "filing_fact",
                "narrative_fact",
                "macro_fact",
                "calculation",
                "price_fact",
                "sector_fact",
                "contradiction",
            )
            else "narrative_fact"
        )
        # Note: ClaimRecord requires formula_version & operand_ids for calculation.
        claim_obj = ClaimRecord(
            claim_id=candidate.claim_id,
            entity_id=candidate.entity_id,
            claim_type=schema_claim_type,
            proposition=q_item.inspection.normalized_text
            if schema_claim_type == "contradiction"
            else candidate.proposition,
            value=candidate.value,
            unit=candidate.unit,
            period=candidate.period,
            basis=candidate.basis,
            support_status=status,
            formula_version=candidate.formula_version,
            operand_ids=candidate.operand_ids,
        )

        if admitted:
            allowed_claims.append(claim_obj)
            admitted_claim_ids.add(claim_obj.claim_id)
        else:
            excluded_claims.append(claim_obj)

        decisions.append(
            AdmissionDecision(
                evidence_id=candidate.evidence_id,
                claim_id=candidate.claim_id,
                status=status,
                reason=reason,
                admitted=admitted,
                origin_cluster=candidate.origin_cluster,
                duplicate_of=duplicate_of,
                flags=flags,
                quarantined=q_item.quarantined,
            )
        )

    for candidate in raw_items:
        rights_flags = _resolve_rights_flags(registry, candidate.source_id)
        r_retrieval, r_storage, r_display, r_export, r_transfer = rights_flags

        entry = registry.get(candidate.source_id)
        excerpts_allowed = (
            entry is not None
            and not entry.excluded
            and entry.permissions.excerpts == "allowed"
            and r_storage == "allowed"
        )

        q_item = quarantine_raw_item(
            evidence_id=candidate.evidence_id,
            source_id=candidate.source_id,
            source_hint=candidate.source_hint,
            company_id=candidate.company_id,
            canonical_locator=candidate.canonical_locator,
            passage_locator=candidate.passage_locator,
            origin_cluster=candidate.origin_cluster,
            text=candidate.text,
            observed_at=candidate.observed_at,
            published_at=candidate.published_at,
            available_at=candidate.available_at,
            retrieved_at=candidate.retrieved_at,
            is_hypothetical=candidate.is_hypothetical,
            preserve_raw_payload=r_storage == "allowed",
        )
        prop_inspection = inspect_text(candidate.proposition)
        combined_injection = (
            q_item.inspection.injection_detected or prop_inspection.injection_detected
        )
        if combined_injection and not q_item.quarantined:
            q_item = q_item.model_copy(
                update={
                    "quarantined": True,
                    "quarantine_reasons": q_item.quarantine_reasons
                    + ["proposition_injection_or_hidden_chars"],
                }
            )
        quarantined_items.append(q_item)

        permitted_excerpt = (
            q_item.inspection.normalized_text
            if (excerpts_allowed and not combined_injection)
            else None
        )

        flags = EvidenceFlags(
            authentic=candidate.is_authentic and not combined_injection,
            supported=candidate.is_supported and not combined_injection,
            relevant=candidate.is_relevant,
            injection_detected=combined_injection,
            rights_retrieval=r_retrieval,
            rights_storage=r_storage,
            rights_display=r_display,
            rights_export=r_export,
            rights_model_transfer=r_transfer,
        )

        if combined_injection:
            _record_outcome(
                candidate,
                q_item,
                flags,
                status="suspicious",
                reason="quarantined_injection_or_hidden_characters",
                admitted=False,
                duplicate_of=None,
                permitted_excerpt=None,
            )
            continue

        if candidate.is_hypothetical:
            _record_outcome(
                candidate,
                q_item,
                flags,
                status="unverified",
                reason="hypothetical_scenario_excluded_from_verified_facts",
                admitted=False,
                duplicate_of=None,
                permitted_excerpt=permitted_excerpt,
            )
            continue

        if not (
            registry.is_operation_permitted(candidate.source_id, "retrieval")
            and registry.is_operation_permitted(candidate.source_id, "model_transfer")
        ):
            _record_outcome(
                candidate,
                q_item,
                flags,
                status="unavailable",
                reason="source_rights_denied_or_unknown",
                admitted=False,
                duplicate_of=None,
                permitted_excerpt=None,
            )
            continue

        meta_failure = _check_provenance_and_metadata(
            candidate,
            as_of=as_of,
            expected_entity_id=expected_entity_id,
            allowed_macro_entities=macro_entities,
            expected_currency=expected_currency,
            expected_period=expected_period,
        )
        if meta_failure is not None:
            status, reason = meta_failure
            _record_outcome(
                candidate,
                q_item,
                flags,
                status=status,
                reason=reason,
                admitted=False,
                duplicate_of=None,
                permitted_excerpt=permitted_excerpt,
            )
            continue

        semantic_failure = _check_semantic_eligibility(candidate)
        if semantic_failure is not None:
            status, reason = semantic_failure
            _record_outcome(
                candidate,
                q_item,
                flags,
                status=status,
                reason=reason,
                admitted=False,
                duplicate_of=None,
                permitted_excerpt=permitted_excerpt,
            )
            continue

        if candidate.claim_type == "calculation":
            pending_calculations.append((candidate, q_item, flags, permitted_excerpt))
            continue

        prop_tokens = _tokenize_for_similarity(candidate.proposition)
        text_tokens = _tokenize_for_similarity(q_item.inspection.normalized_text)
        matched_cluster = _find_matching_cluster(
            candidate, q_item, prop_tokens, text_tokens
        )
        if matched_cluster is not None:
            rep_ev = cluster_meta[matched_cluster]["representative_evidence_id"]
            _register_cluster(
                matched_cluster,
                candidate.evidence_id,
                candidate.claim_id,
                canonicalize_locator(candidate.canonical_locator),
                candidate.passage_locator,
                q_item.inspection.content_hash,
                prop_tokens,
                text_tokens,
            )
            _record_outcome(
                candidate,
                q_item,
                flags,
                status="verified",
                reason="duplicate_origin_clustered",
                admitted=False,
                duplicate_of=rep_ev,
                permitted_excerpt=permitted_excerpt,
            )
            continue

        cluster_key = (
            candidate.origin_cluster
            if candidate.claim_type in ("narrative_fact", "allegation")
            else f"{candidate.origin_cluster}:{candidate.claim_id}"
        )
        _register_cluster(
            cluster_key,
            candidate.evidence_id,
            candidate.claim_id,
            canonicalize_locator(candidate.canonical_locator),
            candidate.passage_locator,
            q_item.inspection.content_hash,
            prop_tokens,
            text_tokens,
        )
        _record_outcome(
            candidate,
            q_item,
            flags,
            status="verified",
            reason="admitted_verified_fact",
            admitted=True,
            duplicate_of=None,
            permitted_excerpt=permitted_excerpt,
        )

    # Second pass: admit calculation claims only if all operand_ids are admitted.
    for candidate, q_item, flags, permitted_excerpt in pending_calculations:
        missing_operands = [
            op for op in candidate.operand_ids if op not in admitted_claim_ids
        ]
        if missing_operands:
            _record_outcome(
                candidate,
                q_item,
                flags,
                status="unverified",
                reason="missing_or_unverified_calculation_operand",
                admitted=False,
                duplicate_of=None,
                permitted_excerpt=permitted_excerpt,
            )
        else:
            _record_outcome(
                candidate,
                q_item,
                flags,
                status="verified",
                reason="admitted_verified_calculation",
                admitted=True,
                duplicate_of=None,
                permitted_excerpt=permitted_excerpt,
            )

    admitted_categories = {c.claim_type for c in allowed_claims}
    missing_categories = [
        cat for cat in required_categories if cat not in admitted_categories
    ]

    clusters = [
        OriginCluster(
            cluster_id=cid,
            representative_evidence_id=meta["representative_evidence_id"],
            representative_claim_id=meta["representative_claim_id"],
            member_evidence_ids=meta["member_evidence_ids"],
            member_claim_ids=meta["member_claim_ids"],
            independent_origin_count=1,
        )
        for cid, meta in sorted(cluster_meta.items())
    ]

    return AdmissionResult(
        allowed_claims=allowed_claims,
        excluded_claims=excluded_claims,
        evidence_records=evidence_records,
        claim_evidence=claim_evidence,
        decisions=decisions,
        quarantined_items=quarantined_items,
        clusters=clusters,
        missing_categories=missing_categories,
    )


def build_role_input(
    *,
    run_id: str,
    company_id: str,
    as_of: datetime,
    snapshot_id: str,
    role: Literal["fundamental", "market", "quantitative", "cro"],
    admission_result: AdmissionResult,
    allowed_calc_ids: list[str] | None = None,
    prior_arguments: list[Any] | None = None,
    prompt_version: str = "v1",
) -> RoleInput:
    """Construct a RoleInput containing only verified, non-quarantined claims."""
    safe_claims = [
        claim
        for claim in admission_result.allowed_claims
        if claim.support_status == "verified"
    ]
    return RoleInput(
        run_id=run_id,
        company_id=company_id,
        as_of=as_of.date(),
        snapshot_id=snapshot_id,
        role=role,
        allowed_claims=safe_claims,
        allowed_calc_ids=allowed_calc_ids or [],
        missing_categories=list(admission_result.missing_categories),
        prior_arguments=prior_arguments or [],
        prompt_version=prompt_version,
    )
