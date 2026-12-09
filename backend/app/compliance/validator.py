"""Output citation, evidence-ID, and numeric grounding validator (§6, §7, §8)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
from typing import Iterable

from pydantic import Field

from backend.app.compliance.quarantine import detect_prompt_injection
from backend.app.schemas.agents import AgentArgument, JudgeThesis
from backend.app.schemas.common import NonEmptyStr, StrictModel
from backend.app.schemas.evidence import ClaimRecord

_DATE_OR_PERIOD_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b|\bFY\d{4}(?:-Q[1-4]|-H[1-2])?\b|\b[QH][1-4]\b",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![A-Za-z0-9_])")
_NUMBER_WITH_UNIT_RE = re.compile(
    r"(?P<num>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*"
    r"(?P<unit>%|percent|pct|crore|cr|lakh|lakhs|inr|usd|bps|x|ratio)\b",
    re.IGNORECASE,
)

_UNIT_ALIASES: dict[str, str] = {
    "%": "PERCENT",
    "percent": "PERCENT",
    "pct": "PERCENT",
    "crore": "INR_CRORE",
    "cr": "INR_CRORE",
    "lakh": "INR_LAKH",
    "lakhs": "INR_LAKH",
    "inr": "INR",
    "usd": "USD",
    "bps": "BPS",
    "x": "RATIO",
    "ratio": "RATIO",
}


class ValidationViolation(StrictModel):
    """Single compliance violation discovered during output validation."""

    code: NonEmptyStr
    field: NonEmptyStr
    message: NonEmptyStr


class OutputValidationResult(StrictModel):
    """Structured result of validating AgentArgument or JudgeThesis."""

    valid: bool
    violations: list[ValidationViolation] = Field(default_factory=list)
    cited_claim_ids: list[str] = Field(default_factory=list)
    citation_coverage: float = Field(ge=0.0, le=1.0)


def _extract_decimals(text: str) -> set[Decimal]:
    cleaned = _DATE_OR_PERIOD_RE.sub(" ", text)
    values: set[Decimal] = set()
    for match in _NUMBER_RE.finditer(cleaned):
        raw = match.group(0).replace(",", "")
        try:
            values.add(Decimal(raw).normalize())
        except InvalidOperation:
            continue
    return values


def _collect_grounded_numbers(
    claims: Iterable[ClaimRecord],
    extra_allowed_numbers: Iterable[Decimal | int | str] | None = None,
) -> set[Decimal]:
    grounded: set[Decimal] = set()
    for claim in claims:
        if claim.value is not None:
            try:
                grounded.add(Decimal(str(claim.value).replace(",", "")).normalize())
            except InvalidOperation:
                pass
        grounded.update(_extract_decimals(claim.proposition))
    for item in extra_allowed_numbers or []:
        try:
            grounded.add(Decimal(str(item).replace(",", "")).normalize())
        except InvalidOperation:
            continue
    return grounded


def _check_unit_consistency(
    text: str,
    cited_claims: list[ClaimRecord],
    field_name: str,
) -> list[ValidationViolation]:
    violations: list[ValidationViolation] = []
    cleaned = _DATE_OR_PERIOD_RE.sub(" ", text)

    claim_units_by_value: dict[Decimal, set[str]] = {}
    for claim in cited_claims:
        if claim.value is not None and claim.unit:
            try:
                val = Decimal(str(claim.value).replace(",", "")).normalize()
                claim_units_by_value.setdefault(val, set()).add(claim.unit.upper())
            except InvalidOperation:
                continue

    for match in _NUMBER_WITH_UNIT_RE.finditer(cleaned):
        raw_num = match.group("num").replace(",", "")
        raw_unit = match.group("unit").lower()
        norm_unit = _UNIT_ALIASES.get(raw_unit)
        if not norm_unit:
            continue
        try:
            num_val = Decimal(raw_num).normalize()
        except InvalidOperation:
            continue
        expected_units = claim_units_by_value.get(num_val)
        if expected_units and norm_unit not in expected_units:
            # Allow "INR" prefix/suffix when the claim is INR_CRORE/INR_LAKH.
            if norm_unit == "INR" and any(u.startswith("INR") for u in expected_units):
                continue
            violations.append(
                ValidationViolation(
                    code="unit_mismatch",
                    field=field_name,
                    message=(
                        f"Value {raw_num} stated with unit '{norm_unit}' does not match "
                        f"cited claim unit(s) {sorted(expected_units)}."
                    ),
                )
            )
    return violations


def _check_text_fields(
    text_items: list[tuple[str, str]],
    cited_claims: list[ClaimRecord],
    grounded_numbers: set[Decimal],
) -> list[ValidationViolation]:
    violations: list[ValidationViolation] = []
    for field_name, text in text_items:
        signals = detect_prompt_injection(text)
        if signals:
            violations.append(
                ValidationViolation(
                    code="injection_in_output",
                    field=field_name,
                    message=f"Disallowed instruction/markup pattern: {signals}",
                )
            )

        found_numbers = _extract_decimals(text)
        ungrounded = sorted(str(n) for n in (found_numbers - grounded_numbers))
        if ungrounded:
            violations.append(
                ValidationViolation(
                    code="ungrounded_numeric_claim",
                    field=field_name,
                    message=(
                        f"Numeric value(s) {ungrounded} not grounded in cited "
                        "admitted claims or calculations."
                    ),
                )
            )

        violations.extend(_check_unit_consistency(text, cited_claims, field_name))
    return violations


def validate_agent_argument(
    argument: AgentArgument,
    allowed_claims: list[ClaimRecord],
    *,
    allowed_calc_ids: set[str] | None = None,
    allowed_numeric_values: Iterable[Decimal | int | str] | None = None,
    expected_entity_id: str | None = None,
) -> OutputValidationResult:
    """Validate AgentArgument citations, IDs, entity consistency, and numeric grounding."""
    claim_map: dict[str, ClaimRecord] = {
        c.claim_id: c for c in allowed_claims if c.support_status == "verified"
    }
    allowed_calcs = allowed_calc_ids or set()
    violations: list[ValidationViolation] = []

    all_cited_ids = list(
        dict.fromkeys(argument.supporting_claim_ids + argument.opposing_claim_ids)
    )
    bad_claims = [cid for cid in all_cited_ids if cid not in claim_map]
    if bad_claims:
        violations.append(
            ValidationViolation(
                code="invalid_claim_citation",
                field="supporting_claim_ids/opposing_claim_ids",
                message=f"Cited claim IDs are not admitted/verified: {bad_claims}",
            )
        )

    bad_calcs = [cid for cid in argument.calculation_ids if cid not in allowed_calcs]
    if bad_calcs:
        violations.append(
            ValidationViolation(
                code="invalid_calculation_citation",
                field="calculation_ids",
                message=f"Cited calculation IDs are not authorized: {bad_calcs}",
            )
        )

    if argument.status == "valid" and argument.stance != "insufficient" and not all_cited_ids and not argument.calculation_ids:
        violations.append(
            ValidationViolation(
                code="missing_citations",
                field="supporting_claim_ids",
                message="Non-insufficient valid argument must cite at least one admitted claim or calculation.",
            )
        )

    cited_claims = [claim_map[cid] for cid in all_cited_ids if cid in claim_map]
    if expected_entity_id is not None:
        mismatched = [
            c.claim_id
            for c in cited_claims
            if c.claim_type != "macro_fact" and c.entity_id != expected_entity_id
        ]
        if mismatched:
            violations.append(
                ValidationViolation(
                    code="entity_mismatch",
                    field="supporting_claim_ids/opposing_claim_ids",
                    message=f"Cited claims belong to wrong entity: {mismatched}",
                )
            )

    grounded_numbers = _collect_grounded_numbers(cited_claims, allowed_numeric_values)
    text_items: list[tuple[str, str]] = [("inference", argument.inference)]
    text_items.extend(
        (f"uncertainty[{idx}]", item) for idx, item in enumerate(argument.uncertainty)
    )
    text_items.extend(
        (f"invalidation_conditions[{idx}]", item)
        for idx, item in enumerate(argument.invalidation_conditions)
    )
    violations.extend(_check_text_fields(text_items, cited_claims, grounded_numbers))

    valid_cited = len(cited_claims)
    coverage = valid_cited / len(all_cited_ids) if all_cited_ids else 1.0
    return OutputValidationResult(
        valid=not violations,
        violations=violations,
        cited_claim_ids=all_cited_ids,
        citation_coverage=coverage,
    )


def validate_judge_thesis(
    thesis: JudgeThesis,
    allowed_claims: list[ClaimRecord],
    *,
    required_challenge_ids: set[str] | None = None,
    allowed_forecast_ids: set[str] | None = None,
    allowed_numeric_values: Iterable[Decimal | int | str] | None = None,
    expected_entity_id: str | None = None,
) -> OutputValidationResult:
    """Validate JudgeThesis citations, challenge coverage, forecast ID, and grounding."""
    claim_map: dict[str, ClaimRecord] = {
        c.claim_id: c for c in allowed_claims if c.support_status == "verified"
    }
    violations: list[ValidationViolation] = []

    bad_claims = [cid for cid in thesis.accepted_claim_ids if cid not in claim_map]
    if bad_claims:
        violations.append(
            ValidationViolation(
                code="invalid_claim_citation",
                field="accepted_claim_ids",
                message=f"Accepted claim IDs are not admitted/verified: {bad_claims}",
            )
        )

    if required_challenge_ids:
        missing_challenges = sorted(
            required_challenge_ids - set(thesis.addressed_challenge_ids)
        )
        if missing_challenges:
            violations.append(
                ValidationViolation(
                    code="unaddressed_challenges",
                    field="addressed_challenge_ids",
                    message=f"JudgeThesis omitted challenge IDs: {missing_challenges}",
                )
            )

    if (
        thesis.selected_forecast_id is not None
        and allowed_forecast_ids is not None
        and thesis.selected_forecast_id not in allowed_forecast_ids
    ):
        violations.append(
            ValidationViolation(
                code="invalid_forecast_id",
                field="selected_forecast_id",
                message=(
                    f"Selected forecast ID '{thesis.selected_forecast_id}' "
                    "is not an authorized server-computed forecast."
                ),
            )
        )

    cited_claims = [
        claim_map[cid] for cid in thesis.accepted_claim_ids if cid in claim_map
    ]
    if expected_entity_id is not None:
        mismatched = [
            c.claim_id
            for c in cited_claims
            if c.claim_type != "macro_fact" and c.entity_id != expected_entity_id
        ]
        if mismatched:
            violations.append(
                ValidationViolation(
                    code="entity_mismatch",
                    field="accepted_claim_ids",
                    message=f"Accepted claims belong to wrong entity: {mismatched}",
                )
            )

    grounded_numbers = _collect_grounded_numbers(cited_claims, allowed_numeric_values)
    text_items: list[tuple[str, str]] = [("thesis_inference", thesis.thesis_inference)]
    text_items.extend(
        (f"conflict_resolutions[{idx}]", item)
        for idx, item in enumerate(thesis.conflict_resolutions)
    )
    text_items.extend(
        (f"remaining_disagreement[{idx}]", item)
        for idx, item in enumerate(thesis.remaining_disagreement)
    )
    if thesis.abstain_reason is not None:
        text_items.append(("abstain_reason", thesis.abstain_reason))

    violations.extend(_check_text_fields(text_items, cited_claims, grounded_numbers))

    coverage = (
        len(cited_claims) / len(thesis.accepted_claim_ids)
        if thesis.accepted_claim_ids
        else 1.0
    )
    return OutputValidationResult(
        valid=not violations,
        violations=violations,
        cited_claim_ids=list(thesis.accepted_claim_ids),
        citation_coverage=coverage,
    )
