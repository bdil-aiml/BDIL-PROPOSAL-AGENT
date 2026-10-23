"""Admin diagnostics from SQLite / stored job metadata (no live provider calls)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..persistence.db import ensure_database, get_connection
from .provider_factory import configured_provider_name


@dataclass(frozen=True)
class DiagnosticsSnapshot:
    provider: str
    model: str | None
    recent_completed: list[dict[str, Any]]
    recent_failed: list[dict[str, Any]]
    running: list[dict[str, Any]]
    review_required: list[dict[str, Any]]
    quota_or_provider_failures: list[dict[str, Any]]
    validation_failures: list[dict[str, Any]]
    last_success_at: str | None
    usage_event_count: int
    audit_recent: list[dict[str, Any]]


def load_diagnostics_snapshot(*, limit: int = 20) -> DiagnosticsSnapshot:
    ensure_database()
    conn = get_connection()
    provider = configured_provider_name()

    def _jobs(status_clause: str, params: tuple = ()) -> list[dict[str, Any]]:
        sql = f"""
            SELECT gj.id, gj.status, gj.provider, gj.model, gj.created_at,
                   gj.completed_at, p.template_id, p.template_version, p.title
            FROM generation_jobs gj
            LEFT JOIN proposals p ON p.id = gj.proposal_id
            WHERE {status_clause}
            ORDER BY gj.created_at DESC
            LIMIT ?
        """
        rows = conn.execute(sql, params + (limit,)).fetchall()
        return [dict(row) for row in rows]

    recent_completed = _jobs("gj.status = 'COMPLETED'")
    recent_failed = _jobs("gj.status = 'FAILED'")
    running = _jobs("gj.status IN ('QUEUED', 'RUNNING', 'VALIDATING', 'PUBLISHING')")
    review_required = _jobs("gj.status = 'REVIEW_REQUIRED'")

    # Heuristic from audit + failed jobs — no live provider call.
    quota_or_provider = []
    for row in recent_failed:
        # Stored provider field only; detailed codes live in job FS (not scanned here).
        quota_or_provider.append(row)

    validation_failures = [
        row
        for row in recent_failed
        if (row.get("status") or "").upper() == "FAILED"
    ]

    last_success = conn.execute(
        """
        SELECT completed_at FROM generation_jobs
        WHERE status = 'COMPLETED' AND completed_at IS NOT NULL
        ORDER BY completed_at DESC LIMIT 1
        """
    ).fetchone()

    usage_count = int(
        conn.execute("SELECT COUNT(*) AS c FROM usage_events").fetchone()["c"]
    )
    audit_rows = conn.execute(
        """
        SELECT action, entity_type, entity_id, created_at
        FROM audit_events
        ORDER BY created_at DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()

    model = None
    if recent_completed:
        model = recent_completed[0].get("model")

    return DiagnosticsSnapshot(
        provider=provider,
        model=model,
        recent_completed=recent_completed,
        recent_failed=recent_failed,
        running=running,
        review_required=review_required,
        quota_or_provider_failures=quota_or_provider[:limit],
        validation_failures=validation_failures[:limit],
        last_success_at=last_success["completed_at"] if last_success else None,
        usage_event_count=usage_count,
        audit_recent=[dict(row) for row in audit_rows],
    )
