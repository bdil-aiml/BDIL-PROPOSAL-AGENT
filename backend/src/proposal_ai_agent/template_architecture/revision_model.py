"""Released artifact revision immutability + linked draft revisions.

Invariant: a RELEASED artifact revision is immutable. Post-release rewrite /
fact correction must create a linked draft revision — never mutate released
bytes in place.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

REVISION_SCHEMA_VERSION = "artifact_revision_v1"
# Status literals mirrored from application contracts (avoid import cycle).
_STATUS_RELEASED = "RELEASED"
_STATUS_HUMAN_REVIEW_REQUIRED = "HUMAN_REVIEW_REQUIRED"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


@dataclass(frozen=True)
class ReleasedRevisionRef:
    job_id: str
    revision_id: str
    document_sha256: str
    document_name: str
    released_at: str | None
    approval_record_id: str | None


def is_released_status(status: str | None) -> bool:
    return (status or "").upper() == _STATUS_RELEASED


def revision_index_path(job_dir: Path) -> Path:
    return job_dir / "artifact_revisions.json"


def load_revision_index(job_dir: Path) -> dict[str, Any]:
    path = revision_index_path(job_dir)
    if not path.is_file():
        return {
            "schema_version": REVISION_SCHEMA_VERSION,
            "current_revision_id": None,
            "released_revision_ids": [],
            "revisions": [],
        }
    return json.loads(path.read_text(encoding="utf-8"))


def save_revision_index(job_dir: Path, index: Mapping[str, Any]) -> None:
    path = revision_index_path(job_dir)
    path.write_text(
        json.dumps(dict(index), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def record_release_revision(
    job_dir: Path,
    *,
    document_name: str,
    document_sha256: str,
    approval_record_id: str | None,
    released_at: str | None = None,
    parent_revision_id: str | None = None,
) -> dict[str, Any]:
    """Record an immutable released revision snapshot (bytes already on disk)."""
    index = load_revision_index(job_dir)
    revision_id = f"rev_{uuid4().hex[:16]}"
    released_dir = job_dir / "released_revisions" / revision_id
    released_dir.mkdir(parents=True, exist_ok=True)
    source = job_dir / document_name
    if source.is_file():
        shutil.copy2(source, released_dir / document_name)
    meta = {
        "revision_id": revision_id,
        "kind": "RELEASED",
        "document_name": document_name,
        "document_sha256": document_sha256,
        "approval_record_id": approval_record_id,
        "released_at": released_at or _utc_now_iso(),
        "parent_revision_id": parent_revision_id,
        "immutable": True,
    }
    (released_dir / "revision_meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    revisions = list(index.get("revisions") or [])
    revisions.append(meta)
    released_ids = list(index.get("released_revision_ids") or [])
    released_ids.append(revision_id)
    index = {
        "schema_version": REVISION_SCHEMA_VERSION,
        "current_revision_id": revision_id,
        "released_revision_ids": released_ids,
        "revisions": revisions,
    }
    save_revision_index(job_dir, index)
    return meta


def create_linked_draft_revision(
    job_dir: Path,
    *,
    parent_released_revision_id: str | None,
    parent_document_sha256: str | None,
    reason: str,
    reviewer: str,
) -> dict[str, Any]:
    """Create a linked draft revision after RELEASED — do not mutate released bytes."""
    index = load_revision_index(job_dir)
    draft_id = f"draft_{uuid4().hex[:16]}"
    draft = {
        "revision_id": draft_id,
        "kind": "DRAFT",
        "parent_revision_id": parent_released_revision_id,
        "parent_document_sha256": parent_document_sha256,
        "status": _STATUS_HUMAN_REVIEW_REQUIRED,
        "created_at": _utc_now_iso(),
        "created_by": reviewer,
        "reason": reason,
        "immutable": False,
        "requires_new_machine_acceptance": True,
        "requires_new_human_approval": True,
        "requires_new_release_event": True,
        "final_download_allowed": False,
    }
    revisions = list(index.get("revisions") or [])
    revisions.append(draft)
    index = {
        **index,
        "schema_version": REVISION_SCHEMA_VERSION,
        "current_revision_id": draft_id,
        "revisions": revisions,
        "active_draft_revision_id": draft_id,
    }
    save_revision_index(job_dir, index)
    # Preserve working copy separately from released snapshots.
    marker = job_dir / "active_draft_revision.json"
    marker.write_text(json.dumps(draft, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return draft


def latest_released_revision(job_dir: Path) -> dict[str, Any] | None:
    index = load_revision_index(job_dir)
    released = [
        r
        for r in (index.get("revisions") or [])
        if isinstance(r, Mapping) and r.get("kind") == "RELEASED"
    ]
    return released[-1] if released else None


def preserve_released_docx_before_mutation(
    job_dir: Path,
    *,
    document_name: str,
    document_sha256: str,
    meta: Mapping[str, Any],
) -> dict[str, Any] | None:
    """If job is RELEASED and no immutable snapshot yet, snapshot current bytes."""
    if not is_released_status(str(meta.get("status") or "")):
        return None
    existing = latest_released_revision(job_dir)
    if existing and existing.get("document_sha256") == document_sha256:
        return existing
    return record_release_revision(
        job_dir,
        document_name=document_name,
        document_sha256=document_sha256,
        approval_record_id=meta.get("human_review_record_id")
        or meta.get("approval_record_id"),
        released_at=meta.get("released_at"),
        parent_revision_id=(existing or {}).get("revision_id"),
    )


__all__ = [
    "REVISION_SCHEMA_VERSION",
    "ReleasedRevisionRef",
    "create_linked_draft_revision",
    "is_released_status",
    "latest_released_revision",
    "load_revision_index",
    "preserve_released_docx_before_mutation",
    "record_release_revision",
    "revision_index_path",
    "save_revision_index",
]
