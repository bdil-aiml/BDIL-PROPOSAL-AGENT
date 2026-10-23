"""Effective content planning for one already-certified writable slot.

This module owns generation-length decisions.  It does not discover DOCX
destinations and cannot make an unregistered candidate writable.
"""

from __future__ import annotations

# Deprecated template-specific compatibility planner. New runtime length and
# paragraph behavior comes exclusively from compiled SlotContract values.
LEGACY_COMPATIBILITY_ONLY = True

from dataclasses import dataclass
import re
from typing import Any, Iterable

from .contracts import ContentMode, SlotDefinition, template_identity_value
from .generation_style_context import GenerationStyleContext
from .slot_context import ContentShape, DestinationStructuralCapacity, TemplateSlotContext


@dataclass(frozen=True)
class AuthoritativeFactCapacity:
    """Data-volume evidence from facts already authorized for one slot."""

    fact_count: int = 0
    item_count: int = 0
    word_count: int = 0

    @classmethod
    def from_facts(cls, facts: Iterable[Any]) -> "AuthoritativeFactCapacity":
        values = [str(getattr(item, "value", item)).strip() for item in facts]
        values = [value for value in values if value]
        item_count = sum(
            max(1, len([part for part in re.split(r"[;\n]+", value) if part.strip()]))
            for value in values
        )
        return cls(
            fact_count=len(values),
            item_count=item_count,
            word_count=sum(len(value.split()) for value in values),
        )


@dataclass(frozen=True)
class TemplateSlotContentPlan:
    slot_id: str
    content_shape: ContentShape
    minimum_words: int
    target_words: int
    maximum_words: int
    minimum_paragraphs: int
    target_paragraphs: int
    maximum_paragraphs: int
    required_subsections: tuple[str, ...] = ()
    provenance: tuple[str, ...] = ()
    reason: str = ""

    def __post_init__(self) -> None:
        if not (0 <= self.minimum_words <= self.target_words <= self.maximum_words):
            raise ValueError("content-plan word bounds are invalid")
        if not (
            1 <= self.minimum_paragraphs
            <= self.target_paragraphs
            <= self.maximum_paragraphs
        ):
            raise ValueError("content-plan paragraph bounds are invalid")


