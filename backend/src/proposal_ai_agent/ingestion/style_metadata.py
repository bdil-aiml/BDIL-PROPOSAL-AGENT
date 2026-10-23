"""Controlled Style-RAG identity, approval, and payload metadata helpers.

These helpers upgrade the existing ingestion/indexing path in place. They do
not authorize factual claims — only writing-style retrieval eligibility.
"""

from __future__ import annotations

from enum import Enum
from hashlib import sha256
from pathlib import Path
from typing import Mapping
from uuid import UUID, uuid5

STYLE_IDENTITY_NAMESPACE = UUID("6b1d8f2a-4c7e-4f91-9a3b-2e5d8c1f0a47")
# style_retrieval_v4: family-scoped tiers A→D, then explicit GENERIC shared tier E.
# D relaxes content_type only. Unrelated template families remain forbidden.
RETRIEVAL_POLICY_VERSION = "style_retrieval_v4"
CHUNKER_VERSION = "1.0"
PARSER_VERSION_STYLE = "1.1"
GENERIC_STYLE_FAMILY = "GENERIC"


class StyleStatus(str, Enum):
    """Single approval authority for style-reference points."""

    DRAFT_STYLE_REFERENCE = "DRAFT_STYLE_REFERENCE"
    APPROVED_STYLE_REFERENCE = "APPROVED_STYLE_REFERENCE"


class RetrievalPurpose(str, Enum):
    """Why a stored chunk may be retrieved."""

    STYLE = "STYLE"


class StyleContentType(str, Enum):
    """Controlled content-type values used by Style-RAG filters."""

    PARAGRAPH = "paragraph"
    TABLE = "table"
    LIST = "list"
    MIXED = "mixed"


def normalize_logical_source_key(relative_path: str) -> str:
    """Normalize a repository-relative source key without using basename alone."""
    cleaned = relative_path.replace("\\", "/").strip().lstrip("/")
    return "/".join(part for part in cleaned.split("/") if part and part != ".")


def compute_logical_source_id(relative_path: str) -> str:
    """Stable source identity across revisions of the same logical document."""
    key = normalize_logical_source_key(relative_path)
    return sha256(f"logical_source:{key}".encode("utf-8")).hexdigest()


def compute_source_version_id(file_bytes_or_fingerprint: str | bytes) -> str:
    """Immutable version identity for one exact source byte snapshot."""
    if isinstance(file_bytes_or_fingerprint, bytes):
        return sha256(file_bytes_or_fingerprint).hexdigest()
    fingerprint = file_bytes_or_fingerprint.strip().lower()
    if len(fingerprint) == 64 and all(ch in "0123456789abcdef" for ch in fingerprint):
        return fingerprint
    return sha256(fingerprint.encode("utf-8")).hexdigest()


def compute_point_id(
    *,
    logical_source_id: str,
    source_version_id: str,
    chunk_index: int,
    section_path: tuple[str, ...] | list[str],
    content_hash: str,
) -> str:
    """Deterministic Qdrant-compatible UUID for one style chunk version."""
    path_key = " > ".join(item.strip() for item in section_path if item and item.strip())
    material = (
        f"bdil-style-point:{logical_source_id}:{source_version_id}:"
        f"{chunk_index}:{path_key}:{content_hash}"
    )
    return str(uuid5(STYLE_IDENTITY_NAMESPACE, material))


def compute_stable_chunk_id(
    *,
    logical_source_id: str,
    source_version_id: str,
    chunk_index: int,
    section_path: tuple[str, ...] | list[str],
    normalized_text: str,
) -> str:
    """Deterministic logical chunk id independent of parse-time UUID4s."""
    path_key = " > ".join(item.strip() for item in section_path if item and item.strip())
    material = (
        f"{logical_source_id}|{source_version_id}|{chunk_index}|{path_key}|{normalized_text}"
    )
    return sha256(material.encode("utf-8")).hexdigest()


