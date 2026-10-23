"""One domain authority for hash-bound document release eligibility."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .artifact_history import ArtifactHistoryStore
from .checkpoint import GenerationCheckpoint, GenerationJobStatus, SlotCheckpointStatus
from .docx_acceptance import (
    CurrentArtifactAcceptanceState,
    project_current_artifact_acceptance,
)
from .human_review import (
    HumanApprovalStatus,
    HumanReviewRecord,
    HumanReviewStore,
    ReviewFindingDisposition,
    verify_approval_for_document,
)
from .models import FrozenModel, TemplatePackage
from .package_lifecycle import LifecycleStatus, package_lifecycle_status
from .registry import TemplateRegistry


class ReleaseEligibility(FrozenModel):
    eligible: bool
    reasons: tuple[str, ...]
    document_sha256: str | None = None
    artifact_acceptance_state: str
    generation_complete: bool
    unresolved_hard_fail_findings: tuple[str, ...] = ()
    unresolved_review_findings: tuple[str, ...] = ()
    approval_record_id: str | None = None
    approval_valid: bool
    current_artifact_version: bool
    package_lifecycle_status: str

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


_RELEASE_DISPOSITIONS = frozenset(
    {ReviewFindingDisposition.ACCEPTED, ReviewFindingDisposition.NOTED}
)


def _latest_review(
    store: HumanReviewStore, document_sha256: str | None
) -> HumanReviewRecord | None:
    return store.latest_for(document_sha256) if document_sha256 else None


def evaluate_release_eligibility(
    *,
    registry: TemplateRegistry,
    package: TemplatePackage,
    checkpoint: GenerationCheckpoint,
    document_path: Path | str,
    acceptance_report_path: Path | str | None = None,
    human_review_store: HumanReviewStore | None = None,
    artifact_history_store: ArtifactHistoryStore | None = None,
    acceptance_evaluated_for_current_result: bool = True,
) -> ReleaseEligibility:
    """Derive release eligibility only from persisted domain evidence."""

    document = Path(document_path).resolve()
    acceptance = project_current_artifact_acceptance(
        document,
        acceptance_report_path=acceptance_report_path,
        evaluated_for_current_result=acceptance_evaluated_for_current_result,
    )
    required = {slot.slot_id for slot in package.slot_contracts if slot.required}
    generation_complete = (
        checkpoint.job_status is GenerationJobStatus.COMPLETED
        and all(
            slot_id in checkpoint.slots
            and checkpoint.slots[slot_id].status is SlotCheckpointStatus.VALIDATED
            for slot_id in required
        )
    )
    hard_fail_items: list[str] = []
    for state in checkpoint.slots.values():
        hard_fail_items.extend(state.hard_fail_findings)
        if state.severity_disposition == "HARD_FAIL" and not state.hard_fail_findings:
            hard_fail_items.append(f"{state.slot_id}:HARD_FAIL")
    hard_fail_findings = tuple(dict.fromkeys(hard_fail_items))
    review_findings = tuple(
        dict.fromkeys(
            finding
            for state in checkpoint.slots.values()
            for finding in state.review_findings
        )
    )
    review_store = human_review_store or HumanReviewStore(document.parent)
    approval = _latest_review(review_store, acceptance.document_sha256)
    approval_valid = bool(
        approval is not None
        and approval.approval_status is HumanApprovalStatus.APPROVED
        and approval.machine_acceptance_reference.acceptance_status == "PASS"
        and verify_approval_for_document(approval, document)
    )
    unresolved_review = tuple(review_findings)
    if approval_valid and approval is not None:
        unresolved_review = tuple(
            finding
            for finding in review_findings
            if approval.finding_dispositions.get(finding) not in _RELEASE_DISPOSITIONS
        )
    history = artifact_history_store or ArtifactHistoryStore.for_document(document)
    current_artifact = bool(
        acceptance.document_sha256
        and history.is_current(document, acceptance.document_sha256)
    )
    lifecycle = package_lifecycle_status(
        registry,
        package.manifest.identity.template_id,
        package.manifest.identity.template_version,
    )
    reasons: list[str] = []
    if not generation_complete:
        reasons.append("GENERATION_NOT_COMPLETE")
    if hard_fail_findings:
        reasons.append("UNRESOLVED_HARD_FAIL")
    if acceptance.state != CurrentArtifactAcceptanceState.ACCEPTED:
        reasons.append(f"CURRENT_ARTIFACT_NOT_ACCEPTED:{acceptance.state}")
    if not approval_valid:
        reasons.append("VALID_HASH_BOUND_HUMAN_APPROVAL_REQUIRED")
    if unresolved_review:
        reasons.append("REVIEW_FINDINGS_NOT_DISPOSITIONED")
    if not current_artifact:
        reasons.append("ARTIFACT_IS_NOT_CURRENT_RELEASE_VERSION")
    if lifecycle is not LifecycleStatus.ACTIVE:
        reasons.append(f"PACKAGE_NOT_ACTIVE:{lifecycle.value}")
    return ReleaseEligibility(
        eligible=not reasons,
        reasons=tuple(reasons),
        document_sha256=acceptance.document_sha256,
        artifact_acceptance_state=acceptance.state,
        generation_complete=generation_complete,
        unresolved_hard_fail_findings=hard_fail_findings,
        unresolved_review_findings=unresolved_review,
        approval_record_id=approval.record_id if approval is not None else None,
        approval_valid=approval_valid,
        current_artifact_version=current_artifact,
        package_lifecycle_status=lifecycle.value,
    )


__all__ = ["ReleaseEligibility", "evaluate_release_eligibility"]
