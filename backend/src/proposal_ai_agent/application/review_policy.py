"""Human-review / release policy helpers (no JobService import)."""

from __future__ import annotations

import os
from typing import Any, Mapping

from .contracts import ProposalJobStatus

# Stamped on every new application job. COMPLETED must never unlock download
# for jobs that carry this marker — only RELEASED does.
REVIEW_LIFECYCLE_V1 = "human_review_v1"


def application_style_rag_enabled() -> bool:
    raw = os.environ.get("APPLICATION_ENABLE_STYLE_RAG", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def application_prompt_cache_enabled() -> bool:
    raw = os.environ.get("APPLICATION_ENABLE_PROMPT_CACHE", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def final_download_allowed(
    status: ProposalJobStatus | str,
    *,
    meta: Mapping[str, Any] | None = None,
) -> bool:
    """Final DOCX download gate.

    New jobs (``review_lifecycle=human_review_v1``) unlock **only** on RELEASED.
    Legacy jobs without that marker may still download when status is COMPLETED.
    """
    # A released status cannot override a persisted certification authority hold.
    if isinstance(meta, Mapping) and (
        "qa_classification" in meta or "qa_release_hold" in meta
    ):
        return False
    value = status.value if isinstance(status, ProposalJobStatus) else str(status)
    lifecycle = None
    if isinstance(meta, Mapping):
        lifecycle = meta.get("review_lifecycle")
    if lifecycle == REVIEW_LIFECYCLE_V1 or value != ProposalJobStatus.COMPLETED.value:
        return value == ProposalJobStatus.RELEASED.value
    # Genuinely historical jobs only: no review_lifecycle stamp + COMPLETED.
    return value == ProposalJobStatus.COMPLETED.value


__all__ = [
    "REVIEW_LIFECYCLE_V1",
    "application_prompt_cache_enabled",
    "application_style_rag_enabled",
    "final_download_allowed",
]
