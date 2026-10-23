"""Immutable replacement-only binding and publishing contracts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID, uuid4

from .contracts import (
    AlignmentPolicy,
    ContentMode,
    ExpectedCurrentState,
    FixedSkeletonOperation,
    StructuralLocator,
    TemplateIdentity,
    ValueOwner,
    VisualOverflowPolicy,
)
from .generation_contracts import UnmappedUserInformation


@dataclass(frozen=True)
class ReplacementOperation:
    operation_id: UUID
    request_id: UUID
    template_id: TemplateIdentity
    template_version: str
    template_hash: str
    slot_id: str
    operation: FixedSkeletonOperation
    value: str
    value_owner: ValueOwner
    package_part: str
    locator: StructuralLocator
    expected_current_state: ExpectedCurrentState
    preserve_formatting: bool
    visual_overflow_policy: VisualOverflowPolicy
    alignment_policy: AlignmentPolicy
    content_mode: ContentMode = ContentMode.SCALAR

    @classmethod
    def create(cls, **values: Any) -> "ReplacementOperation":
        return cls(operation_id=uuid4(), **values)


@dataclass(frozen=True)
class ReplacementOnlyBindingPlan:
    plan_id: UUID
    request_id: UUID
    template_id: TemplateIdentity
    source_path: PurePosixPath
    source_sha256: str
    template_version: str
    operations: tuple[ReplacementOperation, ...]
    unsupported_unmapped_input: tuple[UnmappedUserInformation, ...]
    unresolved_capacity_warnings: tuple[str, ...]
    expected_changed_slot_ids: tuple[str, ...]
    expected_protected_package_invariants: tuple[str, ...]

    @classmethod
    def create(cls, **values: Any) -> "ReplacementOnlyBindingPlan":
        return cls(plan_id=uuid4(), **values)

    def to_diagnostic_dict(self) -> dict[str, Any]:
        """Return a serialization-friendly diagnostic representation."""

        def encode(value: Any) -> Any:
            if isinstance(value, Enum):
                return value.value
            if isinstance(value, UUID):
                return str(value)
            if isinstance(value, PurePosixPath):
                return value.as_posix()
            if isinstance(value, tuple):
                return [encode(item) for item in value]
            if isinstance(value, dict):
                return {key: encode(item) for key, item in value.items()}
            return value

        return encode(asdict(self))


class VisualValidationStatus(str, Enum):
    VERIFIED = "VERIFIED"
    NOT_VERIFIED = "NOT_VERIFIED"
    FAILED = "FAILED"


class PublishingStatus(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    NO_APPROVED_FILLABLE_SLOTS = "NO_APPROVED_FILLABLE_SLOTS"


@dataclass(frozen=True)
class StructuralValidationResult:
    passed: bool
    changed_slot_ids: tuple[str, ...]
    checks: tuple[str, ...]
    failures: tuple[str, ...]


@dataclass(frozen=True)
class PublishingFailure:
    stage: str
    reason: str


@dataclass(frozen=True)
class FixedTemplatePublishingResult:
    request_id: UUID
    plan_id: UUID | None
    template_id: TemplateIdentity
    template_version: str
    source_sha256_before: str
    source_sha256_after: str
    output_path: Path | None
    output_sha256: str | None
    populated_slot_ids: tuple[str, ...]
    populated_value_sha256: tuple[tuple[str, str], ...]
    unsupported_unmapped_input: tuple[UnmappedUserInformation, ...]
    unresolved_capacity_warnings: tuple[str, ...]
    structural_validation: StructuralValidationResult | None
    visual_validation_status: VisualValidationStatus
    source_immutable: bool
    output_created: bool
    status: PublishingStatus
    failures: tuple[PublishingFailure, ...]


__all__ = [
    "FixedTemplatePublishingResult",
    "PublishingFailure",
    "PublishingStatus",
    "ReplacementOnlyBindingPlan",
    "ReplacementOperation",
    "StructuralValidationResult",
    "VisualValidationStatus",
]
