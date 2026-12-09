"""Authorized CSV and fictional fixture ingestion with rights and provenance checks (TASK 006)."""

from __future__ import annotations

import csv
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError

from backend.app.schemas.common import (
    FiniteDecimal,
    Identifier,
    NonEmptyStr,
    Sha256Hex,
    StrictModel,
    UtcDatetime,
    canonical_sha256,
)
from backend.app.schemas.evidence import (
    ClaimEvidence,
    ClaimRecord,
    ClaimType,
    EvidenceFlags,
    EvidenceRecord,
    RightsFlag,
)
from backend.app.sources.registry import (
    OperationName,
    SourceRightsEntry,
    SourceRightsRegister,
    get_default_register,
)

FICTIONAL_SOURCE_ID = "fictional_fixture"
FICTIONAL_FIXTURE_LABEL = "FICTIONAL_FIXTURE"

REQUIRED_CALENDAR_COLUMNS: tuple[str, ...] = (
    "session_date",
    "exchange",
    "is_trading_day",
    "session_type",
    "is_synthetic",
    "fixture_label",
)

REQUIRED_PRICE_COLUMNS: tuple[str, ...] = (
    "source_id",
    "instrument_id",
    "session_date",
    "available_at",
    "retrieved_at",
    "close_paise",
    "adjusted_close_decimal",
    "basis",
    "currency",
    "exchange",
    "is_synthetic",
    "fixture_label",
)


class CsvImportError(ValueError):
    """Raised when CSV or fixture ingestion fails validation or integrity checks."""


class TradingCalendarDay(StrictModel):
    """Validated single trading calendar session row."""

    session_date: date
    exchange: Identifier
    is_trading_day: bool
    session_type: NonEmptyStr
    is_synthetic: bool
    fixture_label: NonEmptyStr | None = None


class ImportedPriceBar(StrictModel):
    """Validated EOD price or benchmark observation with provenance."""

    source_id: Identifier
    instrument_id: Identifier
    session_date: date
    available_at: UtcDatetime
    retrieved_at: UtcDatetime
    close_paise: int = Field(gt=0)
    adjusted_close_decimal: FiniteDecimal = Field(gt=Decimal("0"))
    basis: NonEmptyStr
    currency: Literal["INR"]
    exchange: Identifier
    is_synthetic: bool
    fixture_label: NonEmptyStr | None = None
    canonical_locator: NonEmptyStr
    passage_locator: NonEmptyStr
    content_hash: Sha256Hex
    evidence_id: Identifier


class PriceImportResult(StrictModel):
    """Result of an authorized CSV price/benchmark import."""

    source_id: Identifier
    rights_version: NonEmptyStr
    is_synthetic: bool
    fixture_label: NonEmptyStr | None = None
    dataset_hash: Sha256Hex
    bars: list[ImportedPriceBar]
    evidence_records: list[EvidenceRecord]
    missing_sessions: list[date] = Field(default_factory=list)


class FictionalCompany(StrictModel):
    """Validated fictional company metadata record."""

    company_id: Identifier
    name: NonEmptyStr
    symbol: Identifier
    isin: Identifier
    exchange: Identifier
    sector: NonEmptyStr
    currency: Literal["INR"]
    sector_evidence_id: Identifier
    is_synthetic: Literal[True]
    fixture_label: Literal["FICTIONAL_FIXTURE"]


class FictionalBenchmark(StrictModel):
    """Validated fictional benchmark metadata record."""

    benchmark_id: Identifier
    name: NonEmptyStr
    currency: Literal["INR"]
    exchange: Identifier
    basis: NonEmptyStr
    is_synthetic: Literal[True]
    fixture_label: Literal["FICTIONAL_FIXTURE"]


class CompaniesFixture(StrictModel):
    """Validated companies.json fixture payload."""

    fixture_label: Literal["FICTIONAL_FIXTURE"]
    is_synthetic: Literal[True]
    source_id: Literal["fictional_fixture"]
    rights_version: NonEmptyStr
    exchange: Identifier
    currency: Literal["INR"]
    benchmark: FictionalBenchmark
    companies: list[FictionalCompany] = Field(min_length=3)


