"""Immutable contracts for the two fixed senior-supplied templates."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import PurePosixPath
import re


class TemplateId(str, Enum):
    """Application-owned publishing-template identities."""

    COMPANY_PROPOSAL = "company_proposal"
    PROJECT_PRU = "project_pru"


TemplateIdentity = TemplateId | str


def template_identity_value(identity: TemplateIdentity) -> str:
    value = getattr(identity, "value", identity)
    normalized = str(value).strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", normalized):
        raise ValueError("template identity must be lower snake case")
    return normalized


class FixedSkeletonOperation(str, Enum):
    """The complete mutation vocabulary permitted by fixed-skeleton policy."""

    REPLACE_EXISTING_TEXT = "REPLACE_EXISTING_TEXT"
    FILL_EXISTING_EMPTY_TABLE_CELL = "FILL_EXISTING_EMPTY_TABLE_CELL"
    FILL_EXISTING_EMPTY_PARAGRAPH = "FILL_EXISTING_EMPTY_PARAGRAPH"
    FILL_INLINE_PLACEHOLDER = "FILL_INLINE_PLACEHOLDER"


class LocatorType(str, Enum):
    TABLE_CELL = "TABLE_CELL"
    TEXT = "TEXT"
    EMPTY_PARAGRAPH = "EMPTY_PARAGRAPH"
    INLINE_TEXT_PLACEHOLDER = "INLINE_TEXT_PLACEHOLDER"
    ALTERNATE_CONTENT_MIRRORED_INLINE = "ALTERNATE_CONTENT_MIRRORED_INLINE"
    SECTION_BODY_PARAGRAPH = "SECTION_BODY_PARAGRAPH"


class ExpectedCurrentState(str, Enum):
    EMPTY_TABLE_CELL = "EMPTY_TABLE_CELL"
    EMPTY_PARAGRAPH = "EMPTY_PARAGRAPH"
    EXACT_TEXT = "EXACT_TEXT"
    INLINE_PLACEHOLDER = "INLINE_PLACEHOLDER"


class SemanticContentType(str, Enum):
    PLAIN_TEXT_SCALAR = "PLAIN_TEXT_SCALAR"
    IDENTIFIER = "IDENTIFIER"
    DATE_TEXT = "DATE_TEXT"


class ValueOwner(str, Enum):
    APPLICATION_OWNED = "APPLICATION_OWNED"
    USER_FACT = "USER_FACT"
    LLM_WORDING = "LLM_WORDING"


class CapacityStatus(str, Enum):
    KNOWN = "KNOWN"
    UNRESOLVED = "UNRESOLVED"


class VisualOverflowPolicy(str, Enum):
    """Rendered overflow behavior for an existing fixed-template slot."""

    ALLOW_NATURAL_REFLOW = "ALLOW_NATURAL_REFLOW"
    FAIL_ON_VISUAL_OVERFLOW = "FAIL_ON_VISUAL_OVERFLOW"


class AlignmentPolicy(str, Enum):
    """Paragraph alignment behavior permitted while filling a slot."""

    PRESERVE_EXISTING = "PRESERVE_EXISTING"
    JUSTIFY_NARRATIVE = "JUSTIFY_NARRATIVE"


class UnusableSlotClassification(str, Enum):
    """Why a structurally identifiable destination is not fillable."""

    UNUSABLE_VISUAL_STYLE = "UNUSABLE_VISUAL_STYLE"


class SlotState(str, Enum):
    REPLACEABLE = "REPLACEABLE"
    PROTECTED = "PROTECTED"


class ContentMode(str, Enum):
    """Whether a slot destination hosts a single scalar value or multi-paragraph narrative."""

    SCALAR = "scalar"
    NARRATIVE = "narrative"


@dataclass(frozen=True)
class TemplateDescriptor:
    template_id: TemplateIdentity
    version: str
    source_path: PurePosixPath
    sha256: str
    package_type: str
    slot_registry_id: str

    def __post_init__(self) -> None:
        template_identity_value(self.template_id)
        if not self.version.strip():
            raise ValueError("template version must be non-empty")
        if self.source_path.is_absolute() or ".." in self.source_path.parts:
            raise ValueError("template source path must remain repository-relative")
        if self.source_path.suffix.lower() != ".docx":
            raise ValueError("template source path must identify a DOCX package")
        if len(self.sha256) != 64 or any(
            character not in "0123456789abcdefABCDEF" for character in self.sha256
        ):
            raise ValueError("template SHA-256 must contain exactly 64 hexadecimal digits")
        if not self.slot_registry_id.strip():
            raise ValueError("slot registry identity must be non-empty")


@dataclass(frozen=True)
class TableCellLocator:
    package_part: str
    table_index: int
    table_sha256: str
    row_count: int
    column_count: int
    row_index: int
    column_index: int
    contextual_label: str
    expected_table_text: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class TextLocator:
    package_part: str
    expected_text: str
    occurrence_count: int
    expected_run_text: tuple[str, ...]
    parent_table_sha256: str | None = None
    expected_cell_paragraph_text: tuple[str, ...] = ()
    preceding_body_text: str | None = None
    following_body_text: str | None = None
    following_paragraph_has_page_break: bool | None = None
    # Optional exact run target for cleaned paragraphs containing multiple
    # independently certified text placeholders (for example TITLE/SUBTITLE).
    target_run_index: int | None = None

    def __post_init__(self) -> None:
        if self.target_run_index is not None and not (
            0 <= self.target_run_index < len(self.expected_run_text)
        ):
            raise ValueError("text locator target run is outside expected run structure")


@dataclass(frozen=True)
class EmptyParagraphLocator:
    package_part: str
    paragraph_sha256: str
    preceding_heading: str
    following_text: str
    expected_run_structure: tuple[tuple[str, ...], ...]
    expected_style: str | None
    page_break_run_index: int
    page_break_type: str


@dataclass(frozen=True)
class SectionBodyParagraphLocator:
    """One exact native empty body paragraph inside certified section bounds."""

    package_part: str
    body_child_index: int
    paragraph_sha256: str
    preceding_heading_body_child_index: int
    preceding_heading: str
    following_boundary_body_child_index: int
    following_boundary_text: str
    following_boundary_sha256: str
    expected_style: str | None
    expected_run_structure: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class InlineTextPlaceholderLocator:
    """Exact run-aware identity for one inline placeholder span."""

    package_part: str
    body_child_index: int
    paragraph_sha256: str
    visible_fixed_prefix: str
    xml_fixed_prefix: str
    placeholder_representation: str
    fixed_suffix: str
    occurrence_count: int
    placeholder_run_indices: tuple[int, ...]
    placeholder_text_node_indices: tuple[int, ...]
    run_property_hashes: tuple[str, ...]
    paragraph_property_hash: str
    numbering_label: str | None
    visual_capacity_points: float
    minimum_length: int
    maximum_length: int
    maximum_words: int
    allowed_character_policy: str
    required_value_type: str
    grounding_source: str
    fallback_behavior: str


@dataclass(frozen=True)
class AlternateContentMirroredInlineLocator:
    """Certified dual-branch tab placeholder inside one known AlternateContent.

    This intentionally supports only the cleaned Company Proposal Executive
    Summary shape: one Choice, one Fallback, and one exact underlined-tab run
    in each branch. It is not an arbitrary AlternateContent mutation API.
    """

    package_part: str
    body_child_index: int
    owning_paragraph_sha256: str
    alternate_content_xpath: str
    alternate_content_sha256: str
    expected_alternate_content_count: int
    expected_choice_count: int
    expected_fallback_count: int
    choice_target_xpath: str
    fallback_target_xpath: str
    choice_paragraph_sha256: str
    fallback_paragraph_sha256: str
    choice_run_property_hash: str
    fallback_run_property_hash: str
    expected_prefix: str
    expected_suffix: str
    placeholder_representation: str
    semantic_slot_id: str
    source_template_sha256: str
    visual_capacity_points: float
    minimum_length: int
    maximum_length: int
    maximum_words: int
    allowed_character_policy: str
    required_value_type: str
    grounding_source: str
    fallback_behavior: str

    def __post_init__(self) -> None:
        if self.expected_alternate_content_count != 1:
            raise ValueError("mirrored inline locator requires exactly one AlternateContent")
        if self.expected_choice_count != 1 or self.expected_fallback_count != 1:
            raise ValueError("mirrored inline locator requires one Choice and one Fallback")
        if self.placeholder_representation != "UNDERLINED_TAB":
            raise ValueError("mirrored inline locator supports only an underlined tab")
        if not self.semantic_slot_id.strip():
            raise ValueError("mirrored inline locator requires a semantic slot ID")


StructuralLocator = (
    TableCellLocator
    | TextLocator
    | EmptyParagraphLocator
    | InlineTextPlaceholderLocator
    | AlternateContentMirroredInlineLocator
    | SectionBodyParagraphLocator
)


@dataclass(frozen=True)
class SlotDefinition:
    slot_id: str
    template_id: TemplateIdentity
    template_version: str
    template_sha256: str
    package_part: str
    locator_type: LocatorType
    locator: StructuralLocator
    expected_current_state: ExpectedCurrentState
    allowed_operation: FixedSkeletonOperation
    semantic_content_type: SemanticContentType
    semantic_purpose: str
    required: bool
    value_owner: ValueOwner
    capacity_status: CapacityStatus
    visual_overflow_policy: VisualOverflowPolicy
    alignment_policy: AlignmentPolicy
    maximum_length: int | None
    preserve_formatting: bool
    slot_state: SlotState
    content_mode: ContentMode = ContentMode.SCALAR
    minimum_narrative_words: int = 50  # Hard floor for NARRATIVE only; compiler sets 0 on SCALAR
    minimum_narrative_paragraphs: int = 1

    def __post_init__(self) -> None:
        if not self.slot_id.strip():
            raise ValueError("slot ID must be non-empty")
        if self.package_part != self.locator.package_part:
            raise ValueError("slot and locator package parts disagree")
        if self.locator_type is LocatorType.TABLE_CELL and not isinstance(
            self.locator, TableCellLocator
        ):
            raise ValueError("table-cell slot requires a table-cell locator")
        if self.locator_type is LocatorType.TEXT and not isinstance(
            self.locator, TextLocator
        ):
            raise ValueError("text slot requires a text locator")
        if self.locator_type is LocatorType.EMPTY_PARAGRAPH and not isinstance(
            self.locator, EmptyParagraphLocator
        ):
            raise ValueError("empty-paragraph slot requires an empty-paragraph locator")
        if self.locator_type is LocatorType.SECTION_BODY_PARAGRAPH and not isinstance(
            self.locator, SectionBodyParagraphLocator
        ):
            raise ValueError("section-body slot requires a section-body paragraph locator")
        if self.locator_type is LocatorType.INLINE_TEXT_PLACEHOLDER and not isinstance(
            self.locator, InlineTextPlaceholderLocator
        ):
            raise ValueError("inline-placeholder slot requires an inline locator")
        if self.locator_type is LocatorType.ALTERNATE_CONTENT_MIRRORED_INLINE and not isinstance(
            self.locator, AlternateContentMirroredInlineLocator
        ):
            raise ValueError("mirrored-inline slot requires a mirrored AlternateContent locator")
        if isinstance(self.locator, AlternateContentMirroredInlineLocator) and (
            self.locator.semantic_slot_id != self.slot_id
            or self.locator.source_template_sha256.lower() != self.template_sha256.lower()
        ):
            raise ValueError("mirrored-inline locator identity differs from its certified slot")
        if not self.semantic_purpose.strip():
            raise ValueError("slot semantic purpose must be non-empty")
        if self.capacity_status is CapacityStatus.UNRESOLVED and self.maximum_length is not None:
            raise ValueError("unresolved capacity cannot declare a maximum length")
        if self.maximum_length is not None and self.maximum_length <= 0:
            raise ValueError("maximum length must be positive")
        if (
            not isinstance(self.minimum_narrative_paragraphs, int)
            or isinstance(self.minimum_narrative_paragraphs, bool)
            or self.minimum_narrative_paragraphs <= 0
        ):
            raise ValueError("minimum narrative paragraphs must be a positive integer")
        expected_overflow_policy = (
            VisualOverflowPolicy.ALLOW_NATURAL_REFLOW
            if self.locator_type in {
                LocatorType.EMPTY_PARAGRAPH,
                LocatorType.SECTION_BODY_PARAGRAPH,
            }
            else VisualOverflowPolicy.FAIL_ON_VISUAL_OVERFLOW
        )
        if self.visual_overflow_policy is not expected_overflow_policy:
            raise ValueError("slot overflow policy does not match its structural type")
        expected_alignment = (
            AlignmentPolicy.JUSTIFY_NARRATIVE
            if self.locator_type in {
                LocatorType.EMPTY_PARAGRAPH,
                LocatorType.SECTION_BODY_PARAGRAPH,
            }
            else AlignmentPolicy.PRESERVE_EXISTING
        )
        if self.alignment_policy is not expected_alignment:
            raise ValueError("slot alignment policy does not match its structural type")
        if not self.preserve_formatting or self.slot_state is not SlotState.REPLACEABLE:
            raise ValueError("registered slots must preserve formatting and be replaceable")
        if self.content_mode is ContentMode.NARRATIVE and self.locator_type not in {
            LocatorType.EMPTY_PARAGRAPH,
            LocatorType.SECTION_BODY_PARAGRAPH,
        }:
            raise ValueError("narrative content mode requires a certified body paragraph locator")
        expected_operation = {
            ExpectedCurrentState.EMPTY_TABLE_CELL:
                FixedSkeletonOperation.FILL_EXISTING_EMPTY_TABLE_CELL,
            ExpectedCurrentState.EMPTY_PARAGRAPH:
                FixedSkeletonOperation.FILL_EXISTING_EMPTY_PARAGRAPH,
            ExpectedCurrentState.EXACT_TEXT:
                FixedSkeletonOperation.REPLACE_EXISTING_TEXT,
            ExpectedCurrentState.INLINE_PLACEHOLDER:
                FixedSkeletonOperation.FILL_INLINE_PLACEHOLDER,
        }[self.expected_current_state]
        if self.allowed_operation is not expected_operation:
            raise ValueError("slot operation does not match its expected current state")


@dataclass(frozen=True)
class SlotRegistry:
    registry_id: str
    template_id: TemplateIdentity
    template_version: str
    template_sha256: str
    slots: tuple[SlotDefinition, ...]
    unusable_slots: tuple["UnusableSlot", ...] = ()

    def __post_init__(self) -> None:
        identifiers = [slot.slot_id for slot in self.slots]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("slot IDs must be unique within a registry")
        if any(
            template_identity_value(slot.template_id) != template_identity_value(self.template_id)
            or slot.template_version != self.template_version
            or slot.template_sha256.lower() != self.template_sha256.lower()
            for slot in self.slots
        ):
            raise ValueError("slot/template association mismatch")
        unusable_identifiers = [slot.slot_id for slot in self.unusable_slots]
        if len(unusable_identifiers) != len(set(unusable_identifiers)):
            raise ValueError("unusable slot IDs must be unique within a registry")
        if set(identifiers) & set(unusable_identifiers):
            raise ValueError("a slot cannot be both fillable and unusable")


@dataclass(frozen=True)
class UnusableSlot:
    slot_id: str
    classification: UnusableSlotClassification
    reason: str

    def __post_init__(self) -> None:
        if not self.slot_id.strip() or not self.reason.strip():
            raise ValueError("unusable slot identity and reason must be non-empty")


__all__ = [
    "AlignmentPolicy",
    "ContentMode",
    "CapacityStatus",
    "EmptyParagraphLocator",
    "ExpectedCurrentState",
    "FixedSkeletonOperation",
    "InlineTextPlaceholderLocator",
    "AlternateContentMirroredInlineLocator",
    "LocatorType",
    "SemanticContentType",
    "SectionBodyParagraphLocator",
    "SlotDefinition",
    "SlotRegistry",
    "SlotState",
    "StructuralLocator",
    "TableCellLocator",
    "TemplateDescriptor",
    "TemplateIdentity",
    "TemplateId",
    "TextLocator",
    "ValueOwner",
    "UnusableSlot",
    "UnusableSlotClassification",
    "VisualOverflowPolicy",
    "template_identity_value",
]
