"""Bounded single-worker in-process execution queue with startup recovery (TASK 013)."""

from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from backend.app.agents.adapter import ModelAdapter
from backend.app.config import Settings
from backend.app.orchestration.pipeline import execute_research_run
from backend.app.records.db import connect, transaction
from backend.app.records.repository import ResearchRepository
from backend.app.schemas.risk import DataMode, ModelMode
from backend.app.schemas.runs import ApiError
from backend.app.sources.registry import SourceRightsRegister

logger = logging.getLogger(__name__)

MAX_PENDING_RUNS = 4


class QueueFullError(RuntimeError):
    """Raised when the bounded run queue (max 4 pending) is full."""


@dataclass(frozen=True)
class QueuedJob:
    """In-memory work item for the single-worker background executor."""

    run_id: str
    session_id: str
    company_id: str
    as_of: datetime
    data_mode: DataMode
    model_mode: ModelMode
    adapter_override: ModelAdapter | None = None
    fallback_adapter_override: ModelAdapter | None = None
    real_providers: Any = None
    deterministic_only: bool = False
    allow_provider_fallback: bool | None = None
    requested_mode: str | None = None
    shock_raw_text: str | None = None
    shock_source_hint: str | None = None


def recover_unfinished_runs(db_path: Path | str) -> int:
    """Mark any queued/running runs left over from an unexpected restart as partial."""
    now_iso = datetime.now(timezone.utc).isoformat()
    err_json = ApiError(
        code="interrupted_by_restart",
        message="Run was interrupted before completion and marked partial on startup.",
        stage="failed",
        retryable=True,
        request_id="startup_recovery",
    ).model_dump_json()

    with connect(db_path) as conn, transaction(conn):
        cur = conn.execute(
            """
            UPDATE runs
            SET status = 'partial',
                stage = 'failed',
                completed_at = COALESCE(completed_at, ?),
                error_json = COALESCE(error_json, ?)
            WHERE status IN ('queued', 'running')
            """,
            (now_iso, err_json),
        )
        return int(cur.rowcount)


class BoundedRunWorker:
    """Single-worker bounded queue (max 4 pending, 1 active globally)."""

    def __init__(
        self,
        *,
        db_path: Path | str,
        settings: Settings,
        fixtures_dir: Path,
        register: SourceRightsRegister | None = None,
        register_provider: Callable[[], SourceRightsRegister] | None = None,
        max_pending: int = MAX_PENDING_RUNS,
    ) -> None:
        self.db_path = db_path
        self.settings = settings
        self.fixtures_dir = fixtures_dir
        self.register = register
        self._register_provider = register_provider
        self._queue: queue.Queue[QueuedJob | None] = queue.Queue(maxsize=max_pending)
        self._lock = threading.Lock()
        self._active_run_id: str | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the single background worker thread if not already running."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="promptwaves-run-worker", daemon=True)
            self._thread.start()

    def shutdown(self, timeout: float = 5.0) -> None:
        """Signal shutdown and wait cleanly for the worker thread."""
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def pending_count(self) -> int:
        """Return number of queued items waiting for execution."""
        return self._queue.qsize()

    def active_run_id(self) -> str | None:
        """Return currently executing run_id if any."""
        with self._lock:
            return self._active_run_id

    def enqueue(self, job: QueuedJob) -> None:
        """Enqueue a run job or raise QueueFullError if max pending reached."""
        self.start()
        try:
            self._queue.put_nowait(job)
        except queue.Full as exc:
            raise QueueFullError(f"Research run queue is full (max {self._queue.maxsize} pending).") from exc

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if item is None:
                self._queue.task_done()
                break
            with self._lock:
                self._active_run_id = item.run_id
            try:
                active_register = (
                    self._register_provider()
                    if self._register_provider is not None
                    else self.register
                )
                repo = ResearchRepository(self.db_path, register=active_register,
                                          register_provider=self._register_provider)
                execute_research_run(
                    repo=repo,
                    run_id=item.run_id,
                    session_id=item.session_id,
                    company_id=item.company_id,
                    as_of=item.as_of,
                    data_mode=item.data_mode,
                    model_mode=item.model_mode,
                    settings=self.settings,
                    fixtures_dir=self.fixtures_dir,
                    register=active_register,
                    adapter_override=item.adapter_override,
                    fallback_adapter_override=item.fallback_adapter_override,
                    real_providers=item.real_providers,
                    deterministic_only=item.deterministic_only,
                    allow_provider_fallback=item.allow_provider_fallback,
                    requested_mode=item.requested_mode,
                    shock_raw_text=item.shock_raw_text,
                    shock_source_hint=item.shock_source_hint,
                )
            except Exception:
                logger.exception("Unhandled exception executing research run %s", item.run_id)
                try:
                    fallback_repo = ResearchRepository(self.db_path)
                    err = ApiError(
                        code="worker_execution_error",
                        message="Research run failed unexpectedly during background execution.",
                        stage="failed",
                        retryable=True,
                        request_id=item.run_id,
                    )
                    fallback_repo.update_run_stage(
                        run_id=item.run_id,
                        session_id=item.session_id,
                        stage="failed",
                        status="failed",
                        stage_status="failed",
                        sanitized_message="Run failed due to an unexpected worker execution error.",
                        error=err,
                    )
                except Exception:
                    logger.exception(
                        "Failed to persist terminal failure state for research run %s",
                        item.run_id,
                    )
            finally:
                with self._lock:
                    self._active_run_id = None
                self._queue.task_done()
