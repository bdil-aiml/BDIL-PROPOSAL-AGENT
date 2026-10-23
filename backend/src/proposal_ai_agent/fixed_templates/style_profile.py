"""Closed, data-lossy writing-style contracts for Phase 4.

The models in this module deliberately cannot carry source prose or factual
metadata.  Historical sources are represented only by lowercase SHA-256
attestations.  This module is dormant infrastructure: it is not wired into
retrieval or generation.
"""

from __future__ import annotations

from enum import Enum
from hashlib import sha256
import json
from math import isfinite
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator


class _ClosedEnum(str, Enum):
    """Application-owned vocabulary with no free-text fallback."""


class Tone(_ClosedEnum):
    UNSPECIFIED = "UNSPECIFIED"
    FORMAL = "FORMAL"
    PROFESSIONAL = "PROFESSIONAL"
    PERSUASIVE = "PERSUASIVE"


class TechnicalityLevel(_ClosedEnum):
    UNSPECIFIED = "UNSPECIFIED"
    LOW = "LOW"
    MODERATE = "MODERATE"
    HIGH = "HIGH"


class DetailDensity(_ClosedEnum):
    UNSPECIFIED = "UNSPECIFIED"
    LOW = "LOW"
    MODERATE = "MODERATE"
    HIGH = "HIGH"


class VoiceTendency(_ClosedEnum):
    UNSPECIFIED = "UNSPECIFIED"
    ACTIVE = "ACTIVE"
    BALANCED = "BALANCED"
    PASSIVE = "PASSIVE"


class UsageTendency(_ClosedEnum):
    UNSPECIFIED = "UNSPECIFIED"
    RARE = "RARE"
    OCCASIONAL = "OCCASIONAL"
    FREQUENT = "FREQUENT"


class ConcisenessLevel(_ClosedEnum):
    UNSPECIFIED = "UNSPECIFIED"
    CONCISE = "CONCISE"
    BALANCED = "BALANCED"
    EXPANSIVE = "EXPANSIVE"


class VocabularyRegister(_ClosedEnum):
    UNSPECIFIED = "UNSPECIFIED"
    PLAIN = "PLAIN"
    PROFESSIONAL = "PROFESSIONAL"
    TECHNICAL = "TECHNICAL"


class ExtractionMethod(_ClosedEnum):
    UNSPECIFIED = "UNSPECIFIED"
    DETERMINISTIC = "DETERMINISTIC"
    MODEL_ASSISTED = "MODEL_ASSISTED"
    HYBRID = "HYBRID"


class _FrozenContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BoundedRange(_FrozenContract):
    """Strict integer range whose declared absolute bounds enclose its values."""

    absolute_minimum: StrictInt
    minimum: StrictInt
    target: StrictInt
    maximum: StrictInt
    absolute_maximum: StrictInt

    @model_validator(mode="after")
    def validate_order(self) -> "BoundedRange":
        values = (
            self.absolute_minimum,
            self.minimum,
            self.target,
            self.maximum,
            self.absolute_maximum,
        )
        if not all(left <= right for left, right in zip(values, values[1:])):
            raise ValueError(
                "range must satisfy absolute_minimum <= minimum <= target "
                "<= maximum <= absolute_maximum"
            )
        return self


_SHA256_PATTERN = r"^[0-9a-f]{64}$"


class StyleSourceAttestation(_FrozenContract):
    """Hashed-only provenance; no source identifier, title, filename, or path."""

    source_handle_sha256: str = Field(pattern=_SHA256_PATTERN)
    content_sha256: str = Field(pattern=_SHA256_PATTERN)
    metadata_sha256: str = Field(pattern=_SHA256_PATTERN)

    def ordering_key(self) -> tuple[str, str, str]:
        """Canonical ascending order: handle hash, content hash, metadata hash."""

        return (
            self.source_handle_sha256,
            self.content_sha256,
            self.metadata_sha256,
        )


_RANGE_RULES: dict[str, tuple[int, int, int, int]] = {
    "sentence_words": (3, 60, 4, 40),
    "paragraph_words": (10, 400, 20, 250),
    "paragraph_count": (1, 12, 1, 8),
    "section_depth": (1, 6, 1, 4),
}


def _canonical_json(payload: dict[str, Any]) -> str:
    payload["sources"] = sorted(
        payload["sources"],
        key=lambda source: (
            source["source_handle_sha256"],
            source["content_sha256"],
            source["metadata_sha256"],
        ),
    )
    return json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


