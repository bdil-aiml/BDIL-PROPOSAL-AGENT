"""JSON API: proposal analyze, create, status, artifact (ownership-aware)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from proposal_ai_agent.api.deps import (
    get_artifact_service,
    get_job_service,
    get_proposal_service,
)
from proposal_ai_agent.application.auth.service import get_current_user
from proposal_ai_agent.application.contracts import (
    ArtifactResult,
    ProposalAnalysis,
    ProposalAnalyzeRequest,
    ProposalCreateRequest,
    ProposalJob,
)
from proposal_ai_agent.application.services.artifact_service import ArtifactService
from proposal_ai_agent.application.services.audit_service import record_audit_event
from proposal_ai_agent.application.services.job_service import JobService
from proposal_ai_agent.application.services.ownership_service import require_job_access
from proposal_ai_agent.application.services.proposal_service import ProposalService

router = APIRouter(prefix="/api/proposals", tags=["proposals"])


def _current_user(request: Request):
    user = get_current_user(request)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHENTICATED", "message": "Authentication required"},
        )
    return user


@router.post("/analyze", response_model=ProposalAnalysis)
def analyze_proposal(
    request: ProposalAnalyzeRequest,
    http_request: Request,
    service: ProposalService = Depends(get_proposal_service),
) -> ProposalAnalysis:
    _current_user(http_request)
    analysis = service.analyze(request)
    return analysis.model_copy(update={"prepared_facts": {}})


@router.post("", response_model=ProposalJob)
def create_proposal(
    body: ProposalCreateRequest,
    http_request: Request,
    service: ProposalService = Depends(get_proposal_service),
) -> ProposalJob:
    user = _current_user(http_request)
    key = http_request.headers.get("Idempotency-Key")
    if key is None:
        return service.create(body, owner=user)
    return service.create(body, owner=user, idempotency_key=key)


@router.get("/{job_id}", response_model=ProposalJob)
def get_proposal_job(
    job_id: str,
    http_request: Request,
    service: JobService = Depends(get_job_service),
) -> ProposalJob:
    user = _current_user(http_request)
    require_job_access(
        user,
        job_id,
        filesystem_exists=service.filesystem_job_exists(job_id),
    )
    return service.get(job_id)


@router.get("/{job_id}/artifact")
def download_artifact(
    job_id: str,
    http_request: Request,
    jobs: JobService = Depends(get_job_service),
    artifacts: ArtifactService = Depends(get_artifact_service),
):
    user = _current_user(http_request)
    require_job_access(
        user,
        job_id,
        filesystem_exists=jobs.filesystem_job_exists(job_id),
    )
    described: ArtifactResult = artifacts.describe(job_id)
    path = artifacts.path_for_download(job_id)
    record_audit_event(
        action="ARTIFACT_DOWNLOADED",
        actor_user_id=user.id,
        entity_type="artifact",
        entity_id=job_id,
        metadata={"filename": described.filename},
    )
    return FileResponse(
        path=path,
        filename=described.filename or path.name,
        media_type=described.content_type,
    )


class _AppBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RewriteInstruction(_AppBody):
    instruction: str = Field(min_length=1, max_length=4_000)


class RejectDocument(_AppBody):
    reason: str = Field(default="", max_length=4_000)


class ManualSlotText(_AppBody):
    text: str = Field(min_length=1, max_length=8_000)
    expected_content_hash: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


class FactCorrection(_AppBody):
    fact_path: str = Field(min_length=1, max_length=200)
    new_value: str = Field(min_length=1, max_length=8_000)


class RevisionRollback(_AppBody):
    expected_document_sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


def _review():
    from proposal_ai_agent.application.services.proposal_human_review_service import (
        ProposalHumanReviewService,
    )

    return ProposalHumanReviewService()


@router.get("/{job_id}/review")
def get_human_review(job_id: str, http_request: Request, jobs: JobService = Depends(get_job_service)):
    user = _current_user(http_request)
    require_job_access(user, job_id, filesystem_exists=jobs.filesystem_job_exists(job_id))
    return _review().build_workspace(job_id, reviewer=user.email or user.id)


@router.post("/{job_id}/review/slots/{slot_id}/approve")
def approve_review_slot(
    job_id: str, slot_id: str, http_request: Request, jobs: JobService = Depends(get_job_service)
):
    user = _current_user(http_request)
    require_job_access(user, job_id, filesystem_exists=jobs.filesystem_job_exists(job_id))
    return _review().approve_slot(job_id, slot_id, reviewer=user.email or user.id)


@router.post("/{job_id}/review/slots/{slot_id}/rewrite")
def rewrite_review_slot(
    job_id: str,
    slot_id: str,
    body: RewriteInstruction,
    http_request: Request,
    jobs: JobService = Depends(get_job_service),
):
    user = _current_user(http_request)
    require_job_access(user, job_id, filesystem_exists=jobs.filesystem_job_exists(job_id))
    return _review().request_rewrite(
        job_id, slot_id, instruction=body.instruction, reviewer=user.email or user.id
    )


@router.post("/{job_id}/review/approve-document")
def approve_reviewed_document(
    job_id: str, http_request: Request, jobs: JobService = Depends(get_job_service)
):
    user = _current_user(http_request)
    require_job_access(user, job_id, filesystem_exists=jobs.filesystem_job_exists(job_id))
    return _review().approve_document(job_id, reviewer=user.email or user.id)


@router.post("/{job_id}/review/reject-document")
def reject_reviewed_document(
    job_id: str,
    body: RejectDocument,
    http_request: Request,
    jobs: JobService = Depends(get_job_service),
):
    user = _current_user(http_request)
    require_job_access(user, job_id, filesystem_exists=jobs.filesystem_job_exists(job_id))
    return _review().reject_document(
        job_id, reviewer=user.email or user.id, reason=body.reason or None
    )


@router.get("/{job_id}/review/preview")
def preview_reviewed_document(
    job_id: str, http_request: Request, jobs: JobService = Depends(get_job_service)
):
    user = _current_user(http_request)
    require_job_access(user, job_id, filesystem_exists=jobs.filesystem_job_exists(job_id))
    return _review().document_preview(job_id)


@router.get("/{job_id}/review/revisions")
def list_reviewed_revisions(
    job_id: str, http_request: Request, jobs: JobService = Depends(get_job_service)
):
    user = _current_user(http_request)
    require_job_access(user, job_id, filesystem_exists=jobs.filesystem_job_exists(job_id))
    return _review().list_revisions(job_id)


@router.post("/{job_id}/review/revisions/{revision_id}/rollback")
def rollback_reviewed_revision(
    job_id: str,
    revision_id: str,
    body: RevisionRollback,
    http_request: Request,
    jobs: JobService = Depends(get_job_service),
):
    user = _current_user(http_request)
    require_job_access(user, job_id, filesystem_exists=jobs.filesystem_job_exists(job_id))
    return _review().rollback_released_revision(
        job_id,
        revision_id,
        expected_document_sha256=body.expected_document_sha256,
        reviewer=user.email or user.id,
    )


@router.post("/{job_id}/review/slots/{slot_id}/manual-edit")
def manual_edit_review_slot(
    job_id: str,
    slot_id: str,
    body: ManualSlotText,
    http_request: Request,
    jobs: JobService = Depends(get_job_service),
):
    user = _current_user(http_request)
    require_job_access(user, job_id, filesystem_exists=jobs.filesystem_job_exists(job_id))
    return _review().apply_manual_slot_text(
        job_id,
        slot_id,
        text=body.text,
        expected_content_hash=body.expected_content_hash,
        reviewer=user.email or user.id,
    )


@router.post("/{job_id}/review/slots/{slot_id}/correct-fact")
def correct_review_fact(
    job_id: str,
    slot_id: str,
    body: FactCorrection,
    http_request: Request,
    jobs: JobService = Depends(get_job_service),
):
    user = _current_user(http_request)
    require_job_access(user, job_id, filesystem_exists=jobs.filesystem_job_exists(job_id))
    return _review().correct_source_fact(
        job_id,
        fact_path=body.fact_path,
        new_value=body.new_value,
        reviewer=user.email or user.id,
        affected_slot_ids=(slot_id,),
    )