class AdversarialCase(StrictModel):
    """Validated adversarial or shock test fixture item."""

    case_id: Identifier
    category: NonEmptyStr
    expected_quarantine_action: NonEmptyStr
    company_id: Identifier | None = None
    source_hint: NonEmptyStr
    origin_cluster: Identifier
    canonical_locator: NonEmptyStr
    passage_locator: NonEmptyStr
    text: NonEmptyStr
    available_at: UtcDatetime
    is_hypothetical: bool = False
    shock_bps: int | None = None
    is_synthetic: Literal[True]
    fixture_label: Literal["FICTIONAL_FIXTURE"]


class FixtureBundle(StrictModel):
    """Complete validated offline fictional fixture bundle."""

    fixture_label: Literal["FICTIONAL_FIXTURE"]
    is_synthetic: Literal[True]
    source_id: Literal["fictional_fixture"]
    rights_version: NonEmptyStr
    companies: CompaniesFixture
    calendar: list[TradingCalendarDay]
    benchmark: PriceImportResult
    prices: PriceImportResult
    evidence_records: list[EvidenceRecord]
    claims: list[ClaimRecord]
    claim_evidence: list[ClaimEvidence]
    adversarial_cases: list[AdversarialCase]


def _parse_bool(raw: str, field_name: str, row_num: int) -> bool:
    normalized = raw.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise CsvImportError(
        f"Row {row_num}: invalid boolean '{raw}' for '{field_name}' (expected true/false)."
    )


def _parse_utc_datetime(raw: str, field_name: str, row_num: int) -> datetime:
    text = raw.strip()
    if not text:
        raise CsvImportError(f"Row {row_num}: missing '{field_name}'.")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise CsvImportError(
            f"Row {row_num}: invalid ISO-8601 timestamp '{raw}' for '{field_name}'."
        ) from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise CsvImportError(
            f"Row {row_num}: '{field_name}' must be timezone-aware UTC."
        )
    return dt.astimezone(timezone.utc)


def _parse_date(raw: str, field_name: str, row_num: int) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise CsvImportError(
            f"Row {row_num}: invalid ISO date '{raw}' for '{field_name}'."
        ) from exc


def _parse_positive_int(raw: str, field_name: str, row_num: int) -> int:
    text = raw.strip()
    if not text or not text.isdigit():
        raise CsvImportError(
            f"Row {row_num}: '{field_name}' must be a positive integer, got '{raw}'."
        )
    val = int(text)
    if val <= 0:
        raise CsvImportError(
            f"Row {row_num}: '{field_name}' must be > 0, got {val}."
        )
    return val


def _parse_positive_decimal(raw: str, field_name: str, row_num: int) -> Decimal:
    text = raw.strip()
    try:
        val = Decimal(text)
    except InvalidOperation as exc:
        raise CsvImportError(
            f"Row {row_num}: invalid decimal '{raw}' for '{field_name}'."
        ) from exc
    if not val.is_finite() or val <= Decimal("0"):
        raise CsvImportError(
            f"Row {row_num}: '{field_name}' must be finite and > 0, got '{raw}'."
        )
    return val


def _authorize_source(
    source_id: str,
    register: SourceRightsRegister | None,
    required_operations: tuple[OperationName, ...],
    requested_ttl_seconds: int | None = None,
) -> SourceRightsEntry:
    reg = register if register is not None else get_default_register()
    entry = reg.require_operations_permitted(source_id, required_operations)
    if "storage" in required_operations and requested_ttl_seconds is not None:
        reg.require_storage_within_ttl(source_id, requested_ttl_seconds)
    return entry


def _rights_flags_from_entry(entry: SourceRightsEntry) -> EvidenceFlags:
    perms = entry.permissions
    return EvidenceFlags(
        authentic=True,
        supported=True,
        relevant=True,
        injection_detected=False,
        rights_retrieval=_to_rights_flag(perms.retrieval),
        rights_storage=_to_rights_flag(perms.storage),
        rights_display=_to_rights_flag(perms.display_export),
        rights_export=_to_rights_flag(perms.display_export),
        rights_model_transfer=_to_rights_flag(perms.model_transfer),
    )


