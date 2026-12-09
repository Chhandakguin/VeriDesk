"""Offline unit tests for authorized CSV and fixture ingestion (TASK 006)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import shutil
import uuid

import pytest

from backend.app.sources import (
    SourcePermissions,
    SourceRightsEntry,
    SourceRightsError,
    SourceRightsRegister,
)
from backend.app.sources.import_csv import (
    CsvImportError,
    import_prices_csv,
    load_trading_calendar_csv,
)

PRICE_HEADER = (
    "source_id,instrument_id,session_date,available_at,retrieved_at,"
    "close_paise,adjusted_close_decimal,basis,currency,exchange,"
    "is_synthetic,fixture_label\n"
)
CAL_HEADER = "session_date,exchange,is_trading_day,session_type,is_synthetic,fixture_label\n"


@pytest.fixture
def tmp_path() -> Path:
    """Workspace-local temp directory compatible with sandboxed pytest runs."""
    base = Path(__file__).resolve().parent.parent / ".pytest_cache" / f"tmp_{uuid.uuid4().hex[:8]}"
    base.mkdir(parents=True, exist_ok=True)
    try:
        yield base
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _make_authorized_register(
    source_id: str = "authorized_csv",
    storage_ttl_seconds: int | None = 3600,
) -> SourceRightsRegister:
    return SourceRightsRegister(
        [
            SourceRightsEntry(
                source_id=source_id,
                provider="Operator Authorized CSV",
                terms_version="op-v1",
                storage_ttl_seconds=storage_ttl_seconds,
                permissions=SourcePermissions(
                    retrieval="allowed",
                    storage="allowed",
                    derived_output="allowed",
                ),
            )
        ]
    )


def test_T_DC01_01_rejects_unauthorized_and_excluded_sources(tmp_path: Path) -> None:
    csv_file = tmp_path / "prices.csv"
    csv_file.write_text(
        PRICE_HEADER
        + "authorized_csv,TEST_EQ,2026-12-01,2026-12-01T10:30:00Z,"
        + "2026-12-01T12:00:00Z,10000,100.00,split_adjusted_price,INR,NSE,false,\n",
        encoding="utf-8",
    )

    # Default register has authorized_csv as unknown -> fail closed
    with pytest.raises(SourceRightsError):
        import_prices_csv(csv_file, source_id="authorized_csv")

    # Excluded source -> fail closed
    with pytest.raises(SourceRightsError):
        import_prices_csv(csv_file, source_id="yfinance")

    # Unregistered source -> fail closed
    with pytest.raises(SourceRightsError):
        import_prices_csv(csv_file, source_id="unregistered_feed")


def test_T_DC01_02_authorized_csv_import_preserves_provenance_and_hashes(
    tmp_path: Path,
) -> None:
    csv_file = tmp_path / "authorized_prices.csv"
    csv_file.write_text(
        PRICE_HEADER
        + "authorized_csv,TEST_EQ,2026-12-01,2026-12-01T10:30:00Z,"
        + "2026-12-01T12:00:00Z,10050,100.50,split_adjusted_price,INR,NSE,false,\n"
        + "authorized_csv,TEST_EQ,2026-12-02,2026-12-02T10:30:00Z,"
        + "2026-12-02T12:00:00Z,10125,101.25,split_adjusted_price,INR,NSE,false,\n",
        encoding="utf-8",
    )
    reg = _make_authorized_register()
    result = import_prices_csv(
        csv_file,
        source_id="authorized_csv",
        register=reg,
        as_of=datetime(2026, 12, 2, 18, 0, 0, tzinfo=timezone.utc),
    )

    assert len(result.bars) == 2
    assert result.rights_version == "op-v1"
    assert result.bars[0].canonical_locator == "csv://authorized_prices.csv"
    assert result.bars[0].passage_locator == "row:2"
    assert result.bars[1].passage_locator == "row:3"
    assert len(result.evidence_records) == 2
    assert result.evidence_records[0].flags.rights_retrieval == "allowed"
    assert result.evidence_records[0].flags.rights_storage == "allowed"
    assert result.evidence_records[0].flags.rights_model_transfer == "unknown"


def test_T_FR01_01_rejects_missing_synthetic_label_on_fictional_source(
    tmp_path: Path,
) -> None:
    csv_file = tmp_path / "bad_fict.csv"
    csv_file.write_text(
        PRICE_HEADER
        + "fictional_fixture,FICT_IND_01,2026-12-01,2026-12-01T10:30:00Z,"
        + "2026-12-01T12:00:00Z,10000,100.00,split_adjusted_price,INR,FICTIONAL_NSE,false,\n",
        encoding="utf-8",
    )
    with pytest.raises(CsvImportError, match="FICTIONAL_FIXTURE"):
        import_prices_csv(csv_file, source_id="fictional_fixture")


def test_T_FR02_01_rejects_future_dated_data_leakage(tmp_path: Path) -> None:
    csv_file = tmp_path / "future.csv"
    csv_file.write_text(
        PRICE_HEADER
        + "fictional_fixture,FICT_IND_01,2026-12-05,2026-12-05T10:30:00Z,"
        + "2026-12-05T12:00:00Z,10000,100.00,split_adjusted_price,INR,FICTIONAL_NSE,true,FICTIONAL_FIXTURE\n",
        encoding="utf-8",
    )
    with pytest.raises(CsvImportError, match="future data leakage"):
        import_prices_csv(
            csv_file,
            source_id="fictional_fixture",
            as_of=datetime(2026, 12, 4, 18, 0, 0, tzinfo=timezone.utc),
        )


def test_T_FR02_02_rejects_duplicates_gaps_and_non_trading_days(tmp_path: Path) -> None:
    cal_file = tmp_path / "cal.csv"
    cal_file.write_text(
        CAL_HEADER
        + "2026-12-01,FICTIONAL_NSE,true,regular,true,FICTIONAL_FIXTURE\n"
        + "2026-12-02,FICTIONAL_NSE,true,regular,true,FICTIONAL_FIXTURE\n"
        + "2026-12-03,FICTIONAL_NSE,true,regular,true,FICTIONAL_FIXTURE\n"
        + "2026-12-04,FICTIONAL_NSE,false,synthetic_holiday,true,FICTIONAL_FIXTURE\n",
        encoding="utf-8",
    )
    calendar = load_trading_calendar_csv(cal_file, source_id="fictional_fixture")

    # Duplicate row
    dup_csv = tmp_path / "dup.csv"
    dup_csv.write_text(
        PRICE_HEADER
        + "fictional_fixture,FICT_IND_01,2026-12-01,2026-12-01T10:30:00Z,"
        + "2026-12-01T12:00:00Z,10000,100.00,split_adjusted_price,INR,FICTIONAL_NSE,true,FICTIONAL_FIXTURE\n"
        + "fictional_fixture,FICT_IND_01,2026-12-01,2026-12-01T10:30:00Z,"
        + "2026-12-01T12:00:00Z,10000,100.00,split_adjusted_price,INR,FICTIONAL_NSE,true,FICTIONAL_FIXTURE\n",
        encoding="utf-8",
    )
    with pytest.raises(CsvImportError, match="duplicate"):
        import_prices_csv(dup_csv, source_id="fictional_fixture", trading_calendar=calendar)

    # Gap (missing 2026-12-02)
    gap_csv = tmp_path / "gap.csv"
    gap_csv.write_text(
        PRICE_HEADER
        + "fictional_fixture,FICT_IND_01,2026-12-01,2026-12-01T10:30:00Z,"
        + "2026-12-01T12:00:00Z,10000,100.00,split_adjusted_price,INR,FICTIONAL_NSE,true,FICTIONAL_FIXTURE\n"
        + "fictional_fixture,FICT_IND_01,2026-12-03,2026-12-03T10:30:00Z,"
        + "2026-12-03T12:00:00Z,10200,102.00,split_adjusted_price,INR,FICTIONAL_NSE,true,FICTIONAL_FIXTURE\n",
        encoding="utf-8",
    )
    with pytest.raises(CsvImportError, match="Missing 1 trading session"):
        import_prices_csv(gap_csv, source_id="fictional_fixture", trading_calendar=calendar)

    # Holiday session
    holiday_csv = tmp_path / "holiday.csv"
    holiday_csv.write_text(
        PRICE_HEADER
        + "fictional_fixture,FICT_IND_01,2026-12-04,2026-12-04T10:30:00Z,"
        + "2026-12-04T12:00:00Z,10000,100.00,split_adjusted_price,INR,FICTIONAL_NSE,true,FICTIONAL_FIXTURE\n",
        encoding="utf-8",
    )
    with pytest.raises(CsvImportError, match="not a valid trading day"):
        import_prices_csv(holiday_csv, source_id="fictional_fixture", trading_calendar=calendar)


def test_T_FR02_03_rejects_malformed_currency_basis_and_nonfinite_values(
    tmp_path: Path,
) -> None:
    bad_ccy = tmp_path / "usd.csv"
    bad_ccy.write_text(
        PRICE_HEADER
        + "fictional_fixture,FICT_IND_01,2026-12-01,2026-12-01T10:30:00Z,"
        + "2026-12-01T12:00:00Z,10000,100.00,split_adjusted_price,USD,FICTIONAL_NSE,true,FICTIONAL_FIXTURE\n",
        encoding="utf-8",
    )
    with pytest.raises(CsvImportError, match="unsupported currency"):
        import_prices_csv(bad_ccy, source_id="fictional_fixture")

    bad_nan = tmp_path / "nan.csv"
    bad_nan.write_text(
        PRICE_HEADER
        + "fictional_fixture,FICT_IND_01,2026-12-01,2026-12-01T10:30:00Z,"
        + "2026-12-01T12:00:00Z,10000,NaN,split_adjusted_price,INR,FICTIONAL_NSE,true,FICTIONAL_FIXTURE\n",
        encoding="utf-8",
    )
    with pytest.raises(CsvImportError, match="must be finite"):
        import_prices_csv(bad_nan, source_id="fictional_fixture")

    mixed_basis = tmp_path / "mixed_basis.csv"
    mixed_basis.write_text(
        PRICE_HEADER
        + "fictional_fixture,FICT_IND_01,2026-12-01,2026-12-01T10:30:00Z,"
        + "2026-12-01T12:00:00Z,10000,100.00,split_adjusted_price,INR,FICTIONAL_NSE,true,FICTIONAL_FIXTURE\n"
        + "fictional_fixture,FICT_IND_01,2026-12-02,2026-12-02T10:30:00Z,"
        + "2026-12-02T12:00:00Z,10100,101.00,unadjusted_price,INR,FICTIONAL_NSE,true,FICTIONAL_FIXTURE\n",
        encoding="utf-8",
    )
    with pytest.raises(CsvImportError, match="inconsistent price basis"):
        import_prices_csv(mixed_basis, source_id="fictional_fixture")


def test_T_FR02_04_enforces_storage_ttl_on_import(tmp_path: Path) -> None:
    csv_file = tmp_path / "ttl.csv"
    csv_file.write_text(
        PRICE_HEADER
        + "authorized_csv,TEST_EQ,2026-12-01,2026-12-01T10:30:00Z,"
        + "2026-12-01T12:00:00Z,10000,100.00,split_adjusted_price,INR,NSE,false,\n",
        encoding="utf-8",
    )
    reg = _make_authorized_register(storage_ttl_seconds=600)
    with pytest.raises(SourceRightsError, match="Exceeds|exceeds"):
        import_prices_csv(
            csv_file,
            source_id="authorized_csv",
            register=reg,
            requested_ttl_seconds=1200,
        )
