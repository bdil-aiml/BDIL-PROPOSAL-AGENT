"""Retention-aware cleanup for application storage (dry-run capable)."""

from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import get_settings
from ..paths import (
    APPLICATION_JOBS_ROOT,
    APPLICATION_STORAGE_ROOT,
    TEMP_UPLOADS_ROOT,
    TEMPLATE_WORKSPACE_ROOT,
)
from ..persistence.db import ensure_database, get_connection, transaction
from .audit_service import record_audit_event
from .template_admin_service import (
    ensure_template_admin_schema,
    reference_count,
)

logger = logging.getLogger(__name__)


@dataclass
class CleanupPlan:
    would_delete_temp: list[str] = field(default_factory=list)
    would_delete_artifacts: list[str] = field(default_factory=list)
    would_delete_drafts: list[str] = field(default_factory=list)
    would_delete_intermediates: list[str] = field(default_factory=list)
    would_preserve: list[str] = field(default_factory=list)
    deleted_temp: int = 0
    deleted_artifacts: int = 0
    deleted_drafts: int = 0
    deleted_intermediates: int = 0

    def as_dict(self) -> dict:
        return {
            "would_delete_temp": self.would_delete_temp,
            "would_delete_artifacts": self.would_delete_artifacts,
            "would_delete_drafts": self.would_delete_drafts,
            "would_delete_intermediates": self.would_delete_intermediates,
            "would_preserve": self.would_preserve,
            "deleted_temp": self.deleted_temp,
            "deleted_artifacts": self.deleted_artifacts,
            "deleted_drafts": self.deleted_drafts,
            "deleted_intermediates": self.deleted_intermediates,
        }


# Filesystem meta.json is authoritative when present. These jobs still need
# their document, checkpoints and prompts.
_OPEN_JOB_STATUSES = frozenset(
    {
        "QUEUED",
        "RUNNING",
        "VALIDATING",
        "PUBLISHING",
        "MACHINE_VALIDATED",
        "HUMAN_REVIEW_REQUIRED",
        "REVISION_REQUESTED",
        "REVISING",
        "HUMAN_APPROVED",
        "REVIEW_REQUIRED",
    }
)
_INTERMEDIATE_DIRS = ("checkpoints", "prompts", "cache")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _safe_job_dir(jobs_root: Path, job_id: str | None) -> Path | None:
    if not job_id or job_id in {".", ".."} or "/" in job_id or "\\" in job_id:
        return None
    root = jobs_root.resolve()
    path = (root / job_id).resolve()
    if path.parent != root:
        return None
    return path


