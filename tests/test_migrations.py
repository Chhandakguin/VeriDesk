"""Tests for SQLite connection pragmas and repeatable migrations (TASK 012)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

import pytest

from backend.app.records.db import connect, run_migrations

EXPECTED_TABLES = {
    "schema_migrations",
    "sessions",
    "sources",
    "companies",
    "evidence",
    "claims",
    "claim_evidence",
    "prices",
    "runs",
    "run_claims",
    "arguments",
    "theses",
    "forecasts",
    "resolutions",
    "portfolios",
    "positions",
    "paper_trades",
    "shocks",
    "stage_events",
    "budget_ledger",
    "evaluations",
    "replay_inputs",
    "claim_verifications",
    "replay_manifests",
}

EXPECTED_INDEXES = {
    "idx_runs_session_created",
    "idx_runs_parent",
    "idx_evidence_source_hash",
    "idx_evidence_company_available",
    "idx_prices_instrument_date",
    "idx_stage_events_run_seq",
}


def test_T_NFR07_01_fresh_migration_creates_tables_and_indexes(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh.db"
    applied = run_migrations(db_path)

    assert applied == [
        "001_initial.sql",
        "002_replay_inputs.sql",
        "003_run_sources.sql",
        "004_session_auth_kind.sql",
        "005_claim_verifications.sql",
        "006_replay_manifests.sql",
    ]

    conn = connect(db_path)
    try:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ).fetchall()
        }
        indexes = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index';"
            ).fetchall()
        }
        assert EXPECTED_TABLES.issubset(tables)
        assert EXPECTED_INDEXES.issubset(indexes)
    finally:
        conn.close()


def test_T_NFR07_02_idempotent_migrations_preserve_existing_data(tmp_path: Path) -> None:
    db_path = tmp_path / "idempotent.db"
    assert run_migrations(db_path) == [
        "001_initial.sql",
        "002_replay_inputs.sql",
        "003_run_sources.sql",
        "004_session_auth_kind.sql",
        "005_claim_verifications.sql",
        "006_replay_manifests.sql",
    ]

    now = datetime.now(timezone.utc)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (session_id, created_at, expires_at, auth_token_hash, mode) VALUES (?, ?, ?, ?, ?);",
            (
                "sess-keep-1",
                now.isoformat(),
                (now + timedelta(hours=1)).isoformat(),
                "a" * 64,
                "fixture",
            ),
        )
    finally:
        conn.close()

    second_run = run_migrations(db_path)
    assert second_run == []

    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT session_id, mode FROM sessions WHERE session_id = ?;",
            ("sess-keep-1",),
        ).fetchone()
        assert row is not None
        assert row["session_id"] == "sess-keep-1"
        assert row["mode"] == "fixture"
    finally:
        conn.close()


def test_T_NFR07_03_connection_enforces_foreign_keys_and_rollback_journal(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "pragmas.db"
    run_migrations(db_path)

    conn = connect(db_path)
    try:
        fk_enabled = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert fk_enabled == 1
        assert str(journal_mode).lower() == "delete"

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, session_id, parent_id, company_ids_json, as_of,
                    data_mode, model_mode, status, stage, model_id, prompt_version,
                    policy_hash, snapshot_hash, feature_hash, portfolio_input_hash,
                    created_at, idempotency_key
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "run-orphan",
                    "missing-session",
                    None,
                    '["COMP-A"]',
                    "2026-12-01",
                    "fixture",
                    "mock",
                    "queued",
                    "queued",
                    "mock-model",
                    "v1",
                    "0" * 64,
                    "1" * 64,
                    "2" * 64,
                    "3" * 64,
                    datetime.now(timezone.utc).isoformat(),
                    "idem-orphan",
                ),
            )
    finally:
        conn.close()
