"""Immutable Phase 2B request, slot-generation, response, and report contracts."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Mapping
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .contracts import (
    CapacityStatus, SlotDefinition, TemplateId, TemplateIdentity, ValueOwner,
    template_identity_value,
)
from .catalog import TemplateSelection
from .authoring_length import AuthoringLengthMetadata, PreferredLengthGuidance
from .generation_style_context import GenerationStyleContext
from .effective_content_planner import TemplateSlotContentPlan
from .slot_context import TemplateSlotContext


def validate_single_paragraph_plain_text(value: str) -> str:
    """Validate text without normalizing or silently rewriting provider output."""

    import re

    if not isinstance(value, str) or not value:
        raise ValueError("slot value must be non-empty text")
    if value != value.strip():
        raise ValueError("slot value must be normalized without surrounding whitespace")
    if "\n" in value or "\r" in value:
        raise ValueError("slot value must be one existing paragraph")
    if "\t" in value or any(ord(character) < 32 for character in value):
        raise ValueError("slot value cannot contain tabs or control characters")
    lowered = value.lower()
    forbidden = ("**", "__", "`", "<table", "</table", "|", "# ")
    if any(marker in lowered for marker in forbidden):
        raise ValueError("slot value contains forbidden structural or Markdown syntax")
    if value.startswith(("#", "- ", "* ", "+ ", "> ")):
        raise ValueError("slot value cannot be a heading or list")
    if re.match(r"^\d+[.)]\s", value):
        raise ValueError("slot value cannot be a numbered list")
    if any(
        re.search(pattern, value)
        for pattern in (
            r"!\[[^\]]*\]\([^)]*\)",
            r"\[[^\]]+\]\([^)]*\)",
            r"\*[^*]+\*",
            r"(?<!\w)_[^_]+_(?!\w)",
            r"<[A-Za-z/][^>]*>",
            r"^(?:---|\*\*\*|___)$",
        )
    ):
        raise ValueError("slot value contains forbidden Markdown or HTML syntax")
    return value


def validate_narrative_plain_text(value: str) -> str:
    """Validate narrative multi-paragraph text; surrounding whitespace is normalized."""

    if not isinstance(value, str) or not value:
        raise ValueError("slot value must be non-empty text")
    value = value.strip()
    if not value:
        raise ValueError("slot value must be non-empty text")
    if "\r" in value:
        raise ValueError("slot value must use standard newline formatting")
    paragraphs = value.split("\n\n")
    if not paragraphs or any(not p.strip() or p != p.strip() for p in paragraphs):
        raise ValueError("narrative paragraphs must be non-empty and separated by double newlines")
    for paragraph in paragraphs:
        if "\n" in paragraph:
            raise ValueError("narrative paragraphs must be separated by double newlines")
        validate_single_paragraph_plain_text(paragraph)
    return value


class _FrozenContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)


class ReferenceUsageMode(str, Enum):
    USER_ONLY = "USER_ONLY"
    AUTHORING_CONTEXT = "AUTHORING_CONTEXT"


class SlotValueOrigin(str, Enum):
    APPLICATION = "APPLICATION"
    USER = "USER"
    LLM = "LLM"


class GenerationStatus(str, Enum):
    NO_APPROVED_FILLABLE_SLOTS = "NO_APPROVED_FILLABLE_SLOTS"
    NO_MAPPED_INPUT = "NO_MAPPED_INPUT"
    VALIDATED_SLOT_VALUES = "VALIDATED_SLOT_VALUES"
    PARTIAL = "PARTIAL"
    VALIDATION_FAILED = "VALIDATION_FAILED"


class StructuredUserFact(_FrozenContract):
    fact_id: str = Field(min_length=1)
    target_slot_id: str = Field(min_length=1)
    value: str = Field(min_length=1)
    preserve_exact: bool = False

    @field_validator("fact_id", "target_slot_id", "value")
    @classmethod
    def require_normalized_text(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("structured fact text must not have surrounding whitespace")
        return value


class ApplicationSlotValue(_FrozenContract):
    slot_id: str = Field(min_length=1)
    value: str = Field(min_length=1)

    @field_validator("slot_id", "value")
    @classmethod
    def require_normalized_text(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("application value must not have surrounding whitespace")
        return value


class AuthoringReference(_FrozenContract):
    reference_id: str = Field(min_length=1)
    document_role: Literal["REFERENCE_KNOWLEDGE"]
    context_kind: Literal["AUTHORING_CONTEXT"]
    content: str = Field(min_length=1, max_length=2000)
    length_metadata: AuthoringLengthMetadata | None = None


class FixedTemplateGenerationRequest(_FrozenContract):
    """Application-owned request produced after explicit template selection."""

    request_id: UUID = Field(default_factory=uuid4)
    template_id: TemplateIdentity
    raw_user_input: str = Field(min_length=1)
    structured_user_facts: tuple[StructuredUserFact, ...] = ()
    application_values: tuple[ApplicationSlotValue, ...] = ()
    reference_usage_mode: ReferenceUsageMode = ReferenceUsageMode.USER_ONLY
    authoring_references: tuple[AuthoringReference, ...] = Field(default=(), max_length=3)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="after")
    def validate_request(self) -> "FixedTemplateGenerationRequest":
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware")
        fact_ids = tuple(fact.fact_id for fact in self.structured_user_facts)
        if len(fact_ids) != len(set(fact_ids)):
            raise ValueError("structured fact IDs must be unique")
        application_slots = tuple(item.slot_id for item in self.application_values)
        if len(application_slots) != len(set(application_slots)):
            raise ValueError("application slot values must be unique")
        reference_ids = tuple(item.reference_id for item in self.authoring_references)
        if len(reference_ids) != len(set(reference_ids)):
            raise ValueError("authoring reference IDs must be unique")
        if (
            self.reference_usage_mode is ReferenceUsageMode.USER_ONLY
            and self.authoring_references
        ):
            raise ValueError("USER_ONLY requests cannot carry reference context")
        return self

    @classmethod
    def create(
        cls,
        *,
        template_selection: TemplateSelection | TemplateIdentity,
        raw_user_input: str,
        structured_user_facts: tuple[StructuredUserFact, ...] = (),
        application_values: tuple[ApplicationSlotValue, ...] = (),
        reference_usage_mode: ReferenceUsageMode = ReferenceUsageMode.USER_ONLY,
        authoring_references: tuple[AuthoringReference, ...] = (),
    ) -> "FixedTemplateGenerationRequest":
        """Create application-owned identity fields after strict user selection."""

        selected = (
            str(template_selection.template_key)
            if isinstance(template_selection, TemplateSelection)
            else template_selection
        )
        if not isinstance(selected, (str, TemplateId)):
            raise ValueError("template selection must be a catalog TemplateKey")
        try:
            selected_key = template_identity_value(selected)
        except (TypeError, ValueError) as exc:
            raise ValueError("template selection must be a catalog TemplateKey") from exc
        try:
            template_id = TemplateId(selected_key)
        except ValueError:
            template_id = selected_key
        return cls(
            template_id=template_id,
            raw_user_input=raw_user_input,
            structured_user_facts=structured_user_facts,
            application_values=application_values,
            reference_usage_mode=reference_usage_mode,
            authoring_references=authoring_references,
        )


class UnmappedUserInformation(_FrozenContract):
    source: Literal["raw_user_input", "structured_user_fact", "application_value"]
    text: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class NormalizedProjectFacts(_FrozenContract):
    raw_user_input: str
    normalized_facts: tuple[StructuredUserFact, ...]
    mapped_facts: tuple[StructuredUserFact, ...]
    application_values: tuple[ApplicationSlotValue, ...]
    unsupported_unmapped: tuple[UnmappedUserInformation, ...]


class SlotGenerationRequest(_FrozenContract):
    request_id: UUID
    template_id: TemplateIdentity
    template_version: str
    template_hash: str
    slot_id: str
    slot_definition: SlotDefinition
    value_owner: ValueOwner
    relevant_user_facts: tuple[StructuredUserFact, ...]
    raw_user_input: str
    bounded_reference_context: tuple[AuthoringReference, ...]
    content_requirements: tuple[str, ...]
    plain_text_required: Literal[True] = True
    capacity_status: CapacityStatus
    unsupported_input_context: tuple[UnmappedUserInformation, ...]
    heading_id: str
    heading_path: tuple[str, ...]
    semantic_role: str
    approved_technical_evidence: tuple[str, ...] = ()
    length_guidance: PreferredLengthGuidance
    alignment_policy: Literal["JUSTIFY"] = "JUSTIFY"
    content_mode: Literal["scalar", "narrative"] = "scalar"
    template_context: TemplateSlotContext | None = None
    content_plan: TemplateSlotContentPlan | None = None
    generation_style_context: GenerationStyleContext | None = None

    @model_validator(mode="after")
    def validate_identity(self) -> "SlotGenerationRequest":
        slot = self.slot_definition
        if (
            slot.slot_id != self.slot_id
            or template_identity_value(slot.template_id) != template_identity_value(self.template_id)
            or slot.template_version != self.template_version
            or slot.template_sha256.lower() != self.template_hash.lower()
            or slot.value_owner is not self.value_owner
        ):
            raise ValueError("slot-generation identity does not match the slot definition")
        if slot.content_mode.value != self.content_mode:
            raise ValueError("slot-generation content_mode does not match the slot definition")
        if self.template_context is not None and self.template_context.slot_id != self.slot_id:
            raise ValueError("template context belongs to a different slot")
        if self.content_plan is not None and self.content_plan.slot_id != self.slot_id:
            raise ValueError("content plan belongs to a different slot")
        if self.value_owner is not ValueOwner.LLM_WORDING:
            raise ValueError("only LLM_WORDING slots may create generation requests")
        if not self.relevant_user_facts:
            raise ValueError("slot generation requires relevant current-project facts")
        if any(fact.target_slot_id != self.slot_id for fact in self.relevant_user_facts):
            raise ValueError("relevant facts must target exactly the requested slot")
        return self


class SlotPromptPackage(_FrozenContract):
    request_id: UUID
    template_id: TemplateIdentity
    template_version: str
    template_hash: str = Field(pattern=r"^[0-9A-Fa-f]{64}$")
    slot_id: str
    system_prompt: str = Field(min_length=1)
    user_prompt: str = Field(min_length=1)
    expected_output_model: type[BaseModel]
    heading_id: str
    heading_path: tuple[str, ...]
    semantic_role: str
    assigned_user_facts: tuple[str, ...]
    approved_technical_evidence: tuple[str, ...]
    preferred_word_count: int | None
    acceptable_word_count_min: int | None
    acceptable_word_count_max: int | None
    reference_sample_count: int
    reference_confidence: float
    length_guidance_source: str
    unsupported_missing_facts: tuple[str, ...]
    alignment_policy: str
    overflow_policy: str
    minimum_paragraphs: int = Field(default=1, ge=1)
    target_paragraphs: int = Field(default=1, ge=1)
    maximum_paragraphs: int = Field(default=1, ge=1)


class SlotValueResponse(_FrozenContract):
    request_id: UUID
    template_id: TemplateIdentity
    template_version: str = Field(min_length=1)
    template_hash: str = Field(pattern=r"^[0-9A-Fa-f]{64}$")
    slot_id: str = Field(min_length=1)
    value: str = Field(min_length=1)

    @field_validator("value")
    @classmethod
    def validate_plain_single_paragraph(cls, value: str) -> str:
        return validate_single_paragraph_plain_text(value)


class NarrativeSlotValueResponse(_FrozenContract):
    request_id: UUID
    template_id: TemplateIdentity
    template_version: str = Field(min_length=1)
    template_hash: str = Field(pattern=r"^[0-9A-Fa-f]{64}$")
    slot_id: str = Field(min_length=1)
    value: str = Field(min_length=1)

    @field_validator("value")
    @classmethod
    def validate_plain_narrative(cls, value: str) -> str:
        return validate_narrative_plain_text(value)


class ValidatedSlotValue(_FrozenContract):
    slot_id: str
    value: str
    value_owner: ValueOwner
    origin: SlotValueOrigin


class ValidationFailure(_FrozenContract):
    slot_id: str
    message: str


class FixedTemplateGenerationResult(_FrozenContract):
    request_id: UUID
    template_id: TemplateIdentity
    raw_user_input: str
    status: GenerationStatus
    normalized_facts: tuple[StructuredUserFact, ...]
    mapped_user_facts: tuple[StructuredUserFact, ...]
    mapped_deterministic_fields: tuple[ValidatedSlotValue, ...]
    mapped_llm_slots: tuple[ValidatedSlotValue, ...]
    unsupported_unmapped_input: tuple[UnmappedUserInformation, ...]
    excluded_slots: tuple[str, ...]
    missing_required_facts: tuple[str, ...]
    unresolved_capacity_warnings: tuple[str, ...]
    validation_failures: tuple[ValidationFailure, ...]


ProviderPayload = Mapping[str, Any]


__all__ = [
    "ApplicationSlotValue",
    "AuthoringReference",
    "FixedTemplateGenerationRequest",
    "FixedTemplateGenerationResult",
    "GenerationStatus",
    "NarrativeSlotValueResponse",
    "NormalizedProjectFacts",
    "ProviderPayload",
    "ReferenceUsageMode",
    "SlotGenerationRequest",
    "SlotPromptPackage",
    "SlotValueOrigin",
    "SlotValueResponse",
    "StructuredUserFact",
    "UnmappedUserInformation",
    "ValidatedSlotValue",
    "ValidationFailure",
    "validate_narrative_plain_text",
    "validate_single_paragraph_plain_text",
]
