"""Admin template lifecycle orchestration (application layer only).

Uses public TemplateRegistrationInspector / TemplateCompiler / TemplateRegistry APIs.
Does not invent packages or mutate frozen generation semantics.

Compile/approve for NEW uploads requires an attached TemplateReview JSON that
matches the uploaded DOCX hash (existing compiler public contract).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from proposal_ai_agent.template_architecture.certification_gates import (
    require_coverage_contract_satisfiable,
    require_package_schema_satisfiable,
)
from proposal_ai_agent.template_architecture.compiler import TemplateCompiler
from proposal_ai_agent.template_architecture.models import RegistrationStatus, TemplateReview
from proposal_ai_agent.template_architecture.package_lifecycle import (
    LifecycleStatus,
    record_lifecycle_status,
)
from proposal_ai_agent.template_architecture.registration_inspector import (
    TemplateRegistrationInspector,
    validate_registration_review,
    write_inventory,
)
from proposal_ai_agent.template_architecture.registry import ImmutableTemplateError, TemplateRegistry, digest_file

from ..auth.users import UserRecord
from ..config import get_settings
from ..paths import REGISTRY_ROOT, RUNTIME_PLANS_ROOT, TEMPLATE_WORKSPACE_ROOT
from ..persistence.db import ensure_database, get_connection, transaction
from .audit_service import record_audit_event
from .exceptions import raise_app_error
from .template_service import TemplateService, version_sort_key

logger = logging.getLogger(__name__)

_TEMPLATE_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._ -]+$")

APP_STATUSES = (
    "DRAFT",
    "INSPECTED",
    "REVIEW_REQUIRED",
    "COMPILED",
    "APPROVED",
    "ACTIVE",
    "RETIRED",
    "DELETED",
)

TEMPLATE_RECORD_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("inspection_path", "TEXT"),
    ("review_path", "TEXT"),
    ("findings_json", "TEXT"),
    ("approved_at", "TEXT"),
    ("approved_by", "TEXT"),
    ("activated_at", "TEXT"),
    ("retired_at", "TEXT"),
    ("registry_status", "TEXT"),
    ("lifecycle_status", "TEXT"),
    ("deleted_at", "TEXT"),
)


def ensure_template_admin_schema() -> None:
    ensure_database()
    conn = get_connection()
    existing = {row[1] for row in conn.execute("PRAGMA table_info(template_records)").fetchall()}
    for column, col_type in TEMPLATE_RECORD_MIGRATIONS:
        if column not in existing:
            conn.execute(f"ALTER TABLE template_records ADD COLUMN {column} {col_type}")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _workspace(template_id: str, version: str) -> Path:
    root = (TEMPLATE_WORKSPACE_ROOT / template_id / version).resolve()
    if TEMPLATE_WORKSPACE_ROOT.resolve() not in root.parents and root != TEMPLATE_WORKSPACE_ROOT.resolve():
        raise_app_error("TEMPLATE_UPLOAD_INVALID", details={"reason": "path_escape"})
    return root


def _validate_ids(template_id: str, version: str, display_name: str) -> tuple[str, str, str]:
    tid = (template_id or "").strip()
    ver = (version or "").strip()
    name = (display_name or "").strip()
    if not _TEMPLATE_ID_RE.fullmatch(tid):
        raise_app_error(
            "TEMPLATE_UPLOAD_INVALID",
            message="Template ID must be lowercase snake_case.",
            details={"field": "template_id"},
        )
    if not _VERSION_RE.fullmatch(ver):
        raise_app_error(
            "TEMPLATE_UPLOAD_INVALID",
            message="Version must be semver-like N.N.N.",
            details={"field": "version"},
        )
    if not name or len(name) > 120:
        raise_app_error(
            "TEMPLATE_UPLOAD_INVALID",
            message="Display name is required (max 120 characters).",
            details={"field": "display_name"},
        )
    return tid, ver, name


def _safe_filename(name: str) -> str:
    leaf = Path(name or "upload.docx").name
    if not leaf or ".." in leaf or "/" in leaf or "\\" in leaf:
        raise_app_error("TEMPLATE_UPLOAD_INVALID", details={"reason": "unsafe_filename"})
    if not leaf.casefold().endswith(".docx"):
        raise_app_error("TEMPLATE_UPLOAD_INVALID", message="Only .docx uploads are accepted.")
    if not _SAFE_NAME_RE.fullmatch(leaf):
        leaf = "original.docx"
    return leaf


def _assert_valid_docx(path: Path) -> None:
    try:
        with ZipFile(path) as package:
            names = set(package.namelist())
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise ValueError("missing required DOCX parts")
            package.read("word/document.xml")
    except (BadZipFile, KeyError, ValueError, OSError) as error:
        raise_app_error(
            "TEMPLATE_UPLOAD_INVALID",
            message="Uploaded file is not a valid DOCX package.",
            details={"reason": str(error)[:160]},
        )


def _row_to_record(row: Any) -> "TemplateAdminRecord":
    return TemplateAdminRecord(
        id=row["id"],
        template_id=row["template_id"],
        version=row["version"],
        display_name=row["display_name"],
        status=row["status"],
        uploaded_by=row["uploaded_by"],
        uploaded_at=row["uploaded_at"],
        sha256=row["sha256"],
        size_bytes=row["size_bytes"],
        storage_key=row["storage_key"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        inspection_path=row["inspection_path"] if "inspection_path" in row.keys() else None,
        review_path=row["review_path"] if "review_path" in row.keys() else None,
        findings_json=row["findings_json"] if "findings_json" in row.keys() else None,
        approved_at=row["approved_at"] if "approved_at" in row.keys() else None,
        approved_by=row["approved_by"] if "approved_by" in row.keys() else None,
        activated_at=row["activated_at"] if "activated_at" in row.keys() else None,
        retired_at=row["retired_at"] if "retired_at" in row.keys() else None,
        registry_status=row["registry_status"] if "registry_status" in row.keys() else None,
        lifecycle_status=row["lifecycle_status"] if "lifecycle_status" in row.keys() else None,
        deleted_at=row["deleted_at"] if "deleted_at" in row.keys() else None,
    )


@dataclass(frozen=True)
class TemplateAdminRecord:
    id: str
    template_id: str
    version: str
    display_name: str | None
    status: str
    uploaded_by: str | None
    uploaded_at: str | None
    sha256: str | None
    size_bytes: int | None
    storage_key: str | None
    created_at: str
    updated_at: str
    inspection_path: str | None = None
    review_path: str | None = None
    findings_json: str | None = None
    approved_at: str | None = None
    approved_by: str | None = None
    activated_at: str | None = None
    retired_at: str | None = None
    registry_status: str | None = None
    lifecycle_status: str | None = None
    deleted_at: str | None = None

    @property
    def source_docx(self) -> Path | None:
        if not self.storage_key:
            return None
        return Path(self.storage_key)


@dataclass(frozen=True)
class TemplateAdminListRow:
    template_id: str
    version: str
    display_name: str
    app_status: str
    registry_status: str | None
    lifecycle_status: str | None
    selectable: bool
    uploaded_at: str | None
    uploaded_by: str | None
    approved_at: str | None
    reference_count: int
    source: str  # "application" | "registry"
    record_id: str | None
    actions: tuple[str, ...]


def get_template_record(template_id: str, version: str) -> TemplateAdminRecord | None:
    ensure_template_admin_schema()
    row = get_connection().execute(
        """
        SELECT * FROM template_records
        WHERE template_id = ? AND version = ? AND (deleted_at IS NULL OR deleted_at = '')
        """,
        (template_id, version),
    ).fetchone()
    return _row_to_record(row) if row else None


def get_template_record_by_id(record_id: str) -> TemplateAdminRecord | None:
    ensure_template_admin_schema()
    row = get_connection().execute(
        "SELECT * FROM template_records WHERE id = ?",
        (record_id,),
    ).fetchone()
    return _row_to_record(row) if row else None


def reference_count(template_id: str, version: str) -> int:
    ensure_database()
    conn = get_connection()
    proposals = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM proposals WHERE template_id = ? AND template_version = ?",
            (template_id, version),
        ).fetchone()["c"]
    )
    jobs = int(
        conn.execute(
            """
            SELECT COUNT(*) AS c FROM generation_jobs gj
            JOIN proposals p ON p.id = gj.proposal_id
            WHERE p.template_id = ? AND p.template_version = ?
            """,
            (template_id, version),
        ).fetchone()["c"]
    )
    return proposals + jobs


def active_job_blocks(template_id: str, version: str) -> bool:
    ensure_database()
    row = get_connection().execute(
        """
        SELECT COUNT(*) AS c FROM generation_jobs gj
        JOIN proposals p ON p.id = gj.proposal_id
        WHERE p.template_id = ? AND p.template_version = ?
          AND gj.status IN ('QUEUED', 'RUNNING', 'VALIDATING', 'PUBLISHING')
        """,
        (template_id, version),
    ).fetchone()
    return int(row["c"]) > 0


def _actions_for(
    *,
    app_status: str,
    selectable: bool,
    source: str,
    refs: int,
) -> tuple[str, ...]:
    actions: list[str] = ["view", "versions"]
    if source == "application":
        if app_status in {"DRAFT", "INSPECTED", "REVIEW_REQUIRED"}:
            actions.extend(["inspect", "review", "attach_review"])
        if app_status in {"INSPECTED", "REVIEW_REQUIRED", "COMPILED"}:
            actions.append("validate")
        if app_status in {"REVIEW_REQUIRED", "INSPECTED", "COMPILED"}:
            actions.append("compile")
        if app_status == "COMPILED":
            actions.append("approve")
        if app_status == "APPROVED":
            actions.append("activate")
        if app_status == "ACTIVE":
            actions.append("retire")
        if app_status in {"DRAFT", "INSPECTED", "REVIEW_REQUIRED"} and refs == 0:
            actions.append("delete")
        if app_status in {"APPROVED", "ACTIVE", "RETIRED"}:
            actions.append("retire")
    else:
        # Registry-only packages
        if selectable:
            actions.append("retire")
        actions.append("view")
    # Dedupe preserve order
    seen: set[str] = set()
    ordered: list[str] = []
    for item in actions:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return tuple(ordered)


def list_admin_templates(
    *,
    template_service: TemplateService | None = None,
) -> list[TemplateAdminListRow]:
    """Merge application records + registry inventory for the admin table."""
    ensure_template_admin_schema()
    service = template_service or TemplateService()
    catalog = {(item.template_id, item.version) for item in service.list_approved()}
    inventory = service.list_registry_inventory()
    rows: dict[tuple[str, str], TemplateAdminListRow] = {}

    for item in inventory:
        refs = reference_count(item.template_id, item.version)
        selectable = (item.template_id, item.version) in catalog
        rows[(item.template_id, item.version)] = TemplateAdminListRow(
            template_id=item.template_id,
            version=item.version,
            display_name=item.display_name,
            app_status="REGISTRY",
            registry_status=item.registration_status,
            lifecycle_status=item.lifecycle_status,
            selectable=selectable,
            uploaded_at=None,
            uploaded_by=None,
            approved_at=None,
            reference_count=refs,
            source="registry",
            record_id=None,
            actions=_actions_for(
                app_status="ACTIVE" if selectable else "RETIRED",
                selectable=selectable,
                source="registry",
                refs=refs,
            ),
        )

    db_rows = get_connection().execute(
        """
        SELECT * FROM template_records
        WHERE deleted_at IS NULL OR deleted_at = ''
        ORDER BY template_id, version
        """
    ).fetchall()
    for row in db_rows:
        record = _row_to_record(row)
        key = (record.template_id, record.version)
        refs = reference_count(record.template_id, record.version)
        selectable = key in catalog and record.status == "ACTIVE"
        rows[key] = TemplateAdminListRow(
            template_id=record.template_id,
            version=record.version,
            display_name=record.display_name or record.template_id,
            app_status=record.status,
            registry_status=record.registry_status,
            lifecycle_status=record.lifecycle_status,
            selectable=selectable,
            uploaded_at=record.uploaded_at,
            uploaded_by=record.uploaded_by,
            approved_at=record.approved_at,
            reference_count=refs,
            source="application",
            record_id=record.id,
            actions=_actions_for(
                app_status=record.status,
                selectable=selectable,
                source="application",
                refs=refs,
            ),
        )

    return sorted(
        rows.values(),
        key=lambda r: (r.template_id, version_sort_key(r.version)),
        reverse=False,
    )


def upload_template(
    *,
    actor: UserRecord,
    display_name: str,
    template_id: str,
    version: str,
    filename: str,
    content: bytes,
    registry: TemplateRegistry | None = None,
) -> TemplateAdminRecord:
    ensure_template_admin_schema()
    tid, ver, name = _validate_ids(template_id, version, display_name)
    settings = get_settings()
    if len(content) > settings.template_upload_max_bytes:
        raise_app_error(
            "TEMPLATE_UPLOAD_TOO_LARGE",
            details={"max_bytes": settings.template_upload_max_bytes},
        )
    safe_name = _safe_filename(filename)

    # Reject duplicate application record OR existing registry package.
    if get_template_record(tid, ver) is not None:
        raise_app_error("TEMPLATE_DUPLICATE", details={"template_id": tid, "version": ver})
    reg = registry or TemplateRegistry(REGISTRY_ROOT)
    package_dir = reg.package_directory(tid, ver)
    if package_dir.is_dir():
        raise_app_error("TEMPLATE_DUPLICATE", details={"template_id": tid, "version": ver})

    workspace = _workspace(tid, ver)
    source_dir = workspace / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    dest = source_dir / "original.docx"
    dest.write_bytes(content)
    _assert_valid_docx(dest)

    digest = hashlib.sha256(content).hexdigest()
    now = _utc_now()
    record_id = uuid4().hex
    with transaction() as conn:
        conn.execute(
            """
            INSERT INTO template_records (
                id, template_id, version, display_name, status,
                uploaded_by, uploaded_at, sha256, size_bytes, storage_key,
                created_at, updated_at, registry_status, lifecycle_status
            ) VALUES (?, ?, ?, ?, 'DRAFT', ?, ?, ?, ?, ?, ?, ?, 'DRAFT', 'DRAFT')
            """,
            (
                record_id,
                tid,
                ver,
                name,
                actor.id,
                now,
                digest,
                len(content),
                str(dest),
                now,
                now,
            ),
        )
    record_audit_event(
        action="TEMPLATE_UPLOAD",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{tid}/{ver}",
        metadata={
            "display_name": name,
            "sha256": digest,
            "size_bytes": len(content),
            "filename": safe_name,
        },
    )
    record = get_template_record(tid, ver)
    assert record is not None
    return record


def inspect_template(*, actor: UserRecord, template_id: str, version: str) -> TemplateAdminRecord:
    ensure_template_admin_schema()
    record = get_template_record(template_id, version)
    if record is None or record.source_docx is None:
        raise_app_error("TEMPLATE_NOT_FOUND", details={"template_id": template_id, "version": version})
    if record.status in {"APPROVED", "ACTIVE", "RETIRED", "DELETED"}:
        raise_app_error("TEMPLATE_NOT_DRAFT", details={"status": record.status})

    source = record.source_docx
    if not source.is_file():
        raise_app_error("TEMPLATE_UPLOAD_INVALID", details={"reason": "missing_source"})

    try:
        inventory = TemplateRegistrationInspector().inspect(
            source, template_label=f"{template_id}/{version}"
        )
    except Exception as error:  # noqa: BLE001
        logger.exception("template inspect failed")
        now = _utc_now()
        findings = {"ok": False, "error": str(error)[:500]}
        with transaction() as conn:
            conn.execute(
                """
                UPDATE template_records
                SET status = 'REVIEW_REQUIRED', findings_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (json.dumps(findings), now, record.id),
            )
        record_audit_event(
            action="TEMPLATE_INSPECT",
            actor_user_id=actor.id,
            entity_type="template",
            entity_id=f"{template_id}/{version}",
            metadata={"ok": False, "error": str(error)[:160]},
        )
        raise_app_error(
            "TEMPLATE_VALIDATION_FAILED",
            message="Inspection failed; template remains non-selectable.",
            details={"reason": str(error)[:240]},
        )

    workspace = _workspace(template_id, version)
    inspection_dir = workspace / "inspection"
    inventory_path = inspection_dir / "inventory.json"
    write_inventory(inventory_path, inventory)
    gate = validate_registration_review(inventory)
    summary = {
        "ok": True,
        "certifiable": gate.certifiable,
        "errors": list(gate.errors),
        "pending_regions": len(gate.pending_region_ids),
        "unresolved_exceptions": len(gate.unresolved_exception_ids),
        "heading_count": len(inventory.headings),
        "table_count": len(inventory.tables),
        "candidate_region_count": len(inventory.candidate_regions),
        "exception_count": len(inventory.exceptions),
    }
    status = "INSPECTED" if gate.certifiable else "REVIEW_REQUIRED"
    now = _utc_now()
    with transaction() as conn:
        conn.execute(
            """
            UPDATE template_records
            SET status = ?, inspection_path = ?, findings_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, str(inventory_path), json.dumps(summary), now, record.id),
        )
    record_audit_event(
        action="TEMPLATE_INSPECT",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"status": status, "certifiable": gate.certifiable},
    )
    updated = get_template_record(template_id, version)
    assert updated is not None
    return updated


def attach_template_review(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
    review_bytes: bytes,
) -> TemplateAdminRecord:
    """Attach a TemplateReview JSON produced by the existing certification workflow."""
    ensure_template_admin_schema()
    record = get_template_record(template_id, version)
    if record is None or record.source_docx is None:
        raise_app_error("TEMPLATE_NOT_FOUND", details={"template_id": template_id, "version": version})
    if record.status in {"APPROVED", "ACTIVE", "RETIRED", "DELETED"}:
        raise_app_error("TEMPLATE_NOT_DRAFT", details={"status": record.status})
    try:
        payload = json.loads(review_bytes.decode("utf-8"))
        review = TemplateReview.model_validate(payload)
    except Exception as error:  # noqa: BLE001
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="TemplateReview JSON is invalid.",
            details={"reason": str(error)[:240]},
        )
    if review.template_id != template_id or review.template_version != version:
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="TemplateReview identity must match the draft coordinates.",
        )
    source_hash = digest_file(record.source_docx)
    if source_hash.lower() != review.source_template_hash.lower():
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="TemplateReview source hash does not match the uploaded DOCX.",
        )
    workspace = _workspace(template_id, version)
    review_path = workspace / "review" / "template_review.json"
    review_path.parent.mkdir(parents=True, exist_ok=True)
    review_path.write_bytes(json.dumps(payload, indent=2).encode("utf-8"))
    now = _utc_now()
    with transaction() as conn:
        conn.execute(
            """
            UPDATE template_records
            SET review_path = ?, status = 'REVIEW_REQUIRED', updated_at = ?
            WHERE id = ?
            """,
            (str(review_path), now, record.id),
        )
    record_audit_event(
        action="TEMPLATE_REVIEW",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"slots": len(review.reviewed_slots)},
    )
    updated = get_template_record(template_id, version)
    assert updated is not None
    return updated


def compile_template(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
    registry_root: Path | None = None,
) -> TemplateAdminRecord:
    ensure_template_admin_schema()
    from .guided_review_service import guided_review_blocks_compile

    block = guided_review_blocks_compile(template_id, version)
    # Only enforce when a guided draft exists; manual attach still works if no draft.
    from .guided_review_service import _draft_path

    if _draft_path(template_id, version).is_file() and block:
        raise_app_error(
            "TEMPLATE_VALIDATION_FAILED",
            message=block,
        )
    record = get_template_record(template_id, version)
    if record is None or record.source_docx is None:
        raise_app_error("TEMPLATE_NOT_FOUND", details={"template_id": template_id, "version": version})
    if not record.review_path:
        raise_app_error("TEMPLATE_REVIEW_REQUIRED")
    review_path = Path(record.review_path)
    if not review_path.is_file():
        raise_app_error("TEMPLATE_REVIEW_REQUIRED", details={"reason": "missing_review_file"})
    review = TemplateReview.model_validate_json(review_path.read_text(encoding="utf-8"))
    root = (registry_root or REGISTRY_ROOT).resolve()
    package_dir = root / template_id / version
    if package_dir.is_dir():
        # Never overwrite an existing package (approved or otherwise).
        raise_app_error(
            "TEMPLATE_DUPLICATE",
            message="A registry package already exists for this template/version.",
        )
    try:
        TemplateCompiler().compile_review(
            source=record.source_docx,
            registry_root=root,
            review=review,
            approve=False,
            reviewer=actor.email,
            block_plan_root=RUNTIME_PLANS_ROOT,
        )
    except Exception as error:  # noqa: BLE001
        logger.exception("template compile failed")
        raise_app_error(
            "TEMPLATE_VALIDATION_FAILED",
            message="Compilation failed via TemplateCompiler.",
            details={"reason": str(error)[:240]},
        )
    now = _utc_now()
    with transaction() as conn:
        conn.execute(
            """
            UPDATE template_records
            SET status = 'COMPILED', registry_status = 'DRAFT', updated_at = ?
            WHERE id = ?
            """,
            (now, record.id),
        )
    record_audit_event(
        action="TEMPLATE_COMPILE",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"registry_root": str(root)},
    )
    updated = get_template_record(template_id, version)
    assert updated is not None
    return updated


def validate_template(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
    registry_root: Path | None = None,
) -> dict[str, Any]:
    ensure_template_admin_schema()
    root = (registry_root or REGISTRY_ROOT).resolve()
    registry = TemplateRegistry(root)
    findings: list[str] = []
    try:
        package = registry.load_isolated_draft(template_id, version)
    except Exception as error:  # noqa: BLE001
        findings.append(f"load_failed:{error}")
        record = get_template_record(template_id, version)
        if record is not None:
            now = _utc_now()
            with transaction() as conn:
                conn.execute(
                    """
                    UPDATE template_records
                    SET status = 'REVIEW_REQUIRED', findings_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps({"validation": findings}), now, record.id),
                )
        raise_app_error(
            "TEMPLATE_VALIDATION_FAILED",
            details={"findings": findings},
        )
    try:
        require_package_schema_satisfiable(package)
    except Exception as error:  # noqa: BLE001
        findings.append(f"package_schema:{error}")
    try:
        require_coverage_contract_satisfiable(package)
    except Exception as error:  # noqa: BLE001
        findings.append(f"coverage:{error}")

    record = get_template_record(template_id, version)
    now = _utc_now()
    if findings:
        if record is not None:
            with transaction() as conn:
                conn.execute(
                    """
                    UPDATE template_records
                    SET status = 'REVIEW_REQUIRED', findings_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps({"validation": findings}), now, record.id),
                )
        record_audit_event(
            action="TEMPLATE_VALIDATE",
            actor_user_id=actor.id,
            entity_type="template",
            entity_id=f"{template_id}/{version}",
            metadata={"ok": False, "findings_count": len(findings)},
        )
        raise_app_error("TEMPLATE_VALIDATION_FAILED", details={"findings": findings})

    if record is not None and record.status == "COMPILED":
        with transaction() as conn:
            conn.execute(
                "UPDATE template_records SET findings_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps({"validation": [], "ok": True}), now, record.id),
            )
    record_audit_event(
        action="TEMPLATE_VALIDATE",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"ok": True},
    )
    return {"ok": True, "findings": []}


def approve_template(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
    registry_root: Path | None = None,
) -> TemplateAdminRecord:
    ensure_template_admin_schema()
    record = get_template_record(template_id, version)
    if record is None:
        raise_app_error("TEMPLATE_NOT_FOUND", details={"template_id": template_id, "version": version})
    if record.status not in {"COMPILED", "APPROVED", "ACTIVE"}:
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Compile and validate before approval.",
            details={"status": record.status},
        )
    root = (registry_root or REGISTRY_ROOT).resolve()
    registry = TemplateRegistry(root)
    # Approval may already be durable if an earlier admin DB write failed.
    try:
        approved_package = registry.load(template_id, version)
    except (FileNotFoundError, ImmutableTemplateError):
        approved_package = None
    if approved_package is None:
        validate_template(
            actor=actor, template_id=template_id, version=version, registry_root=registry_root
        )
    else:
        require_package_schema_satisfiable(approved_package)
        require_coverage_contract_satisfiable(approved_package)
        if registry.lifecycle_status(template_id, version) is LifecycleStatus.RETIRED:
            raise_app_error("PACKAGE_RETIRED")
    if record.source_docx:
        inventory = TemplateRegistrationInspector().inspect(Path(record.source_docx))
        blocking = [
            item
            for item in inventory.exceptions
            if item.blocks_certification and not item.resolved
        ]
        if blocking:
            raise_app_error(
                "TEMPLATE_VALIDATION_FAILED",
                message="Blocking registration exceptions must be resolved before QA certification.",
                details={
                    "exceptions": [
                        f"{item.exception_type}: {item.message}" for item in blocking
                    ]
                },
            )
    from .guided_review_service import _draft_path, validate_guided_review

    if _draft_path(template_id, version).is_file():
        review_gate = validate_guided_review(
            actor=actor, template_id=template_id, version=version
        )
        if not review_gate.get("ok"):
            raise_app_error(
                "TEMPLATE_VALIDATION_FAILED",
                message="Guided mapping is not approved.",
                details=review_gate,
            )
    root = (registry_root or REGISTRY_ROOT).resolve()
    try:
        if approved_package is None:
            TemplateCompiler().approve(root, template_id, version, actor=actor.email)
    except FileExistsError:
        raise_app_error(
            "TEMPLATE_DUPLICATE",
            message="Approved package is immutable and cannot be overwritten.",
        )
    except Exception as error:  # noqa: BLE001
        raise_app_error(
            "TEMPLATE_VALIDATION_FAILED",
            details={"reason": str(error)[:240]},
        )
    lifecycle = registry.lifecycle_status(template_id, version)
    app_status = "ACTIVE" if lifecycle is LifecycleStatus.ACTIVE else "APPROVED"
    now = _utc_now()
    with transaction() as conn:
        conn.execute(
            """
            UPDATE template_records
            SET status = ?, registry_status = 'APPROVED',
                lifecycle_status = ?,
                approved_at = COALESCE(approved_at, ?), approved_by = COALESCE(approved_by, ?), updated_at = ?
            WHERE id = ?
            """,
            (app_status, lifecycle.value, now, actor.id, now, record.id),
        )
    record_audit_event(
        action="TEMPLATE_APPROVE",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={},
    )
    updated = get_template_record(template_id, version)
    assert updated is not None
    return updated


def activate_template(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
    registry_root: Path | None = None,
) -> TemplateAdminRecord:
    ensure_template_admin_schema()
    record = get_template_record(template_id, version)
    root = (registry_root or REGISTRY_ROOT).resolve()
    registry = TemplateRegistry(root)
    # Application-managed draft that was approved, OR registry package.
    if record is not None:
        if record.status not in {"APPROVED", "ACTIVE"}:
            raise_app_error(
                "TEMPLATE_REVIEW_REQUIRED",
                message="Only approved packages can be activated.",
                details={"status": record.status},
            )
        package = registry.load(template_id, version)
        if package.manifest.identity.registration_status is not RegistrationStatus.APPROVED:
            raise_app_error("TEMPLATE_NOT_APPROVED")
        # Ensure not retired
        if registry.lifecycle_status(template_id, version) is LifecycleStatus.RETIRED:
            raise_app_error("PACKAGE_RETIRED")
        record_lifecycle_status(
            registry,
            template_id,
            version,
            status=LifecycleStatus.ACTIVE,
            actor=actor.email,
            reason="activated for production generation",
        )
        now = _utc_now()
        with transaction() as conn:
            conn.execute(
                """
                UPDATE template_records
                SET status = 'ACTIVE', lifecycle_status = 'ACTIVE',
                    activated_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, now, record.id),
            )
        record_audit_event(
            action="TEMPLATE_ACTIVATE",
            actor_user_id=actor.id,
            entity_type="template",
            entity_id=f"{template_id}/{version}",
            metadata={},
        )
        updated = get_template_record(template_id, version)
        assert updated is not None
        return updated

    # Registry-only activation is a no-op beyond audit if already APPROVED+ACTIVE
    package = registry.load(template_id, version)
    if package.manifest.identity.registration_status is not RegistrationStatus.APPROVED:
        raise_app_error("TEMPLATE_NOT_APPROVED")
    if registry.lifecycle_status(template_id, version) is LifecycleStatus.RETIRED:
        raise_app_error("PACKAGE_RETIRED")
    record_lifecycle_status(
        registry,
        template_id,
        version,
        status=LifecycleStatus.ACTIVE,
        actor=actor.email,
        reason="activated for production generation",
    )
    record_audit_event(
        action="TEMPLATE_ACTIVATE",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"source": "registry"},
    )
    return TemplateAdminRecord(
        id="",
        template_id=template_id,
        version=version,
        display_name=template_id,
        status="ACTIVE",
        uploaded_by=None,
        uploaded_at=None,
        sha256=None,
        size_bytes=None,
        storage_key=None,
        created_at=_utc_now(),
        updated_at=_utc_now(),
        registry_status="APPROVED",
        lifecycle_status="ACTIVE",
    )


