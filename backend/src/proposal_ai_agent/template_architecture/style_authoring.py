"""Production Style-RAG authoring adapter (provider-safe contract only).

Retrieves approved style references when a StyleRetriever is supplied, builds
``style_provider_contract_v1`` for prompts, and keeps raw corpus body local for
``STYLE_LEAK`` validation only. Missing style → facts-only (role STYLE_GUIDANCE).
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol

from proposal_ai_agent.ingestion.style_egress_policy import (
    STYLE_PROVIDER_CONTRACT_VERSION,
    build_provider_safe_style_contract,
    resolve_style_howto_role,
)
from proposal_ai_agent.ingestion.style_metadata import GENERIC_STYLE_FAMILY
from proposal_ai_agent.proposal_generation.style_retrieval import (
    StyleRetrievalRequest,
    StyleRetrievalResult,
    StyleRetrievalStatus,
    empty_style_result,
)

from .models import ContentType, FrozenModel, SlotContract
from .provenance import semantic_query_concept


class _StyleRetrieverPort(Protocol):
    def retrieve(self, request: StyleRetrievalRequest) -> StyleRetrievalResult: ...


class StyleAuthoringBundle(FrozenModel):
    """Resolved style context for one slot generation."""

    style_contract: dict[str, Any]
    style_reference_texts: tuple[str, ...] = ()
    style_reference_used: bool = False
    retrieval_status: str = StyleRetrievalStatus.NO_APPROVED_STYLE_MATCH.value
    fallback_tier_used: str | None = None
    template_family: str | None = None
    semantic_role: str | None = None
    # Observable ops diagnostic; never blocks generation. Facts-only on error/empty.
    diagnostic: str | None = None
    retrieval_provenance: dict[str, Any] | None = None


AUTHORING_FAMILY_BY_TEMPLATE_ID = {
    "project_pru": "project_pru",
    "technical_proposal": "technical_proposal",
    "shipping_policy_central": "shipping_policy_proposal",
    "shipping_policy_state": "shipping_policy_proposal",
    "company_proposal": "company_proposal",
}


def style_template_family(template_id: str) -> str:
    """Map production template_id onto Style-RAG template_family metadata."""
    identity = (template_id or "").strip()
    return AUTHORING_FAMILY_BY_TEMPLATE_ID.get(identity, identity)


def style_retrieval_content_type(slot: SlotContract) -> str:
    """Map slot content_type onto Style-RAG content_type filter values."""
    if slot.content_type is ContentType.TABLE:
        return "table"
    if slot.content_type is ContentType.SCALAR:
        return "paragraph"
    # Narrative authoring: prefer paragraph exemplars; Tier D may relax.
    return "paragraph"


def style_retrieval_semantic_role(slot: SlotContract) -> str:
    """Prefer howto-catalog role so retrieval matches approved corpus metadata."""
    mapped = resolve_style_howto_role(slot.semantic_role)
    return mapped or slot.semantic_role


def empty_style_authoring_bundle(
    *,
    template_family: str | None = None,
    semantic_role: str | None = None,
    retrieval_status: str | None = None,
    diagnostic: str | None = None,
    retrieval_provenance: dict[str, Any] | None = None,
) -> StyleAuthoringBundle:
    contract = build_provider_safe_style_contract(
        (),
        semantic_role=semantic_role,
        template_family=template_family,
        style_reference_used=False,
    )
    return StyleAuthoringBundle(
        style_contract=contract,
        style_reference_texts=(),
        style_reference_used=False,
        retrieval_status=(
            retrieval_status or StyleRetrievalStatus.NO_APPROVED_STYLE_MATCH.value
        ),
        fallback_tier_used=None,
        template_family=template_family,
        semantic_role=semantic_role,
        diagnostic=diagnostic,
        retrieval_provenance=retrieval_provenance,
    )


def resolve_style_authoring_bundle(
    *,
    slot: SlotContract,
    template_id: str,
    style_retriever: _StyleRetrieverPort | None,
    query_text: str | None = None,
    max_results: int = 3,
) -> StyleAuthoringBundle:
    """Retrieve approved style (optional) and build provider-safe authoring bundle.

    Never raises for empty/missing style — returns facts-only contract.
    Retrieval failures remain facts-only but record an observable diagnostic.
    """
    family = slot.authoring_family or style_template_family(template_id)
    role = style_retrieval_semantic_role(slot)
    if style_retriever is None or slot.content_type is not ContentType.NARRATIVE:
        return empty_style_authoring_bundle(
            template_family=family,
            semantic_role=role,
        )
    request = StyleRetrievalRequest(
        # Built from approved semantic metadata (howto-catalog role) only —
        # never from slot.display_name/slot_id, which are mechanical
        # projections of an internal identifier and must not enter a RAG
        # query as if they were a human-facing writing concept.
        query_text=query_text or f"{semantic_query_concept(semantic_role=role)} writing style",
        semantic_role=role,
        content_type=style_retrieval_content_type(slot),
        template_family=family,
        max_results=max_results,
        section_id=slot.slot_id,
    )
    try:
        result = style_retriever.retrieve(request)
    except Exception as error:
        # Style must never fail generation; fall back to facts-only with a diagnostic.
        return empty_style_authoring_bundle(
            template_family=family,
            semantic_role=role,
            retrieval_status="STYLE_RAG_UNAVAILABLE",
            diagnostic=f"STYLE_RAG_ERROR:{type(error).__name__}:{error}",
        )
    if result is None:
        result = empty_style_result(template_family=family, semantic_role=role)
    provenance = None if result.provenance is None else {
        "retrieval_policy_version": result.provenance.retrieval_policy_version,
        "retrieval_status": result.provenance.retrieval_status,
        "style_reference_used": result.provenance.style_reference_used,
        "template_family": result.provenance.template_family,
        "semantic_role": result.provenance.semantic_role,
        "fallback_tier_used": result.provenance.fallback_tier_used,
        "retrieved_chunks": list(result.provenance.retrieved_chunks),
        "index_identity": result.provenance.index_identity,
    }
    allowed_families = {family, GENERIC_STYLE_FAMILY}
    if any(
        chunk.style_status != "APPROVED_STYLE_REFERENCE"
        or chunk.template_family not in allowed_families
        or chunk.semantic_role != role
        for chunk in result.style_reference
    ):
        return empty_style_authoring_bundle(
            template_family=family,
            semantic_role=role,
            retrieval_provenance=provenance,
            diagnostic="STYLE_RAG_FILTERED:eligibility_or_family_mismatch",
        )
    contract = build_provider_safe_style_contract(
        result.style_reference,
        semantic_role=role,
        template_family=family,
        style_reference_used=result.style_reference_used,
    )
    # Local-only bodies for STYLE_LEAK — never put into provider prompts.
    local_texts = tuple(
        chunk.content.strip()
        for chunk in result.style_reference
        if (chunk.content or "").strip()
    )
    return StyleAuthoringBundle(
        style_contract=contract,
        style_reference_texts=local_texts,
        style_reference_used=bool(result.style_reference_used),
        retrieval_status=result.status.value,
        fallback_tier_used=result.fallback_tier_used,
        template_family=family,
        semantic_role=role,
        diagnostic=None,
        retrieval_provenance=provenance,
    )


__all__ = [
    "STYLE_PROVIDER_CONTRACT_VERSION",
    "StyleAuthoringBundle",
    "empty_style_authoring_bundle",
    "resolve_style_authoring_bundle",
    "style_retrieval_content_type",
    "style_retrieval_semantic_role",
    "style_template_family",
    "AUTHORING_FAMILY_BY_TEMPLATE_ID",
]
