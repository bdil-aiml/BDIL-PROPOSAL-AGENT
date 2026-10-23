"""Controlled Style-RAG retrieval over the existing Qdrant proposal path.

Metadata eligibility is mandatory. Semantic ranking happens only inside an
approved eligibility tier. Filters are never relaxed into unrestricted search.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Protocol, Sequence

from proposal_ai_agent.ingestion.style_metadata import (
    GENERIC_STYLE_FAMILY,
    RETRIEVAL_POLICY_VERSION,
    RetrievalPurpose,
    StyleStatus,
)
from proposal_ai_agent.indexing import DocumentRole

from .prompt_composer import RetrievedReference
from .retrieval_query import ReferenceType, RetrievalStrategy, SectionRetrievalQuery


class StyleRetrievalStatus(str, Enum):
    STYLE_MATCHED = "STYLE_MATCHED"
    NO_APPROVED_STYLE_MATCH = "NO_APPROVED_STYLE_MATCH"


class StyleFallbackTier(str, Enum):
    """Family-scoped eligibility tiers (style_retrieval_v4).

    A→C prefer content_type match. D keeps ``template_family`` + ``semantic_role``
    but relaxes ``content_type`` so approved mixed/list exemplars remain reachable
    from narrative/paragraph authoring slots.

    Tier E may retrieve chunks explicitly tagged ``GENERIC`` only. Unrelated
    template families remain forbidden cross-family fallbacks.
    """

    TIER_A = "A"
    TIER_B = "B"
    TIER_C = "C"
    TIER_D = "D"
    TIER_E_GENERIC = "E_GENERIC"


@dataclass(frozen=True, slots=True)
class StyleRetrievalRequest:
    """Destination-aware style retrieval instruction (family-agnostic)."""

    query_text: str
    semantic_role: str
    content_type: str
    template_family: str | None = None
    section_title: str | None = None
    subsection_title: str | None = None
    max_results: int = 3
    section_id: str = "style"


@dataclass(frozen=True, slots=True)
class RetrievedStyleChunk:
    point_id: str
    logical_source_id: str
    source_version_id: str
    score: float | None
    semantic_role: str | None = None
    template_family: str | None = None
    section_title: str | None = None
    subsection_title: str | None = None
    content_type: str | None = None
    # Content is available for offline tests / prompt preflight only.
    # Production persistence should prefer identifiers in provenance.
    content: str = ""
    style_status: str | None = None


@dataclass(frozen=True, slots=True)
class StyleRetrievalProvenance:
    retrieval_policy_version: str
    retrieval_status: str
    style_reference_used: bool
    template_family: str | None
    semantic_role: str
    fallback_tier_used: str | None
    retrieved_chunks: tuple[dict[str, Any], ...] = ()
    index_identity: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class StyleRetrievalResult:
    status: StyleRetrievalStatus
    style_reference: tuple[RetrievedStyleChunk, ...] = ()
    style_reference_used: bool = False
    fallback_tier_used: str | None = None
    retrieval_policy_version: str = RETRIEVAL_POLICY_VERSION
    provenance: StyleRetrievalProvenance | None = None

    def facts_only(self) -> bool:
        return self.status is StyleRetrievalStatus.NO_APPROVED_STYLE_MATCH


class _StyleReferenceRetriever(Protocol):
    def retrieve(self, query: SectionRetrievalQuery) -> tuple[RetrievedReference, ...]: ...


def empty_style_result(
    *,
    template_family: str | None,
    semantic_role: str,
    index_identity: dict[str, Any] | None = None,
) -> StyleRetrievalResult:
    """Hard empty-result contract: continue generation with facts only."""
    provenance = StyleRetrievalProvenance(
        retrieval_policy_version=RETRIEVAL_POLICY_VERSION,
        retrieval_status=StyleRetrievalStatus.NO_APPROVED_STYLE_MATCH.value,
        style_reference_used=False,
        template_family=template_family,
        semantic_role=semantic_role,
        fallback_tier_used=None,
        retrieved_chunks=(),
        index_identity=index_identity,
    )
    return StyleRetrievalResult(
        status=StyleRetrievalStatus.NO_APPROVED_STYLE_MATCH,
        style_reference=(),
        style_reference_used=False,
        fallback_tier_used=None,
        provenance=provenance,
    )


def _mandatory_eligibility() -> dict[str, str]:
    return {
        "document_role": DocumentRole.REFERENCE_KNOWLEDGE.value,
        "style_status": StyleStatus.APPROVED_STYLE_REFERENCE.value,
        "retrieval_purpose": RetrievalPurpose.STYLE.value,
    }


def build_style_tier_filters(request: StyleRetrievalRequest) -> tuple[tuple[str, dict[str, str]], ...]:
    """Return ordered eligibility tiers A→D (family) then optional GENERIC E.

    If ``template_family`` is missing, return no tiers — caller must stop with
    ``NO_APPROVED_STYLE_MATCH``. Never drop family scoping into unrelated
    template families. Explicit ``GENERIC`` chunks may be shared only via Tier E.
    """
    family = (request.template_family or "").strip()
    if not family:
        return ()
    role_family = {
        **_mandatory_eligibility(),
        "template_family": family,
        "semantic_role": request.semantic_role,
    }
    with_type = {
        **role_family,
        "content_type": request.content_type,
    }
    tiers: list[tuple[str, dict[str, str]]] = []
    if request.section_title and request.subsection_title:
        tiers.append(
            (
                StyleFallbackTier.TIER_A.value,
                {
                    **with_type,
                    "section_title": request.section_title,
                    "subsection_title": request.subsection_title,
                },
            )
        )
    if request.section_title:
        tiers.append(
            (
                StyleFallbackTier.TIER_B.value,
                {
                    **with_type,
                    "section_title": request.section_title,
                },
            )
        )
    tiers.append((StyleFallbackTier.TIER_C.value, dict(with_type)))
    tiers.append((StyleFallbackTier.TIER_D.value, dict(role_family)))
    if family != GENERIC_STYLE_FAMILY:
        tiers.append(
            (
                StyleFallbackTier.TIER_E_GENERIC.value,
                {
                    **_mandatory_eligibility(),
                    "template_family": GENERIC_STYLE_FAMILY,
                    "semantic_role": request.semantic_role,
                },
            )
        )
    return tuple(tiers)


def _chunk_from_reference(reference: RetrievedReference) -> RetrievedStyleChunk:
    metadata = dict(reference.metadata or {})
    return RetrievedStyleChunk(
        point_id=str(
            metadata.get("point_id")
            or reference.reference_id
            or reference.chunk_id
            or ""
        ),
        logical_source_id=str(metadata.get("logical_source_id") or ""),
        source_version_id=str(
            metadata.get("source_version_id") or metadata.get("source_hash") or ""
        ),
        score=reference.score,
        semantic_role=(
            None if metadata.get("semantic_role") is None else str(metadata.get("semantic_role"))
        ),
        template_family=(
            None
            if metadata.get("template_family") is None
            else str(metadata.get("template_family"))
        ),
        section_title=(
            None if metadata.get("section_title") is None else str(metadata.get("section_title"))
        ),
        subsection_title=(
            None
            if metadata.get("subsection_title") is None
            else str(metadata.get("subsection_title"))
        ),
        content_type=(
            None if metadata.get("content_type") is None else str(metadata.get("content_type"))
        ),
        content=reference.content,
        style_status=metadata.get("style_status"),
    )


def _provenance(
    *,
    request: StyleRetrievalRequest,
    status: StyleRetrievalStatus,
    chunks: Sequence[RetrievedStyleChunk],
    tier: str | None,
    index_identity: dict[str, Any] | None = None,
) -> StyleRetrievalProvenance:
    return StyleRetrievalProvenance(
        retrieval_policy_version=RETRIEVAL_POLICY_VERSION,
        retrieval_status=status.value,
        style_reference_used=bool(chunks),
        template_family=request.template_family,
        semantic_role=request.semantic_role,
        fallback_tier_used=tier,
        retrieved_chunks=tuple(
            {
                "logical_source_id": item.logical_source_id,
                "source_version_id": item.source_version_id,
                "point_id": item.point_id,
                "score": item.score,
                "section_title": item.section_title,
                "subsection_title": item.subsection_title,
                "content_type": item.content_type,
            }
            for item in chunks
        ),
        index_identity=index_identity,
    )


class StyleRetriever:
    """Tiered style retrieval adapter over an existing proposal retriever."""

    def __init__(
        self,
        retriever: _StyleReferenceRetriever,
        *,
        rag_trace: Callable[[Mapping[str, Any]], None] | None = None,
        index_identity: Mapping[str, Any] | None = None,
    ) -> None:
        self._retriever = retriever
        self._rag_trace = rag_trace
        self._index_identity = None if index_identity is None else dict(index_identity)

    def retrieve(self, request: StyleRetrievalRequest) -> StyleRetrievalResult:
        if not isinstance(request, StyleRetrievalRequest):
            raise TypeError("request must be a StyleRetrievalRequest")
        if not request.semantic_role.strip() or not request.content_type.strip():
            result = empty_style_result(
                template_family=request.template_family,
                semantic_role=request.semantic_role,
                index_identity=self._index_identity,
            )
            self._emit_trace(request, result, retrieved=[])
            return result
        if not (request.template_family or "").strip():
            result = empty_style_result(
                template_family=request.template_family,
                semantic_role=request.semantic_role,
                index_identity=self._index_identity,
            )
            self._emit_trace(request, result, retrieved=[])
            return result

        for tier_name, filters in build_style_tier_filters(request):
            # Hard rule: never drop style_status / retrieval_purpose gates.
            # Family must remain the request family or explicit GENERIC share.
            if filters.get("style_status") != StyleStatus.APPROVED_STYLE_REFERENCE.value:
                raise AssertionError("style retrieval eligibility lost style_status gate")
            if filters.get("retrieval_purpose") != RetrievalPurpose.STYLE.value:
                raise AssertionError("style retrieval eligibility lost retrieval_purpose gate")
            tier_family = (filters.get("template_family") or "").strip()
            request_family = (request.template_family or "").strip()
            allowed_families = {request_family, GENERIC_STYLE_FAMILY}
            if tier_family not in allowed_families:
                raise AssertionError("style retrieval eligibility lost template_family gate")
            query = SectionRetrievalQuery(
                section_id=request.section_id,
                reference_type=ReferenceType.AUTHORING,
                query_text=request.query_text,
                metadata_filters=filters,
                max_results=request.max_results,
                retrieval_strategy=RetrievalStrategy.DENSE,
                rerank_enabled=False,
            )
            references = self._retriever.retrieve(query)
            references = tuple(r for r in references if
                r.metadata.get("style_status") == StyleStatus.APPROVED_STYLE_REFERENCE.value
                and r.metadata.get("template_family") == tier_family
                and r.metadata.get("semantic_role") == request.semantic_role
                and r.metadata.get("retrieval_purpose", "STYLE") == "STYLE")
            if not references:
                continue
            chunks = tuple(_chunk_from_reference(item) for item in references)
            status = StyleRetrievalStatus.STYLE_MATCHED
            result = StyleRetrievalResult(
                status=status,
                style_reference=chunks,
                style_reference_used=True,
                fallback_tier_used=tier_name,
                provenance=_provenance(
                    request=request,
                    status=status,
                    chunks=chunks,
                    tier=tier_name,
                    index_identity=self._index_identity,
                ),
            )
            self._emit_trace(
                request,
                result,
                retrieved=[
                    {
                        "point_id": chunk.point_id,
                        "rank": index + 1,
                        "score": None,
                        "template_family": chunk.template_family,
                    }
                    for index, chunk in enumerate(chunks)
                ],
            )
            return result

        result = empty_style_result(
            template_family=request.template_family,
            semantic_role=request.semantic_role,
            index_identity=self._index_identity,
        )
        self._emit_trace(request, result, retrieved=[])
        return result

    def _emit_trace(
        self,
        request: StyleRetrievalRequest,
        result: StyleRetrievalResult,
        *,
        retrieved: Sequence[Mapping[str, Any]],
    ) -> None:
        if self._rag_trace is None:
            return
        self._rag_trace(
            {
                "event": "STYLE_RAG_RETRIEVAL",
                "template_family": request.template_family,
                "semantic_role": request.semantic_role,
                "content_type": request.content_type,
                "query": request.query_text,
                "section_id": request.section_id,
                "status": result.status.value,
                "fallback_tier_used": result.fallback_tier_used,
                "empty_retrieval": not bool(result.style_reference),
                "retrieved_chunks": list(retrieved),
                "selected_style_guidance_ids": [
                    chunk.point_id for chunk in result.style_reference
                ],
                "index_identity": self._index_identity,
            }
        )


__all__ = [
    "RetrievedStyleChunk",
    "StyleFallbackTier",
    "StyleRetrievalProvenance",
    "StyleRetrievalRequest",
    "StyleRetrievalResult",
    "StyleRetrievalStatus",
    "StyleRetriever",
    "build_style_tier_filters",
    "empty_style_result",
]
