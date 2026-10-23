"""Proposal history queries over SQLite ownership tables (no filesystem scans)."""

from __future__ import annotations

from dataclasses import dataclass

from ..auth.users import UserRecord
from ..persistence.db import ensure_database, get_connection
from .ownership_service import ensure_ownership_schema


@dataclass(frozen=True)
class ProposalHistoryRow:
    proposal_id: str
    title: str | None
    template_id: str
    template_version: str
    status: str
    job_id: str | None
    provider: str | None
    model: str | None
    created_at: str
    updated_at: str
    completed_at: str | None
    artifact_available: bool


@dataclass(frozen=True)
class AdminProposalRow(ProposalHistoryRow):
    owner_user_id: str
    owner_name: str
    owner_email: str


def _history_row(row) -> ProposalHistoryRow:
    return ProposalHistoryRow(
        proposal_id=row["proposal_id"],
        title=row["title"],
        template_id=row["template_id"],
        template_version=row["template_version"],
        status=row["status"],
        job_id=row["job_id"],
        provider=row["provider"],
        model=row["model"] if "model" in row.keys() else None,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        completed_at=row["completed_at"] if "completed_at" in row.keys() else None,
        artifact_available=bool(row["artifact_available"]),
    )


def list_proposals_for_user(user: UserRecord, *, limit: int = 100) -> list[ProposalHistoryRow]:
    """List the caller's own proposals from SQLite (USER and ADMIN alike)."""
    ensure_ownership_schema()
    ensure_database()
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT
            p.id AS proposal_id,
            p.title AS title,
            p.template_id AS template_id,
            p.template_version AS template_version,
            p.status AS status,
            p.created_at AS created_at,
            p.updated_at AS updated_at,
            gj.id AS job_id,
            gj.provider AS provider,
            gj.model AS model,
            gj.completed_at AS completed_at,
            CASE WHEN EXISTS (
                SELECT 1 FROM artifacts a
                WHERE a.proposal_id = p.id AND a.deleted_at IS NULL
            ) THEN 1 ELSE 0 END AS artifact_available
        FROM proposals p
        LEFT JOIN generation_jobs gj ON gj.id = (
            SELECT g2.id FROM generation_jobs g2
            WHERE g2.proposal_id = p.id
            ORDER BY g2.created_at DESC
            LIMIT 1
        )
        WHERE p.user_id = ?
        ORDER BY p.updated_at DESC
        LIMIT ?
        """,
        (user.id, limit),
    ).fetchall()
    return [_history_row(row) for row in rows]


def list_proposals_for_user_id(user_id: str, *, limit: int = 100) -> list[ProposalHistoryRow]:
    """Admin detail helper — proposals owned by a specific user_id."""
    ensure_ownership_schema()
    ensure_database()
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT
            p.id AS proposal_id,
            p.title AS title,
            p.template_id AS template_id,
            p.template_version AS template_version,
            p.status AS status,
            p.created_at AS created_at,
            p.updated_at AS updated_at,
            gj.id AS job_id,
            gj.provider AS provider,
            gj.model AS model,
            gj.completed_at AS completed_at,
            CASE WHEN EXISTS (
                SELECT 1 FROM artifacts a
                WHERE a.proposal_id = p.id AND a.deleted_at IS NULL
            ) THEN 1 ELSE 0 END AS artifact_available
        FROM proposals p
        LEFT JOIN generation_jobs gj ON gj.id = (
            SELECT g2.id FROM generation_jobs g2
            WHERE g2.proposal_id = p.id
            ORDER BY g2.created_at DESC
            LIMIT 1
        )
        WHERE p.user_id = ?
        ORDER BY p.updated_at DESC
        LIMIT ?
        """,
        (user_id, limit),
    ).fetchall()
    return [_history_row(row) for row in rows]


def list_all_proposals_admin(*, limit: int = 200) -> list[AdminProposalRow]:
    """Organization-wide proposal list (ADMIN pages only)."""
    ensure_ownership_schema()
    ensure_database()
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT
            p.id AS proposal_id,
            p.title AS title,
            p.template_id AS template_id,
            p.template_version AS template_version,
            p.status AS status,
            p.created_at AS created_at,
            p.updated_at AS updated_at,
            p.user_id AS owner_user_id,
            u.name AS owner_name,
            u.email AS owner_email,
            gj.id AS job_id,
            gj.provider AS provider,
            gj.model AS model,
            gj.completed_at AS completed_at,
            CASE WHEN EXISTS (
                SELECT 1 FROM artifacts a
                WHERE a.proposal_id = p.id AND a.deleted_at IS NULL
            ) THEN 1 ELSE 0 END AS artifact_available
        FROM proposals p
        JOIN users u ON u.id = p.user_id
        LEFT JOIN generation_jobs gj ON gj.id = (
            SELECT g2.id FROM generation_jobs g2
            WHERE g2.proposal_id = p.id
            ORDER BY g2.created_at DESC
            LIMIT 1
        )
        ORDER BY p.updated_at DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [
        AdminProposalRow(
            proposal_id=row["proposal_id"],
            title=row["title"],
            template_id=row["template_id"],
            template_version=row["template_version"],
            status=row["status"],
            job_id=row["job_id"],
            provider=row["provider"],
            model=row["model"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
            artifact_available=bool(row["artifact_available"]),
            owner_user_id=row["owner_user_id"],
            owner_name=row["owner_name"],
            owner_email=row["owner_email"],
        )
        for row in rows
    ]