def resolve_style_heading_fields(
    section_path: tuple[str, ...] | list[str] | None,
    *,
    section_title_hint: str | None = None,
    subsection_title_hint: str | None = None,
) -> tuple[str | None, str | None]:
    """Derive parent/leaf heading fields for Style-RAG filters.

    ``section_title`` = path root (or sole heading).
    ``subsection_title`` = path leaf when path depth > 1; otherwise None.
    Hints are used only when path is empty.
    """
    path = tuple(
        " ".join(str(part).replace("\n", " ").split())
        for part in (section_path or ())
        if str(part).strip()
    )
    if len(path) > 1:
        return path[0], path[-1]
    if len(path) == 1:
        return path[0], None
    title = (section_title_hint or "").strip() or None
    sub = (subsection_title_hint or "").strip() or None
    if title and sub and title == sub:
        return title, None
    return title, sub


def map_element_to_style_content_type(element_type: str | None) -> str:
    value = (element_type or "mixed").strip().casefold()
    if value in {item.value for item in StyleContentType}:
        return value
    return StyleContentType.MIXED.value


def relative_reference_path(source_path: Path, reference_root: Path) -> str:
    """Return the authorized relative path used for logical source identity."""
    resolved = Path(source_path).resolve()
    root = Path(reference_root).resolve()
    try:
        return normalize_logical_source_key(str(resolved.relative_to(root)))
    except ValueError:
        return normalize_logical_source_key(resolved.as_posix())


def style_payload_fields(
    *,
    logical_source_id: str,
    source_version_id: str,
    source_doc: str,
    source_type: str | None,
    template_family: str | None,
    template_semantic_identity: str | None,
    section_title: str,
    subsection_title: str | None,
    heading_level: int | None,
    semantic_role: str,
    content_type: str,
    style_status: StyleStatus | str = StyleStatus.DRAFT_STYLE_REFERENCE,
    retrieval_purpose: RetrievalPurpose | str = RetrievalPurpose.STYLE,
    chunk_index: int,
    point_id: str,
    source_hash: str,
    parser_version: str | None,
    chunker_version: str = CHUNKER_VERSION,
) -> dict[str, str | int | None]:
    """Build first-class Style-RAG payload fields (filterable scalars)."""
    status = (
        style_status.value if isinstance(style_status, StyleStatus) else str(style_status)
    )
    purpose = (
        retrieval_purpose.value
        if isinstance(retrieval_purpose, RetrievalPurpose)
        else str(retrieval_purpose)
    )
    return {
        "logical_source_id": logical_source_id,
        "source_version_id": source_version_id,
        "source_doc": source_doc,
        "source_type": source_type,
        "template_family": template_family,
        "template_semantic_identity": template_semantic_identity,
        "section_title": section_title,
        "subsection_title": subsection_title,
        "heading_level": heading_level,
        "semantic_role": semantic_role,
        "content_type": content_type,
        "style_status": status,
        "retrieval_purpose": purpose,
        "chunk_index": chunk_index,
        "point_id": point_id,
        "source_hash": source_hash,
        "parser_version": parser_version,
        "chunker_version": chunker_version,
        "retrieval_policy_version": RETRIEVAL_POLICY_VERSION,
    }


def is_production_style_eligible(payload: Mapping[str, object]) -> bool:
    """DRAFT points are never production-retrievable."""
    return (
        payload.get("style_status") == StyleStatus.APPROVED_STYLE_REFERENCE.value
        and payload.get("retrieval_purpose") == RetrievalPurpose.STYLE.value
    )


def mark_style_approved(payload: Mapping[str, object]) -> dict[str, object]:
    """Return a copy with the single approved style authority set."""
    updated = dict(payload)
    updated["style_status"] = StyleStatus.APPROVED_STYLE_REFERENCE.value
    updated["retrieval_purpose"] = RetrievalPurpose.STYLE.value
    return updated


__all__ = [
    "CHUNKER_VERSION",
    "GENERIC_STYLE_FAMILY",
    "PARSER_VERSION_STYLE",
    "RETRIEVAL_POLICY_VERSION",
    "RetrievalPurpose",
    "STYLE_IDENTITY_NAMESPACE",
    "StyleContentType",
    "StyleStatus",
    "compute_logical_source_id",
    "compute_point_id",
    "compute_source_version_id",
    "compute_stable_chunk_id",
    "is_production_style_eligible",
    "map_element_to_style_content_type",
    "mark_style_approved",
    "normalize_logical_source_key",
    "relative_reference_path",
    "resolve_style_heading_fields",
    "style_payload_fields",
]
