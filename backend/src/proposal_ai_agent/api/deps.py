"""FastAPI dependency wiring for the application layer."""

from __future__ import annotations

from functools import lru_cache

from proposal_ai_agent.application.services import (
    ArtifactService,
    JobService,
    PreflightService,
    ProposalService,
    TemplateService,
)


@lru_cache(maxsize=1)
def get_template_service() -> TemplateService:
    return TemplateService()


@lru_cache(maxsize=1)
def get_preflight_service() -> PreflightService:
    return PreflightService(get_template_service())


@lru_cache(maxsize=1)
def get_job_service() -> JobService:
    return JobService(
        template_service=get_template_service(),
        preflight_service=get_preflight_service(),
    )


@lru_cache(maxsize=1)
def get_proposal_service() -> ProposalService:
    return ProposalService(
        preflight_service=get_preflight_service(),
        job_service=get_job_service(),
    )


@lru_cache(maxsize=1)
def get_artifact_service() -> ArtifactService:
    return ArtifactService(get_job_service())
