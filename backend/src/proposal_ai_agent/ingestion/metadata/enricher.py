"""Pure enrichment functions for converting Phase 1 chunks into frozen payloads."""

from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from typing import Any, Iterable, Mapping, Optional, Union
from uuid import UUID

from ..chunk_models import Chunk
from ..style_metadata import (
    CHUNKER_VERSION,
    RETRIEVAL_POLICY_VERSION,
    RetrievalPurpose,
    StyleStatus,
    compute_point_id,
    compute_stable_chunk_id,
    map_element_to_style_content_type,
    resolve_style_heading_fields,
)
from .schemas import (
    ChunkMetadataPayload,
    DocumentMetadataPayload,
    EnrichedChunkPayload,
    LocationMetadataPayload,
    SectionMetadataPayload,
    StyleMetadataPayload,
)

METADATA_PIPELINE_VERSION = "2.2"


def normalize_text(text: str) -> str:
    """Trim and collapse whitespace without changing the order of text content."""
    return " ".join(text.split())


def compute_content_hash(text: str) -> str:
    """Return the SHA-256 hash of normalized text."""
    return sha256(normalize_text(text).encode("utf-8")).hexdigest()


def compute_chunk_id(
    document_id: Union[UUID, str],
    section_id: Optional[Union[UUID, str]],
    chunk_index: int,
    normalized_text: str,
) -> str:
    """Return the deterministic SHA-256 identifier for an enriched chunk.

    Text is normalized here so direct callers and ``enrich_chunk`` share the
    same identifier contract. Prefer ``compute_stable_chunk_id`` when Style-RAG
    logical source identity is available.
    """
    section_value = "" if section_id is None else str(section_id)
    identifier_input = (
        f"{document_id}{section_value}{chunk_index}{normalize_text(normalized_text)}"
    )
    return sha256(identifier_input.encode("utf-8")).hexdigest()


def build_embedding_text(chunk: Chunk) -> str:
    """Add concise structural context without modifying canonical chunk text."""
    context: list[str] = []
    if chunk.document_title and chunk.document_title.strip():
        context.append(f"Document: {chunk.document_title.strip()}")
    section_path = tuple(item.strip() for item in chunk.section_path if item and item.strip())
    if section_path:
        context.append(f"Section Path: {' > '.join(section_path)}")
    if chunk.element_type and chunk.element_type.strip():
        context.append(f"Element Type: {chunk.element_type.strip()}")

    body = chunk.text
    rendered_path = "\n".join(chunk.section_path)
    if rendered_path and body.startswith(f"{rendered_path}\n\n"):
        body = body[len(rendered_path) + 2 :]
    context_text = "\n".join(context)
    return f"{context_text}\n\n{body}" if context else body


def _resolve_style_metadata(
    chunk: Chunk,
    *,
    content_hash: str,
    style_metadata: Mapping[str, Any],
) -> tuple[StyleMetadataPayload, str]:
    logical_source_id = str(style_metadata.get("logical_source_id") or "").strip()
    source_version_id = str(style_metadata.get("source_version_id") or "").strip()
    if not logical_source_id or not source_version_id:
        raise ValueError("style_metadata requires logical_source_id and source_version_id")

    section_path = tuple(chunk.section_path)
    section_title, subsection_title = resolve_style_heading_fields(
        section_path,
        section_title_hint=str(style_metadata.get("section_title") or "").strip() or None,
        subsection_title_hint=(
            None
            if style_metadata.get("subsection_title") in (None, "")
            else str(style_metadata.get("subsection_title"))
        ),
    )
    authoring = chunk.authoring_length_metadata or {}
    semantic_role = str(
        style_metadata.get("semantic_role")
        or authoring.get("section_semantic_role")
        or (section_title or "").casefold()
        or "unspecified"
    ).strip()
    content_type = str(
        style_metadata.get("content_type")
        or map_element_to_style_content_type(chunk.element_type)
    )
    style_status = str(
        style_metadata.get("style_status") or StyleStatus.DRAFT_STYLE_REFERENCE.value
    )
    retrieval_purpose = str(
        style_metadata.get("retrieval_purpose") or RetrievalPurpose.STYLE.value
    )
    heading_level = style_metadata.get("heading_level")
    if heading_level is None:
        heading_level = authoring.get("heading_level")
    point_id = str(
        style_metadata.get("point_id")
        or compute_point_id(
            logical_source_id=logical_source_id,
            source_version_id=source_version_id,
            chunk_index=chunk.chunk_index,
            section_path=section_path,
            content_hash=content_hash,
        )
    )
    return (
        StyleMetadataPayload(
            logical_source_id=logical_source_id,
            source_version_id=source_version_id,
            source_doc=str(style_metadata.get("source_doc") or chunk.source_file or ""),
            source_type=(
                None
                if style_metadata.get("source_type") is None
                else str(style_metadata.get("source_type"))
            ),
            template_family=(
                None
                if style_metadata.get("template_family") is None
                else str(style_metadata.get("template_family"))
            ),
            template_semantic_identity=(
                None
                if style_metadata.get("template_semantic_identity") is None
                else str(style_metadata.get("template_semantic_identity"))
            ),
            section_title=section_title,
            subsection_title=subsection_title,
            heading_level=None if heading_level is None else int(heading_level),
            semantic_role=semantic_role,
            content_type=content_type,
            style_status=style_status,
            retrieval_purpose=retrieval_purpose,
            chunker_version=str(style_metadata.get("chunker_version") or CHUNKER_VERSION),
            retrieval_policy_version=str(
                style_metadata.get("retrieval_policy_version") or RETRIEVAL_POLICY_VERSION
            ),
        ),
        point_id,
    )


