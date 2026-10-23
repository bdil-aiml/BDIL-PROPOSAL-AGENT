"""Proposal / job / artifact ownership metadata (SQLite) around filesystem jobs.

Filesystem JobService remains runtime truth for generation state.
SQLite stores ownership and queryable metadata only.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..auth.users import Role, UserRecord
from ..persistence.db import ensure_database, get_connection, transaction
from .audit_service import record_audit_event
from .exceptions import raise_app_error

logger = logging.getLogger(__name__)

OWNERSHIP_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_generation_jobs_proposal_id ON generation_jobs(proposal_id);
CREATE INDEX IF NOT EXISTS idx_generation_jobs_id ON generation_jobs(id);
CREATE INDEX IF NOT EXISTS idx_artifacts_user_id ON artifacts(user_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_job_id ON artifacts(job_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_proposal_id ON artifacts(proposal_id);
"""


def ensure_ownership_schema() -> None:
    ensure_database()
    conn = get_connection()
    conn.executescript(OWNERSHIP_INDEX_SQL)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ProposalRecord:
    id: str
    user_id: str
    template_id: str
    template_version: str
    title: str | None
    status: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class GenerationJobRecord:
    id: str
    proposal_id: str
    user_id: str
    provider: str | None
    model: str | None
    status: str
    filesystem_job_id: str | None
    started_at: str | None
    completed_at: str | None
    created_at: str


@dataclass(frozen=True)
class ArtifactRecord:
    id: str
    job_id: str
    proposal_id: str
    user_id: str
    artifact_type: str
    storage_key: str
    sha256: str | None
    file_size: int | None
    created_at: str


@dataclass(frozen=True)
class JobAccess:
    """Authorized access to a job. legacy=True means FS job with no ownership row."""

    job_id: str
    user_id: str | None
    proposal_id: str | None
    legacy: bool


