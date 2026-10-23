"""Source-grounded natural-language understanding for approved template slots."""

from __future__ import annotations

import json
from enum import Enum
from typing import Any, Literal, Mapping, Protocol, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .contracts import (
    SemanticContentType, TemplateIdentity, ValueOwner, template_identity_value,
)
from .generation_contracts import (
    FixedTemplateGenerationRequest,
    StructuredUserFact,
    UnmappedUserInformation,
)
from .resolver import ResolvedTemplate


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MappingStatus(str, Enum):
    CERTAIN = "CERTAIN"
    AMBIGUOUS = "AMBIGUOUS"
    UNMAPPED = "UNMAPPED"


class ApprovedSlotSummary(_FrozenModel):
    slot_id: str
    semantic_purpose: str
    value_owner: ValueOwner
    semantic_content_type: SemanticContentType


class InputUnderstandingRequest(_FrozenModel):
    request_id: UUID
    template_id: TemplateIdentity
    template_version: str
    template_hash: str = Field(pattern=r"^[0-9A-Fa-f]{64}$")
    raw_user_input: str = Field(min_length=1)
    approved_slots: tuple[ApprovedSlotSummary, ...]
    application_owned_slot_ids: tuple[str, ...]
    already_mapped_slot_ids: tuple[str, ...] = ()


class InputUnderstandingPrompt(_FrozenModel):
    request_id: UUID
    template_id: TemplateIdentity
    template_version: str
    template_hash: str = Field(pattern=r"^[0-9A-Fa-f]{64}$")
    system_prompt: str
    user_prompt: str
    expected_output_model: type[BaseModel]

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)


class UnderstoodFact(_FrozenModel):
    fact_id: str = Field(min_length=1)
    value: str = Field(min_length=1)
    source_text: str = Field(min_length=1)
    source_start: int = Field(ge=0)
    source_end: int = Field(gt=0)
    proposed_slot_id: str | None = None
    fact_owner: Literal[ValueOwner.USER_FACT]
    preserve_exact: bool = False
    mapping_status: MappingStatus
    confidence: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_mapping_shape(self) -> "UnderstoodFact":
        if self.source_end <= self.source_start:
            raise ValueError("source span end must follow its start")
        if self.mapping_status is MappingStatus.CERTAIN and not self.proposed_slot_id:
            raise ValueError("certain mappings require a proposed slot ID")
        if self.mapping_status is not MappingStatus.CERTAIN and self.confidence >= 1.0:
            raise ValueError("ambiguous/unmapped facts cannot claim absolute confidence")
        return self


class UnmappedSourceSpan(_FrozenModel):
    source_text: str = Field(min_length=1)
    source_start: int = Field(ge=0)
    source_end: int = Field(gt=0)
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_span(self) -> "UnmappedSourceSpan":
        if self.source_end <= self.source_start:
            raise ValueError("source span end must follow its start")
        return self


class InputUnderstandingResponse(_FrozenModel):
    request_id: UUID
    template_id: TemplateIdentity
    template_version: str
    template_hash: str = Field(pattern=r"^[0-9A-Fa-f]{64}$")
    extracted_facts: tuple[UnderstoodFact, ...] = ()
    unmapped_source_spans: tuple[UnmappedSourceSpan, ...] = ()
    ambiguities: tuple[str, ...] = ()


class InputUnderstandingResult(_FrozenModel):
    accepted_facts: tuple[StructuredUserFact, ...]
    accepted_source_spans: tuple[tuple[int, int], ...]
    unresolved_information: tuple[UnmappedUserInformation, ...]
    rejected_fact_ids: tuple[str, ...]


class InputUnderstandingError(ValueError):
    pass


@runtime_checkable
class InputUnderstandingProvider(Protocol):
    @property
    def provider_name(self) -> str:
        ...

    def understand(self, prompt: InputUnderstandingPrompt) -> Mapping[str, Any]:
        ...


