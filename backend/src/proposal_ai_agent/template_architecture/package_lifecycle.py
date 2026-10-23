"""Generic package lifecycle (retirement) for the template registry.

Retirement metadata lives beside packages, never inside hashed artifacts.
Approved package bytes and package_hash remain immutable. Retired packages
stay loadable for history, replay, and audit; only NEW generation jobs are
blocked unless explicit regression access is granted.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import Field, field_validator

from .models import FrozenModel, RegistrationStatus
from .registry import ImmutableTemplateError, TemplateRegistry, digest_file


POLICY_ID = "package_lifecycle_v1"
POLICY_VERSION = "1"
LIFECYCLE_DIRNAME = "_lifecycle"
EVENTS_FILENAME = "events.jsonl"


class LifecycleStatus(str, Enum):
    ACTIVE = "ACTIVE"
    NOT_ACTIVATED = "NOT_ACTIVATED"
    RETIRED = "RETIRED"


class PackageRetiredError(ValueError):
    """New generation attempted against a retired package."""

    code = "PACKAGE_RETIRED"

    def __init__(self, template_id: str, version: str, message: str | None = None):
        self.template_id = template_id
        self.version = version
        super().__init__(
            message
            or (
                f"{self.code}: {template_id}/{version} is RETIRED and cannot start "
                "new generation jobs; load remains available for history/replay/audit"
            )
        )


class PackageLifecycleError(ValueError):
    code: str = "PACKAGE_LIFECYCLE_ERROR"

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


class PackageLifecycleRecord(FrozenModel):
    """Auditable lifecycle event bound to one package coordinate + package_hash."""

    schema_version: str = "1"
    policy_id: str = POLICY_ID
    policy_version: str = POLICY_VERSION
    event_id: str = Field(min_length=1)
    template_id: str = Field(min_length=1)
    template_version: str = Field(min_length=1)
    status: LifecycleStatus
    package_hash: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    template_hash: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    recorded_at: str = Field(min_length=1)
    actor: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    previous_status: LifecycleStatus | None = None

    @field_validator("actor", "reason")
    @classmethod
    def require_trimmed(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or cleaned != value:
            raise ValueError("lifecycle actor/reason must be trimmed non-empty text")
        if cleaned.casefold() in {"system", "auto", "default", "none", "unknown"}:
            raise ValueError("lifecycle actor/reason rejects sentinel defaults")
        return cleaned

    @field_validator("recorded_at")
    @classmethod
    def require_aware_timestamp(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("recorded_at is required")
        normalized = text.replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as error:
            raise ValueError("recorded_at must be ISO-8601") from error
        if parsed.tzinfo is None:
            raise ValueError("recorded_at must be timezone-aware")
        return text

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


class PackageLifecycleStore:
    """Append-only lifecycle ledger under ``{registry_root}/_lifecycle/``."""

    def __init__(self, registry_root: Path | str):
        self.registry_root = Path(registry_root).resolve()
        self.root = (self.registry_root / LIFECYCLE_DIRNAME).resolve()
        if self.registry_root not in self.root.parents and self.root != self.registry_root:
            raise ValueError("lifecycle store escaped registry root")
        self.events_path = self.root / EVENTS_FILENAME

    def state_path(self, template_id: str, version: str) -> Path:
        path = (self.root / template_id / f"{version}.json").resolve()
        if self.root not in path.parents:
            raise ValueError("lifecycle state path escaped lifecycle root")
        return path

    def append(self, record: PackageLifecycleRecord) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(record.as_dict(), ensure_ascii=False, sort_keys=True)
        with self.events_path.open("a", encoding="utf-8") as handle:
            handle.write(payload + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        state = self.state_path(record.template_id, record.template_version)
        state.parent.mkdir(parents=True, exist_ok=True)
        from .checkpoint import _atomic_write_bytes
        _atomic_write_bytes(state, (payload + "\n").encode("utf-8"), replace=True)
        return self.events_path

    def load_events(self) -> tuple[PackageLifecycleRecord, ...]:
        if not self.events_path.is_file():
            return ()
        records: list[PackageLifecycleRecord] = []
        for line in self.events_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            records.append(PackageLifecycleRecord.model_validate(json.loads(line)))
        return tuple(records)

    def history_for(
        self, template_id: str, version: str
    ) -> tuple[PackageLifecycleRecord, ...]:
        return tuple(
            item
            for item in self.load_events()
            if item.template_id == template_id and item.template_version == version
        )

    def current(
        self, template_id: str, version: str
    ) -> PackageLifecycleRecord | None:
        path = self.state_path(template_id, version)
        if path.is_file():
            return PackageLifecycleRecord.model_validate_json(
                path.read_text(encoding="utf-8")
            )
        history = self.history_for(template_id, version)
        return history[-1] if history else None

    def status(self, template_id: str, version: str) -> LifecycleStatus:
        current = self.current(template_id, version)
        if current is None:
            return LifecycleStatus.ACTIVE
        return current.status


def lifecycle_store_for(registry: TemplateRegistry) -> PackageLifecycleStore:
    return PackageLifecycleStore(registry.root)


def package_lifecycle_status(
    registry: TemplateRegistry, template_id: str, version: str
) -> LifecycleStatus:
    return lifecycle_store_for(registry).status(template_id, version)


def retire_package(
    registry: TemplateRegistry,
    template_id: str,
    version: str,
    *,
    actor: str,
    reason: str,
    recorded_at: str | None = None,
) -> PackageLifecycleRecord:
    """Retire an APPROVED package without mutating package artifacts."""

    package = registry.load(template_id, version)
    identity = package.manifest.identity
    if identity.registration_status is not RegistrationStatus.APPROVED:
        raise PackageLifecycleError(
            "NOT_APPROVED",
            "only APPROVED packages can be retired",
        )
    store = lifecycle_store_for(registry)
    existing = store.current(template_id, version)
    if existing is not None and existing.status is LifecycleStatus.RETIRED:
        raise PackageLifecycleError(
            "ALREADY_RETIRED",
            f"{template_id}/{version} is already RETIRED",
        )
    # Immutability check immediately before recording.
    docx = Path(package.package_directory) / "template.docx"
    if digest_file(docx) != identity.template_hash:
        raise ImmutableTemplateError("registered DOCX hash differs from template identity")
    record = PackageLifecycleRecord(
        event_id=uuid4().hex,
        template_id=template_id,
        template_version=version,
        status=LifecycleStatus.RETIRED,
        package_hash=package.manifest.package_hash,
        template_hash=identity.template_hash,
        recorded_at=recorded_at or utc_now_iso(),
        actor=actor,
        reason=reason,
        previous_status=(
            existing.status if existing is not None else LifecycleStatus.ACTIVE
        ),
    )
    store.append(record)
    # Prove artifacts were not rewritten by the retirement write.
    reloaded = registry.load(template_id, version)
    if reloaded.manifest.package_hash != package.manifest.package_hash:
        raise ImmutableTemplateError("retirement mutated package_hash")
    if digest_file(docx) != identity.template_hash:
        raise ImmutableTemplateError("retirement mutated template.docx")
    return record


def reserve_approval_lifecycle(
    registry: TemplateRegistry, package, approved_package_hash: str, *, actor: str,
) -> PackageLifecycleRecord:
    """Reserve a future approved hash only after compiler prerequisites pass."""
    identity = package.manifest.identity
    if identity.registration_status is not RegistrationStatus.DRAFT:
        raise PackageLifecycleError("NOT_DRAFT", "approval reservation requires DRAFT")
    store = lifecycle_store_for(registry)
    existing = store.current(identity.template_id, identity.template_version)
    if existing is not None:
        if existing.status is not LifecycleStatus.NOT_ACTIVATED:
            raise PackageLifecycleError("APPROVAL_LIFECYCLE_CONFLICT", "existing ACTIVE/RETIRED lifecycle cannot be overwritten")
        if existing.package_hash != approved_package_hash or existing.template_hash != identity.template_hash:
            raise PackageLifecycleError("APPROVAL_IDENTITY_MISMATCH", "reserved approval identity changed")
        return existing
    record = PackageLifecycleRecord(
        event_id=uuid4().hex, template_id=identity.template_id,
        template_version=identity.template_version, status=LifecycleStatus.NOT_ACTIVATED,
        package_hash=approved_package_hash, template_hash=identity.template_hash,
        recorded_at=utc_now_iso(), actor=actor,
        reason="approval prepared; explicit activation required", previous_status=None,
    )
    store.append(record)
    return record


def record_lifecycle_status(
    registry: TemplateRegistry,
    template_id: str,
    version: str,
    *,
    status: LifecycleStatus,
    actor: str,
    reason: str,
    recorded_at: str | None = None,
) -> PackageLifecycleRecord:
    """Append an explicit lifecycle record without rewriting package artifacts.

    A missing record stays ACTIVE for legacy packages. Approval of a newly
    registered package writes NOT_ACTIVATED and does not downgrade an existing
    ACTIVE record. Activation writes ACTIVE as a separate transition.
    """

    if status is LifecycleStatus.RETIRED:
        raise PackageLifecycleError(
            "USE_RETIRE",
            "retirement must use retire_package",
        )
    package = registry.load(template_id, version)
    identity = package.manifest.identity
    if identity.registration_status is not RegistrationStatus.APPROVED:
        raise PackageLifecycleError(
            "NOT_APPROVED",
            "only APPROVED packages receive lifecycle records",
        )
    store = lifecycle_store_for(registry)
    existing = store.current(template_id, version)
    if existing is not None and existing.status is LifecycleStatus.RETIRED:
        raise PackageLifecycleError(
            "ALREADY_RETIRED",
            f"{template_id}/{version} is already RETIRED",
        )
    if (
        status is LifecycleStatus.NOT_ACTIVATED
        and existing is not None
        and existing.status is LifecycleStatus.ACTIVE
    ):
        return existing
    if existing is not None and existing.status is status:
        return existing
    docx = Path(package.package_directory) / "template.docx"
    if digest_file(docx) != identity.template_hash:
        raise ImmutableTemplateError("registered DOCX hash differs from template identity")
    record = PackageLifecycleRecord(
        event_id=uuid4().hex,
        template_id=template_id,
        template_version=version,
        status=status,
        package_hash=package.manifest.package_hash,
        template_hash=identity.template_hash,
        recorded_at=recorded_at or utc_now_iso(),
        actor=actor,
        reason=reason,
        previous_status=existing.status if existing is not None else None,
    )
    store.append(record)
    reloaded = registry.load(template_id, version)
    if reloaded.manifest.package_hash != package.manifest.package_hash:
        raise ImmutableTemplateError("lifecycle write mutated package_hash")
    if digest_file(docx) != identity.template_hash:
        raise ImmutableTemplateError("lifecycle write mutated template.docx")
    return record


def assert_active_for_new_job(
    registry: TemplateRegistry,
    template_id: str,
    version: str,
    *,
    allow_retired_package: bool = False,
) -> None:
    """Fail-closed gate for NEW generation jobs.

    Missing lifecycle files remain ACTIVE so existing approved packages stay
    selectable. RETIRED stays a distinct error. Any other explicit status,
    including NOT_ACTIVATED, cannot start a new job.
    """

    status = package_lifecycle_status(registry, template_id, version)
    if status is LifecycleStatus.RETIRED:
        if allow_retired_package:
            return
        raise PackageRetiredError(template_id, version)
    if allow_retired_package:
        return
    if status is not LifecycleStatus.ACTIVE:
        raise PackageLifecycleError(
            "PACKAGE_NOT_ACTIVE",
            f"{template_id}/{version} is {status.value} and cannot start new generation jobs",
        )


def lifecycle_snapshot(
    registry: TemplateRegistry, template_id: str, version: str
) -> dict[str, Any]:
    store = lifecycle_store_for(registry)
    current = store.current(template_id, version)
    return {
        "template_id": template_id,
        "template_version": version,
        "lifecycle_status": store.status(template_id, version).value,
        "current": None if current is None else current.as_dict(),
        "history": [item.as_dict() for item in store.history_for(template_id, version)],
    }


__all__ = [
    "EVENTS_FILENAME",
    "LIFECYCLE_DIRNAME",
    "LifecycleStatus",
    "POLICY_ID",
    "POLICY_VERSION",
    "PackageLifecycleError",
    "PackageLifecycleRecord",
    "PackageLifecycleStore",
    "PackageRetiredError",
    "assert_active_for_new_job",
    "lifecycle_snapshot",
    "lifecycle_store_for",
    "package_lifecycle_status",
    "retire_package",
    "utc_now_iso",
]