def _job_status(conn, job_id: str | None, job_dir: Path | None) -> tuple[str | None, bool]:
    """Return ``(status, unreadable)``. Unreadable job metadata fails closed."""
    if job_dir is not None and (job_dir / "meta.json").is_file():
        try:
            payload = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None, True
        if not isinstance(payload, dict) or not payload.get("status"):
            return None, True
        return str(payload["status"]).upper(), False
    if not job_id:
        return None, False
    row = conn.execute(
        "SELECT status FROM generation_jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    if row is None or not row["status"]:
        return None, False
    return str(row["status"]).upper(), False


def run_cleanup(*, dry_run: bool = True, actor_user_id: str | None = None) -> CleanupPlan:
    """Idempotent cleanup. dry_run=True deletes nothing."""
    ensure_database()
    ensure_template_admin_schema()
    settings = get_settings()
    plan = CleanupPlan()
    now = _utc_now()

    # 1) Temp files
    temp_root = TEMP_UPLOADS_ROOT
    temp_cutoff = now - timedelta(hours=settings.temp_retention_hours)
    if temp_root.is_dir():
        for path in temp_root.rglob("*"):
            if not path.is_file():
                continue
            mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
            rel = str(path)
            if mtime < temp_cutoff:
                plan.would_delete_temp.append(rel)
                if not dry_run:
                    path.unlink(missing_ok=True)
                    plan.deleted_temp += 1
            else:
                plan.would_preserve.append(f"temp_not_expired:{rel}")

    # 2) Expired artifacts (metadata + optional file)
    artifact_cutoff = now - timedelta(days=settings.artifact_retention_days)
    conn = get_connection()
    artifact_rows = conn.execute(
        """
        SELECT id, storage_key, created_at, expires_at, deleted_at, job_id
        FROM artifacts
        WHERE deleted_at IS NULL OR deleted_at = ''
        """
    ).fetchall()
    for row in artifact_rows:
        created = _parse_iso(row["created_at"])
        expires = _parse_iso(row["expires_at"])
        expired = False
        if expires is not None and expires < now:
            expired = True
        elif created is not None and created < artifact_cutoff:
            expired = True
        if not expired:
            plan.would_preserve.append(f"artifact_active:{row['id']}")
            continue
        job_dir = _safe_job_dir(APPLICATION_JOBS_ROOT, row["job_id"])
        authoritative, unreadable = _job_status(
            conn, row["job_id"], job_dir if job_dir is not None and job_dir.is_dir() else None
        )
        if unreadable or authoritative in _OPEN_JOB_STATUSES:
            plan.would_preserve.append(f"artifact_open_job:{row['id']}")
            continue
        plan.would_delete_artifacts.append(row["id"])
        if not dry_run:
            storage = Path(row["storage_key"]) if row["storage_key"] else None
            if storage and storage.is_file():
                try:
                    storage.unlink()
                except OSError:
                    logger.warning("failed to unlink artifact %s", storage)
            with transaction() as tx:
                tx.execute(
                    "UPDATE artifacts SET deleted_at = ? WHERE id = ?",
                    (now.isoformat(), row["id"]),
                )
            plan.deleted_artifacts += 1

    # 3) Abandoned unused drafts past temp retention
    draft_cutoff = now - timedelta(hours=settings.temp_retention_hours)
    drafts = conn.execute(
        """
        SELECT id, template_id, version, status, created_at, storage_key
        FROM template_records
        WHERE status IN ('DRAFT', 'INSPECTED', 'REVIEW_REQUIRED')
          AND (deleted_at IS NULL OR deleted_at = '')
        """
    ).fetchall()
    for row in drafts:
        created = _parse_iso(row["created_at"])
        key = f"{row['template_id']}/{row['version']}"
        if created is None or created >= draft_cutoff:
            plan.would_preserve.append(f"draft_fresh:{key}")
            continue
        if reference_count(row["template_id"], row["version"]) > 0:
            plan.would_preserve.append(f"draft_referenced:{key}")
            continue
        plan.would_delete_drafts.append(key)
        if not dry_run:
            workspace = TEMPLATE_WORKSPACE_ROOT / row["template_id"] / row["version"]
            if workspace.is_dir():
                shutil.rmtree(workspace, ignore_errors=True)
            with transaction() as tx:
                tx.execute(
                    """
                    UPDATE template_records
                    SET status = 'DELETED', deleted_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (now.isoformat(), now.isoformat(), row["id"]),
                )
            plan.deleted_drafts += 1

    # 4) Expired terminal intermediates. Open reviews and in-window releases stay.
    jobs_root = APPLICATION_JOBS_ROOT
    if jobs_root.is_dir():
        job_rows = conn.execute("SELECT id, created_at FROM generation_jobs").fetchall()
        for row in job_rows:
            job_dir = _safe_job_dir(jobs_root, row["id"])
            present = job_dir if job_dir is not None and job_dir.is_dir() else None
            status, unreadable = _job_status(conn, row["id"], present)
            created = _parse_iso(row["created_at"])
            if unreadable or status in _OPEN_JOB_STATUSES or status is None:
                plan.would_preserve.append(f"job_open:{row['id']}")
                continue
            if status == "RELEASED":
                if created is None or created >= artifact_cutoff:
                    plan.would_preserve.append(f"job_released_retained:{row['id']}")
                    continue
            elif status in {"FAILED", "REJECTED", "COMPLETED"}:
                if created is None or created >= temp_cutoff:
                    plan.would_preserve.append(f"job_recent_terminal:{row['id']}")
                    continue
            else:
                plan.would_preserve.append(f"job_unclassified:{status}:{row['id']}")
                continue
            if present is None:
                continue
            for name in _INTERMEDIATE_DIRS:
                target = present / name
                if not target.is_dir():
                    continue
                plan.would_delete_intermediates.append(str(target))
                if not dry_run:
                    shutil.rmtree(target)
                    plan.deleted_intermediates += 1

    # Always preserve active/approved workspace markers for clarity
    if APPLICATION_STORAGE_ROOT.is_dir():
        plan.would_preserve.append("storage_root_kept")

    record_audit_event(
        action="CLEANUP_RUN",
        actor_user_id=actor_user_id,
        entity_type="system",
        entity_id="cleanup",
        metadata={
            "dry_run": dry_run,
            "temp": len(plan.would_delete_temp),
            "artifacts": len(plan.would_delete_artifacts),
            "drafts": len(plan.would_delete_drafts),
            "deleted_temp": plan.deleted_temp,
            "deleted_artifacts": plan.deleted_artifacts,
            "deleted_drafts": plan.deleted_drafts,
            "intermediates": len(plan.would_delete_intermediates),
            "deleted_intermediates": plan.deleted_intermediates,
        },
    )
    return plan