class _StyleProfilePayload(_FrozenContract):
    """Identity-free validation boundary used only by StyleProfile.create."""

    tone: Tone = Tone.UNSPECIFIED
    technicality_level: TechnicalityLevel = TechnicalityLevel.UNSPECIFIED
    detail_density: DetailDensity = DetailDensity.UNSPECIFIED
    voice_tendency: VoiceTendency = VoiceTendency.UNSPECIFIED
    list_usage_tendency: UsageTendency = UsageTendency.UNSPECIFIED
    table_usage_tendency: UsageTendency = UsageTendency.UNSPECIFIED
    conciseness_level: ConcisenessLevel = ConcisenessLevel.UNSPECIFIED
    vocabulary_register: VocabularyRegister = VocabularyRegister.UNSPECIFIED
    sentence_words: BoundedRange
    paragraph_words: BoundedRange
    paragraph_count: BoundedRange
    section_depth: BoundedRange
    sample_count: StrictInt = Field(ge=1, le=20)
    confidence: float = Field(ge=0.0, le=1.0)
    extraction_method: ExtractionMethod = ExtractionMethod.UNSPECIFIED
    sources: tuple[StyleSourceAttestation, ...] = Field(min_length=1, max_length=20)

    @field_validator("confidence", mode="before")
    @classmethod
    def validate_confidence_type_and_finiteness(cls, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("confidence must be a finite numeric value")
        if not isfinite(value):
            raise ValueError("confidence must be finite")
        return value

    @field_validator("sources")
    @classmethod
    def canonicalize_sources(
        cls, value: tuple[StyleSourceAttestation, ...]
    ) -> tuple[StyleSourceAttestation, ...]:
        ordered = tuple(sorted(value, key=StyleSourceAttestation.ordering_key))
        if len(ordered) != len(set(ordered)):
            raise ValueError("source attestations must be unique")
        return ordered

    @model_validator(mode="after")
    def validate_ranges(self) -> "_StyleProfilePayload":
        for field_name, bounds in _RANGE_RULES.items():
            absolute_minimum, absolute_maximum, target_minimum, target_maximum = bounds
            value = getattr(self, field_name)
            if (
                value.absolute_minimum != absolute_minimum
                or value.absolute_maximum != absolute_maximum
            ):
                raise ValueError(f"{field_name} must use its approved absolute bounds")
            if not target_minimum <= value.target <= target_maximum:
                raise ValueError(f"{field_name} target is outside its approved target bounds")
        if self.sample_count != len(self.sources):
            raise ValueError("sample_count must equal the number of source attestations")
        return self

    def canonical_payload_json(self) -> str:
        """Return compact UTF-8 JSON with sorted keys and source attestations."""

        return _canonical_json(self.model_dump(mode="json"))


class StyleProfile(_StyleProfilePayload):
    """Validated abstract style controls with content-addressed identity.

    Use :meth:`create` for new profiles. Direct construction is supported for
    persisted profiles and verifies both supplied identity fields.
    """

    profile_id: str = Field(pattern=r"^sp_[0-9a-f]{32}$")
    profile_sha256: str = Field(pattern=_SHA256_PATTERN)

    @model_validator(mode="after")
    def validate_identity(self) -> "StyleProfile":
        expected_hash = sha256(self.canonical_payload_json().encode("utf-8")).hexdigest()
        if self.profile_sha256 != expected_hash:
            raise ValueError("profile_sha256 does not match canonical profile contents")
        if self.profile_id != f"sp_{expected_hash[:32]}":
            raise ValueError("profile_id does not correspond to profile_sha256")
        return self

    def canonical_payload_json(self) -> str:
        """Return compact UTF-8 JSON excluding identity fields.

        Object keys are lexicographically sorted and source attestations are
        sorted by their three-hash ordering key, so input mapping and source
        order cannot affect identity.
        """

        payload = self.model_dump(
            mode="json", exclude={"profile_id", "profile_sha256"}
        )
        return _canonical_json(payload)

    @classmethod
    def create(cls, **style_fields: Any) -> "StyleProfile":
        """Create a profile by validating payload first, then deriving identity."""

        if "profile_id" in style_fields or "profile_sha256" in style_fields:
            raise ValueError(
                "create derives profile identity; identity fields are not accepted"
            )

        payload = _StyleProfilePayload.model_validate(style_fields)
        canonical = payload.canonical_payload_json()
        profile_hash = sha256(canonical.encode("utf-8")).hexdigest()
        return cls(
            **payload.model_dump(),
            profile_sha256=profile_hash,
            profile_id=f"sp_{profile_hash[:32]}",
        )
