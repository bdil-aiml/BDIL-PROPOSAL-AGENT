"""Fail-closed schema and bounded semantic validation for slot values."""

from __future__ import annotations

import re
from typing import Any, Mapping

from pydantic import ValidationError

from .contracts import (
    AlternateContentMirroredInlineLocator,
    ContentMode,
    InlineTextPlaceholderLocator, SlotDefinition, ValueOwner, template_identity_value,
)
from .generation_contracts import (
    NarrativeSlotValueResponse,
    SlotGenerationRequest,
    SlotValueOrigin,
    SlotValueResponse,
    ValidatedSlotValue,
    validate_narrative_plain_text,
    validate_single_paragraph_plain_text,
)
from .resolver import ResolvedTemplate, UnknownSlotError


class SlotValueValidationError(ValueError):
    """A provider or deterministic value is unsafe for its approved slot."""


_NUMBER_OR_IDENTIFIER = re.compile(
    r"(?<![A-Za-z0-9])(?:\d+(?:[.,]\d+)*(?:\s?(?:%|W|kW|MW|V|A|kg|km|kilometers?|mm))?|"
    r"(?=[A-Z0-9-]{3,}(?![A-Za-z0-9-]))(?=[A-Z0-9-]*\d)[A-Z0-9-]+)"
)
_KILOMETER_TOKEN = re.compile(r"^(\d+(?:[.,]\d+)*)\s*(?:km|kilometers?)$", re.IGNORECASE)


def _sensitive_tokens(value: str) -> set[str]:
    tokens = set()
    for match in _NUMBER_OR_IDENTIFIER.finditer(value):
        token = match.group(0).casefold()
        kilometer = _KILOMETER_TOKEN.fullmatch(token)
        tokens.add(f"{kilometer.group(1)} km" if kilometer else token)
    return tokens


def _validate_direct_plain_text(value: str) -> None:
    try:
        validate_single_paragraph_plain_text(value)
    except (TypeError, ValueError) as error:
        raise SlotValueValidationError("direct slot value is not safe plain text") from error


def _validate_certified_capacity(slot: SlotDefinition, value: str) -> None:
    if slot.maximum_length is not None and len(value) > slot.maximum_length and not isinstance(
        slot.locator, (InlineTextPlaceholderLocator, AlternateContentMirroredInlineLocator)
    ):
        raise SlotValueValidationError(
            f"slot value exceeds certified visual capacity: {slot.slot_id}"
        )
    if isinstance(
        slot.locator,
        (InlineTextPlaceholderLocator, AlternateContentMirroredInlineLocator),
    ):
        locator = slot.locator
        if isinstance(locator, InlineTextPlaceholderLocator) and not re.fullmatch(
            r"[A-Za-z0-9]+(?:[+\-/][A-Za-z0-9]+)*(?: [A-Za-z0-9]+(?:[+\-/][A-Za-z0-9]+)*)*",
            value,
        ):
            raise SlotValueValidationError("inline placeholder value violates its allowed character policy")
        if isinstance(locator, AlternateContentMirroredInlineLocator) and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9&+()'.,\-/]*(?: [A-Za-z0-9&+()'.,\-/]+)*",
            value,
        ):
            raise SlotValueValidationError("mirrored inline value violates its safe plain-text policy")
        if len(value) > locator.maximum_length or len(value.split()) > locator.maximum_words:
            raise SlotValueValidationError("INLINE_PLACEHOLDER_VISUAL_OVERFLOW")
        # The certified capacity is the usable remainder of the existing heading
        # line, measured in the Word-rendered source. Helvetica is a conservative
        # metric surrogate for the 15pt Trebuchet heading font.
        import pymupdf

        rendered_width = pymupdf.Font("helv").text_length(value, fontsize=15)
        if rendered_width > locator.visual_capacity_points:
            raise SlotValueValidationError("INLINE_PLACEHOLDER_VISUAL_OVERFLOW")


