"""Application-layer configuration (env-driven, no hardcoded secrets)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .paths import ROOT

# SQLite versions below this are not treated as WAL-safe for this project.
WAL_SAFE_SQLITE_MIN = (3, 51, 3)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return int(raw)


@dataclass(frozen=True)
class AppSettings:
    """Runtime settings for auth/persistence. Generation engine is unaffected."""

    db_path: Path
    session_secret: str
    cookie_secure: bool
    session_max_age_seconds: int
    session_cookie_name: str
    csrf_form_field: str
    csrf_header_name: str
    sqlite_busy_timeout_ms: int
    template_upload_max_bytes: int
    artifact_retention_days: int
    project_input_retention_days: int
    temp_retention_hours: int
    diagnostic_retention_days: int
    usage_retention_days: int
    audit_retention_days: int

    @property
    def is_ephemeral_secret(self) -> bool:
        return self.session_secret.startswith("dev-insecure-")


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    db_raw = os.environ.get("PROPOSAL_APP_DB_PATH", "").strip()
    db_path = Path(db_raw) if db_raw else (ROOT / "output" / "application" / "app.db")
    secret = os.environ.get("PROPOSAL_APP_SESSION_SECRET", "").strip()
    if not secret:
        # Local/dev only. Production must set PROPOSAL_APP_SESSION_SECRET.
        secret = "dev-insecure-proposal-app-session-secret"
    return AppSettings(
        db_path=db_path.resolve(),
        session_secret=secret,
        cookie_secure=_env_bool("PROPOSAL_APP_COOKIE_SECURE", default=False),
        session_max_age_seconds=_env_int("PROPOSAL_APP_SESSION_MAX_AGE", 60 * 60 * 12),
        session_cookie_name=os.environ.get("PROPOSAL_APP_SESSION_COOKIE", "bdil_session").strip()
        or "bdil_session",
        csrf_form_field="csrf_token",
        csrf_header_name="X-CSRF-Token",
        sqlite_busy_timeout_ms=_env_int("PROPOSAL_APP_SQLITE_BUSY_TIMEOUT_MS", 5000),
        template_upload_max_bytes=_env_int(
            "PROPOSAL_APP_TEMPLATE_UPLOAD_MAX_BYTES", 25 * 1024 * 1024
        ),
        artifact_retention_days=_env_int("ARTIFACT_RETENTION_DAYS", 90),
        project_input_retention_days=_env_int("PROJECT_INPUT_RETENTION_DAYS", 90),
        temp_retention_hours=_env_int("TEMP_RETENTION_HOURS", 48),
        diagnostic_retention_days=_env_int("DIAGNOSTIC_RETENTION_DAYS", 180),
        usage_retention_days=_env_int("USAGE_RETENTION_DAYS", 730),
        audit_retention_days=_env_int("AUDIT_RETENTION_DAYS", 730),
    )


def reset_settings_cache() -> None:
    get_settings.cache_clear()
