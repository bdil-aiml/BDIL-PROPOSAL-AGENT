"""Proposal analyze/create façade with ownership for new generations."""

from __future__ import annotations

import logging
from uuid import uuid4
from proposal_ai_agent.template_architecture.fingerprints import canonical_hash
from . import idempotency_service
from .ownership_service import require_job_access

logger = logging.getLogger(__name__)

from ..auth.users import UserRecord
from ..contracts import (
    ProposalAnalysis,
    ProposalAnalyzeRequest,
    ProposalCreateRequest,
    ProposalJob,
)
from .exceptions import ApplicationException, raise_app_error
from .job_service import JobService
from .ownership_service import create_owned_generation, mark_generation_failed
from .preflight_service import PreflightService
from .provider_factory import configured_provider_name


class ProposalService:
    def __init__(
        self,
        *,
        preflight_service: PreflightService | None = None,
        job_service: JobService | None = None,
    ) -> None:
        self.preflight = preflight_service or PreflightService()
        self.jobs = job_service or JobService(preflight_service=self.preflight)

    def analyze(self, request: ProposalAnalyzeRequest) -> ProposalAnalysis:
        return self.preflight.analyze(request)

    def create(self, request: ProposalCreateRequest, *, owner: UserRecord,
               idempotency_key: str | None = None) -> ProposalJob:
        if idempotency_key is None:
            return self._create_once(request, owner=owner)
        if owner is None or not owner.id:
            raise_app_error("UNAUTHENTICATED", message="Authentication required")
        reservation = idempotency_service.reserve(owner.id, idempotency_key,
            canonical_hash(request.model_dump(mode="json")))
        if not reservation.created:
            if reservation.state != "READY":
                raise_app_error("SERVICE_UNAVAILABLE",
                    message="This submission is pending or needs recovery review; reuse its key after resolution.")
            require_job_access(owner, reservation.job_id,
                filesystem_exists=self.jobs.filesystem_job_exists(reservation.job_id))
            return self.jobs.get(reservation.job_id)
        try:
            job = self._create_once(request, owner=owner, job_id=reservation.job_id)
        except Exception:
            try:
                idempotency_service.finish(owner.id, idempotency_key, reservation.job_id, "FAILED")
            except Exception:
                logger.exception("submission reservation needs reconciliation")
            raise
        idempotency_service.finish(owner.id, idempotency_key, reservation.job_id, "READY")
        return job

    def _create_once(
        self,
        request: ProposalCreateRequest,
        *,
        owner: UserRecord,
        job_id: str | None = None,
    ) -> ProposalJob:
        """Create an owned proposal+job, then launch the existing JobService.

        ``owner`` must come from the authenticated session — never from client input.
        """
        if owner is None or not owner.id:
            raise_app_error("UNAUTHENTICATED", message="Authentication required")

        analysis = self.preflight.analyze(
            ProposalAnalyzeRequest(
                template_id=request.template_id,
                template_version=request.template_version,
                project_brief=request.project_brief,
                supplemental_brief=request.supplemental_brief,
                structured_facts=request.structured_facts,
                table_intents=request.table_intents,
            )
        )
        if not analysis.can_generate:
            missing_labels = [item.label for item in analysis.missing]
            raise_app_error(
                "INPUT_INCOMPLETE",
                details={
                    "gate_2_status": analysis.gate_2_status,
                    "missing": missing_labels,
                    "missing_detail": [
                        item.model_dump(mode="json") for item in analysis.missing
                    ],
                },
            )

        job_id = job_id or uuid4().hex
        provider = configured_provider_name(provider_name=self.jobs.provider_name)
        create_owned_generation(
            user_id=owner.id,
            template_id=request.template_id,
            template_version=request.template_version,
            job_id=job_id,
            provider=provider,
            model=None,
            title=f"{analysis.display_name} {request.template_version}",
        )

        try:
            return self.jobs.create(request, job_id=job_id)
        except ApplicationException:
            mark_generation_failed(job_id, status="FAILED")
            raise
        except Exception:
            mark_generation_failed(job_id, status="FAILED")
            raise
