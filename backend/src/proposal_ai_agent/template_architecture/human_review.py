"""Hash-bound human review artifacts for final DOCX delivery (Phase 4).

Machine DOCX acceptance (Phase 3) remains separate. This module records an
explicit human decision against the exact final document SHA-256. Approval is
never defaulted or fabricated, and a changed DOCX hash invalidates prior
approval.

Open release finding (host-dependent): ``RENDER_CHECK_UNAVAILABLE`` when
LibreOffice render was unavailable during machine acceptance.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
from uuid import uuid4

from pydantic import Field, field_validator, model_validator

from .models import FrozenModel
from .registry import digest_file


POLICY_ID = "hash_bound_human_review_v1"
POLICY_VERSION = "1"
OPEN_RELEASE_FINDING_RENDER_UNAVAILABLE = "RENDER_CHECK_UNAVAILABLE"

_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_FORBIDDEN_REVIEWER_SENTINELS = frozenset({
    "",
    "PENDING_HUMAN_REVIEW",
    "PENDING",
    "NONE",
    "NULL",
    "UNKNOWN",
    "SYSTEM",
    "AUTO",
    "DEFAULT",
})


class HumanApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    INVALIDATED = "INVALIDATED"


class ReviewFindingDisposition(str, Enum):
    """How the human treated one visible runtime finding."""

    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    DEFERRED = "DEFERRED"
    NOTED = "NOTED"


class HumanReviewError(ValueError):
    """Fail-closed human-review contract violation."""

    code: str = "HUMAN_REVIEW_ERROR"

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


class MachineAcceptanceReference(FrozenModel):
    """Pointer to the Phase 3 machine acceptance result for the same DOCX."""

    docx_sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    acceptance_status: str = Field(min_length=1)
    accepted: bool
    report_path: str | None = None
    policy_id: str | None = None
    open_release_findings: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_reference(self) -> "MachineAcceptanceReference":
        if self.accepted is not True:
            raise ValueError("machine acceptance reference must record accepted=true")
        if self.acceptance_status.upper() in {"FAIL", "FAILED", "REJECTED"}:
            raise ValueError("machine acceptance reference status is not accepted")
        return self


class HumanReviewRecord(FrozenModel):
    """Immutable human-review artifact bound to one DOCX SHA-256."""

    schema_version: str = "1"
    policy_id: str = POLICY_ID
    policy_version: str = POLICY_VERSION
    record_id: str = Field(min_length=1)
    document_sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    reviewer: str = Field(min_length=1)
    reviewed_at: str = Field(min_length=1)
    acceptance_result: str = Field(min_length=1)
    approval_status: HumanApprovalStatus
    review_findings: tuple[str, ...] = ()
    finding_dispositions: dict[str, ReviewFindingDisposition] = Field(default_factory=dict)
    hard_fail_findings: tuple[str, ...] = ()
    machine_acceptance_reference: MachineAcceptanceReference
    notes: str | None = None
    previous_record_id: str | None = None
    invalidation_reason: str | None = None

    @field_validator("reviewer")
    @classmethod
    def validate_reviewer(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned.casefold() in {item.casefold() for item in _FORBIDDEN_REVIEWER_SENTINELS}:
            raise ValueError("reviewer identity is required; sentinels/defaults are rejected")
        if cleaned != value or "  " in cleaned:
            raise ValueError("reviewer identity must be trimmed non-empty text")
        return cleaned

    @field_validator("reviewed_at")
    @classmethod
    def validate_timestamp(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("reviewed timestamp is required")
        # Accept ISO-8601; require timezone awareness via trailing Z or offset.
        normalized = text.replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as error:
            raise ValueError("reviewed timestamp must be ISO-8601") from error
        if parsed.tzinfo is None:
            raise ValueError("reviewed timestamp must be timezone-aware")
        return text

    @model_validator(mode="after")
    def validate_approval_contract(self) -> "HumanReviewRecord":
        if (
            self.machine_acceptance_reference.docx_sha256.casefold()
            != self.document_sha256.casefold()
        ):
            raise ValueError(
                "machine acceptance reference SHA-256 must match document_sha256"
            )
        # REVIEW findings remain visible: dispositions may only annotate known findings.
        unknown = set(self.finding_dispositions) - set(self.review_findings)
        if unknown:
            raise ValueError(
                "finding dispositions reference findings not present in review_findings"
            )
        if self.approval_status is HumanApprovalStatus.APPROVED:
            if self.acceptance_result.upper() not in {"APPROVED", "ACCEPT", "ACCEPTED"}:
                raise ValueError("approved records require an approved acceptance_result")
            unresolved_hard = tuple(
                code for code in self.hard_fail_findings if str(code).strip()
            )
            if unresolved_hard:
                raise ValueError("unresolved HARD_FAIL findings cannot be approved")
            missing = [
                code for code in self.review_findings if code not in self.finding_dispositions
            ]
            if missing:
                raise ValueError(
                    "every visible REVIEW finding must carry a human disposition before approval"
                )
        if self.approval_status is HumanApprovalStatus.INVALIDATED and not self.invalidation_reason:
            raise ValueError("invalidated records require an invalidation_reason")
        return self

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def machine_acceptance_reference_from_report(
    report: Mapping[str, Any],
) -> MachineAcceptanceReference:
    """Build a machine-acceptance reference from a Phase 3 acceptance payload."""

    sha = str(report.get("docx_sha256") or "")
    status = str(report.get("status") or "")
    accepted = bool(report.get("accepted"))
    open_findings: list[str] = []
    render = report.get("render_check") if isinstance(report.get("render_check"), Mapping) else {}
    if str(render.get("status") or "").upper() == "UNAVAILABLE":
        open_findings.append(OPEN_RELEASE_FINDING_RENDER_UNAVAILABLE)
    return MachineAcceptanceReference(
        docx_sha256=sha,
        acceptance_status=status,
        accepted=accepted,
        report_path=(
            str(report.get("report_path")) if report.get("report_path") is not None else None
        ),
        policy_id=(
            str(report.get("policy_id")) if report.get("policy_id") is not None else None
        ),
        open_release_findings=tuple(open_findings),
    )


def create_human_review(
    *,
    document_sha256: str,
    reviewer: str,
    acceptance_result: str,
    approval_status: HumanApprovalStatus | str,
    machine_acceptance_reference: MachineAcceptanceReference | Mapping[str, Any],
    review_findings: Sequence[str] = (),
    finding_dispositions: Mapping[str, str | ReviewFindingDisposition] | None = None,
    hard_fail_findings: Sequence[str] = (),
    reviewed_at: str | None = None,
    notes: str | None = None,
    previous_record_id: str | None = None,
    record_id: str | None = None,
    invalidation_reason: str | None = None,
) -> HumanReviewRecord:
    """Create a validated human-review record. Never invents approval."""

    status = (
        approval_status
        if isinstance(approval_status, HumanApprovalStatus)
        else HumanApprovalStatus(str(approval_status))
    )
    reference = (
        machine_acceptance_reference
        if isinstance(machine_acceptance_reference, MachineAcceptanceReference)
        else MachineAcceptanceReference.model_validate(machine_acceptance_reference)
    )
    dispositions: dict[str, ReviewFindingDisposition] = {}
    for key, value in dict(finding_dispositions or {}).items():
        dispositions[str(key)] = (
            value
            if isinstance(value, ReviewFindingDisposition)
            else ReviewFindingDisposition(str(value))
        )
    try:
        return HumanReviewRecord(
            record_id=record_id or uuid4().hex,
            document_sha256=document_sha256,
            reviewer=reviewer,
            reviewed_at=reviewed_at or utc_now_iso(),
            acceptance_result=acceptance_result,
            approval_status=status,
            review_findings=tuple(review_findings),
            finding_dispositions=dispositions,
            hard_fail_findings=tuple(hard_fail_findings),
            machine_acceptance_reference=reference,
            notes=notes,
            previous_record_id=previous_record_id,
            invalidation_reason=invalidation_reason,
        )
    except Exception as error:
        message = str(error)
        if "reviewer" in message.casefold():
            raise HumanReviewError("MISSING_REVIEWER", message) from error
        if "timestamp" in message.casefold() or "reviewed_at" in message.casefold():
            raise HumanReviewError("MISSING_REVIEW_EVIDENCE", message) from error
        if "hard_fail" in message.casefold():
            raise HumanReviewError("HARD_FAIL_BLOCKS_APPROVAL", message) from error
        if "machine acceptance" in message.casefold():
            raise HumanReviewError("MISSING_MACHINE_ACCEPTANCE", message) from error
        if "disposition" in message.casefold():
            raise HumanReviewError("INCOMPLETE_FINDING_DISPOSITIONS", message) from error
        raise HumanReviewError("INVALID_HUMAN_REVIEW", message) from error


def approval_binds_to_hash(record: HumanReviewRecord, document_sha256: str) -> bool:
    """True only when an APPROVED record still matches the exact DOCX hash."""

    if record.approval_status is not HumanApprovalStatus.APPROVED:
        return False
    return record.document_sha256.casefold() == str(document_sha256).casefold()


def verify_approval_for_document(
    record: HumanReviewRecord,
    docx_path: Path | str,
) -> bool:
    current = digest_file(Path(docx_path))
    return approval_binds_to_hash(record, current)


def invalidate_approval_for_hash_change(
    record: HumanReviewRecord,
    *,
    current_document_sha256: str,
    reviewer: str,
    reviewed_at: str | None = None,
) -> HumanReviewRecord:
    """Emit an INVALIDATED successor when the DOCX hash no longer matches."""

    if record.document_sha256.casefold() == current_document_sha256.casefold():
        raise HumanReviewError(
            "HASH_UNCHANGED",
            "cannot invalidate approval while the DOCX SHA-256 is unchanged",
        )
    if record.approval_status is not HumanApprovalStatus.APPROVED:
        raise HumanReviewError(
            "NOT_APPROVED",
            "only APPROVED records can be invalidated by hash change",
        )
    return create_human_review(
        document_sha256=record.document_sha256,
        reviewer=reviewer,
        acceptance_result="INVALIDATED",
        approval_status=HumanApprovalStatus.INVALIDATED,
        machine_acceptance_reference=record.machine_acceptance_reference,
        review_findings=record.review_findings,
        finding_dispositions={
            key: value.value for key, value in record.finding_dispositions.items()
        },
        hard_fail_findings=record.hard_fail_findings,
        reviewed_at=reviewed_at,
        notes=record.notes,
        previous_record_id=record.record_id,
        invalidation_reason=(
            "DOCUMENT_SHA256_CHANGED:"
            f"{record.document_sha256}->{current_document_sha256}"
        ),
    )


class HumanReviewStore:
    """Append-only review/audit history. Prior records are never rewritten."""

    def __init__(self, root: Path, *, filename: str = "human_reviews.jsonl"):
        self.root = Path(root).resolve()
        self.path = (self.root / filename).resolve()
        if self.path.parent != self.root:
            raise ValueError("human review store path escapes root")

    def append(self, record: HumanReviewRecord) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(record.as_dict(), ensure_ascii=False, sort_keys=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(payload + "\n")
            handle.flush()
        return self.path

    def load_history(self) -> tuple[HumanReviewRecord, ...]:
        if not self.path.is_file():
            return ()
        records: list[HumanReviewRecord] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            records.append(HumanReviewRecord.model_validate(json.loads(line)))
        return tuple(records)

    def history_for(self, document_sha256: str) -> tuple[HumanReviewRecord, ...]:
        needle = document_sha256.casefold()
        return tuple(
            item
            for item in self.load_history()
            if item.document_sha256.casefold() == needle
        )

    def latest_for(self, document_sha256: str) -> HumanReviewRecord | None:
        history = self.history_for(document_sha256)
        return history[-1] if history else None

    def submit(
        self,
        record: HumanReviewRecord,
    ) -> HumanReviewRecord:
        self.append(record)
        return record


__all__ = [
    "HumanApprovalStatus",
    "HumanReviewError",
    "HumanReviewRecord",
    "HumanReviewStore",
    "MachineAcceptanceReference",
    "OPEN_RELEASE_FINDING_RENDER_UNAVAILABLE",
    "POLICY_ID",
    "POLICY_VERSION",
    "ReviewFindingDisposition",
    "approval_binds_to_hash",
    "create_human_review",
    "invalidate_approval_for_hash_change",
    "machine_acceptance_reference_from_report",
    "utc_now_iso",
    "verify_approval_for_document",
]
