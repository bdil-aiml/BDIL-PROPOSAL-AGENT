"""Pure transformation from enriched chunks and vectors to index points."""

from __future__ import annotations

from typing import Iterable, List, Sequence, Tuple

from proposal_ai_agent.ingestion.metadata import EnrichedChunkPayload

from .models import IndexPoint


class IndexBuilder:
    """Build database-neutral points without IDs, hashing, or I/O."""

    def __init__(self, vector_dimensions: int) -> None:
        if vector_dimensions <= 0:
            raise ValueError("vector_dimensions must be positive")
        self._vector_dimensions = vector_dimensions

    def build(self, payload: EnrichedChunkPayload, vector: Sequence[float]) -> IndexPoint:
        """Map one payload and its validated-size vector to an index point."""
        if len(vector) != self._vector_dimensions:
            raise ValueError(
                f"Expected {self._vector_dimensions} dimensions, received {len(vector)}"
            )
        point_payload = payload.model_dump(mode="json")
        point_payload.update(
            {
                "document_id": payload.document.document_id,
                "document_type": payload.document.document_type,
                "section_path": list(payload.section.section_path),
                "section_id": payload.section.section_id,
                "section_title": payload.section.heading,
                "parent_section_id": payload.section.parent_section_id,
                "element_type": payload.chunk.element_type,
                "language": payload.document.language,
                "document_role": payload.document_role,
            }
        )
        if payload.style is not None:
            style = payload.style
            point_payload.update(
                {
                    "logical_source_id": style.logical_source_id,
                    "source_version_id": style.source_version_id,
                    "source_doc": style.source_doc,
                    "source_type": style.source_type,
                    "template_family": style.template_family,
                    "template_semantic_identity": style.template_semantic_identity,
                    "subsection_title": style.subsection_title,
                    "heading_level": style.heading_level,
                    "semantic_role": style.semantic_role,
                    "content_type": style.content_type,
                    "style_status": style.style_status,
                    "retrieval_purpose": style.retrieval_purpose,
                    "chunker_version": style.chunker_version,
                    "retrieval_policy_version": style.retrieval_policy_version,
                    "point_id": payload.point_uuid,
                    "source_hash": style.source_version_id,
                }
            )
            if style.section_title:
                point_payload["section_title"] = style.section_title
        return IndexPoint(
            id=payload.point_uuid,
            vector=[float(value) for value in vector],
            payload=point_payload,
        )

    def build_batch(
        self, items: Iterable[Tuple[EnrichedChunkPayload, Sequence[float]]]
    ) -> List[IndexPoint]:
        """Build points in input order without side effects."""
        return [self.build(payload, vector) for payload, vector in items]