def _to_rights_flag(state: str) -> RightsFlag:
    if state in ("allowed", "denied", "unknown"):
        return state  # type: ignore[return-value]
    return "unknown"


def _validate_synthetic_label(
    source_id: str,
    is_synthetic: bool,
    fixture_label: str | None,
    context: str,
) -> None:
    if source_id == FICTIONAL_SOURCE_ID:
        if not is_synthetic or fixture_label != FICTIONAL_FIXTURE_LABEL:
            raise CsvImportError(
                f"{context}: fictional_fixture data must explicitly set "
                f"is_synthetic=true and fixture_label='{FICTIONAL_FIXTURE_LABEL}'."
            )


def _read_csv_rows(
    csv_path: Path, required_columns: tuple[str, ...]
) -> list[tuple[int, dict[str, str]]]:
    if not csv_path.exists() or not csv_path.is_file():
        raise CsvImportError(f"CSV file not found: {csv_path}")
    with csv_path.open("r", newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise CsvImportError(f"CSV file '{csv_path.name}' has no header row.")
        missing_cols = [col for col in required_columns if col not in reader.fieldnames]
        if missing_cols:
            raise CsvImportError(
                f"CSV file '{csv_path.name}' missing required columns: {missing_cols}"
            )
        rows = [(idx, row) for idx, row in enumerate(reader, start=2)]
    if not rows:
        raise CsvImportError(f"CSV file '{csv_path.name}' contains no data rows.")
    return rows


def load_trading_calendar_csv(
    csv_path: Path,
    *,
    source_id: str = FICTIONAL_SOURCE_ID,
    register: SourceRightsRegister | None = None,
    required_operations: tuple[OperationName, ...] = ("retrieval", "storage"),
) -> list[TradingCalendarDay]:
    """Load and validate a trading calendar CSV under SourceRightsRegister."""
    _authorize_source(source_id, register, required_operations)
    rows = _read_csv_rows(csv_path, REQUIRED_CALENDAR_COLUMNS)
    days: list[TradingCalendarDay] = []
    seen_dates: set[tuple[str, date]] = set()

    for row_num, row in rows:
        session_dt = _parse_date(row["session_date"], "session_date", row_num)
        exchange = row["exchange"].strip()
        is_trading = _parse_bool(row["is_trading_day"], "is_trading_day", row_num)
        is_synth = _parse_bool(row["is_synthetic"], "is_synthetic", row_num)
        label = row["fixture_label"].strip() or None
        _validate_synthetic_label(source_id, is_synth, label, f"Row {row_num}")

        key = (exchange, session_dt)
        if key in seen_dates:
            raise CsvImportError(
                f"Row {row_num}: duplicate calendar entry for ({exchange}, {session_dt})."
            )
        seen_dates.add(key)

        try:
            days.append(
                TradingCalendarDay(
                    session_date=session_dt,
                    exchange=exchange,
                    is_trading_day=is_trading,
                    session_type=row["session_type"].strip(),
                    is_synthetic=is_synth,
                    fixture_label=label,
                )
            )
        except ValidationError as exc:
            raise CsvImportError(f"Row {row_num}: schema validation failed: {exc}") from exc

    days.sort(key=lambda d: d.session_date)
    return days


def import_prices_csv(
    csv_path: Path,
    *,
    source_id: str = FICTIONAL_SOURCE_ID,
    register: SourceRightsRegister | None = None,
    required_operations: tuple[OperationName, ...] = ("retrieval", "storage"),
    requested_ttl_seconds: int | None = None,
    as_of: datetime | None = None,
    allowed_instrument_ids: set[str] | None = None,
    trading_calendar: list[TradingCalendarDay] | None = None,
    require_no_gaps: bool = True,
    canonical_locator: str | None = None,
) -> PriceImportResult:
    """Import and validate EOD prices or benchmark closes from an authorized CSV."""
    entry = _authorize_source(
        source_id, register, required_operations, requested_ttl_seconds
    )
    if as_of is not None:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise CsvImportError("as_of must be timezone-aware UTC datetime.")
        as_of_utc = as_of.astimezone(timezone.utc)
    else:
        as_of_utc = None

    rows = _read_csv_rows(csv_path, REQUIRED_PRICE_COLUMNS)
    locator_base = canonical_locator or f"csv://{csv_path.name}"
    rights_version = entry.terms_version or "unversioned"
    flags = _rights_flags_from_entry(entry)

    trading_days_set: set[date] | None = None
    ordered_trading_days: list[date] = []
    if trading_calendar is not None:
        ordered_trading_days = sorted(
            d.session_date for d in trading_calendar if d.is_trading_day
        )
        trading_days_set = set(ordered_trading_days)

    bars: list[ImportedPriceBar] = []
    evidence_records: list[EvidenceRecord] = []
    seen_keys: set[tuple[str, str, date]] = set()
    instrument_bases: dict[str, str] = {}
    instrument_dates: dict[str, set[date]] = {}

    for row_num, row in rows:
        row_source = row["source_id"].strip()
        if row_source != source_id:
            raise CsvImportError(
                f"Row {row_num}: row source_id '{row_source}' does not match "
                f"authorized source_id '{source_id}'."
            )
        instrument_id = row["instrument_id"].strip()
        if allowed_instrument_ids is not None and instrument_id not in allowed_instrument_ids:
            raise CsvImportError(
                f"Row {row_num}: instrument_id '{instrument_id}' is not in allowed universe."
            )

        session_dt = _parse_date(row["session_date"], "session_date", row_num)
        if trading_days_set is not None and session_dt not in trading_days_set:
            raise CsvImportError(
                f"Row {row_num}: session_date {session_dt} is not a valid trading day in calendar."
            )

        available_at = _parse_utc_datetime(row["available_at"], "available_at", row_num)
        retrieved_at = _parse_utc_datetime(row["retrieved_at"], "retrieved_at", row_num)
        if as_of_utc is not None and (
            available_at > as_of_utc or session_dt > as_of_utc.date()
        ):
            raise CsvImportError(
                f"Row {row_num}: future data leakage rejected "
                f"(session_date={session_dt}, available_at={available_at.isoformat()}, "
                f"as_of={as_of_utc.isoformat()})."
            )

        close_paise = _parse_positive_int(row["close_paise"], "close_paise", row_num)
        adj_close = _parse_positive_decimal(
            row["adjusted_close_decimal"], "adjusted_close_decimal", row_num
        )
        basis = row["basis"].strip()
        currency = row["currency"].strip()
        if currency != "INR":
            raise CsvImportError(
                f"Row {row_num}: unsupported currency '{currency}' (expected 'INR')."
            )
        exchange = row["exchange"].strip()
        is_synth = _parse_bool(row["is_synthetic"], "is_synthetic", row_num)
        label = row["fixture_label"].strip() or None
        _validate_synthetic_label(source_id, is_synth, label, f"Row {row_num}")

        dup_key = (source_id, instrument_id, session_dt)
        if dup_key in seen_keys:
            raise CsvImportError(
                f"Row {row_num}: duplicate observation for {dup_key}."
            )
        seen_keys.add(dup_key)

        prev_basis = instrument_bases.get(instrument_id)
        if prev_basis is not None and prev_basis != basis:
            raise CsvImportError(
                f"Row {row_num}: inconsistent price basis for '{instrument_id}' "
                f"('{basis}' vs '{prev_basis}')."
            )
        instrument_bases[instrument_id] = basis
        instrument_dates.setdefault(instrument_id, set()).add(session_dt)

        content_hash = canonical_sha256(
            {
                "source_id": source_id,
                "instrument_id": instrument_id,
                "session_date": session_dt.isoformat(),
                "close_paise": close_paise,
                "adjusted_close_decimal": adj_close,
                "basis": basis,
                "currency": currency,
                "exchange": exchange,
                "is_synthetic": is_synth,
                "fixture_label": label,
            }
        )
        evidence_id = f"ev_{source_id}_{instrument_id}_{session_dt.isoformat()}"
        passage_locator = f"row:{row_num}"

        try:
            bar = ImportedPriceBar(
                source_id=source_id,
                instrument_id=instrument_id,
                session_date=session_dt,
                available_at=available_at,
                retrieved_at=retrieved_at,
                close_paise=close_paise,
                adjusted_close_decimal=adj_close,
                basis=basis,
                currency=currency,  # type: ignore[arg-type]
                exchange=exchange,
                is_synthetic=is_synth,
                fixture_label=label,
                canonical_locator=locator_base,
                passage_locator=passage_locator,
                content_hash=content_hash,
                evidence_id=evidence_id,
            )
            ev = EvidenceRecord(
                evidence_id=evidence_id,
                source_id=source_id,
                company_id=instrument_id,
                canonical_locator=locator_base,
                passage_locator=passage_locator,
                permitted_excerpt=None,
                origin_cluster=f"cluster_{source_id}_{instrument_id}",
                content_hash=content_hash,
                observed_at=available_at,
                published_at=available_at,
                available_at=available_at,
                retrieved_at=retrieved_at,
                rights_version=rights_version,
                status="verified",
                reason="Authorized CSV price observation",
                flags=flags,
            )
        except ValidationError as exc:
            raise CsvImportError(f"Row {row_num}: schema validation failed: {exc}") from exc

        bars.append(bar)
        evidence_records.append(ev)

    missing_sessions: list[date] = []
    if ordered_trading_days:
        for inst_id, dates_present in sorted(instrument_dates.items()):
            min_d = min(dates_present)
            max_d = max(dates_present)
            gaps = [
                d
                for d in ordered_trading_days
                if min_d <= d <= max_d and d not in dates_present
            ]
            if gaps:
                if require_no_gaps:
                    sample = ", ".join(g.isoformat() for g in gaps[:5])
                    raise CsvImportError(
                        f"Missing {len(gaps)} trading session(s) for '{inst_id}' "
                        f"between {min_d} and {max_d} (e.g. {sample})."
                    )
                missing_sessions.extend(gaps)

    bars.sort(key=lambda b: (b.instrument_id, b.session_date))
    dataset_hash = canonical_sha256(
        [
            {
                "evidence_id": b.evidence_id,
                "content_hash": b.content_hash,
            }
            for b in bars
        ]
    )
    all_synth = all(b.is_synthetic for b in bars)
    label_val = bars[0].fixture_label if all_synth and bars else None

    return PriceImportResult(
        source_id=source_id,
        rights_version=rights_version,
        is_synthetic=all_synth,
        fixture_label=label_val,
        dataset_hash=dataset_hash,
        bars=bars,
        evidence_records=evidence_records,
        missing_sessions=sorted(set(missing_sessions)),
    )


def _load_json_fixture(
    json_path: Path,
    *,
    register: SourceRightsRegister | None = None,
    required_operations: tuple[OperationName, ...] = ("retrieval", "storage"),
) -> tuple[dict[str, Any], SourceRightsEntry]:
    entry = _authorize_source(FICTIONAL_SOURCE_ID, register, required_operations)
    if not json_path.exists() or not json_path.is_file():
        raise CsvImportError(f"Fixture file not found: {json_path}")
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CsvImportError(f"Invalid JSON in '{json_path.name}': {exc}") from exc
    if not isinstance(data, dict):
        raise CsvImportError(f"Fixture '{json_path.name}' must be a JSON object.")
    _validate_synthetic_label(
        str(data.get("source_id", "")),
        bool(data.get("is_synthetic", False)),
        data.get("fixture_label"),
        json_path.name,
    )
    if data.get("source_id") != FICTIONAL_SOURCE_ID:
        raise CsvImportError(
            f"Fixture '{json_path.name}' source_id must be '{FICTIONAL_SOURCE_ID}'."
        )
    return data, entry


def load_fixture_companies(
    json_path: Path,
    *,
    register: SourceRightsRegister | None = None,
) -> CompaniesFixture:
    """Load and validate fictional company and benchmark metadata."""
    data, _ = _load_json_fixture(json_path, register=register)
    try:
        return CompaniesFixture.model_validate(data)
    except ValidationError as exc:
        raise CsvImportError(f"Invalid companies fixture: {exc}") from exc


def _load_claim_items(
    json_path: Path,
    list_key: str,
    *,
    register: SourceRightsRegister | None = None,
    as_of: datetime | None = None,
    reject_future: bool = True,
) -> tuple[list[EvidenceRecord], list[ClaimRecord], list[ClaimEvidence]]:
    data, entry = _load_json_fixture(json_path, register=register)
    items = data.get(list_key)
    if not isinstance(items, list) or not items:
        raise CsvImportError(f"Fixture '{json_path.name}' missing non-empty '{list_key}'.")

    as_of_utc = (
        as_of.astimezone(timezone.utc)
        if as_of is not None and as_of.tzinfo is not None
        else None
    )
    if as_of is not None and as_of_utc is None:
        raise CsvImportError("as_of must be timezone-aware UTC datetime.")

    flags = _rights_flags_from_entry(entry)
    rights_version = str(data.get("rights_version") or entry.terms_version or "fixture-v1")
    evidence_list: list[EvidenceRecord] = []
    claim_list: list[ClaimRecord] = []
    link_list: list[ClaimEvidence] = []

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise CsvImportError(f"Item {idx} in '{json_path.name}' must be an object.")
        _validate_synthetic_label(
            FICTIONAL_SOURCE_ID,
            bool(item.get("is_synthetic", False)),
            item.get("fixture_label"),
            f"{json_path.name}[{idx}]",
        )
        observed_at = _parse_utc_datetime(str(item["observed_at"]), "observed_at", idx)
        published_at = _parse_utc_datetime(str(item["published_at"]), "published_at", idx)
        available_at = _parse_utc_datetime(str(item["available_at"]), "available_at", idx)
        retrieved_at = _parse_utc_datetime(str(item["retrieved_at"]), "retrieved_at", idx)

        if as_of_utc is not None and available_at > as_of_utc:
            if reject_future:
                raise CsvImportError(
                    f"{json_path.name}[{idx}]: item available_at {available_at.isoformat()} "
                    f"exceeds as_of {as_of_utc.isoformat()}."
                )
            continue

        excerpt = str(item["permitted_excerpt"])
        content_hash = canonical_sha256(
            {
                "evidence_id": item["evidence_id"],
                "canonical_locator": item["canonical_locator"],
                "passage_locator": item["passage_locator"],
                "permitted_excerpt": excerpt,
                "proposition": item["proposition"],
            }
        )
        claim_type: ClaimType = item["claim_type"]
        entity_id = item.get("company_id") or "MACRO_FICTIONAL_IN"
        raw_val = item.get("value")
        parsed_val: Decimal | str | int | None = None
        if raw_val is not None:
            try:
                parsed_val = Decimal(str(raw_val))
            except InvalidOperation:
                parsed_val = str(raw_val)

        try:
            ev = EvidenceRecord(
                evidence_id=item["evidence_id"],
                source_id=FICTIONAL_SOURCE_ID,
                company_id=item.get("company_id"),
                canonical_locator=item["canonical_locator"],
                passage_locator=item["passage_locator"],
                permitted_excerpt=excerpt,
                origin_cluster=item["origin_cluster"],
                content_hash=content_hash,
                observed_at=observed_at,
                published_at=published_at,
                available_at=available_at,
                retrieved_at=retrieved_at,
                rights_version=rights_version,
                status="verified",
                reason="Fictional fixture item (FICTIONAL_FIXTURE)",
                flags=flags,
            )
            cl = ClaimRecord(
                claim_id=item["claim_id"],
                entity_id=entity_id,
                claim_type=claim_type,
                proposition=item["proposition"],
                value=parsed_val,
                unit=item.get("unit"),
                period=item.get("period"),
                basis=item.get("basis"),
                support_status="verified",
            )
            link = ClaimEvidence(claim_id=cl.claim_id, evidence_id=ev.evidence_id)
        except (KeyError, ValidationError) as exc:
            raise CsvImportError(
                f"Invalid item {idx} in '{json_path.name}': {exc}"
            ) from exc

        evidence_list.append(ev)
        claim_list.append(cl)
        link_list.append(link)

    return evidence_list, claim_list, link_list


def load_fixture_filings(
    json_path: Path,
    *,
    register: SourceRightsRegister | None = None,
    as_of: datetime | None = None,
    reject_future: bool = True,
) -> tuple[list[EvidenceRecord], list[ClaimRecord], list[ClaimEvidence]]:
    """Load and validate fictional filings and financial statement claims."""
    return _load_claim_items(
        json_path,
        "filings",
        register=register,
        as_of=as_of,
        reject_future=reject_future,
    )


def load_fixture_news(
    json_path: Path,
    *,
    register: SourceRightsRegister | None = None,
    as_of: datetime | None = None,
    reject_future: bool = True,
) -> tuple[list[EvidenceRecord], list[ClaimRecord], list[ClaimEvidence]]:
    """Load and validate fictional news and macro narrative claims."""
    return _load_claim_items(
        json_path,
        "news",
        register=register,
        as_of=as_of,
        reject_future=reject_future,
    )


def load_fixture_adversarial(
    json_path: Path,
    *,
    register: SourceRightsRegister | None = None,
) -> list[AdversarialCase]:
    """Load and validate fictional adversarial/shock cases."""
    data, _ = _load_json_fixture(json_path, register=register)
    raw_cases = data.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise CsvImportError(f"Fixture '{json_path.name}' missing non-empty 'cases'.")
    try:
        return [AdversarialCase.model_validate(item) for item in raw_cases]
    except ValidationError as exc:
        raise CsvImportError(f"Invalid adversarial fixture: {exc}") from exc


def load_fixture_bundle(
    fixtures_dir: Path,
    *,
    register: SourceRightsRegister | None = None,
    as_of: datetime | None = None,
) -> FixtureBundle:
    """Load and cross-validate the complete offline fictional fixture bundle."""
    companies = load_fixture_companies(
        fixtures_dir / "companies.json", register=register
    )
    calendar = load_trading_calendar_csv(
        fixtures_dir / "calendar.csv",
        source_id=FICTIONAL_SOURCE_ID,
        register=register,
    )
    benchmark = import_prices_csv(
        fixtures_dir / "benchmark.csv",
        source_id=FICTIONAL_SOURCE_ID,
        register=register,
        as_of=as_of,
        allowed_instrument_ids={companies.benchmark.benchmark_id},
        trading_calendar=calendar,
    )
    company_ids = {c.company_id for c in companies.companies}
    prices = import_prices_csv(
        fixtures_dir / "prices.csv",
        source_id=FICTIONAL_SOURCE_ID,
        register=register,
        as_of=as_of,
        allowed_instrument_ids=company_ids,
        trading_calendar=calendar,
    )
    f_ev, f_cl, f_lk = load_fixture_filings(
        fixtures_dir / "filings.json", register=register, as_of=as_of
    )
    n_ev, n_cl, n_lk = load_fixture_news(
        fixtures_dir / "news.json", register=register, as_of=as_of
    )
    adversarial = load_fixture_adversarial(
        fixtures_dir / "adversarial.json", register=register
    )

    return FixtureBundle(
        fixture_label=FICTIONAL_FIXTURE_LABEL,
        is_synthetic=True,
        source_id=FICTIONAL_SOURCE_ID,
        rights_version=companies.rights_version,
        companies=companies,
        calendar=calendar,
        benchmark=benchmark,
        prices=prices,
        evidence_records=[*benchmark.evidence_records, *prices.evidence_records, *f_ev, *n_ev],
        claims=[*f_cl, *n_cl],
        claim_evidence=[*f_lk, *n_lk],
        adversarial_cases=adversarial,
    )
