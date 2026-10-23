"""Observable Style-RAG runtime statuses (non-blocking, facts-authoritative)."""

from __future__ import annotations

from typing import Any

from proposal_ai_agent.proposal_generation.style_retrieval import StyleRetrievalStatus
from proposal_ai_agent.template_architecture.models import ContentType

STYLE_RAG_USED = "STYLE_RAG_USED"
STYLE_RAG_SKIPPED_DISABLED = "STYLE_RAG_SKIPPED_DISABLED"
STYLE_RAG_SKIPPED_NO_CORPUS = "STYLE_RAG_SKIPPED_NO_CORPUS"
STYLE_RAG_SKIPPED_NO_APPROVED_MATCH = "STYLE_RAG_SKIPPED_NO_APPROVED_MATCH"
STYLE_RAG_SKIPPED_LOW_RELEVANCE = "STYLE_RAG_SKIPPED_LOW_RELEVANCE"
STYLE_RAG_SKIPPED_INCOMPATIBLE_SCOPE = "STYLE_RAG_SKIPPED_INCOMPATIBLE_SCOPE"

NON_BLOCKING_STYLE_RAG_STATUSES = frozenset(
    {
        STYLE_RAG_SKIPPED_DISABLED,
        STYLE_RAG_SKIPPED_NO_CORPUS,
        STYLE_RAG_SKIPPED_NO_APPROVED_MATCH,
        STYLE_RAG_SKIPPED_LOW_RELEVANCE,
        STYLE_RAG_SKIPPED_INCOMPATIBLE_SCOPE,
    }
)


def style_rag_runtime_status(
    *,
    enable_style_rag: bool,
    content_type: ContentType,
    style_retriever_present: bool,
    retrieval_status: str | None = None,
    style_reference_used: bool = False,
    diagnostic: str | None = None,
) -> str:
    """Map internal retrieval signals to the production runtime status contract."""

    if content_type is not ContentType.NARRATIVE:
        return STYLE_RAG_SKIPPED_INCOMPATIBLE_SCOPE
    if not enable_style_rag:
        return STYLE_RAG_SKIPPED_DISABLED
    if not style_retriever_present:
        return STYLE_RAG_SKIPPED_NO_CORPUS

    status = (retrieval_status or "").strip()
    if style_reference_used or status == StyleRetrievalStatus.STYLE_MATCHED.value:
        return STYLE_RAG_USED

    diag = (diagnostic or "").upper()
    if status == "STYLE_RAG_UNAVAILABLE" or diag.startswith("STYLE_RAG_UNAVAILABLE"):
        return STYLE_RAG_SKIPPED_NO_CORPUS
    if "FILTERED" in diag or status.endswith("_FILTERED"):
        return STYLE_RAG_SKIPPED_INCOMPATIBLE_SCOPE
    if status == StyleRetrievalStatus.NO_APPROVED_STYLE_MATCH.value:
        return STYLE_RAG_SKIPPED_NO_APPROVED_MATCH
    if "LOW_RELEVANCE" in diag:
        return STYLE_RAG_SKIPPED_LOW_RELEVANCE
    if not status or status in {"STYLE_NOT_APPLICABLE"}:
        return STYLE_RAG_SKIPPED_INCOMPATIBLE_SCOPE
    return STYLE_RAG_SKIPPED_NO_APPROVED_MATCH


def style_rag_status_from_bundle(
    *,
    enable_style_rag: bool,
    content_type: ContentType,
    style_retriever_present: bool,
    bundle: Any | None,
) -> str:
    if bundle is None:
        return style_rag_runtime_status(
            enable_style_rag=enable_style_rag,
            content_type=content_type,
            style_retriever_present=style_retriever_present,
        )
    return style_rag_runtime_status(
        enable_style_rag=enable_style_rag,
        content_type=content_type,
        style_retriever_present=style_retriever_present,
        retrieval_status=getattr(bundle, "retrieval_status", None),
        style_reference_used=bool(getattr(bundle, "style_reference_used", False)),
        diagnostic=getattr(bundle, "diagnostic", None),
    )


__all__ = [
    "NON_BLOCKING_STYLE_RAG_STATUSES",
    "STYLE_RAG_SKIPPED_DISABLED",
    "STYLE_RAG_SKIPPED_INCOMPATIBLE_SCOPE",
    "STYLE_RAG_SKIPPED_LOW_RELEVANCE",
    "STYLE_RAG_SKIPPED_NO_APPROVED_MATCH",
    "STYLE_RAG_SKIPPED_NO_CORPUS",
    "STYLE_RAG_USED",
    "style_rag_runtime_status",
    "style_rag_status_from_bundle",
]
