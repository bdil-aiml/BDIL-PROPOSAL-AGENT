"""Append-only audit event helpers (no secrets in metadata)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import uuid4

from ..persistence.db import ensure_database, transaction

# Keys that must never appear in audit metadata.
_REDACT_KEYS = {
    "password",
    "password_hash",
    "secret",
    "session_secret",
    "api_key",
    "authorization",
    "token",
    "gemini_api_key",
    "access_token",
    "refresh_token",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    if not metadata:
        return {}
    clean: dict[str, Any] = {}
    for key, value in metadata.items():
        lowered = str(key).casefold()
        if any(part in lowered for part in _REDACT_KEYS):
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            clean[str(key)] = value
        else:
            clean[str(key)] = str(value)[:240]
    return clean


def record_audit_event(
    *,
    action: str,
    actor_user_id: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> str:
    ensure_database()
    event_id = uuid4().hex
    payload = _sanitize(metadata)
    with transaction() as conn:
        conn.execute(
            """
            INSERT INTO audit_events (
                id, actor_user_id, action, entity_type, entity_id, metadata_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                actor_user_id,
                action,
                entity_type,
                entity_id,
                json.dumps(payload, separators=(",", ":")),
                _utc_now(),
            ),
        )
    return event_id
