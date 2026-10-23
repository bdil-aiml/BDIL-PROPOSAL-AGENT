"""Registry-driven context for certified slots in one analyzed template."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .contracts import (
    AlternateContentMirroredInlineLocator,
    ContentMode,
    EmptyParagraphLocator,
    InlineTextPlaceholderLocator,
    LocatorType,
    SectionBodyParagraphLocator,
    SlotDefinition,
    TableCellLocator,
    template_identity_value,
)
from .resolver import ResolvedTemplate
from .template_intelligence import CertificationState, HeadingStructure, TemplateStructure


class ContentShape(str, Enum):
    EXACT_VALUE = "EXACT_VALUE"
    SHORT_VALUE = "SHORT_VALUE"
    SHORT_PHRASE = "SHORT_PHRASE"
    SINGLE_PARAGRAPH = "SINGLE_PARAGRAPH"
    MULTI_PARAGRAPH = "MULTI_PARAGRAPH"
    MILESTONE_BODY = "MILESTONE_BODY"
    LABELED_TECHNICAL_BLOCKS = "LABELED_TECHNICAL_BLOCKS"
    CHECKLIST_OR_LABELED_BLOCKS = "CHECKLIST_OR_LABELED_BLOCKS"
    STAGED_ROADMAP = "STAGED_ROADMAP"
    PHASED_TIMELINE = "PHASED_TIMELINE"
    LIST = "LIST"
    TABLE_VALUE = "TABLE_VALUE"

    @classmethod
    def for_slot(cls, slot: SlotDefinition) -> "ContentShape":
        if slot.content_mode is ContentMode.NARRATIVE:
            return cls.MULTI_PARAGRAPH
        if isinstance(slot.locator, (EmptyParagraphLocator, SectionBodyParagraphLocator)):
            return cls.SINGLE_PARAGRAPH
        if isinstance(slot.locator, TableCellLocator):
            return cls.TABLE_VALUE
        if isinstance(
            slot.locator,
            (InlineTextPlaceholderLocator, AlternateContentMirroredInlineLocator),
        ):
            return cls.SHORT_PHRASE
        return cls.SHORT_VALUE


@dataclass(frozen=True)
class DestinationStructuralCapacity:
    locator_type: LocatorType
    maximum_characters: int | None
    visual_capacity_points: float | None
    natural_reflow_allowed: bool
    evidence: str

    @classmethod
    def from_slot(cls, slot: SlotDefinition) -> "DestinationStructuralCapacity":
        locator = slot.locator
        return cls(
            locator_type=slot.locator_type,
            maximum_characters=slot.maximum_length,
            visual_capacity_points=(
                locator.visual_capacity_points
                if isinstance(
                    locator,
                    (InlineTextPlaceholderLocator, AlternateContentMirroredInlineLocator),
                )
                else None
            ),
            natural_reflow_allowed=isinstance(
                locator, (EmptyParagraphLocator, SectionBodyParagraphLocator)
            ),
            evidence="CERTIFIED_LOCATOR_AND_SLOT_CAPACITY",
        )


@dataclass(frozen=True)
class TemplateSlotContext:
    slot_id: str
    content_shape: ContentShape
    heading_id: str | None
    heading_text: str | None
    heading_level: int | None
    parent_heading_id: str | None
    parent_subheading_id: str | None
    locator_type: LocatorType
    inline_prefix: str | None
    inline_suffix: str | None
    table_label: str | None
    table_header: str | None
    capacity_characters: int | None
    certification_state: CertificationState
    required: bool
    capacity_evidence: DestinationStructuralCapacity | None = None


class SlotContextBuilder:
    """Build contexts only for slots already present in the SlotRegistry."""

    def build(
        self, resolved: ResolvedTemplate, structure: TemplateStructure
    ) -> tuple[TemplateSlotContext, ...]:
        headings_by_text = {heading.visible_text: heading for heading in structure.headings}
        headings_by_body = {heading.body_child_index: heading for heading in structure.headings}
        contexts: list[TemplateSlotContext] = []
        for slot in resolved.slot_registry.slots:
            locator = slot.locator
            heading: HeadingStructure | None = None
            inline_prefix = inline_suffix = table_label = table_header = None
            if isinstance(locator, EmptyParagraphLocator):
                heading = headings_by_text.get(locator.preceding_heading)
            elif isinstance(locator, SectionBodyParagraphLocator):
                heading = headings_by_text.get(locator.preceding_heading)
            elif isinstance(locator, InlineTextPlaceholderLocator):
                heading = headings_by_body.get(locator.body_child_index)
                inline_prefix, inline_suffix = locator.visible_fixed_prefix, locator.fixed_suffix
            elif isinstance(locator, AlternateContentMirroredInlineLocator):
                heading = headings_by_body.get(locator.body_child_index)
                inline_prefix, inline_suffix = locator.expected_prefix, locator.expected_suffix
            elif isinstance(locator, TableCellLocator):
                table_label = locator.contextual_label
                if locator.row_index > 0 and locator.expected_table_text:
                    first_row = locator.expected_table_text[0]
                    if locator.column_index < len(first_row):
                        table_header = first_row[locator.column_index] or None
            capacity = DestinationStructuralCapacity.from_slot(slot)
            contexts.append(TemplateSlotContext(
                slot_id=slot.slot_id,
                content_shape=ContentShape.for_slot(slot),
                heading_id=heading.heading_id if heading else None,
                heading_text=heading.visible_text if heading else None,
                heading_level=heading.level if heading else None,
                parent_heading_id=heading.parent_heading_id if heading else None,
                parent_subheading_id=(
                    heading.heading_id if heading and heading.level > 1
                    else heading.parent_subheading_id if heading else None
                ),
                locator_type=slot.locator_type,
                inline_prefix=inline_prefix,
                inline_suffix=inline_suffix,
                table_label=table_label,
                table_header=table_header,
                capacity_characters=slot.maximum_length,
                certification_state=CertificationState.CERTIFIED,
                required=(
                    slot.required
                    or template_identity_value(slot.template_id) == "project_pru"
                ),
                capacity_evidence=capacity,
            ))
        return tuple(contexts)


def build_slot_contexts(
    resolved: ResolvedTemplate,
    structure: TemplateStructure,
) -> tuple[TemplateSlotContext, ...]:
    return SlotContextBuilder().build(resolved, structure)


__all__ = [
    "ContentShape",
    "DestinationStructuralCapacity",
    "SlotContextBuilder",
    "TemplateSlotContext",
    "build_slot_contexts",
]
