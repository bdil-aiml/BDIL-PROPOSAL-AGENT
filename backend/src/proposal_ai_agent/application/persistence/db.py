"""SQLite metadata store for the application layer (not for DOCX binaries)."""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from ..config import WAL_SAFE_SQLITE_MIN, get_settings

logger = logging.getLogger(__name__)

_local = threading.local()

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    email_normalized TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('USER', 'ADMIN')),
    approval_status TEXT NOT NULL DEFAULT 'APPROVED'
        CHECK (approval_status IN ('PENDING', 'APPROVED', 'REJECTED')),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY,
    user_id TEXT REFERENCES users(id),
    template_id TEXT NOT NULL,
    template_version TEXT NOT NULL,
    title TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS generation_jobs (
    id TEXT PRIMARY KEY,
    proposal_id TEXT REFERENCES proposals(id),
    user_id TEXT REFERENCES users(id),
    provider TEXT,
    model TEXT,
    status TEXT NOT NULL,
    filesystem_job_id TEXT,
    started_at TEXT,
    completed_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    job_id TEXT REFERENCES generation_jobs(id),
    proposal_id TEXT REFERENCES proposals(id),
    user_id TEXT REFERENCES users(id),
    artifact_type TEXT NOT NULL,
    storage_key TEXT NOT NULL,
    sha256 TEXT,
    file_size INTEGER,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS usage_events (
    id TEXT PRIMARY KEY,
    user_id TEXT REFERENCES users(id),
    proposal_id TEXT,
    job_id TEXT,
    provider TEXT,
    model TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    total_tokens INTEGER,
    estimated_cost REAL,
    currency TEXT,
    attempt_ref TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    actor_user_id TEXT,
    action TEXT NOT NULL,
    entity_type TEXT,
    entity_id TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS template_records (
    id TEXT PRIMARY KEY,
    template_id TEXT NOT NULL,
    version TEXT NOT NULL,
    display_name TEXT,
    status TEXT NOT NULL,
    uploaded_by TEXT,
    uploaded_at TEXT,
    sha256 TEXT,
    size_bytes INTEGER,
    storage_key TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (template_id, version)
);

CREATE INDEX IF NOT EXISTS idx_users_email_normalized ON users(email_normalized);
CREATE INDEX IF NOT EXISTS idx_proposals_user_id ON proposals(user_id);
CREATE INDEX IF NOT EXISTS idx_generation_jobs_user_id ON generation_jobs(user_id);
CREATE INDEX IF NOT EXISTS idx_generation_jobs_proposal_id ON generation_jobs(proposal_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_user_id ON artifacts(user_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_job_id ON artifacts(job_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_proposal_id ON artifacts(proposal_id);
CREATE INDEX IF NOT EXISTS idx_usage_events_user_id ON usage_events(user_id);
CREATE INDEX IF NOT EXISTS idx_audit_events_created_at ON audit_events(created_at);
"""


def parse_sqlite_version(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in version.split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if digits:
            parts.append(int(digits))
    return tuple(parts)


def wal_is_safe(sqlite_version: str | None = None) -> bool:
    version = sqlite_version or sqlite3.sqlite_version
    return parse_sqlite_version(version) >= WAL_SAFE_SQLITE_MIN


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(db_path),
        check_same_thread=False,
        isolation_level=None,  # explicit transactions via BEGIN
    )
    conn.row_factory = sqlite3.Row
    settings = get_settings()
    conn.execute(f"PRAGMA busy_timeout = {int(settings.sqlite_busy_timeout_ms)}")
    conn.execute("PRAGMA foreign_keys = ON")
    # Do not enable WAL on SQLite versions below the documented safe floor.
    if wal_is_safe():
        conn.execute("PRAGMA journal_mode = WAL")
        logger.info("sqlite journal_mode=WAL (runtime %s is WAL-safe)", sqlite3.sqlite_version)
    else:
        conn.execute("PRAGMA journal_mode = DELETE")
        logger.info(
            "sqlite journal_mode=DELETE (runtime %s < %s; WAL not enabled)",
            sqlite3.sqlite_version,
            ".".join(str(p) for p in WAL_SAFE_SQLITE_MIN),
        )
    return conn


def get_connection() -> sqlite3.Connection:
    settings = get_settings()
    path = settings.db_path
    cached_path = getattr(_local, "db_path", None)
    conn: sqlite3.Connection | None = getattr(_local, "conn", None)
    if conn is None or cached_path != str(path):
        if conn is not None:
            conn.close()
        conn = _connect(path)
        _local.conn = conn
        _local.db_path = str(path)
        _local.initialized = False
    return conn


def close_thread_connection() -> None:
    conn: sqlite3.Connection | None = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
    _local.conn = None
    _local.db_path = None
    _local.initialized = False


def reset_db_state() -> None:
    """Test helper: drop thread-local connection after settings/path changes."""
    close_thread_connection()


def migrate_users_approval_status(conn: sqlite3.Connection) -> None:
    """Idempotently add approval_status; existing rows become APPROVED."""
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()
    }
    if "approval_status" not in columns:
        conn.execute(
            """
            ALTER TABLE users
            ADD COLUMN approval_status TEXT NOT NULL DEFAULT 'APPROVED'
            """
        )
    # Existing active admins/users remain usable without DB wipe.
    conn.execute(
        """
        UPDATE users
        SET approval_status = 'APPROVED'
        WHERE approval_status IS NULL OR approval_status = ''
        """
    )


def initialize_database(conn: sqlite3.Connection | None = None) -> dict[str, str]:
    """Create schema idempotently. Returns diagnostic journal/version info."""
    own = conn is None
    connection = conn or get_connection()
    # executescript issues an implicit commit; do not wrap in BEGIN/COMMIT.
    connection.executescript(SCHEMA_SQL)
    migrate_users_approval_status(connection)
    if own:
        _local.initialized = True
    journal = connection.execute("PRAGMA journal_mode").fetchone()[0]
    fk = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    return {
        "sqlite_version": sqlite3.sqlite_version,
        "journal_mode": str(journal),
        "foreign_keys": str(fk),
        "db_path": str(get_settings().db_path),
        "wal_safe": str(wal_is_safe()).lower(),
    }


def ensure_database() -> dict[str, str]:
    if getattr(_local, "initialized", False):
        conn = get_connection()
        migrate_users_approval_status(conn)
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        return {
            "sqlite_version": sqlite3.sqlite_version,
            "journal_mode": str(journal),
            "foreign_keys": str(fk),
            "db_path": str(get_settings().db_path),
            "wal_safe": str(wal_is_safe()).lower(),
        }
    return initialize_database()


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    conn = get_connection()
    ensure_database()
    conn.execute("BEGIN")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
