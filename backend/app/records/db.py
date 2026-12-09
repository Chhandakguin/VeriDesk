"""SQLite connection management, short transactions, and repeatable migrations."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"


def utc_now_iso() -> str:
    """Return the current UTC timestamp formatted as ISO-8601."""
    return datetime.now(timezone.utc).isoformat()


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys ON and rollback journal mode."""
    path_str = str(db_path)
    if path_str != ":memory:":
        Path(path_str).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(path_str, isolation_level=None, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = DELETE;")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Execute a short explicit SQLite transaction with automatic rollback on error."""
    if conn.in_transaction:
        yield conn
        return

    conn.execute("BEGIN IMMEDIATE;")
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    else:
        if conn.in_transaction:
            conn.execute("COMMIT;")


def run_migrations(
    db_path: str | Path,
    migrations_dir: Path | None = None,
) -> list[str]:
    """Apply unapplied numbered SQL migrations idempotently and return applied names."""
    target_dir = migrations_dir or DEFAULT_MIGRATIONS_DIR
    if not target_dir.is_dir():
        raise FileNotFoundError(f"Migrations directory does not exist: {target_dir}")

    migration_files = sorted(target_dir.glob("*.sql"), key=lambda p: p.name)
    applied: list[str] = []

    conn = connect(db_path)
    try:
        with transaction(conn):
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                """
            )
            existing = {
                row["version"]
                for row in conn.execute("SELECT version FROM schema_migrations;").fetchall()
            }

        for migration_path in migration_files:
            version = migration_path.name
            if version in existing:
                continue

            sql = migration_path.read_text(encoding="utf-8")
            conn.executescript(sql)
            conn.execute("PRAGMA foreign_keys = ON;")
            with transaction(conn):
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                    (version, utc_now_iso()),
                )
            applied.append(version)
    finally:
        conn.close()

    return applied