class InputUnderstandingPromptComposer:
    _SYSTEM = "\n".join(
        (
            "Extract only facts explicitly supported by the supplied raw user input.",
            "Map only to the listed approved slot IDs and never create another slot.",
            "Do not choose or change the template and do not emit filesystem paths.",
            "Do not create sections, headings, paragraphs, tables, rows, modules, diagrams, operations, or OOXML locators.",
            "Never invent missing values, identifiers, quantities, names, dates, or specifications.",
            "Quote every fact's exact supporting source text and exact character offsets.",
            "Mark uncertain mappings AMBIGUOUS and preserve unsupported material as unmapped.",
            "Never map application-owned slots; report mentions of them as unmapped policy candidates.",
            "Return only JSON conforming to InputUnderstandingResponse.",
        )
    )

    def compose(self, request: InputUnderstandingRequest) -> InputUnderstandingPrompt:
        slots = "\n".join(
            f"- {slot.slot_id}: {slot.semantic_purpose} (owner={slot.value_owner.value}, type={slot.semantic_content_type.value})"
            for slot in request.approved_slots
        ) or "- None"
        user_prompt = "\n\n".join(
            (
                "[TEMPLATE]\n"
                f"TemplateKey: {template_identity_value(request.template_id)}\n"
                f"Version: {request.template_version}\nHash: {request.template_hash}",
                "[APPROVED_SLOTS]\n" + slots,
                "[APPLICATION_OWNED_SLOTS_NOT_MODEL_WRITABLE]\n"
                + (", ".join(request.application_owned_slot_ids) or "None"),
                "[ALREADY_MAPPED_SLOTS]\n"
                + (", ".join(request.already_mapped_slot_ids) or "None"),
                "[IMMUTABLE_TEMPLATE_RULE]\nOnly map source-supported facts; no document structure may be created.",
                "[RAW_USER_INPUT]\n" + request.raw_user_input,
                "[OUTPUT_SCHEMA]\n"
                + json.dumps(InputUnderstandingResponse.model_json_schema(), sort_keys=True),
            )
        )
        return InputUnderstandingPrompt(
            request_id=request.request_id,
            template_id=request.template_id,
            template_version=request.template_version,
            template_hash=request.template_hash,
            system_prompt=self._SYSTEM,
            user_prompt=user_prompt,
            expected_output_model=InputUnderstandingResponse,
        )