class SlotValueValidator:
    def validate_provider_payload(
        self,
        generation_request: SlotGenerationRequest,
        payload: Mapping[str, Any],
        resolved_template: ResolvedTemplate,
    ) -> ValidatedSlotValue:
        if not isinstance(payload, Mapping):
            raise SlotValueValidationError("slot provider payload must be a mapping")
        try:
            if generation_request.content_mode == "narrative":
                response = NarrativeSlotValueResponse.model_validate(payload)
            else:
                response = SlotValueResponse.model_validate(payload)
        except ValidationError as error:
            raise SlotValueValidationError("slot response schema validation failed") from error
        if response.request_id != generation_request.request_id:
            raise SlotValueValidationError("slot response request_id mismatch")
        if template_identity_value(response.template_id) != template_identity_value(generation_request.template_id):
            raise SlotValueValidationError("slot response template_id mismatch")
        if response.template_version != generation_request.template_version:
            raise SlotValueValidationError("slot response template version mismatch")
        if response.template_hash.lower() != generation_request.template_hash.lower():
            raise SlotValueValidationError("slot response template hash mismatch")
        if response.slot_id != generation_request.slot_id:
            raise SlotValueValidationError("slot response slot_id mismatch")
        try:
            registered_slot = resolved_template.slot(response.slot_id)
        except UnknownSlotError as error:
            raise SlotValueValidationError("slot response targets an absent destination") from error
        if registered_slot != generation_request.slot_definition:
            raise SlotValueValidationError("slot response contract does not match the registry")
        if registered_slot.value_owner is not ValueOwner.LLM_WORDING:
            raise SlotValueValidationError("provider cannot populate a deterministic slot")
        _validate_certified_capacity(registered_slot, response.value)
        label = response.slot_id.replace("_", " ").casefold() + ":"
        if response.value.casefold().startswith(label):
            raise SlotValueValidationError("slot response must not repeat the slot label")
        user_text = " ".join(fact.value for fact in generation_request.relevant_user_facts)
        for fact in generation_request.relevant_user_facts:
            if fact.preserve_exact and fact.value not in response.value:
                raise SlotValueValidationError(
                    f"exact user fact was not preserved: {fact.fact_id}"
                )
        user_tokens = _sensitive_tokens(user_text)
        output_tokens = _sensitive_tokens(response.value)
        unsupported_output_tokens = output_tokens - user_tokens
        if unsupported_output_tokens:
            raise SlotValueValidationError(
                "slot response introduced an identifier or quantity absent from user facts"
            )
        reference_text = " ".join(
            reference.content for reference in generation_request.bounded_reference_context
        )
        reference_only_tokens = _sensitive_tokens(reference_text) - user_tokens
        if output_tokens & reference_only_tokens:
            raise SlotValueValidationError(
                "slot response copied a detectable reference-only identifier or quantity"
            )
        return ValidatedSlotValue(
            slot_id=response.slot_id,
            value=response.value,
            value_owner=ValueOwner.LLM_WORDING,
            origin=SlotValueOrigin.LLM,
        )

    def validate_deterministic(
        self,
        slot: SlotDefinition,
        value: str,
        resolved_template: ResolvedTemplate,
    ) -> ValidatedSlotValue:
        registered = resolved_template.slot(slot.slot_id)
        if registered != slot:
            raise SlotValueValidationError("deterministic slot contract mismatch")
        if slot.value_owner not in {ValueOwner.APPLICATION_OWNED, ValueOwner.USER_FACT}:
            raise SlotValueValidationError("LLM wording slots are not deterministic")
        # Validate based on content_mode: narrative allows multi-paragraph, scalar requires single
        try:
            if slot.content_mode is ContentMode.NARRATIVE:
                validate_narrative_plain_text(value)
            else:
                _validate_direct_plain_text(value)
        except (TypeError, ValueError) as error:
            raise SlotValueValidationError(f"deterministic value is not valid plain text: {slot.slot_id}") from error
        _validate_certified_capacity(slot, value)
        return ValidatedSlotValue(
            slot_id=slot.slot_id,
            value=value,
            value_owner=slot.value_owner,
            origin=(
                SlotValueOrigin.APPLICATION
                if slot.value_owner is ValueOwner.APPLICATION_OWNED
                else SlotValueOrigin.USER
            ),
        )


__all__ = ["SlotValueValidationError", "SlotValueValidator"]
