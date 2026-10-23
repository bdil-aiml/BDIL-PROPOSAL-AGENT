"""Section-scoped authoring metadata, selection priority, and advisory ranges."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from statistics import median
from typing import Any, Mapping, Sequence


class LengthGuidanceSource(str, Enum):
    EXACT_TEMPLATE_HEADING_PATH = "EXACT_TEMPLATE_HEADING_PATH"
    SEMANTIC_ROLE_AND_LEVEL = "SEMANTIC_ROLE_AND_LEVEL"
    PARENT_SEMANTIC_CONTEXT = "PARENT_SEMANTIC_CONTEXT"
    GENERAL_DOCUMENT_TYPE = "GENERAL_DOCUMENT_TYPE"
    GENERAL_AUTHORING_GUIDANCE = "GENERAL_AUTHORING_GUIDANCE"
    NONE = "NONE"


class LengthDeviation(str, Enum):
    WITHIN_REFERENCE_GUIDANCE = "WITHIN_REFERENCE_GUIDANCE"
    LENGTH_BELOW_REFERENCE_GUIDANCE = "LENGTH_BELOW_REFERENCE_GUIDANCE"
    LENGTH_ABOVE_REFERENCE_GUIDANCE = "LENGTH_ABOVE_REFERENCE_GUIDANCE"
    NO_AUTHORING_LENGTH_GUIDANCE = "NO_AUTHORING_LENGTH_GUIDANCE"


@dataclass(frozen=True)
class AuthoringLengthMetadata:
    normalized_heading_path: tuple[str, ...]
    heading_level: int
    parent_path: tuple[str, ...]
    section_semantic_role: str
    word_count: int
    token_count: int
    character_count: int
    paragraph_count: int
    sentence_count: int
    list_item_count: int
    table_count: int
    direct_content_length: int
    subtree_content_length: int
    source_document_id: str
    source_template_family: str
    document_role: str
    confidence: float
    security_provenance: str
    security_label: str = "APPROVED_REFERENCE"

    def to_index_payload(self) -> dict[str, Any]:
        return {
            **self.__dict__,
            "normalized_heading_path": list(self.normalized_heading_path),
            "parent_path": list(self.parent_path),
        }

    @classmethod
    def from_index_payload(cls, payload: Mapping[str, Any]) -> "AuthoringLengthMetadata":
        values = dict(payload)
        values["normalized_heading_path"] = tuple(values["normalized_heading_path"])
        values["parent_path"] = tuple(values["parent_path"])
        return cls(**values)


@dataclass(frozen=True)
class PreferredLengthGuidance:
    preferred_word_count: int | None
    acceptable_word_count_min: int | None
    acceptable_word_count_max: int | None
    reference_sample_count: int
    reference_confidence: float
    length_guidance_source: LengthGuidanceSource

    def deviation(self, actual_word_count: int) -> LengthDeviation:
        if self.preferred_word_count is None:
            return LengthDeviation.NO_AUTHORING_LENGTH_GUIDANCE
        if actual_word_count < self.acceptable_word_count_min:
            return LengthDeviation.LENGTH_BELOW_REFERENCE_GUIDANCE
        if actual_word_count > self.acceptable_word_count_max:
            return LengthDeviation.LENGTH_ABOVE_REFERENCE_GUIDANCE
        return LengthDeviation.WITHIN_REFERENCE_GUIDANCE


class AuthoringLengthSelector:
    """Select authoring samples by semantic identity before similarity score."""

    def select(
        self, samples: Sequence[AuthoringLengthMetadata], *, template_family: str,
        heading_path: tuple[str, ...], semantic_role: str, heading_level: int,
        parent_path: tuple[str, ...], document_type: str,
    ) -> PreferredLengthGuidance:
        eligible = [item for item in samples if item.document_role == "REFERENCE_KNOWLEDGE"]
        tiers = (
            (LengthGuidanceSource.EXACT_TEMPLATE_HEADING_PATH,
             [item for item in eligible if item.source_template_family == template_family and item.normalized_heading_path == heading_path]),
            (LengthGuidanceSource.SEMANTIC_ROLE_AND_LEVEL,
             [item for item in eligible if item.section_semantic_role == semantic_role and item.heading_level == heading_level]),
            (LengthGuidanceSource.PARENT_SEMANTIC_CONTEXT,
             [item for item in eligible if item.parent_path == parent_path and parent_path]),
            (LengthGuidanceSource.GENERAL_DOCUMENT_TYPE,
             [item for item in eligible if item.source_template_family == document_type]),
            (LengthGuidanceSource.GENERAL_AUTHORING_GUIDANCE, eligible),
        )
        for source, selected in tiers:
            if selected:
                return self._guidance(selected, source)
        return PreferredLengthGuidance(None, None, None, 0, 0.0, LengthGuidanceSource.NONE)

    @staticmethod
    def _guidance(samples: Sequence[AuthoringLengthMetadata], source: LengthGuidanceSource) -> PreferredLengthGuidance:
        counts = sorted(item.direct_content_length for item in samples)
        center = int(round(median(counts)))
        deviations = sorted(abs(value - center) for value in counts)
        spread = max(10, int(round(median(deviations))) * 2)
        return PreferredLengthGuidance(
            center, max(1, center - spread), center + spread, len(samples),
            min(item.confidence for item in samples), source,
        )


def profile_text(
    *, heading_path: tuple[str, ...], heading_level: int, semantic_role: str,
    direct_paragraphs: Sequence[str], descendant_word_counts: Sequence[int] = (),
    list_item_count: int = 0, table_count: int = 0, source_document_id: str,
    source_template_family: str, security_provenance: str,
    security_label: str = "APPROVED_REFERENCE",
) -> AuthoringLengthMetadata:
    text = " ".join(item.strip() for item in direct_paragraphs if item.strip())
    words = text.split()
    direct = len(words)
    sentences = sum(text.count(mark) for mark in ".!?")
    return AuthoringLengthMetadata(
        normalized_heading_path=heading_path, heading_level=heading_level,
        parent_path=heading_path[:-1], section_semantic_role=semantic_role,
        word_count=direct, token_count=direct, character_count=len(text),
        paragraph_count=sum(bool(item.strip()) for item in direct_paragraphs),
        sentence_count=sentences, list_item_count=list_item_count, table_count=table_count,
        direct_content_length=direct,
        subtree_content_length=direct + sum(descendant_word_counts),
        source_document_id=source_document_id,
        source_template_family=source_template_family,
        document_role="REFERENCE_KNOWLEDGE", confidence=1.0,
        security_provenance=security_provenance,
        security_label=security_label,
    )


__all__ = ["AuthoringLengthMetadata", "AuthoringLengthSelector", "LengthDeviation", "LengthGuidanceSource", "PreferredLengthGuidance", "profile_text"]
