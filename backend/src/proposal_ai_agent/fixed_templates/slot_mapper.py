"""Deterministic validated-value to replacement-only binding-plan mapping."""

from __future__ import annotations

from .binding_contracts import ReplacementOnlyBindingPlan, ReplacementOperation
from .contracts import (
    CapacityStatus, ContentMode, FixedSkeletonOperation, TextLocator, ValueOwner,
    template_identity_value,
)
from .generation_contracts import (
    FixedTemplateGenerationResult,
    GenerationStatus,
    SlotValueOrigin,
    ValidatedSlotValue,
    validate_narrative_plain_text,
    validate_single_paragraph_plain_text,
)
from .resolver import ResolvedTemplate
from .catalog import TemplateCapability


class SlotMappingError(ValueError):
    pass


class NoApprovedFillableSlotsError(SlotMappingError):
    pass


_ALLOWED_OPERATIONS = frozenset(FixedSkeletonOperation)
_PROTECTED_INVARIANTS = (
    "package_part_set",
    "content_types",
    "relationships",
    "headers_footers",
    "styles_numbering_themes_settings",
    "section_properties",
    "page_breaks",
    "table_grid_rows_cells",
    "drawings_vml_media_hyperlinks_fields_bookmarks_content_controls",
    "unapproved_document_nodes",
)


class FixedTemplateSlotMapper:
    def map(
        self,
        result: FixedTemplateGenerationResult,
        resolved: ResolvedTemplate,
    ) -> ReplacementOnlyBindingPlan:
        if not isinstance(result, FixedTemplateGenerationResult):
            raise TypeError("result must be a FixedTemplateGenerationResult")
        if not isinstance(resolved, ResolvedTemplate):
            raise TypeError("resolved must be a ResolvedTemplate")
        if template_identity_value(result.template_id) != template_identity_value(resolved.descriptor.template_id):
            raise SlotMappingError("generation result belongs to a different template")
        if not resolved.slot_registry.slots:
            raise NoApprovedFillableSlotsError("NO_APPROVED_FILLABLE_SLOTS")
        if result.status is not GenerationStatus.VALIDATED_SLOT_VALUES:
            raise SlotMappingError("only a successful validated generation result may be mapped")
        if result.validation_failures:
            raise SlotMappingError("generation result contains validation failures")

        supplied = result.mapped_deterministic_fields + result.mapped_llm_slots
        supplied_by_id: dict[str, ValidatedSlotValue] = {}
        for value in supplied:
            if value.slot_id in supplied_by_id:
                raise SlotMappingError(f"duplicate mapped slot: {value.slot_id}")
            supplied_by_id[value.slot_id] = value
        registered_ids = {slot.slot_id for slot in resolved.slot_registry.slots}
        unknown = set(supplied_by_id) - registered_ids
        if unknown:
            raise SlotMappingError(f"mapped values contain unknown slots: {sorted(unknown)}")

        operations: list[ReplacementOperation] = []
        for slot in resolved.slot_registry.slots:
            value = supplied_by_id.get(slot.slot_id)
            if value is None:
                continue
            self._validate_value(value, slot.value_owner)
            if template_identity_value(slot.template_id) != template_identity_value(result.template_id):
                raise SlotMappingError("slot belongs to a different template")
            if (
                slot.template_version != resolved.descriptor.version
                or slot.template_sha256.lower() != resolved.descriptor.sha256.lower()
            ):
                raise SlotMappingError("slot version/hash differs from resolved template")
            if slot.allowed_operation not in _ALLOWED_OPERATIONS:
                raise SlotMappingError("slot requests a forbidden structural operation")
            capability = TemplateCapability(
                slot.allowed_operation.value.replace(
                    "FILL_EXISTING_EMPTY_TABLE_CELL", "FILL_TABLE_CELL"
                )
            )
            if capability not in resolved.capabilities:
                raise SlotMappingError("slot requests an uncertified template capability")
            if slot.package_part != "word/document.xml":
                raise SlotMappingError("Phase 2C permits only the certified document story")
            try:
                if slot.content_mode is ContentMode.NARRATIVE:
                    validate_narrative_plain_text(value.value)
                else:
                    validate_single_paragraph_plain_text(value.value)
            except ValueError as error:
                raise SlotMappingError(f"slot value is not validated plain text: {slot.slot_id}") from error
            if isinstance(slot.locator, TextLocator) and value.value == slot.locator.expected_text:
                raise SlotMappingError(
                    f"existing-text replacement must change its target: {slot.slot_id}"
                )
            operations.append(
                ReplacementOperation.create(
                    request_id=result.request_id,
                    template_id=result.template_id,
                    template_version=resolved.descriptor.version,
                    template_hash=resolved.descriptor.sha256,
                    slot_id=slot.slot_id,
                    operation=slot.allowed_operation,
                    value=value.value,
                    value_owner=value.value_owner,
                    package_part=slot.package_part,
                    locator=slot.locator,
                    expected_current_state=slot.expected_current_state,
                    preserve_formatting=slot.preserve_formatting,
                    visual_overflow_policy=slot.visual_overflow_policy,
                    alignment_policy=slot.alignment_policy,
                    content_mode=slot.content_mode,
                )
            )
        if not operations:
            raise SlotMappingError("validated result contains no mapped slot values")
        operation_ids = tuple(operation.slot_id for operation in operations)
        warnings = tuple(
            f"{slot.slot_id}: capacity is UNRESOLVED"
            for slot in resolved.slot_registry.slots
            if slot.slot_id in operation_ids
            and slot.capacity_status is CapacityStatus.UNRESOLVED
        )
        return ReplacementOnlyBindingPlan.create(
            request_id=result.request_id,
            template_id=result.template_id,
            source_path=resolved.descriptor.source_path,
            source_sha256=resolved.descriptor.sha256,
            template_version=resolved.descriptor.version,
            operations=tuple(operations),
            unsupported_unmapped_input=result.unsupported_unmapped_input,
            unresolved_capacity_warnings=warnings,
            expected_changed_slot_ids=operation_ids,
            expected_protected_package_invariants=_PROTECTED_INVARIANTS,
        )

    @staticmethod
    def _validate_value(value: ValidatedSlotValue, expected_owner: ValueOwner) -> None:
        if value.value_owner is not expected_owner:
            raise SlotMappingError(f"value ownership mismatch for slot {value.slot_id}")
        expected_origins = {
            ValueOwner.APPLICATION_OWNED: {SlotValueOrigin.APPLICATION},
            ValueOwner.USER_FACT: {SlotValueOrigin.USER},
            ValueOwner.LLM_WORDING: {SlotValueOrigin.LLM},
        }[expected_owner]
        if value.origin not in expected_origins:
            raise SlotMappingError(f"unvalidated value origin for slot {value.slot_id}")


__all__ = [
    "FixedTemplateSlotMapper",
    "NoApprovedFillableSlotsError",
    "SlotMappingError",
]
