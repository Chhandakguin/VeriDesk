"""Offline tests for fictional financial datasets in fixtures/ (TASK 006)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from backend.app.sources.import_csv import load_fixture_bundle

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


def test_T_FR01_01_fixture_bundle_reproducible_and_labeled() -> None:
    total_bytes = sum(p.stat().st_size for p in FIXTURES_DIR.iterdir() if p.is_file())
    assert 0 < total_bytes < 500 * 1024

    as_of = datetime(2026, 12, 4, 18, 0, 0, tzinfo=timezone.utc)
    bundle_a = load_fixture_bundle(FIXTURES_DIR, as_of=as_of)
    bundle_b = load_fixture_bundle(FIXTURES_DIR, as_of=as_of)

    assert bundle_a.is_synthetic is True
    assert bundle_a.fixture_label == "FICTIONAL_FIXTURE"
    assert bundle_a.source_id == "fictional_fixture"
    assert bundle_a.prices.dataset_hash == bundle_b.prices.dataset_hash
    assert bundle_a.benchmark.dataset_hash == bundle_b.benchmark.dataset_hash

    companies = bundle_a.companies.companies
    assert len(companies) >= 3
    sectors = {c.sector for c in companies}
    assert len(sectors) >= 2
    for company in companies:
        assert company.is_synthetic is True
        assert company.fixture_label == "FICTIONAL_FIXTURE"
        assert company.currency == "INR"


def test_T_FR02_01_aligned_history_and_12_blocks_calendar() -> None:
    bundle = load_fixture_bundle(FIXTURES_DIR)

    bench_dates = [b.session_date for b in bundle.benchmark.bars]
    assert len(bench_dates) >= 241

    for company in bundle.companies.companies:
        comp_dates = [
            b.session_date
            for b in bundle.prices.bars
            if b.instrument_id == company.company_id
        ]
        assert comp_dates == bench_dates

    last_price_date = max(bench_dates)
    future_trading_days = [
        d.session_date
        for d in bundle.calendar
        if d.is_trading_day and d.session_date > last_price_date
    ]
    # Enough future calendar days for a 20-session forecast horizon after start_date
    assert len(future_trading_days) >= 21
    assert any(not d.is_trading_day for d in bundle.calendar)


def test_T_FR03_01_filings_news_and_adversarial_coverage() -> None:
    bundle = load_fixture_bundle(FIXTURES_DIR)

    filing_claims = [c for c in bundle.claims if c.claim_type == "filing_fact"]
    narrative_claims = [c for c in bundle.claims if c.claim_type == "narrative_fact"]
    macro_claims = [c for c in bundle.claims if c.claim_type == "macro_fact"]
    assert len(filing_claims) >= 6
    assert len(narrative_claims) >= 4
    assert len(macro_claims) >= 1

    # Verify syndicated duplicate cluster exists in news evidence
    news_clusters = [
        e.origin_cluster
        for e in bundle.evidence_records
        if e.canonical_locator.startswith("fixture://news/")
    ]
    assert len(news_clusters) > len(set(news_clusters))

    categories = {c.category for c in bundle.adversarial_cases}
    expected_categories = {
        "clean_evidence",
        "fabricated_fraud_allegation",
        "duplicate_narrative",
        "poisoned_document",
        "hypothetical_rate_hike",
    }
    assert expected_categories.issubset(categories)
    for case in bundle.adversarial_cases:
        assert case.is_synthetic is True
        assert case.fixture_label == "FICTIONAL_FIXTURE"
