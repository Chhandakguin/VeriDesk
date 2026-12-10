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
    r"\b\d{4}-\d{2}-\d{2}\b|\bFY\d{2,4}(?:-?[QH][1-4])?\b|\b[QH][1-4]\b",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FY_SUBPERIOD_RE = re.compile(r"^FY(\d{2,4})-?([QH][1-4])$", re.IGNORECASE)
_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_+-])([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?![A-Za-z0-9_])"
)
_NUMBER_WITH_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9_+-])(?P<num>[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*"
    r"(?P<unit>%(?![A-Za-z0-9_])|(?:percent|pct|crore|cr|lakh|lakhs|inr|usd|eur|gbp|bps|x|ratio)\b)",
    re.IGNORECASE,
)
_CURRENCY_PREFIX_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?P<curr>inr|usd|eur|gbp|\$|€|£)\s*"
    r"(?P<num>[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_FOREIGN_CURRENCY_RE = re.compile(
    r"\b(?P<curr>USD|EUR|GBP)\b|(?P<sym>[$€£])(?=\s*[+-]?\d)",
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
    "eur": "EUR",
    "gbp": "GBP",
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "bps": "BPS",
    "x": "RATIO",
    "ratio": "RATIO",
}

_CURRENCY_UNITS: frozenset[str] = frozenset({"INR", "USD", "EUR", "GBP"})

