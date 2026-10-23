"""Generation-boundary validation for closed ``StyleProfile`` values."""

from __future__ import annotations

from hashlib import sha256
from math import isfinite
import re

from pydantic import ValidationError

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


_SHA256 = re.compile(r"[0-9a-f]{64}")
_PROFILE_ID = re.compile(r"sp_[0-9a-f]{32}")
_RANGE_RULES: dict[str, tuple[int, int, int, int]] = {
    "sentence_words": (3, 60, 4, 40),
    "paragraph_words": (10, 400, 20, 250),
    "paragraph_count": (1, 12, 1, 8),
    "section_depth": (1, 6, 1, 4),
}
_ENUM_RULES = {
    "tone": Tone,
    "technicality_level": TechnicalityLevel,
    "detail_density": DetailDensity,
    "voice_tendency": VoiceTendency,
    "list_usage_tendency": UsageTendency,
    "table_usage_tendency": UsageTendency,
    "conciseness_level": ConcisenessLevel,
    "vocabulary_register": VocabularyRegister,
    "extraction_method": ExtractionMethod,
}


class StyleProfileValidationError(ValueError):
    """A profile failed the generation-specific trust boundary."""


class StyleProfileValidator:
    """Revalidate profiles defensively before generation-safe projection."""

    __slots__ = ()

    def validate(self, profile: StyleProfile) -> StyleProfile:
        """Return a freshly validated profile or fail closed.

        Runtime shape checks detect Pydantic bypass APIs and direct internal
        mutation. Full reconstruction then reruns every Phase-4C.1 validator;
        no raw reference fallback exists at this boundary.
        """

        try:
            self._validate_runtime_shape(profile)
            self._validate_attestations(profile)
            self._validate_ranges(profile)
            self._validate_scalars(profile)

            payload = {
                field_name: getattr(profile, field_name)
                for field_name in StyleProfile.model_fields
            }
            rebuilt = StyleProfile.model_validate(payload)
            first_canonical = rebuilt.canonical_payload_json()
            second_canonical = rebuilt.canonical_payload_json()
            if first_canonical != second_canonical:
                raise StyleProfileValidationError(
                    "canonical profile serialization is not deterministic"
                )
            expected_hash = sha256(first_canonical.encode("utf-8")).hexdigest()
            if rebuilt.profile_sha256 != expected_hash:
                raise StyleProfileValidationError("profile hash is inconsistent")
            if rebuilt.profile_id != f"sp_{expected_hash[:32]}":
                raise StyleProfileValidationError("profile ID is inconsistent")
            return rebuilt
        except StyleProfileValidationError:
            raise
        except (AttributeError, TypeError, ValueError, ValidationError) as error:
            raise StyleProfileValidationError(
                "StyleProfile failed generation-boundary validation"
            ) from error

    @staticmethod
    def _validate_runtime_shape(profile: StyleProfile) -> None:
        if type(profile) is not StyleProfile:
            raise StyleProfileValidationError(
                "value must be an exact StyleProfile instance"
            )
        expected_fields = set(StyleProfile.model_fields)
        if set(profile.__dict__) != expected_fields:
            raise StyleProfileValidationError(
                "StyleProfile runtime fields do not match the closed contract"
            )
        if getattr(profile, "__pydantic_extra__", None):
            raise StyleProfileValidationError("StyleProfile contains extra fields")
        for field_name, enum_type in _ENUM_RULES.items():
            if type(getattr(profile, field_name)) is not enum_type:
                raise StyleProfileValidationError(
                    f"{field_name} is not an approved closed enum value"
                )
        for field_name in _RANGE_RULES:
            if type(getattr(profile, field_name)) is not BoundedRange:
                raise StyleProfileValidationError(
                    f"{field_name} is not a validated BoundedRange"
                )
        if type(profile.sources) is not tuple or any(
            type(source) is not StyleSourceAttestation for source in profile.sources
        ):
            raise StyleProfileValidationError(
                "sources must be validated StyleSourceAttestation values"
            )

    @staticmethod
    def _validate_attestations(profile: StyleProfile) -> None:
        if not profile.sources:
            raise StyleProfileValidationError("source attestations must exist")
        if len(profile.sources) > 20:
            raise StyleProfileValidationError("too many source attestations")
        if len(profile.sources) != len(set(profile.sources)):
            raise StyleProfileValidationError("source attestations must be unique")
        ordered = tuple(sorted(profile.sources, key=StyleSourceAttestation.ordering_key))
        if profile.sources != ordered:
            raise StyleProfileValidationError(
                "source attestations are not canonically ordered"
            )
        if profile.sample_count != len(profile.sources):
            raise StyleProfileValidationError(
                "sample_count does not match source attestations"
            )
        for source in profile.sources:
            for value in source.ordering_key():
                if _SHA256.fullmatch(value) is None:
                    raise StyleProfileValidationError(
                        "source attestation contains an invalid SHA-256 value"
                    )

    @staticmethod
    def _validate_ranges(profile: StyleProfile) -> None:
        for field_name, bounds in _RANGE_RULES.items():
            absolute_minimum, absolute_maximum, target_minimum, target_maximum = bounds
            value = getattr(profile, field_name)
            numeric_values = (
                value.absolute_minimum,
                value.minimum,
                value.target,
                value.maximum,
                value.absolute_maximum,
            )
            if any(type(item) is not int for item in numeric_values):
                raise StyleProfileValidationError(
                    f"{field_name} must contain strict integers"
                )
            if (
                value.absolute_minimum != absolute_minimum
                or value.absolute_maximum != absolute_maximum
                or not target_minimum <= value.target <= target_maximum
                or not all(
                    left <= right
                    for left, right in zip(numeric_values, numeric_values[1:])
                )
            ):
                raise StyleProfileValidationError(
                    f"{field_name} violates its approved bounds"
                )

    @staticmethod
    def _validate_scalars(profile: StyleProfile) -> None:
        if type(profile.sample_count) is not int or not 1 <= profile.sample_count <= 20:
            raise StyleProfileValidationError("sample_count is invalid")
        if isinstance(profile.confidence, bool) or not isinstance(
            profile.confidence, (int, float)
        ):
            raise StyleProfileValidationError("confidence is not numeric")
        if not isfinite(profile.confidence) or not 0.0 <= profile.confidence <= 1.0:
            raise StyleProfileValidationError("confidence is not finite and bounded")
        if _SHA256.fullmatch(profile.profile_sha256) is None:
            raise StyleProfileValidationError("profile SHA-256 is invalid")
        if _PROFILE_ID.fullmatch(profile.profile_id) is None:
            raise StyleProfileValidationError("profile ID is invalid")


__all__ = ["StyleProfileValidationError", "StyleProfileValidator"]
