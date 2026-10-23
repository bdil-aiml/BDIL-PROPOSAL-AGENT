"""Minimal generation-facing projection of validated style controls.

Future prompt/provider code may depend on ``GenerationStyleContext``. It must
not depend on ``StyleProfile``, source attestations, or retrieved references.
This module performs no retrieval, inference, provider call, or persistence.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from .style_profile import (
    BoundedRange,
    ConcisenessLevel,
    DetailDensity,
    StyleProfile,
    TechnicalityLevel,
    Tone,
    UsageTendency,
    VocabularyRegister,
    VoiceTendency,
)
from .style_profile_validator import StyleProfileValidator


class GenerationStyleContext(BaseModel):
    """Closed style controls safe for future generation-provider input."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tone: Tone
    technicality_level: TechnicalityLevel
    detail_density: DetailDensity
    voice_tendency: VoiceTendency
    list_usage: UsageTendency
    table_usage: UsageTendency
    conciseness: ConcisenessLevel
    vocabulary_register: VocabularyRegister
    sentence_words: BoundedRange
    paragraph_words: BoundedRange
    paragraph_count: BoundedRange
    section_depth: BoundedRange


def project_generation_style_context(profile: StyleProfile) -> GenerationStyleContext:
    """Revalidate and data-minimize one profile without inspecting references."""

    validated = StyleProfileValidator().validate(profile)
    return GenerationStyleContext(
        tone=validated.tone,
        technicality_level=validated.technicality_level,
        detail_density=validated.detail_density,
        voice_tendency=validated.voice_tendency,
        list_usage=validated.list_usage_tendency,
        table_usage=validated.table_usage_tendency,
        conciseness=validated.conciseness_level,
        vocabulary_register=validated.vocabulary_register,
        sentence_words=validated.sentence_words,
        paragraph_words=validated.paragraph_words,
        paragraph_count=validated.paragraph_count,
        section_depth=validated.section_depth,
    )


__all__ = ["GenerationStyleContext", "project_generation_style_context"]