class EffectiveContentPlanner:
    """Combine certified bounds with structure, fact capacity, and safe style."""

    def plan(
        self,
        slot: SlotDefinition,
        *,
        destination_capacity: DestinationStructuralCapacity | None = None,
        heading_context: TemplateSlotContext | None = None,
        authoritative_fact_capacity: AuthoritativeFactCapacity | None = None,
        safe_style_context: GenerationStyleContext | None = None,
    ) -> TemplateSlotContentPlan:
        facts = authoritative_fact_capacity or AuthoritativeFactCapacity()
        capacity = destination_capacity or DestinationStructuralCapacity.from_slot(slot)
        shape = heading_context.content_shape if heading_context else ContentShape.for_slot(slot)
        provenance = ["CERTIFIED_SLOT_CONTRACT", "DESTINATION_CAPACITY"]
        if heading_context and heading_context.heading_text:
            provenance.append("HEADING_SEMANTICS")
        if facts.fact_count:
            provenance.append("AUTHORITATIVE_FACT_CAPACITY")

        if slot.content_mode is ContentMode.NARRATIVE:
            pru_policy = (
                _PROJECT_PRU_CONTENT_POLICIES.get(slot.slot_id)
                if template_identity_value(slot.template_id) == "project_pru"
                else None
            )
            if pru_policy is not None:
                provenance.append("PROJECT_PRU_CERTIFIED_CONTENT_POLICY")
                fact_supported_target = facts.word_count + max(
                    12, facts.item_count * pru_policy.words_per_fact_item
                )
                target_words = min(
                    pru_policy.maximum_words,
                    max(pru_policy.minimum_words, fact_supported_target),
                )
                return TemplateSlotContentPlan(
                    slot_id=slot.slot_id,
                    content_shape=pru_policy.content_shape,
                    minimum_words=pru_policy.minimum_words,
                    target_words=target_words,
                    maximum_words=pru_policy.maximum_words,
                    minimum_paragraphs=pru_policy.minimum_paragraphs,
                    target_paragraphs=pru_policy.target_paragraphs,
                    maximum_paragraphs=pru_policy.maximum_paragraphs,
                    required_subsections=pru_policy.required_subsections,
                    provenance=tuple(provenance),
                    reason=(
                        "PRU-specific certified shape adjusted within its bounds by "
                        "authoritative fact richness."
                    ),
                )
            minimum_words = slot.minimum_narrative_words
            # Facts affect the plan; a slot ID never selects a fixed verbosity tuple.
            fact_target = facts.word_count + max(20, facts.item_count * 12)
            target_words = max(
                minimum_words,
                minimum_words + min(50, minimum_words),
                fact_target,
            )
            paragraph_minimum = slot.minimum_narrative_paragraphs
            paragraph_target = max(
                paragraph_minimum, 3, facts.item_count or paragraph_minimum
            )
            paragraph_maximum = max(paragraph_target, paragraph_minimum + 2)

            if safe_style_context is not None:
                provenance.append("SAFE_STYLE_CONTEXT")
                target_words = max(
                    minimum_words,
                    min(target_words, safe_style_context.paragraph_words.maximum * paragraph_target),
                )
                paragraph_target = max(
                    paragraph_minimum,
                    min(paragraph_target, safe_style_context.paragraph_count.maximum),
                )
                paragraph_maximum = max(
                    paragraph_target,
                    min(paragraph_maximum, safe_style_context.paragraph_count.maximum),
                )

            maximum_words = max(minimum_words * 2, target_words + max(30, target_words // 2))
            if capacity.maximum_characters is not None:
                maximum_words = min(maximum_words, max(minimum_words, capacity.maximum_characters // 6))
                target_words = min(target_words, maximum_words)
            return TemplateSlotContentPlan(
                slot.slot_id,
                shape,
                minimum_words,
                target_words,
                maximum_words,
                paragraph_minimum,
                paragraph_target,
                paragraph_maximum,
                (),
                tuple(provenance),
                "Certified narrative floors adjusted by authorized fact volume and destination capacity.",
            )

        maximum_words = max(1, capacity.maximum_characters or slot.maximum_length or 80)
        target_words = min(8, maximum_words)
        return TemplateSlotContentPlan(
            slot.slot_id,
            shape,
            1,
            target_words,
            maximum_words,
            1,
            1,
            1,
            (),
            tuple(provenance),
            "Scalar plan constrained by the certified destination.",
        )


@dataclass(frozen=True)
class _ProjectPRUContentPolicy:
    content_shape: ContentShape
    minimum_words: int
    maximum_words: int
    minimum_paragraphs: int
    target_paragraphs: int
    maximum_paragraphs: int
    required_subsections: tuple[str, ...]
    words_per_fact_item: int = 12


_PROJECT_PRU_CONTENT_POLICIES = {
    "scope": _ProjectPRUContentPolicy(
        ContentShape.MULTI_PARAGRAPH, 180, 280, 3, 4, 5,
        ("objective", "system_configuration", "operational_profile", "integration_and_verification"),
    ),
    "milestone_1_body": _ProjectPRUContentPolicy(
        ContentShape.MILESTONE_BODY, 50, 80, 1, 1, 1,
        ("design_and_architecture",),
    ),
    "milestone_2_body": _ProjectPRUContentPolicy(
        ContentShape.MILESTONE_BODY, 50, 80, 1, 1, 1,
        ("assembly_and_bench_verification",),
    ),
    "milestone_3_body": _ProjectPRUContentPolicy(
        ContentShape.MILESTONE_BODY, 50, 80, 1, 1, 1,
        ("integration_and_flight_verification",),
    ),
    "engineering_focus_areas": _ProjectPRUContentPolicy(
        ContentShape.LABELED_TECHNICAL_BLOCKS, 180, 280, 4, 5, 6,
        ("EMI/EMC", "thermal", "vibration", "fail_safes"),
    ),
    "level_1_completion_criteria": _ProjectPRUContentPolicy(
        ContentShape.CHECKLIST_OR_LABELED_BLOCKS, 120, 180, 3, 3, 5,
        ("hover_verification", "live_video_verification", "return_to_home_verification"),
    ),
    "technology_readiness_level_roadmap": _ProjectPRUContentPolicy(
        ContentShape.STAGED_ROADMAP, 120, 180, 3, 3, 4,
        ("current_state", "development_progression", "target_state"),
    ),
    "integration_timeline": _ProjectPRUContentPolicy(
        ContentShape.PHASED_TIMELINE, 140, 220, 4, 4, 5,
        ("phase_1", "phase_2", "phase_3", "phase_4"),
    ),
}


def content_plan_for(
    slot: SlotDefinition,
    *,
    destination_capacity: DestinationStructuralCapacity | None = None,
    heading_context: TemplateSlotContext | None = None,
    authoritative_fact_capacity: AuthoritativeFactCapacity | None = None,
    safe_style_context: GenerationStyleContext | None = None,
) -> TemplateSlotContentPlan:
    """Compatibility facade over the production planner."""

    return EffectiveContentPlanner().plan(
        slot,
        destination_capacity=destination_capacity,
        heading_context=heading_context,
        authoritative_fact_capacity=authoritative_fact_capacity,
        safe_style_context=safe_style_context,
    )


__all__ = [
    "AuthoritativeFactCapacity",
    "EffectiveContentPlanner",
    "TemplateSlotContentPlan",
    "content_plan_for",
]
