"""Enforced generation quality gate and length compliance."""

from __future__ import annotations

from dataclasses import dataclass
import re

from .authoring_length import LengthDeviation, PreferredLengthGuidance
from .generation_contracts import SlotGenerationRequest


class GenerationError(RuntimeError):
    """Raised when generated content repeatedly fails the quality gate."""


_UNRESOLVED_PATTERNS = (
    re.compile(r"_{2,}"),
    re.compile(r"-{4,}"),
    re.compile(r"\[(?:tbd|todo|insert|replace|placeholder)[^\]]*\]", re.IGNORECASE),
    re.compile(r"<(?:tbd|todo|insert|replace|placeholder)[^>]*>", re.IGNORECASE),
)


@dataclass(frozen=True)
class QualityGateResult:
    passed: bool
    reason: str | None = None
    word_count: int = 0
    deviation: LengthDeviation = LengthDeviation.NO_AUTHORING_LENGTH_GUIDANCE


class GenerationQualityGate:
    """Enforces structural integrity, unresolved placeholder absence, and length compliance."""

    def validate(self, value: str, request: SlotGenerationRequest) -> QualityGateResult:
        if not isinstance(value, str) or not value.strip():
            return QualityGateResult(passed=False, reason="content is empty or whitespace-only")

        # Content mode paragraph structure check
        if request.content_mode == "scalar":
            if "\n" in value or "\r" in value:
                return QualityGateResult(passed=False, reason="scalar slot content must not contain newlines")
        elif request.content_mode == "narrative":
            if "\r" in value:
                return QualityGateResult(passed=False, reason="narrative slot content must not contain carriage returns")
            paragraphs = value.split("\n\n")
            if not paragraphs or any(not p.strip() or p != p.strip() for p in paragraphs):
                return QualityGateResult(passed=False, reason="narrative paragraphs must be non-empty and separated by double newlines")
            if any("\n" in p for p in paragraphs):
                return QualityGateResult(passed=False, reason="narrative paragraphs must be separated by double newlines")
            minimum_paragraphs = request.slot_definition.minimum_narrative_paragraphs
            if request.content_plan is not None:
                minimum_paragraphs = max(
                    minimum_paragraphs,
                    request.content_plan.minimum_paragraphs,
                )
            if len(paragraphs) < minimum_paragraphs:
                return QualityGateResult(
                    passed=False,
                    reason=(
                        f"generated narrative paragraph count ({len(paragraphs)}) is below "
                        f"slot minimum ({minimum_paragraphs})"
                    ),
                )
            if request.content_plan is not None and len(paragraphs) > request.content_plan.maximum_paragraphs:
                return QualityGateResult(
                    passed=False,
                    reason=(
                        f"generated narrative paragraph count ({len(paragraphs)}) exceeds "
                        f"content-plan maximum ({request.content_plan.maximum_paragraphs})"
                    ),
                )

        # Unresolved template placeholders check
        for pattern in _UNRESOLVED_PATTERNS:
            if pattern.search(value):
                return QualityGateResult(passed=False, reason="content contains unresolved template placeholders")

        # Word count calculation & hard length enforcement
        words = value.split()
        word_count = len(words)
        guidance = request.length_guidance

        # Authoring samples may supply an acceptable min. NARRATIVE also has a
        # slot-level hard floor (minimum_narrative_words) so short content cannot
        # pass merely because no authoring references were selected.
        min_required = guidance.acceptable_word_count_min
        max_required = guidance.acceptable_word_count_max
        if request.content_plan is not None:
            min_required = request.content_plan.minimum_words
            max_required = request.content_plan.maximum_words
        if request.content_mode == "narrative":
            hard_min = request.slot_definition.minimum_narrative_words
            if hard_min > 0:
                min_required = hard_min if min_required is None else max(min_required, hard_min)

        if min_required is not None and word_count < min_required:
            return QualityGateResult(
                passed=False,
                reason=(
                    f"generated word count ({word_count}) is below acceptable minimum ({min_required})"
                ),
                word_count=word_count,
                deviation=LengthDeviation.LENGTH_BELOW_REFERENCE_GUIDANCE,
            )

        if max_required is not None and word_count > max_required:
            return QualityGateResult(
                passed=False,
                reason=(
                    f"generated word count ({word_count}) exceeds acceptable maximum ({max_required})"
                ),
                word_count=word_count,
                deviation=LengthDeviation.LENGTH_ABOVE_REFERENCE_GUIDANCE,
            )

        generic_padding = (
            "this section provides",
            "it is important to note",
            "in conclusion",
            "this ensures successful delivery",
            "this reflects a commitment to quality",
            "ultimately, this provides a roadmap",
        )
        if any(item in value.casefold() for item in generic_padding):
            return QualityGateResult(
                passed=False,
                reason="content uses generic padding instead of slot-specific professional wording",
                word_count=word_count,
            )
        if request.content_mode == "narrative":
            paragraphs = value.split("\n\n")
            normalized = tuple(" ".join(item.casefold().split()) for item in paragraphs)
            if len(normalized) != len(set(normalized)):
                return QualityGateResult(
                    passed=False,
                    reason="narrative repeats the same paragraph instead of distinct technical content",
                    word_count=word_count,
                )
            heading = (
                request.template_context.heading_text
                if request.template_context is not None
                else None
            )
            if heading and value.casefold().startswith(heading.casefold()):
                return QualityGateResult(
                    passed=False,
                    reason="generated body repeats the template-owned heading",
                    word_count=word_count,
                )
            missing_semantics = self._missing_required_semantics(value, request)
            if missing_semantics:
                return QualityGateResult(
                    passed=False,
                    reason=(
                        "narrative omits required semantic coverage: "
                        + ", ".join(missing_semantics)
                    ),
                    word_count=word_count,
                )
        deviation = guidance.deviation(word_count)
        return QualityGateResult(
            passed=True,
            reason=None,
            word_count=word_count,
            deviation=deviation,
        )

    @staticmethod
    def _missing_required_semantics(
        value: str, request: SlotGenerationRequest
    ) -> tuple[str, ...]:
        """Check PRU semantic blocks without requiring model-created headings.

        The aliases are deliberately narrow and template-specific. They verify
        coverage in body prose while leaving the certified DOCX headings owned
        by the template.
        """

        plan = request.content_plan
        if plan is None or not plan.required_subsections:
            return ()
        aliases = {
            "objective": ("objective", "purpose"),
            "system_configuration": ("configuration", "airframe", "system"),
            "operational_profile": ("operation", "terrain", "mission"),
            "integration_and_verification": ("integration", "verification", "testing"),
            "design_and_architecture": ("design", "architecture", "cad"),
            "assembly_and_bench_verification": ("assembly", "bench"),
            "integration_and_flight_verification": ("integration", "flight"),
            "EMI/EMC": ("emi", "emc", "shielding"),
            "thermal": ("thermal",),
            "vibration": ("vibration",),
            "fail_safes": ("fail-safe", "failsafe", "auto-rth", "geofencing", "parachute"),
            "hover_verification": ("hover",),
            "live_video_verification": ("live video", "video"),
            "return_to_home_verification": ("auto-rth", "return-to-home"),
            "current_state": ("current", "proof of concept"),
            "development_progression": ("progress", "transition", "validation", "testing"),
            "target_state": ("target", "operational prototype"),
            "phase_1": ("month 1", "design and architecture"),
            "phase_2": ("months 2-3", "procurement and bench testing"),
            "phase_3": ("month 4", "integration and assembly"),
            "phase_4": ("months 5-6", "flight trials"),
        }
        folded = " ".join(value.casefold().split())
        return tuple(
            requirement
            for requirement in plan.required_subsections
            if not any(alias.casefold() in folded for alias in aliases.get(
                requirement, (requirement.replace("_", " "),)
            ))
        )


__all__ = [
    "GenerationError",
    "GenerationQualityGate",
    "QualityGateResult",
]
