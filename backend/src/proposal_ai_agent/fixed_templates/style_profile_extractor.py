"""Deterministic, data-lossy extraction of safe writing-style measurements.

Raw ``RetrievedReference`` content exists only as local data during ``extract``.
The returned value is the closed :class:`StyleProfile`; no reference object,
source prose, entity, vocabulary item, or free-form analysis is retained.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from hashlib import sha256
import json
from math import floor, isfinite
import re
from typing import Any
import unicodedata

from proposal_ai_agent.proposal_generation.prompt_composer import RetrievedReference

from .style_profile import (
    BoundedRange,
    ConcisenessLevel,
    DetailDensity,
    ExtractionMethod,
    StyleProfile,
    StyleSourceAttestation,
    TechnicalityLevel,
    Tone,
    UsageTendency,
    VocabularyRegister,
    VoiceTendency,
)


_WORD_PATTERN = re.compile(r"[\w]+(?:[-'’][\w]+)*", flags=re.UNICODE)
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+")
_PARAGRAPH_BOUNDARY = re.compile(r"\n[\t ]*\n+")
_LIST_MARKER = re.compile(r"^[\t ]*(?:[-*+]\s+|\d+[.)]\s+)")


def _canonical_json(value: Any) -> str:
    """Canonicalize JSON metadata as sorted, compact, UTF-8 JSON.

    Mapping keys are sorted recursively by ``json.dumps``; immutable tuples in
    ``RetrievedReference.metadata`` serialize as JSON arrays. NaN and infinity
    fail closed because they have no canonical JSON representation here.
    """

    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _digest_text(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def _normalized_text(value: str) -> str:
    return unicodedata.normalize("NFKC", value.replace("\r\n", "\n").replace("\r", "\n"))


def _word_count(value: str) -> int:
    return len(_WORD_PATTERN.findall(value))


def _paragraphs(content: str) -> tuple[str, ...]:
    return tuple(
        paragraph.strip()
        for paragraph in _PARAGRAPH_BOUNDARY.split(content.strip())
        if paragraph.strip()
    )


def _sentences(paragraphs: Sequence[str]) -> tuple[str, ...]:
    sentences: list[str] = []
    for paragraph in paragraphs:
        collapsed = " ".join(paragraph.split())
        sentences.extend(
            sentence.strip()
            for sentence in _SENTENCE_BOUNDARY.split(collapsed)
            if sentence.strip()
        )
    return tuple(sentences)


def _round_half_up(value: float) -> int:
    return floor(value + 0.5)


def _percentile(values: Sequence[int], fraction: float) -> float:
    """Linear-interpolated percentile over sorted values."""

    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower_index = floor(position)
    upper_index = min(lower_index + 1, len(ordered) - 1)
    weight = position - lower_index
    return ordered[lower_index] * (1.0 - weight) + ordered[upper_index] * weight


def _clamp(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(value, maximum))


def _project_range(
    values: Sequence[int],
    *,
    absolute_minimum: int,
    absolute_maximum: int,
    target_minimum: int,
    target_maximum: int,
) -> BoundedRange:
    """Project P25/median/P75 using half-up rounding and bounded clamping."""

    if not values:
        raise ValueError("style measurements must not be empty")
    lower = _clamp(
        _round_half_up(_percentile(values, 0.25)),
        absolute_minimum,
        absolute_maximum,
    )
    target = _clamp(
        _round_half_up(_percentile(values, 0.50)),
        target_minimum,
        target_maximum,
    )
    upper = _clamp(
        _round_half_up(_percentile(values, 0.75)),
        absolute_minimum,
        absolute_maximum,
    )
    return BoundedRange(
        absolute_minimum=absolute_minimum,
        minimum=min(lower, target),
        target=target,
        maximum=max(upper, target),
        absolute_maximum=absolute_maximum,
    )


def _tendency(evidence: int, opportunities: int) -> UsageTendency:
    if evidence == 0:
        return UsageTendency.RARE
    ratio = evidence / opportunities
    if ratio <= 0.25:
        return UsageTendency.OCCASIONAL
    return UsageTendency.FREQUENT


def _mapping_at(value: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    candidate = value.get(key)
    return candidate if isinstance(candidate, Mapping) else {}


def _section_depth(metadata: Mapping[str, Any]) -> int | None:
    """Read only explicit structural paths/levels; never parse prose headings."""

    section = _mapping_at(metadata, "section")
    candidates = (
        metadata.get("section_path"),
        metadata.get("header_path"),
        section.get("section_path"),
    )
    depths = [
        len(path)
        for path in candidates
        if isinstance(path, (list, tuple))
        and path
        and all(isinstance(item, str) and item.strip() for item in path)
    ]
    for level in (metadata.get("heading_level"), section.get("heading_level")):
        if isinstance(level, int) and not isinstance(level, bool) and level > 0:
            depths.append(level)
    return max(depths) if depths else None


def _has_table_evidence(metadata: Mapping[str, Any]) -> bool:
    """Accept only explicit structural metadata as table evidence."""

    chunk = _mapping_at(metadata, "chunk")
    for container in (metadata, chunk):
        element_type = container.get("element_type")
        if isinstance(element_type, str) and element_type.casefold() == "table":
            return True
        if container.get("contains_table") is True:
            return True
        table_count = container.get("table_count")
        if isinstance(table_count, int) and not isinstance(table_count, bool) and table_count > 0:
            return True
    return False


def _detail_density(
    sentence_lengths: Sequence[int], paragraph_lengths: Sequence[int]
) -> DetailDensity:
    average_sentence = sum(sentence_lengths) / len(sentence_lengths)
    average_paragraph = sum(paragraph_lengths) / len(paragraph_lengths)
    density_score = (average_sentence / 20.0 + average_paragraph / 100.0) / 2.0
    if density_score < 0.75:
        return DetailDensity.LOW
    if density_score <= 1.5:
        return DetailDensity.MODERATE
    return DetailDensity.HIGH


def _conciseness(
    sentence_lengths: Sequence[int], paragraph_lengths: Sequence[int]
) -> ConcisenessLevel:
    average_sentence = sum(sentence_lengths) / len(sentence_lengths)
    average_paragraph = sum(paragraph_lengths) / len(paragraph_lengths)
    if average_sentence <= 12 and average_paragraph <= 80:
        return ConcisenessLevel.CONCISE
    if average_sentence >= 25 or average_paragraph >= 180:
        return ConcisenessLevel.EXPANSIVE
    return ConcisenessLevel.BALANCED


def _confidence(
    reference_count: int,
    sentence_lengths: Sequence[int],
    paragraph_lengths: Sequence[int],
) -> float:
    """Confidence in measured features, not in UNSPECIFIED semantic fields.

    Evidence contributes 30% references (saturating at five), 35% sentences
    (25), and 25% paragraphs (10). The final 10% rewards stable sentence
    lengths using ``1 - min(1, IQR / median)``. The result is rounded to six
    decimals for stable serialization.
    """

    median = max(_percentile(sentence_lengths, 0.50), 1.0)
    interquartile_range = _percentile(sentence_lengths, 0.75) - _percentile(
        sentence_lengths, 0.25
    )
    consistency = 1.0 - min(1.0, interquartile_range / median)
    value = (
        0.30 * min(1.0, reference_count / 5.0)
        + 0.35 * min(1.0, len(sentence_lengths) / 25.0)
        + 0.25 * min(1.0, len(paragraph_lengths) / 10.0)
        + 0.10 * consistency
    )
    return round(_clamp_float(value, 0.0, 1.0), 6)


def _clamp_float(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(value, maximum))


class StyleProfileExtractor:
    """Stateless deterministic boundary from references to a closed profile."""

    __slots__ = ()

    def extract(self, references: Sequence[RetrievedReference]) -> StyleProfile:
        if not isinstance(references, Sequence) or isinstance(
            references, (str, bytes, bytearray)
        ):
            raise TypeError("references must be a sequence of RetrievedReference values")
        accepted = tuple(references)
        if not accepted:
            raise ValueError("at least one style reference is required")
        if len(accepted) > 20:
            raise ValueError("no more than 20 style references are permitted")
        if any(not isinstance(reference, RetrievedReference) for reference in accepted):
            raise TypeError("references must contain only RetrievedReference values")

        attestations: list[StyleSourceAttestation] = []
        sentence_lengths: list[int] = []
        paragraph_lengths: list[int] = []
        paragraph_counts: list[int] = []
        explicit_section_depths: list[int] = []
        list_markers = 0
        nonblank_lines = 0
        table_references = 0

        for reference in accepted:
            if reference.reference_type != "authoring":
                raise ValueError("style extraction accepts only authoring references")
            if not isfinite(reference.score):
                raise ValueError("reference score must be finite")
            if not reference.content.strip():
                raise ValueError("style reference content must not be blank")

            metadata = dict(reference.metadata)
            try:
                metadata_json = _canonical_json(metadata)
            except (TypeError, ValueError) as error:
                raise ValueError("reference metadata must be canonical JSON") from error
            source_handle_json = _canonical_json(
                {
                    "chunk_id": reference.chunk_id,
                    "reference_id": reference.reference_id,
                    "reference_type": reference.reference_type,
                    "source_document": reference.source_document,
                }
            )
            attestations.append(
                StyleSourceAttestation(
                    source_handle_sha256=_digest_text(source_handle_json),
                    content_sha256=_digest_text(reference.content),
                    metadata_sha256=_digest_text(metadata_json),
                )
            )

            normalized = _normalized_text(reference.content)
            paragraphs = _paragraphs(normalized)
            sentences = _sentences(paragraphs)
            measured_paragraphs = [_word_count(paragraph) for paragraph in paragraphs]
            measured_sentences = [_word_count(sentence) for sentence in sentences]
            measured_paragraphs = [count for count in measured_paragraphs if count > 0]
            measured_sentences = [count for count in measured_sentences if count > 0]
            if not measured_paragraphs or not measured_sentences:
                raise ValueError("style reference cannot produce meaningful measurements")
            paragraph_lengths.extend(measured_paragraphs)
            sentence_lengths.extend(measured_sentences)
            paragraph_counts.append(len(measured_paragraphs))

            lines = [line for line in normalized.split("\n") if line.strip()]
            nonblank_lines += len(lines)
            list_markers += sum(bool(_LIST_MARKER.match(line)) for line in lines)
            depth = _section_depth(metadata)
            if depth is not None:
                explicit_section_depths.append(depth)
            table_references += int(_has_table_evidence(metadata))

        if len(attestations) != len(set(attestations)):
            raise ValueError("duplicate source attestations are not permitted")

        return StyleProfile.create(
            tone=Tone.UNSPECIFIED,
            technicality_level=TechnicalityLevel.UNSPECIFIED,
            detail_density=_detail_density(sentence_lengths, paragraph_lengths),
            voice_tendency=VoiceTendency.UNSPECIFIED,
            list_usage_tendency=_tendency(list_markers, max(nonblank_lines, 1)),
            table_usage_tendency=_tendency(table_references, len(accepted)),
            conciseness_level=_conciseness(sentence_lengths, paragraph_lengths),
            vocabulary_register=VocabularyRegister.UNSPECIFIED,
            sentence_words=_project_range(
                sentence_lengths,
                absolute_minimum=3,
                absolute_maximum=60,
                target_minimum=4,
                target_maximum=40,
            ),
            paragraph_words=_project_range(
                paragraph_lengths,
                absolute_minimum=10,
                absolute_maximum=400,
                target_minimum=20,
                target_maximum=250,
            ),
            paragraph_count=_project_range(
                paragraph_counts,
                absolute_minimum=1,
                absolute_maximum=12,
                target_minimum=1,
                target_maximum=8,
            ),
            section_depth=_project_range(
                explicit_section_depths or [1],
                absolute_minimum=1,
                absolute_maximum=6,
                target_minimum=1,
                target_maximum=4,
            ),
            sample_count=len(accepted),
            confidence=_confidence(
                len(accepted), sentence_lengths, paragraph_lengths
            ),
            extraction_method=ExtractionMethod.DETERMINISTIC,
            sources=tuple(attestations),
        )
