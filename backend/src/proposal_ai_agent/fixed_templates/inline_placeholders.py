"""Certified Part M inventory for inline blanks in the Company Proposal package."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .template_outline import DestinationKind


class FillabilityClassification(str, Enum):
    FILLABLE_INLINE_PLACEHOLDER = "FILLABLE_INLINE_PLACEHOLDER"
    EXCLUDED_INLINE_CANDIDATE = "EXCLUDED_INLINE_CANDIDATE"
    DECORATIVE_OR_LAYOUT = "DECORATIVE_OR_LAYOUT"


@dataclass(frozen=True)
class InlinePlaceholderInventoryRecord:
    visible_context: str
    fixed_prefix: str
    placeholder_representation: str
    fixed_suffix: str
    package_part: str
    destination_kind: DestinationKind
    proposed_slot_id: str | None
    classification: FillabilityClassification
    capacity: str
    certification_result: str
    exclusion_reason: str | None = None


COMPANY_PROPOSAL_INLINE_PLACEHOLDER_INVENTORY = (
    InlinePlaceholderInventoryRecord(
        "This proposal presents ... Bharati Exicom and ____ , aimed",
        "This proposal presents a strategic collaboration framework between Bharati Exicom and",
        "UNDERLINED_TAB_IN_ALTERNATECONTENT_CHOICE_AND_FALLBACK",
        ", aimed",
        "word/document.xml",
        DestinationKind.INLINE_TEXT_PLACEHOLDER,
        "collaboration_partner_name",
        FillabilityClassification.FILLABLE_INLINE_PLACEHOLDER,
        "150.0pt; 1-40 characters; maximum 5 words",
        "CERTIFIED_MIRRORED_CHOICE_AND_FALLBACK",
    ),
    InlinePlaceholderInventoryRecord(
        "at ____ . Bharati Exicom offers",
        "at",
        "UNDERLINED_TAB_IN_ALTERNATECONTENT_CHOICE_AND_FALLBACK",
        ". Bharati Exicom offers",
        "word/document.xml",
        DestinationKind.INLINE_TEXT_PLACEHOLDER,
        "collaboration_objective",
        FillabilityClassification.FILLABLE_INLINE_PLACEHOLDER,
        "150.0pt; 1-48 characters; maximum 7 words",
        "CERTIFIED_MIRRORED_CHOICE_AND_FALLBACK",
    ),
    InlinePlaceholderInventoryRecord(
        "Bharati Exicom offers ____ direct access",
        "Bharati Exicom offers",
        "UNDERLINED_TAB_IN_ALTERNATECONTENT_CHOICE_AND_FALLBACK",
        "direct access to the Indian defence establishment",
        "word/document.xml",
        DestinationKind.INLINE_TEXT_PLACEHOLDER,
        "institutional_access_qualifier",
        FillabilityClassification.FILLABLE_INLINE_PLACEHOLDER,
        "150.0pt; 1-32 characters; maximum 5 words",
        "CERTIFIED_MIRRORED_CHOICE_AND_FALLBACK",
    ),
    InlinePlaceholderInventoryRecord(
        "This collaboration positions ____ not merely as",
        "This collaboration positions",
        "UNDERLINED_TAB_IN_ALTERNATECONTENT_CHOICE_AND_FALLBACK",
        "not merely as a connectivity provider",
        "word/document.xml",
        DestinationKind.INLINE_TEXT_PLACEHOLDER,
        "positioned_partner_name",
        FillabilityClassification.FILLABLE_INLINE_PLACEHOLDER,
        "150.0pt; 1-40 characters; maximum 5 words",
        "CERTIFIED_MIRRORED_CHOICE_AND_FALLBACK",
    ),
    InlinePlaceholderInventoryRecord(
        "8. Defence Applications with ____ Integration",
        "8. Defence Applications with",
        "UNDERLINED_TAB",
        "Integration",
        "word/document.xml",
        DestinationKind.INLINE_TEXT_PLACEHOLDER,
        "defence_application_integration_type",
        FillabilityClassification.FILLABLE_INLINE_PLACEHOLDER,
        "180.0pt; 1-24 characters; maximum 3 words",
        "CERTIFIED",
    ),
    InlinePlaceholderInventoryRecord(
        "9. Civil Applications with ____ Integration",
        "9. Civil Applications with",
        "UNDERLINED_PRESERVED_SPACES:13",
        "Integration",
        "word/document.xml",
        DestinationKind.INLINE_TEXT_PLACEHOLDER,
        "civil_application_integration_type",
        FillabilityClassification.FILLABLE_INLINE_PLACEHOLDER,
        "180.0pt; 1-24 characters; maximum 3 words",
        "CERTIFIED",
    ),
    InlinePlaceholderInventoryRecord(
        "11. Strategic Value ____",
        "11. Strategic Value",
        "UNDERLINED_TAB",
        "",
        "word/document.xml",
        DestinationKind.INLINE_TEXT_PLACEHOLDER,
        "strategic_value_for",
        FillabilityClassification.FILLABLE_INLINE_PLACEHOLDER,
        "180.0pt; 1-32 characters; maximum 5 words",
        "CERTIFIED",
    ),
    InlinePlaceholderInventoryRecord(
        "Table-of-contents dotted/underscore leaders",
        "",
        "TAB_LEADERS",
        "",
        "word/document.xml",
        DestinationKind.NONE,
        None,
        FillabilityClassification.DECORATIVE_OR_LAYOUT,
        "NOT_APPLICABLE",
        "EXCLUDED",
        "GENERATED_TOC_NAVIGATION_AND_DECORATIVE_LEADERS",
    ),
    InlinePlaceholderInventoryRecord(
        "BHARATI|EXICOM || CONFIDENTIAL",
        "",
        "HEADER_LAYOUT_TABS",
        "",
        "word/header1.xml; word/header3.xml",
        DestinationKind.NONE,
        None,
        FillabilityClassification.DECORATIVE_OR_LAYOUT,
        "NOT_APPLICABLE",
        "EXCLUDED",
        "HEADER_LAYOUT_NOT_AUTOMATIC_MUTATION",
    ),
)


__all__ = [
    "COMPANY_PROPOSAL_INLINE_PLACEHOLDER_INVENTORY",
    "FillabilityClassification",
    "InlinePlaceholderInventoryRecord",
]
