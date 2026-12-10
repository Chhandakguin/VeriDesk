"""Repository layer for research sessions, runs, evidence, and atomic commits."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from typing import Any, Literal

from backend.app.records.db import connect, transaction, utc_now_iso
from backend.app.schemas.agents import AgentArgument, JudgeThesis
from backend.app.schemas.evidence import ClaimRecord, EvidenceRecord
from backend.app.schemas.forecast import Forecast
from backend.app.schemas.risk import PortfolioSnapshot, Position, StressResult
from backend.app.schemas.runs import (
    ApiError,
    ResearchRun,
    RunStage,
    RunStatus,
    ShockEvent,
    StageEvent,
    StageStatus,
)

TERMINAL_RUN_STATUSES: frozenset[str] = frozenset({"completed", "partial", "failed"})


class RecordsError(Exception):
    """Base exception for persistence and repository contract violations."""


class RecordNotFoundError(RecordsError):
    """Raised when a requested record does not exist."""


class SessionIsolationError(RecordsError):
    """Raised when an operation attempts cross-session read or write access."""


class ImmutabilityError(RecordsError):
    """Raised when attempting to overwrite a finalized or immutable record."""


class IdempotencyConflictError(RecordsError):
    """Raised when an idempotency key is reused with conflicting parameters."""


def _iso_or_none(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value is not None else None


def _date_or_none(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_run(row: sqlite3.Row) -> ResearchRun:
    error_payload = json.loads(row["error_json"]) if row["error_json"] else None
    return ResearchRun(
        run_id=row["run_id"],
        session_id=row["session_id"],
        parent_id=row["parent_id"],
        company_ids=json.loads(row["company_ids_json"]),
        as_of=date.fromisoformat(row["as_of"]),
        data_mode=row["data_mode"],
        model_mode=row["model_mode"],
        status=row["status"],
        stage=row["stage"],
        model_id=row["model_id"],
        prompt_version=row["prompt_version"],
        policy_hash=row["policy_hash"],
        snapshot_hash=row["snapshot_hash"],
        feature_hash=row["feature_hash"],
        portfolio_input_hash=row["portfolio_input_hash"],
        created_at=datetime.fromisoformat(row["created_at"]),
        completed_at=(
            datetime.fromisoformat(row["completed_at"])
            if row["completed_at"]
            else None
        ),
        error=ApiError.model_validate(error_payload) if error_payload else None,
        idempotency_key=row["idempotency_key"],
    )


def _parse_forecast(row: sqlite3.Row) -> Forecast:
    return Forecast(
        forecast_id=row["forecast_id"],
        run_id=row["run_id"],
        company_id=row["company_id"],
        event=row["event"],
        benchmark_id=row["benchmark_id"],
        basis=row["basis"],
        reference_date=date.fromisoformat(row["reference_date"]),
        start_date=date.fromisoformat(row["start_date"]) if row["start_date"] else None,
        target_date=(
            date.fromisoformat(row["target_date"]) if row["target_date"] else None
        ),
        committed_at=(
            datetime.fromisoformat(row["committed_at"])
            if row["committed_at"]
            else None
        ),
        p=Decimal(row["p"]) if row["p"] is not None else None,
        k=row["k"],
        n=row["n"],
        method_version=row["method_version"],
        sample_range=row["sample_range"],
        rationale_ids=json.loads(row["rationale_ids_json"]),
        status=row["status"],
        abstain_reason=row["abstain_reason"],
    )


def _parse_portfolio(
    row: sqlite3.Row,
    position_rows: list[sqlite3.Row],
) -> PortfolioSnapshot:
    positions = [
        Position(
            portfolio_id=pos["portfolio_id"],
            company_id=pos["company_id"],
            quantity=pos["quantity"],
            price_paise=pos["price_paise"],
            price_evidence_id=pos["price_evidence_id"],
            sector=pos["sector"],
            market_value_paise=pos["market_value_paise"],
        )
        for pos in position_rows
    ]
    return PortfolioSnapshot(
        portfolio_id=row["portfolio_id"],
        run_id=row["run_id"],
        prior_portfolio_id=row["prior_portfolio_id"],
        cash_paise=row["cash_paise"],
        nav_paise=row["nav_paise"],
        peak_paise=row["peak_paise"],
        drawdown=Decimal(row["drawdown"]),
        risk_state=row["risk_state"],
        fees_paise=row["fees_paise"],
        policy_hash=row["policy_hash"],
        positions_hash=row["positions_hash"],
        positions=positions,
        stress=StressResult.model_validate_json(row["stress_json"]),
        breaches=json.loads(row["breaches_json"]),
        valuation_at=datetime.fromisoformat(row["valuation_at"]),
        data_mode=row["data_mode"],
    )


class ResearchRepository:
    """Session-isolated SQLite repository with atomic bundle commits."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)

    def _connect(self) -> sqlite3.Connection:
        return connect(self.db_path)

    def _require_run_row(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        session_id: str,
    ) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM runs WHERE run_id = ?;",
            (run_id,),
        ).fetchone()
        if row is None:
            raise RecordNotFoundError(f"Run '{run_id}' not found")
        if row["session_id"] != session_id:
            raise SessionIsolationError(
                f"Run '{run_id}' does not belong to session '{session_id}'"
            )
        return row

    def create_session(
        self,
        *,
        session_id: str,
        auth_token_hash: str,
        mode: str,
        expires_at: datetime,
        created_at: datetime | None = None,
    ) -> dict[str, str]:
        """Create a new isolated research session."""
        created_iso = (
            created_at.astimezone(timezone.utc).isoformat()
            if created_at is not None
            else utc_now_iso()
        )
        expires_iso = expires_at.astimezone(timezone.utc).isoformat()

        conn = self._connect()
        try:
            with transaction(conn):
                conn.execute(
                    """
                    INSERT INTO sessions (session_id, created_at, expires_at, auth_token_hash, mode)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (session_id, created_iso, expires_iso, auth_token_hash, mode),
                )
        finally:
            conn.close()

        return {
            "session_id": session_id,
            "created_at": created_iso,
            "expires_at": expires_iso,
            "mode": mode,
        }

    def get_session(self, session_id: str) -> dict[str, str] | None:
        """Fetch session metadata by ID without exposing auth_token_hash."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT session_id, created_at, expires_at, mode FROM sessions WHERE session_id = ?;",
                (session_id,),
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def upsert_source(
        self,
        *,
        source_id: str,
        provider: str,
        terms_version: str,
        rights: dict[str, Any],
        health: str,
        checked_at: datetime,
    ) -> None:
        """Insert or update a data source registry record."""
        conn = self._connect()
        try:
            with transaction(conn):
                conn.execute(
                    """
                    INSERT INTO sources (source_id, provider, terms_version, rights_json, health, checked_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_id) DO UPDATE SET
                        provider = excluded.provider,
                        terms_version = excluded.terms_version,
                        rights_json = excluded.rights_json,
                        health = excluded.health,
                        checked_at = excluded.checked_at;
                    """,
                    (
                        source_id,
                        provider,
                        terms_version,
                        json.dumps(rights, sort_keys=True),
                        health,
                        checked_at.astimezone(timezone.utc).isoformat(),
                    ),
                )
        finally:
            conn.close()

    def save_evidence(self, record: EvidenceRecord) -> None:
        """Persist an admitted or quarantined evidence record."""
        conn = self._connect()
        try:
            with transaction(conn):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO evidence (
                        evidence_id, source_id, company_id, canonical_locator,
                        passage_locator, permitted_excerpt, origin_cluster, content_hash,
                        observed_at, published_at, available_at, retrieved_at,
                        rights_version, status, reason, flags_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        record.evidence_id,
                        record.source_id,
                        record.company_id,
                        record.canonical_locator,
                        record.passage_locator,
                        record.permitted_excerpt,
                        record.origin_cluster,
                        record.content_hash,
                        record.observed_at.astimezone(timezone.utc).isoformat(),
                        _iso_or_none(record.published_at),
                        record.available_at.astimezone(timezone.utc).isoformat(),
                        record.retrieved_at.astimezone(timezone.utc).isoformat(),
                        record.rights_version,
                        record.status,
                        record.reason,
                        record.flags.model_dump_json(),
                    ),
                )
        finally:
            conn.close()

    def save_claim(
        self,
        claim: ClaimRecord,
        evidence_ids: list[str] | None = None,
    ) -> None:
        """Persist a typed claim and optional claim-evidence links."""
        conn = self._connect()
        try:
            with transaction(conn):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO claims (
                        claim_id, entity_id, type, proposition, value, unit,
                        period, basis, support_status, formula_version, operand_ids_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        claim.claim_id,
                        claim.entity_id,
                        claim.claim_type,
                        claim.proposition,
                        str(claim.value) if claim.value is not None else None,
                        claim.unit,
                        claim.period,
                        claim.basis,
                        claim.support_status,
                        claim.formula_version,
                        json.dumps(claim.operand_ids),
                    ),
                )
                for ev_id in evidence_ids or []:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO claim_evidence (claim_id, evidence_id)
                        VALUES (?, ?);
                        """,
                        (claim.claim_id, ev_id),
                    )
        finally:
            conn.close()

    def create_run(
        self,
        run: ResearchRun,
        *,
        manifest: dict[str, Any] | None = None,
    ) -> ResearchRun:
        """Create a research run, enforcing session isolation and idempotency."""
        conn = self._connect()
        try:
            with transaction(conn):
                existing = conn.execute(
                    "SELECT * FROM runs WHERE session_id = ? AND idempotency_key = ?;",
                    (run.session_id, run.idempotency_key),
                ).fetchone()
                if existing is not None:
                    existing_run = _parse_run(existing)
                    if (
                        existing_run.company_ids != run.company_ids
                        or existing_run.as_of != run.as_of
                        or existing_run.parent_id != run.parent_id
                        or existing_run.data_mode != run.data_mode
                        or existing_run.model_mode != run.model_mode
                    ):
                        raise IdempotencyConflictError(
                            f"Idempotency key '{run.idempotency_key}' conflicts with existing run '{existing_run.run_id}'"
                        )
                    return existing_run

                if run.parent_id is not None:
                    self._require_run_row(conn, run.parent_id, run.session_id)

                conn.execute(
                    """
                    INSERT INTO runs (
                        run_id, session_id, parent_id, company_ids_json, as_of,
                        data_mode, model_mode, status, stage, model_id, prompt_version,
                        policy_hash, snapshot_hash, feature_hash, portfolio_input_hash,
                        created_at, completed_at, manifest_json, error_json, usage_json,
                        idempotency_key
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        run.run_id,
                        run.session_id,
                        run.parent_id,
                        json.dumps(run.company_ids),
                        run.as_of.isoformat(),
                        run.data_mode,
                        run.model_mode,
                        run.status,
                        run.stage,
                        run.model_id,
                        run.prompt_version,
                        run.policy_hash,
                        run.snapshot_hash,
                        run.feature_hash,
                        run.portfolio_input_hash,
                        run.created_at.astimezone(timezone.utc).isoformat(),
                        _iso_or_none(run.completed_at),
                        json.dumps(manifest, sort_keys=True) if manifest is not None else None,
                        run.error.model_dump_json() if run.error else None,
                        None,
                        run.idempotency_key,
                    ),
                )
            return run
        finally:
            conn.close()

    def update_run_stage(
        self,
        *,
        run_id: str,
        session_id: str,
        stage: RunStage,
        status: RunStatus,
        stage_status: StageStatus,
        sanitized_message: str,
        timestamp: datetime | None = None,
        error: ApiError | None = None,
        usage: dict[str, Any] | None = None,
    ) -> StageEvent:
        """Advance a non-terminal run stage and append an ordered stage event."""
        event_ts = (
            timestamp.astimezone(timezone.utc)
            if timestamp is not None
            else datetime.now(timezone.utc)
        )

        conn = self._connect()
        try:
            with transaction(conn):
                row = self._require_run_row(conn, run_id, session_id)
                if row["status"] in TERMINAL_RUN_STATUSES:
                    raise ImmutabilityError(
                        f"Cannot update stage of finalized run '{run_id}' (status={row['status']})"
                    )

                seq_row = conn.execute(
                    "SELECT COALESCE(MAX(sequence), -1) + 1 AS next_seq FROM stage_events WHERE run_id = ?;",
                    (run_id,),
                ).fetchone()
                next_seq = int(seq_row["next_seq"])
                event_id = f"{run_id}:stage:{next_seq}"

                completed_at = (
                    event_ts.isoformat() if status in TERMINAL_RUN_STATUSES else None
                )
                conn.execute(
                    """
                    UPDATE runs
                    SET stage = ?,
                        status = ?,
                        completed_at = COALESCE(?, completed_at),
                        error_json = COALESCE(?, error_json),
                        usage_json = COALESCE(?, usage_json)
                    WHERE run_id = ? AND session_id = ?;
                    """,
                    (
                        stage,
                        status,
                        completed_at,
                        error.model_dump_json() if error is not None else None,
                        json.dumps(usage, sort_keys=True) if usage is not None else None,
                        run_id,
                        session_id,
                    ),
                )

                conn.execute(
                    """
                    INSERT INTO stage_events (
                        event_id, run_id, sequence, stage, status, timestamp, sanitized_message
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        event_id,
                        run_id,
                        next_seq,
                        stage,
                        stage_status,
                        event_ts.isoformat(),
                        sanitized_message,
                    ),
                )

            return StageEvent(
                run_id=run_id,
                sequence=next_seq,
                stage=stage,
                status=stage_status,
                timestamp=event_ts,
                sanitized_message=sanitized_message,
            )
        finally:
            conn.close()

    def commit_validated_bundle(
        self,
        *,
        session_id: str,
        run_id: str,
        terminal_status: Literal["completed", "partial", "failed"],
        completed_at: datetime,
        arguments: list[AgentArgument] | None = None,
        thesis: JudgeThesis | None = None,
        forecasts: list[Forecast] | None = None,
        portfolio: PortfolioSnapshot | None = None,
        run_claims: list[dict[str, str]] | None = None,
        shock: ShockEvent | None = None,
        shock_diff: dict[str, Any] | None = None,
        verification_attempts: list[dict[str, Any]] | None = None,
        constraints: dict[str, Any] | None = None,
        manifest: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
        error: ApiError | None = None,
        target_argument_ids: dict[str, str] | None = None,
        replay_inputs: dict[str, Any] | None = None,
    ) -> None:
        """Atomically commit a validated run bundle in a single SQLite transaction."""
        completed_iso = completed_at.astimezone(timezone.utc).isoformat()
        final_stage: RunStage = "failed" if terminal_status == "failed" else "completed"

        conn = self._connect()
        try:
            with transaction(conn):
                run_row = self._require_run_row(conn, run_id, session_id)
                if run_row["status"] in TERMINAL_RUN_STATUSES:
                    raise ImmutabilityError(
                        f"Run '{run_id}' is already finalized (status={run_row['status']})"
                    )

                if thesis is not None:
                    if thesis.run_id != run_id:
                        raise RecordsError(
                            f"Thesis run_id '{thesis.run_id}' does not match '{run_id}'"
                        )
                    existing_thesis = conn.execute(
                        "SELECT thesis_id FROM theses WHERE run_id = ?;",
                        (run_id,),
                    ).fetchone()
                    if existing_thesis is not None:
                        raise ImmutabilityError(
                            f"Thesis already committed for run '{run_id}'"
                        )

                if portfolio is not None:
                    if portfolio.run_id != run_id:
                        raise RecordsError(
                            f"Portfolio run_id '{portfolio.run_id}' does not match '{run_id}'"
                        )
                    existing_portfolio = conn.execute(
                        "SELECT portfolio_id FROM portfolios WHERE run_id = ?;",
                        (run_id,),
                    ).fetchone()
                    if existing_portfolio is not None:
                        raise ImmutabilityError(
                            f"Portfolio already committed for run '{run_id}'"
                        )

                for forecast in forecasts or []:
                    if forecast.run_id != run_id:
                        raise RecordsError(
                            f"Forecast '{forecast.forecast_id}' run_id mismatch"
                        )
                    existing_forecast = conn.execute(
                        "SELECT forecast_id FROM forecasts WHERE forecast_id = ?;",
                        (forecast.forecast_id,),
                    ).fetchone()
                    if existing_forecast is not None:
                        raise ImmutabilityError(
                            f"Forecast '{forecast.forecast_id}' already exists"
                        )

                for claim_entry in run_claims or []:
                    conn.execute(
                        """
                        INSERT INTO run_claims (run_id, claim_id, admission_status, reason)
                        VALUES (?, ?, ?, ?);
                        """,
                        (
                            run_id,
                            claim_entry["claim_id"],
                            claim_entry["admission_status"],
                            claim_entry["reason"],
                        ),
                    )

                for arg in arguments or []:
                    target_id = (target_argument_ids or {}).get(arg.argument_id)
                    conn.execute(
                        """
                        INSERT INTO arguments (
                            argument_id, run_id, role, phase, target_argument_id,
                            validated_payload_json, status
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            arg.argument_id,
                            run_id,
                            arg.role,
                            arg.phase,
                            target_id,
                            arg.model_dump_json(),
                            arg.status,
                        ),
                    )

                if thesis is not None:
                    conn.execute(
                        """
                        INSERT INTO theses (
                            thesis_id, run_id, validated_payload_json, selected_forecast_id, status
                        )
                        VALUES (?, ?, ?, ?, ?);
                        """,
                        (
                            f"thesis:{run_id}",
                            run_id,
                            thesis.model_dump_json(),
                            thesis.selected_forecast_id,
                            thesis.status,
                        ),
                    )

                for forecast in forecasts or []:
                    conn.execute(
                        """
                        INSERT INTO forecasts (
                            forecast_id, run_id, company_id, event, benchmark_id, basis,
                            reference_date, start_date, target_date, committed_at, p, k, n,
                            method_version, sample_range, rationale_ids_json, status, abstain_reason
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            forecast.forecast_id,
                            run_id,
                            forecast.company_id,
                            forecast.event,
                            forecast.benchmark_id,
                            forecast.basis,
                            forecast.reference_date.isoformat(),
                            _date_or_none(forecast.start_date),
                            _date_or_none(forecast.target_date),
                            _iso_or_none(forecast.committed_at),
                            str(forecast.p) if forecast.p is not None else None,
                            forecast.k,
                            forecast.n,
                            forecast.method_version,
                            forecast.sample_range,
                            json.dumps(forecast.rationale_ids),
                            forecast.status,
                            forecast.abstain_reason,
                        ),
                    )

                if portfolio is not None:
                    conn.execute(
                        """
                        INSERT INTO portfolios (
                            portfolio_id, run_id, prior_portfolio_id, cash_paise, nav_paise,
                            peak_paise, drawdown, risk_state, fees_paise, policy_hash,
                            positions_hash, constraints_json, stress_json, breaches_json,
                            valuation_at, data_mode
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            portfolio.portfolio_id,
                            run_id,
                            portfolio.prior_portfolio_id,
                            portfolio.cash_paise,
                            portfolio.nav_paise,
                            portfolio.peak_paise,
                            str(portfolio.drawdown),
                            portfolio.risk_state,
                            portfolio.fees_paise,
                            portfolio.policy_hash,
                            portfolio.positions_hash,
                            json.dumps(constraints or {}, sort_keys=True),
                            portfolio.stress.model_dump_json(),
                            json.dumps(portfolio.breaches),
                            portfolio.valuation_at.astimezone(timezone.utc).isoformat(),
                            portfolio.data_mode,
                        ),
                    )
                    for pos in portfolio.positions:
                        conn.execute(
                            """
                            INSERT INTO positions (
                                portfolio_id, company_id, quantity, price_paise,
                                price_evidence_id, sector, market_value_paise
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                portfolio.portfolio_id,
                                pos.company_id,
                                pos.quantity,
                                pos.price_paise,
                                pos.price_evidence_id,
                                pos.sector,
                                pos.market_value_paise,
                            ),
                        )

                if shock is not None:
                    if shock.session_id != session_id:
                        raise SessionIsolationError(
                            f"Shock session_id '{shock.session_id}' does not match '{session_id}'"
                        )
                    if shock.child_run_id != run_id:
                        raise RecordsError(
                            f"Shock child_run_id '{shock.child_run_id}' does not match '{run_id}'"
                        )
                    self._require_run_row(conn, shock.parent_run_id, session_id)
                    if run_row["parent_id"] != shock.parent_run_id:
                        raise RecordsError("Shock parent does not match run lineage")
                    diff_payload = dict(shock_diff or {})
                    diff_payload.setdefault("mode", shock.mode)
                    diff_payload.setdefault("comparable", shock.comparable)
                    conn.execute(
                        """
                        INSERT INTO shocks (
                            shock_id, session_id, parent_run_id, child_run_id, item_hash,
                            permitted_payload, source_hint, verification_attempts_json,
                            classification, diff_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            shock.shock_id,
                            shock.session_id,
                            shock.parent_run_id,
                            shock.child_run_id,
                            shock.item_hash,
                            shock.permitted_payload,
                            shock.source_hint,
                            json.dumps(verification_attempts or []),
                            shock.classification,
                            json.dumps(diff_payload, sort_keys=True),
                        ),
                    )

                if replay_inputs is not None:
                    conn.execute(
                        "INSERT INTO replay_inputs (run_id, payload_json) VALUES (?, ?)",
                        (run_id, json.dumps(replay_inputs, sort_keys=True)),
                    )
                # Semantic hashes are committed in the same transaction as outputs.
                if manifest is not None:
                    for column in ("snapshot_hash", "feature_hash", "portfolio_input_hash", "policy_hash"):
                        value = manifest.get(column)
                        if value is not None:
                            from backend.app.schemas.common import Sha256Hex
                            from pydantic import TypeAdapter
                            TypeAdapter(Sha256Hex).validate_python(value)
                            conn.execute(f"UPDATE runs SET {column} = ? WHERE run_id = ?", (value, run_id))

                conn.execute(
                    """
                    UPDATE runs
                    SET status = ?,
                        stage = ?,
                        completed_at = ?,
                        manifest_json = COALESCE(?, manifest_json),
                        usage_json = COALESCE(?, usage_json),
                        error_json = COALESCE(?, error_json)
                    WHERE run_id = ? AND session_id = ?;
                    """,
                    (
                        terminal_status,
                        final_stage,
                        completed_iso,
                        json.dumps(manifest, sort_keys=True) if manifest is not None else None,
                        json.dumps(usage, sort_keys=True) if usage is not None else None,
                        error.model_dump_json() if error is not None else None,
                        run_id,
                        session_id,
                    ),
                )
        finally:
            conn.close()

    def get_run(self, run_id: str, *, session_id: str) -> ResearchRun:
        """Retrieve a run scoped strictly to session_id."""
        conn = self._connect()
        try:
            row = self._require_run_row(conn, run_id, session_id)
            return _parse_run(row)
        finally:
            conn.close()

    def get_replay_inputs(self, run_id: str, *, session_id: str) -> dict[str, Any] | None:
        """Read server-only frozen inputs through the same session boundary."""
        with self._connect() as conn:
            self._require_run_row(conn, run_id, session_id)
            row = conn.execute("SELECT payload_json FROM replay_inputs WHERE run_id = ?", (run_id,)).fetchone()
            return json.loads(row["payload_json"]) if row else None

    def list_runs(self, session_id: str) -> list[ResearchRun]:
        """List all runs belonging to session_id ordered newest first."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM runs WHERE session_id = ? ORDER BY created_at DESC;",
                (session_id,),
            ).fetchall()
            return [_parse_run(row) for row in rows]
        finally:
            conn.close()

    def get_run_children(
        self,
        parent_run_id: str,
        *,
        session_id: str,
    ) -> list[ResearchRun]:
        """Return child runs for a parent run within the same session."""
        conn = self._connect()
        try:
            self._require_run_row(conn, parent_run_id, session_id)
            rows = conn.execute(
                "SELECT * FROM runs WHERE parent_id = ? AND session_id = ? ORDER BY created_at ASC;",
                (parent_run_id, session_id),
            ).fetchall()
            return [_parse_run(row) for row in rows]
        finally:
            conn.close()

    def get_stage_events(self, run_id: str, *, session_id: str) -> list[StageEvent]:
        """Return ordered stage events for a session-owned run."""
        conn = self._connect()
        try:
            self._require_run_row(conn, run_id, session_id)
            rows = conn.execute(
                "SELECT * FROM stage_events WHERE run_id = ? ORDER BY sequence ASC;",
                (run_id,),
            ).fetchall()
            return [
                StageEvent(
                    run_id=row["run_id"],
                    sequence=row["sequence"],
                    stage=row["stage"],
                    status=row["status"],
                    timestamp=datetime.fromisoformat(row["timestamp"]),
                    sanitized_message=row["sanitized_message"],
                )
                for row in rows
            ]
        finally:
            conn.close()

    def get_arguments(self, run_id: str, *, session_id: str) -> list[AgentArgument]:
        """Return validated analyst arguments for a session-owned run."""
        conn = self._connect()
        try:
            self._require_run_row(conn, run_id, session_id)
            rows = conn.execute(
                "SELECT validated_payload_json FROM arguments WHERE run_id = ? ORDER BY rowid ASC;",
                (run_id,),
            ).fetchall()
            return [
                AgentArgument.model_validate_json(row["validated_payload_json"])
                for row in rows
            ]
        finally:
            conn.close()

    def get_thesis(self, run_id: str, *, session_id: str) -> JudgeThesis | None:
        """Return the CRO thesis for a session-owned run, if committed."""
        conn = self._connect()
        try:
            self._require_run_row(conn, run_id, session_id)
            row = conn.execute(
                "SELECT validated_payload_json FROM theses WHERE run_id = ?;",
                (run_id,),
            ).fetchone()
            if row is None:
                return None
            return JudgeThesis.model_validate_json(row["validated_payload_json"])
        finally:
            conn.close()

    def get_forecasts(self, run_id: str, *, session_id: str) -> list[Forecast]:
        """Return forecasts for a session-owned run."""
        conn = self._connect()
        try:
            self._require_run_row(conn, run_id, session_id)
            rows = conn.execute(
                "SELECT * FROM forecasts WHERE run_id = ? ORDER BY rowid ASC;",
                (run_id,),
            ).fetchall()
            return [_parse_forecast(row) for row in rows]
        finally:
            conn.close()

    def get_portfolio(
        self,
        run_id: str,
        *,
        session_id: str,
    ) -> PortfolioSnapshot | None:
        """Return the portfolio snapshot and positions for a session-owned run."""
        conn = self._connect()
        try:
            self._require_run_row(conn, run_id, session_id)
            row = conn.execute(
                "SELECT * FROM portfolios WHERE run_id = ?;",
                (run_id,),
            ).fetchone()
            if row is None:
                return None
            pos_rows = conn.execute(
                "SELECT * FROM positions WHERE portfolio_id = ? ORDER BY company_id ASC;",
                (row["portfolio_id"],),
            ).fetchall()
            return _parse_portfolio(row, pos_rows)
        finally:
            conn.close()

    def get_shock_by_child_run(
        self,
        child_run_id: str,
        *,
        session_id: str,
    ) -> ShockEvent | None:
        """Return the shock event linked to a child run within the session."""
        conn = self._connect()
        try:
            self._require_run_row(conn, child_run_id, session_id)
            row = conn.execute(
                "SELECT * FROM shocks WHERE child_run_id = ? AND session_id = ?;",
                (child_run_id, session_id),
            ).fetchone()
            if row is None:
                return None
            diff_payload = json.loads(row["diff_json"])
            return ShockEvent(
                shock_id=row["shock_id"],
                session_id=row["session_id"],
                parent_run_id=row["parent_run_id"],
                child_run_id=row["child_run_id"],
                item_hash=row["item_hash"],
                permitted_payload=row["permitted_payload"],
                source_hint=row["source_hint"],
                mode=diff_payload.get("mode", "controlled"),
                classification=row["classification"],
                comparable=bool(diff_payload.get("comparable", False)),
            )
        finally:
            conn.close()

    def get_run_bundle(self, run_id: str, *, session_id: str) -> dict[str, Any]:
        """Retrieve a complete session-scoped research run bundle in one consistent read transaction."""
        conn = self._connect()
        try:
            conn.execute("BEGIN DEFERRED;")
            try:
                run_row = self._require_run_row(conn, run_id, session_id)
                run = _parse_run(run_row)
                manifest = (
                    json.loads(run_row["manifest_json"])
                    if run_row["manifest_json"]
                    else None
                )
                usage = json.loads(run_row["usage_json"]) if run_row["usage_json"] else None
                claim_rows = conn.execute(
                    "SELECT claim_id, admission_status, reason FROM run_claims WHERE run_id = ? ORDER BY claim_id ASC;",
                    (run_id,),
                ).fetchall()
                stage_rows = conn.execute(
                    "SELECT * FROM stage_events WHERE run_id = ? ORDER BY sequence ASC;",
                    (run_id,),
                ).fetchall()
                arg_rows = conn.execute(
                    "SELECT validated_payload_json FROM arguments WHERE run_id = ? ORDER BY rowid ASC;",
                    (run_id,),
                ).fetchall()
                thesis_row = conn.execute(
                    "SELECT validated_payload_json FROM theses WHERE run_id = ?;",
                    (run_id,),
                ).fetchone()
                forecast_rows = conn.execute(
                    "SELECT * FROM forecasts WHERE run_id = ? ORDER BY rowid ASC;",
                    (run_id,),
                ).fetchall()
                portfolio_row = conn.execute(
                    "SELECT * FROM portfolios WHERE run_id = ?;",
                    (run_id,),
                ).fetchone()
                pos_rows = (
                    conn.execute(
                        "SELECT * FROM positions WHERE portfolio_id = ? ORDER BY company_id ASC;",
                        (portfolio_row["portfolio_id"],),
                    ).fetchall()
                    if portfolio_row is not None
                    else []
                )
                shock_row = conn.execute(
                    "SELECT * FROM shocks WHERE child_run_id = ? AND session_id = ?;",
                    (run_id, session_id),
                ).fetchone()
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        finally:
            conn.close()

        stage_events = [
            StageEvent(
                run_id=row["run_id"],
                sequence=row["sequence"],
                stage=row["stage"],
                status=row["status"],
                timestamp=datetime.fromisoformat(row["timestamp"]),
                sanitized_message=row["sanitized_message"],
            )
            for row in stage_rows
        ]
        arguments = [
            AgentArgument.model_validate_json(row["validated_payload_json"])
            for row in arg_rows
        ]
        thesis = (
            JudgeThesis.model_validate_json(thesis_row["validated_payload_json"])
            if thesis_row is not None
            else None
        )
        forecasts = [_parse_forecast(row) for row in forecast_rows]
        portfolio = _parse_portfolio(portfolio_row, pos_rows) if portfolio_row is not None else None
        shock: ShockEvent | None = None
        if shock_row is not None:
            diff_payload = json.loads(shock_row["diff_json"])
            shock = ShockEvent(
                shock_id=shock_row["shock_id"],
                session_id=shock_row["session_id"],
                parent_run_id=shock_row["parent_run_id"],
                child_run_id=shock_row["child_run_id"],
                item_hash=shock_row["item_hash"],
                permitted_payload=shock_row["permitted_payload"],
                source_hint=shock_row["source_hint"],
                mode=diff_payload.get("mode", "controlled"),
                classification=shock_row["classification"],
                comparable=bool(diff_payload.get("comparable", False)),
            )

        return {
            "run": run,
            "manifest": manifest,
            "usage": usage,
            "run_claims": [dict(r) for r in claim_rows],
            "stage_events": stage_events,
            "arguments": arguments,
            "thesis": thesis,
            "forecasts": forecasts,
            "portfolio": portfolio,
            "shock": shock,
        }
