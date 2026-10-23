"""Artifact download adapter over application job storage."""

from __future__ import annotations

from pathlib import Path

from ..contracts import ArtifactResult
from .job_service import JobService


class ArtifactService:
    def __init__(self, job_service: JobService | None = None) -> None:
        self.jobs = job_service or JobService()

    def describe(self, job_id: str) -> ArtifactResult:
        job = self.jobs.get(job_id)
        filename = None
        if job.artifact_available:
            path = self.jobs.artifact_path(job_id)
            filename = path.name
        return ArtifactResult(
            job_id=job_id,
            available=job.artifact_available,
            filename=filename,
        )

    def path_for_download(self, job_id: str) -> Path:
        return self.jobs.artifact_path(job_id)