def retire_template(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
    reason: str,
    registry_root: Path | None = None,
) -> None:
    ensure_template_admin_schema()
    if active_job_blocks(template_id, version):
        raise_app_error(
            "TEMPLATE_RETIRE_BLOCKED",
            message="Cannot retire a template referenced by a queued/running job.",
        )
    root = (registry_root or REGISTRY_ROOT).resolve()
    registry = TemplateRegistry(root)
    try:
        registry.retire(
            template_id,
            version,
            actor=actor.email or actor.id,
            reason=(reason or "admin retire").strip() or "admin retire",
        )
    except Exception as error:  # noqa: BLE001
        raise_app_error(
            "TEMPLATE_RETIRE_BLOCKED",
            details={"reason": str(error)[:240]},
        )
    now = _utc_now()
    record = get_template_record(template_id, version)
    if record is not None:
        with transaction() as conn:
            conn.execute(
                """
                UPDATE template_records
                SET status = 'RETIRED', lifecycle_status = 'RETIRED',
                    retired_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, now, record.id),
            )
    record_audit_event(
        action="TEMPLATE_RETIRE",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"reason": reason[:160]},
    )


def delete_template_draft(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
) -> None:
    """Hard-delete unused DRAFT/INSPECTED/REVIEW_REQUIRED application drafts only."""
    ensure_template_admin_schema()
    record = get_template_record(template_id, version)
    if record is None:
        raise_app_error("TEMPLATE_NOT_FOUND", details={"template_id": template_id, "version": version})
    if record.status not in {"DRAFT", "INSPECTED", "REVIEW_REQUIRED"}:
        raise_app_error(
            "TEMPLATE_DELETE_BLOCKED",
            message="Only unused draft templates can be hard-deleted.",
            details={"status": record.status},
        )
    if record.approved_at or record.status in {"APPROVED", "ACTIVE", "RETIRED"}:
        raise_app_error("TEMPLATE_DELETE_BLOCKED", message="Approved packages cannot be hard-deleted.")
    if reference_count(template_id, version) > 0:
        raise_app_error(
            "TEMPLATE_DELETE_BLOCKED",
            message="Template is referenced by proposals or jobs.",
        )
    if active_job_blocks(template_id, version):
        raise_app_error(
            "TEMPLATE_DELETE_BLOCKED",
            message="Cannot delete while jobs are queued or running.",
        )
    # Never delete registry packages here.
    workspace = _workspace(template_id, version)
    if workspace.is_dir():
        shutil.rmtree(workspace, ignore_errors=True)
    now = _utc_now()
    with transaction() as conn:
        conn.execute(
            """
            UPDATE template_records
            SET status = 'DELETED', deleted_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (now, now, record.id),
        )
    record_audit_event(
        action="TEMPLATE_DELETE",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"hard_delete": True},
    )


def load_inspection_summary(record: TemplateAdminRecord) -> dict[str, Any]:
    if record.findings_json:
        try:
            return json.loads(record.findings_json)
        except json.JSONDecodeError:
            return {"raw": record.findings_json[:500]}
    return {}