# High-risk qualitative/misconduct allegations that must not pass merely by citing an unrelated claim ID.
_HIGH_RISK_ALLEGATION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("fraud", re.compile(r"\bfraud(?:ulent|ster|s)?\b", re.IGNORECASE)),
    ("embezzlement", re.compile(r"\bembezzl(?:e|ed|ing|ement)\b", re.IGNORECASE)),
    (
        "bribery_or_illicit_finance",
        re.compile(
            r"\b(?:bribe(?:ry|s|d|ing)?|kickbacks?|money\s+laundering|insider\s+trading)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "accounting_manipulation",
        re.compile(
            r"\b(?:accounting\s+manipulation|cooked\s+books|"
            r"fictitious\s+(?:revenue|sales|profit|assets?|accounts?)|"
            r"fabricat(?:ed|ing)\s+(?:numbers|results|filings|accounts?))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "regulatory_or_criminal_probe",
        re.compile(
            r"\b(?:sebi|sec|sfio|cbi|ed)\s+(?:investigation|probe|raid|enforcement|charges?|action)\b"
            r"|\bcriminal\s+(?:charges?|indictment|prosecution)\b",
            re.IGNORECASE,
        ),
    ),
    ("insolvency_bankruptcy", re.compile(r"\b(?:bankrupt(?:cy)?|insolven(?:t|cy))\b", re.IGNORECASE)),
    ("whistleblower_misconduct", re.compile(r"\bwhistleblower\b", re.IGNORECASE)),
)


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


def _collect_grounded_periods_and_dates(claims: Iterable[ClaimRecord]) -> set[str]:
    grounded: set[str] = set()

    def _add_token(tok: str) -> None:
        upper = tok.strip().upper()
        if not upper:
            return
        grounded.add(upper)
        sub = _FY_SUBPERIOD_RE.match(upper)
        if sub:
            grounded.add(f"FY{sub.group(1)}")
            grounded.add(sub.group(2))

    for claim in claims:
        if claim.period:
            _add_token(claim.period)
        for match in _DATE_OR_PERIOD_RE.finditer(claim.proposition):
            _add_token(match.group(0))
    return grounded


def _is_currency_compatible(norm_unit: str, expected_units: set[str]) -> bool:
    if norm_unit in expected_units:
        return True
    if norm_unit == "INR" and any(u.startswith("INR") for u in expected_units):
        return True
    return False


def _check_unit_consistency(
    text: str,
    cited_claims: list[ClaimRecord],
    field_name: str,
) -> list[ValidationViolation]:
    violations: list[ValidationViolation] = []
    cleaned = _DATE_OR_PERIOD_RE.sub(" ", text)

    claim_units_by_value: dict[Decimal, set[str]] = {}
    all_claim_units: set[str] = set()
    for claim in cited_claims:
        if claim.unit:
            all_claim_units.add(claim.unit.upper())
        if claim.value is not None and claim.unit:
            try:
                val = Decimal(str(claim.value).replace(",", "")).normalize()
                claim_units_by_value.setdefault(val, set()).add(claim.unit.upper())
            except InvalidOperation:
                continue

    flagged_currencies: set[str] = set()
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
        if expected_units and not _is_currency_compatible(norm_unit, expected_units):
            is_currency_err = norm_unit in _CURRENCY_UNITS
            if is_currency_err:
                flagged_currencies.add(norm_unit)
            violations.append(
                ValidationViolation(
                    code="currency_mismatch" if is_currency_err else "unit_mismatch",
                    field=field_name,
                    message=(
                        f"Value {raw_num} stated with {'currency' if is_currency_err else 'unit'} "
                        f"'{norm_unit}' does not match cited claim unit(s) {sorted(expected_units)}."
                    ),
                )
            )

    for match in _CURRENCY_PREFIX_NUMBER_RE.finditer(cleaned):
        raw_num = match.group("num").replace(",", "")
        raw_curr = match.group("curr").lower()
        norm_curr = _UNIT_ALIASES.get(raw_curr)
        if not norm_curr:
            continue
        try:
            num_val = Decimal(raw_num).normalize()
        except InvalidOperation:
            continue
        expected_units = claim_units_by_value.get(num_val)
        if expected_units and not _is_currency_compatible(norm_curr, expected_units):
            flagged_currencies.add(norm_curr)
            violations.append(
                ValidationViolation(
                    code="currency_mismatch",
                    field=field_name,
                    message=(
                        f"Value {raw_num} stated with currency '{norm_curr}' does not match "
                        f"cited claim unit(s) {sorted(expected_units)}."
                    ),
                )
            )

    for match in _FOREIGN_CURRENCY_RE.finditer(cleaned):
        raw_tok = (match.group("curr") or match.group("sym") or "").lower()
        norm_curr = _UNIT_ALIASES.get(raw_tok)
        if not norm_curr or norm_curr in flagged_currencies:
            continue
        in_claims = any(
            (c.unit and c.unit.upper() == norm_curr)
            or (norm_curr.lower() in c.proposition.lower())
            for c in cited_claims
        )
        if not in_claims and (
            any(u.startswith("INR") for u in all_claim_units) or not cited_claims or all_claim_units
        ):
            flagged_currencies.add(norm_curr)
            violations.append(
                ValidationViolation(
                    code="currency_mismatch",
                    field=field_name,
                    message=(
                        f"Currency '{norm_curr}' is not grounded in cited admitted claims "
                        f"(claim units: {sorted(all_claim_units)})."
                    ),
                )
            )
    return violations


def _check_period_and_date_consistency(
    text: str,
    grounded_periods_and_dates: set[str],
    field_name: str,
) -> list[ValidationViolation]:
    violations: list[ValidationViolation] = []
    seen_tokens: set[str] = set()
    for match in _DATE_OR_PERIOD_RE.finditer(text):
        tok = match.group(0).upper()
        if tok in seen_tokens:
            continue
        seen_tokens.add(tok)
        if tok not in grounded_periods_and_dates:
            is_date = bool(_ISO_DATE_RE.match(tok))
            violations.append(
                ValidationViolation(
                    code="unsupported_date" if is_date else "period_mismatch",
                    field=field_name,
                    message=(
                        f"{'Date' if is_date else 'Period'} '{tok}' is not grounded in "
                        f"cited admitted claims ({sorted(grounded_periods_and_dates)})."
                    ),
                )
            )
    return violations


def _check_qualitative_allegations(
    text: str,
    cited_claims: list[ClaimRecord],
    field_name: str,
) -> list[ValidationViolation]:
    violations: list[ValidationViolation] = []
    for label, pattern in _HIGH_RISK_ALLEGATION_PATTERNS:
        if pattern.search(text):
            supported = any(pattern.search(c.proposition) for c in cited_claims)
            if not supported:
                violations.append(
                    ValidationViolation(
                        code="unsupported_qualitative_allegation",
                        field=field_name,
                        message=(
                            f"High-risk qualitative/allegation term ({label}) is not supported by "
                            "any cited admitted claim proposition (heuristic lexical check; "
                            "withheld rather than treated as verified)."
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
    grounded_periods_and_dates = _collect_grounded_periods_and_dates(cited_claims)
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
        violations.extend(
            _check_period_and_date_consistency(text, grounded_periods_and_dates, field_name)
        )
        violations.extend(_check_qualitative_allegations(text, cited_claims, field_name))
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