def enrich_chunk(
    chunk: Chunk,
    processing_timestamp: datetime,
    pipeline_version: str = METADATA_PIPELINE_VERSION,
    document_role: str | None = None,
    style_metadata: Mapping[str, Any] | None = None,
) -> EnrichedChunkPayload:
    """Create an immutable, serializable payload from one Phase 1 chunk.

    The caller provides the timestamp, keeping enrichment deterministic except
    for that explicit provenance value. The timestamp is never used in a hash.
    When ``style_metadata`` supplies logical/source version identity, chunk and
    point identifiers become deterministic across re-parses of the same version.
    """
    normalized_text = normalize_text(chunk.text)
    content_hash = compute_content_hash(chunk.text)
    resolved_style = None
    point_uuid = str(chunk.chunk_id)
    if style_metadata:
        style_payload, point_uuid = _resolve_style_metadata(
            chunk, content_hash=content_hash, style_metadata=style_metadata
        )
        resolved_style = style_payload
        chunk_id = compute_stable_chunk_id(
            logical_source_id=str(style_payload.logical_source_id),
            source_version_id=str(style_payload.source_version_id),
            chunk_index=chunk.chunk_index,
            section_path=tuple(chunk.section_path),
            normalized_text=normalized_text,
        )
    else:
        chunk_id = compute_chunk_id(
            chunk.document_id,
            chunk.section_id,
            chunk.chunk_index,
            normalized_text,
        )
    return EnrichedChunkPayload(
        schema_version=chunk.schema_version,
        pipeline_version=pipeline_version,
        processing_timestamp=processing_timestamp,
        content_hash=content_hash,
        chunk_id=chunk_id,
        point_uuid=point_uuid,
        document_role=document_role,
        authoring_length_metadata=(
            chunk.authoring_length_metadata
            if document_role == "REFERENCE_KNOWLEDGE"
            else None
        ),
        style=resolved_style,
        document=DocumentMetadataPayload(
            document_id=str(chunk.document_id),
            document_type=chunk.document_type,
            language=chunk.language,
            source_file=chunk.source_file,
            source_path=chunk.source_path,
            document_title=chunk.document_title,
        ),
        section=SectionMetadataPayload(
            section_id=str(chunk.section_id) if chunk.section_id is not None else None,
            section_path=tuple(chunk.section_path),
            heading=chunk.heading,
            parent_section_id=str(chunk.parent_section_id) if chunk.parent_section_id is not None else None,
        ),
        chunk=ChunkMetadataPayload(
            chunk_index=chunk.chunk_index,
            token_count=chunk.token_count,
            total_chunks=chunk.total_chunks,
            is_first_chunk=chunk.is_first_chunk,
            is_last_chunk=chunk.is_last_chunk,
            section_chunk_index=chunk.section_chunk_index,
            total_chunks_in_section=chunk.total_chunks_in_section,
            parser_version=chunk.parser_version,
            element_type=chunk.element_type,
        ),
        location=LocationMetadataPayload(
            order_start=chunk.order_start,
            order_end=chunk.order_end,
            char_start=chunk.char_start,
            char_end=chunk.char_end,
        ),
        original_text=chunk.text,
        embedding_text=build_embedding_text(chunk),
    )


def enrich_chunks(
    chunks: Iterable[Chunk],
    processing_timestamp: datetime,
    pipeline_version: str = METADATA_PIPELINE_VERSION,
    document_role: str | None = None,
    style_metadata: Mapping[str, Any] | None = None,
) -> tuple[EnrichedChunkPayload, ...]:
    """Enrich chunks in input order without mutating the input collection."""
    return tuple(
        enrich_chunk(
            chunk,
            processing_timestamp,
            pipeline_version,
            document_role,
            style_metadata=style_metadata,
        )
        for chunk in chunks
    )


__all__ = [
    "METADATA_PIPELINE_VERSION",
    "compute_chunk_id",
    "compute_content_hash",
    "build_embedding_text",
    "enrich_chunk",
    "enrich_chunks",
    "normalize_text",
]