def get_proposal(proposal_id: str) -> ProposalRecord | None:
    ensure_ownership_schema()
    row = get_connection().execute(
        "SELECT * FROM proposals WHERE id = ?", (proposal_id,)
    ).fetchone()
    if row is None:
        return None
    return ProposalRecord(
        id=row["id"],
        user_id=row["user_id"],
        template_id=row["template_id"],
        template_version=row["template_version"],
        title=row["title"],
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def get_generation_job(job_id: str) -> GenerationJobRecord | None:
    ensure_ownership_schema()
    row = get_connection().execute(
        "SELECT * FROM generation_jobs WHERE id = ?", (job_id,)
    ).fetchone()
    if row is None:
        return None
    return GenerationJobRecord(
        id=row["id"],
        proposal_id=row["proposal_id"],
        user_id=row["user_id"],
        provider=row["provider"],
        model=row["model"],
        status=row["status"],
        filesystem_job_id=row["filesystem_job_id"],
        started_at=row["started_at"],
        completed_at=row["completed_at"],
        created_at=row["created_at"],
    )


def get_artifact_for_job(job_id: str) -> ArtifactRecord | None:
    ensure_ownership_schema()
    row = get_connection().execute(
        "SELECT * FROM artifacts WHERE job_id = ? AND deleted_at IS NULL ORDER BY created_at DESC LIMIT 1",
        (job_id,),
    ).fetchone()
    if row is None:
        return None
    return ArtifactRecord(
        id=row["id"],
        job_id=row["job_id"],
        proposal_id=row["proposal_id"],
        user_id=row["user_id"],
        artifact_type=row["artifact_type"],
        storage_key=row["storage_key"],
        sha256=row["sha256"],
        file_size=row["file_size"],
        created_at=row["created_at"],
    )


def create_owned_generation(
    *,
    user_id: str,
    template_id: str,
    template_version: str,
    job_id: str,
    provider: str | None,
    model: str | None = None,
    title: str | None = None,
) -> tuple[ProposalRecord, GenerationJobRecord]:
    """Persist Proposal + GenerationJob before launching filesystem JobService."""
    ensure_ownership_schema()
    proposal_id = uuid4().hex
    now = _utc_now()
    proposal_title = title or f"{template_id} {template_version}"
    with transaction() as conn:
        conn.execute(
            """
            INSERT INTO proposals (
                id, user_id, template_id, template_version, title, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                proposal_id,
                user_id,
                template_id,
                template_version,
                proposal_title,
                "QUEUED",
                now,
                now,
            ),
        )
        conn.execute(
            """
            INSERT INTO generation_jobs (
                id, proposal_id, user_id, provider, model, status,
                filesystem_job_id, started_at, completed_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
            """,
            (
                job_id,
                proposal_id,
                user_id,
                provider,
                model,
                "QUEUED",
                job_id,
                now,
            ),
        )
    record_audit_event(
        action="PROPOSAL_CREATED",
        actor_user_id=user_id,
        entity_type="proposal",
        entity_id=proposal_id,
        metadata={
            "template_id": template_id,
            "template_version": template_version,
            "job_id": job_id,
        },
    )
    record_audit_event(
        action="GENERATION_STARTED",
        actor_user_id=user_id,
        entity_type="generation_job",
        entity_id=job_id,
        metadata={"proposal_id": proposal_id, "provider": provider},
    )
    proposal = get_proposal(proposal_id)
    job = get_generation_job(job_id)
    assert proposal is not None and job is not None
    return proposal, job


def mark_generation_failed(job_id: str, *, status: str = "FAILED") -> None:
    ensure_ownership_schema()
    now = _utc_now()
    with transaction() as conn:
        row = conn.execute(
            "SELECT proposal_id FROM generation_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return
        conn.execute(
            """
            UPDATE generation_jobs
            SET status = ?, completed_at = COALESCE(completed_at, ?)
            WHERE id = ?
            """,
            (status, now, job_id),
        )
        conn.execute(
            "UPDATE proposals SET status = ?, updated_at = ? WHERE id = ?",
            (status, now, row["proposal_id"]),
        )


def sync_job_status(
    job_id: str,
    *,
    status: str,
    started_at: str | None = None,
    completed_at: str | None = None,
) -> None:
    """Opportunistic metadata sync. Filesystem job status remains authoritative."""
    ensure_ownership_schema()
    job = get_generation_job(job_id)
    if job is None:
        return
    now = _utc_now()
    terminal = status in {"COMPLETED", "REVIEW_REQUIRED", "FAILED"}
    with transaction() as conn:
        conn.execute(
            """
            UPDATE generation_jobs
            SET status = ?,
                started_at = COALESCE(?, started_at),
                completed_at = CASE WHEN ? THEN COALESCE(?, completed_at, ?) ELSE completed_at END
            WHERE id = ?
            """,
            (
                status,
                started_at,
                1 if terminal else 0,
                completed_at,
                now if terminal else None,
                job_id,
            ),
        )
        conn.execute(
            "UPDATE proposals SET status = ?, updated_at = ? WHERE id = ?",
            (status, now, job.proposal_id),
        )


def register_artifact_if_needed(
    *,
    job_id: str,
    storage_path: Path,
    artifact_type: str = "DOCX",
) -> ArtifactRecord | None:
    ensure_ownership_schema()
    job = get_generation_job(job_id)
    if job is None:
        return None
    existing = get_artifact_for_job(job_id)
    if existing is not None:
        return existing
    if not storage_path.is_file():
        return None
    path = storage_path.resolve()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    size = path.stat().st_size
    # Store path relative to repo root when possible; absolute otherwise.
    from ..paths import ROOT

    try:
        storage_key = str(path.relative_to(ROOT.resolve()))
    except ValueError:
        storage_key = str(path)
    artifact_id = uuid4().hex
    now = _utc_now()
    with transaction() as conn:
        conn.execute(
            """
            INSERT INTO artifacts (
                id, job_id, proposal_id, user_id, artifact_type,
                storage_key, sha256, file_size, created_at, expires_at, deleted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)
            """,
            (
                artifact_id,
                job_id,
                job.proposal_id,
                job.user_id,
                artifact_type,
                storage_key,
                digest,
                size,
                now,
            ),
        )
    record_audit_event(
        action="ARTIFACT_CREATED",
        actor_user_id=job.user_id,
        entity_type="artifact",
        entity_id=artifact_id,
        metadata={
            "job_id": job_id,
            "proposal_id": job.proposal_id,
            "sha256": digest,
            "file_size": size,
        },
    )
    return get_artifact_for_job(job_id)


def observe_filesystem_meta(job_id: str, meta: dict[str, Any], *, artifact_path: Path | None = None) -> None:
    """Called from JobService when meta.json changes (application layer only)."""
    status = str(meta.get("status") or "")
    if not status:
        return
    started = None
    if status in {"RUNNING", "VALIDATING", "PUBLISHING"}:
        started = meta.get("updated_at") or _utc_now()
    completed = None
    if status in {"COMPLETED", "REVIEW_REQUIRED", "FAILED"}:
        completed = meta.get("updated_at") or _utc_now()
    try:
        sync_job_status(job_id, status=status, started_at=started, completed_at=completed)
        if meta.get("artifact_available") and artifact_path is not None:
            register_artifact_if_needed(job_id=job_id, storage_path=artifact_path)
        if status in {"COMPLETED", "REVIEW_REQUIRED", "FAILED"}:
            from .usage_service import harvest_job_usage

            jobs_root = None
            if isinstance(meta.get("_jobs_root"), str):
                jobs_root = Path(meta["_jobs_root"])
            if jobs_root is None:
                from ..paths import APPLICATION_JOBS_ROOT

                jobs_root = APPLICATION_JOBS_ROOT
            harvest_job_usage(job_id=job_id, jobs_root=jobs_root)
    except Exception:  # noqa: BLE001 — ownership must not break generation
        logger.exception("ownership observe failed for job %s", job_id)


def _deny_access(*, actor: UserRecord, entity_type: str, entity_id: str) -> None:
    try:
        record_audit_event(
            action="UNAUTHORIZED_RESOURCE_ACCESS",
            actor_user_id=actor.id,
            entity_type=entity_type,
            entity_id=entity_id,
            metadata={"role": actor.role.value},
        )
    except Exception:  # noqa: BLE001
        logger.exception("failed to audit unauthorized access")
    raise_app_error("JOB_NOT_FOUND", details={"job_id": entity_id})


def require_job_access(
    user: UserRecord,
    job_id: str,
    *,
    filesystem_exists: bool,
) -> JobAccess:
    """Authorize job access. Legacy (FS only) jobs: ADMIN only."""
    record = get_generation_job(job_id)
    if record is None:
        if filesystem_exists and user.role is Role.ADMIN:
            return JobAccess(job_id=job_id, user_id=None, proposal_id=None, legacy=True)
        if filesystem_exists:
            _deny_access(actor=user, entity_type="generation_job", entity_id=job_id)
        raise_app_error("JOB_NOT_FOUND", details={"job_id": job_id})
    if user.role is Role.ADMIN or record.user_id == user.id:
        return JobAccess(
            job_id=record.id,
            user_id=record.user_id,
            proposal_id=record.proposal_id,
            legacy=False,
        )
    _deny_access(actor=user, entity_type="generation_job", entity_id=job_id)
    raise AssertionError("unreachable")


def require_proposal_access(user: UserRecord, proposal_id: str) -> ProposalRecord:
    record = get_proposal(proposal_id)
    if record is None:
        raise_app_error("JOB_NOT_FOUND", details={"proposal_id": proposal_id})
    if user.role is Role.ADMIN or record.user_id == user.id:
        return record
    _deny_access(actor=user, entity_type="proposal", entity_id=proposal_id)
    raise AssertionError("unreachable")


def require_artifact_access(user: UserRecord, job_id: str, *, filesystem_exists: bool) -> JobAccess:
    return require_job_access(user, job_id, filesystem_exists=filesystem_exists)