class InputUnderstandingValidator:
    def validate(
        self,
        request: InputUnderstandingRequest,
        payload: Mapping[str, Any],
        resolved: ResolvedTemplate,
    ) -> InputUnderstandingResult:
        try:
            response = InputUnderstandingResponse.model_validate(payload)
        except ValidationError as error:
            raise InputUnderstandingError("input-understanding schema validation failed") from error
        if response.request_id != request.request_id:
            raise InputUnderstandingError("input-understanding request_id mismatch")
        if template_identity_value(response.template_id) != template_identity_value(request.template_id):
            raise InputUnderstandingError("input-understanding template_id mismatch")
        if response.template_version != request.template_version:
            raise InputUnderstandingError("input-understanding template version mismatch")
        if response.template_hash.lower() != request.template_hash.lower():
            raise InputUnderstandingError("input-understanding template hash mismatch")

        approved = {slot.slot_id: slot for slot in resolved.slot_registry.slots}
        accepted: list[StructuredUserFact] = []
        accepted_spans: list[tuple[int, int]] = []
        unresolved: list[UnmappedUserInformation] = []
        rejected: list[str] = []
        mapped_by_slot: dict[str, UnderstoodFact] = {}
        values_by_slot: dict[str, set[str]] = {}
        for candidate in response.extracted_facts:
            if candidate.mapping_status is MappingStatus.CERTAIN and candidate.proposed_slot_id:
                values_by_slot.setdefault(candidate.proposed_slot_id, set()).add(
                    candidate.value
                )
        contradictory_slots = {
            slot_id for slot_id, values in values_by_slot.items() if len(values) > 1
        }

        for fact in response.extracted_facts:
            reason = self._rejection_reason(fact, request, approved)
            if fact.proposed_slot_id in contradictory_slots:
                reason = "duplicate contradictory mapping to one scalar slot"
            if reason is None:
                prior = mapped_by_slot.get(fact.proposed_slot_id or "")
                if prior is not None and prior.value != fact.value:
                    reason = "duplicate contradictory mapping to one scalar slot"
            if reason is not None:
                rejected.append(fact.fact_id)
                unresolved.append(
                    UnmappedUserInformation(
                        source="raw_user_input",
                        text=fact.source_text,
                        reason=reason,
                    )
                )
                continue
            assert fact.proposed_slot_id is not None
            mapped_by_slot[fact.proposed_slot_id] = fact
            accepted.append(
                StructuredUserFact(
                    fact_id=fact.fact_id,
                    target_slot_id=fact.proposed_slot_id,
                    value=fact.value,
                    preserve_exact=fact.preserve_exact,
                )
            )
            accepted_spans.append((fact.source_start, fact.source_end))

        for span in response.unmapped_source_spans:
            reason = self._span_error(
                request.raw_user_input, span.source_text, span.source_start, span.source_end
            )
            unresolved.append(
                UnmappedUserInformation(
                    source="raw_user_input",
                    text=span.source_text,
                    reason=reason or span.reason,
                )
            )
        unresolved.extend(
            UnmappedUserInformation(
                source="raw_user_input", text=ambiguity, reason="ambiguous mapping"
            )
            for ambiguity in response.ambiguities
        )
        return InputUnderstandingResult(
            accepted_facts=tuple(accepted),
            accepted_source_spans=tuple(accepted_spans),
            unresolved_information=tuple(unresolved),
            rejected_fact_ids=tuple(rejected),
        )

    @classmethod
    def _rejection_reason(
        cls,
        fact: UnderstoodFact,
        request: InputUnderstandingRequest,
        approved: dict[str, Any],
    ) -> str | None:
        span_error = cls._span_error(
            request.raw_user_input, fact.source_text, fact.source_start, fact.source_end
        )
        if span_error:
            return span_error
        if fact.value.casefold() not in fact.source_text.casefold():
            return "fact value is not traceable to its supporting source text"
        if fact.mapping_status is not MappingStatus.CERTAIN:
            return "mapping is ambiguous or unresolved"
        slot = approved.get(fact.proposed_slot_id)
        if slot is None:
            return "proposed slot is absent from the selected approved registry"
        if slot.value_owner is ValueOwner.APPLICATION_OWNED:
            return "model cannot populate an application-owned slot"
        if slot.value_owner not in {ValueOwner.USER_FACT, ValueOwner.LLM_WORDING}:
            return "proposed fact ownership is not permitted by the slot contract"
        if fact.proposed_slot_id in request.already_mapped_slot_ids:
            return "slot was already mapped deterministically"
        return None

    @staticmethod
    def _span_error(raw: str, source_text: str, start: int, end: int) -> str | None:
        if end > len(raw) or raw[start:end] != source_text:
            return "supporting source span is not exact raw user input"
        return None


def build_understanding_request(
    request: FixedTemplateGenerationRequest,
    resolved: ResolvedTemplate,
    *,
    already_mapped_slot_ids: tuple[str, ...],
) -> InputUnderstandingRequest:
    slots = tuple(
        ApprovedSlotSummary(
            slot_id=slot.slot_id,
            semantic_purpose=slot.semantic_purpose,
            value_owner=slot.value_owner,
            semantic_content_type=slot.semantic_content_type,
        )
        for slot in resolved.slot_registry.slots
        if slot.value_owner is not ValueOwner.APPLICATION_OWNED
    )
    application_owned = tuple(
        slot.slot_id
        for slot in resolved.slot_registry.slots
        if slot.value_owner is ValueOwner.APPLICATION_OWNED
    )
    return InputUnderstandingRequest(
        request_id=request.request_id,
        template_id=request.template_id,
        template_version=resolved.descriptor.version,
        template_hash=resolved.descriptor.sha256,
        raw_user_input=request.raw_user_input,
        approved_slots=slots,
        application_owned_slot_ids=application_owned,
        already_mapped_slot_ids=already_mapped_slot_ids,
    )


__all__ = [
    "ApprovedSlotSummary",
    "InputUnderstandingError",
    "InputUnderstandingPrompt",
    "InputUnderstandingPromptComposer",
    "InputUnderstandingProvider",
    "InputUnderstandingRequest",
    "InputUnderstandingResponse",
    "InputUnderstandingResult",
    "InputUnderstandingValidator",
    "MappingStatus",
    "UnderstoodFact",
    "UnmappedSourceSpan",
    "build_understanding_request",
]
