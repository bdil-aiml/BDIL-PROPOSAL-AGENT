"""LEGACY_COMPATIBILITY_ONLY: catalog-era slot generation.

Production generation is
``template_architecture.validated_generation.ValidatedTemplateGenerationService``.
Do not import this module from ``__main__.py`` or ``CheckpointedGenerationJob``.
"""

from __future__ import annotations

import re

from .contracts import CapacityStatus, InlineTextPlaceholderLocator, SlotDefinition, ValueOwner
from .authoring_length import AuthoringLengthSelector
from .generation_contracts import (
    ApplicationSlotValue,
    FixedTemplateGenerationRequest,
    FixedTemplateGenerationResult,
    GenerationStatus,
    NormalizedProjectFacts,
    ReferenceUsageMode,
    SlotGenerationRequest,
    StructuredUserFact,
    UnmappedUserInformation,
    ValidatedSlotValue,
    ValidationFailure,
)
from .generation_quality_gate import GenerationError, GenerationQualityGate
from .fact_authority import (
    FactAuthorityLedger,
    adapt_application_slot_value,
    adapt_structured_user_fact,
)
from .effective_content_planner import (
    AuthoritativeFactCapacity,
    EffectiveContentPlanner,
)
from .slot_context import SlotContextBuilder, TemplateSlotContext
from .template_intelligence import TemplateStructuralAnalyzer
from .authoring_length import LengthGuidanceSource, PreferredLengthGuidance
from .input_understanding import (
    InputUnderstandingError,
    InputUnderstandingPromptComposer,
    InputUnderstandingProvider,
    InputUnderstandingValidator,
    build_understanding_request,
)
from .resolver import ResolvedTemplate, TemplateResolver
from .slot_prompt import SlotAwarePromptComposer
from .slot_provider import FixedTemplateSlotProvider
from .slot_validation import SlotValueValidationError, SlotValueValidator
from .template_outline import TemplateOutlineDiscoverer


_LABELED_FACT = re.compile(r"^([a-z][a-z0-9_]*)\s*:\s*(.+)$")


class FixedTemplateInputNormalizer:
    """Perform only explicit, deterministic slot-label normalization."""

    def normalize(
        self,
        request: FixedTemplateGenerationRequest,
        resolved_template: ResolvedTemplate,
    ) -> NormalizedProjectFacts:
        slots = {slot.slot_id: slot for slot in resolved_template.slot_registry.slots}
        unusable = {
            slot.slot_id: slot for slot in resolved_template.slot_registry.unusable_slots
        }
        normalized_facts: list[StructuredUserFact] = list(request.structured_user_facts)
        mapped_facts: list[StructuredUserFact] = []
        application_values: list[ApplicationSlotValue] = []
        unsupported: list[UnmappedUserInformation] = []
        occupied_targets: set[str] = set()

        for fact in request.structured_user_facts:
            slot = slots.get(fact.target_slot_id)
            if slot is None:
                unusable_slot = unusable.get(fact.target_slot_id)
                unsupported.append(
                    UnmappedUserInformation(
                        source="structured_user_fact",
                        text=f"{fact.fact_id}: {fact.value}",
                        reason=(
                            f"{unusable_slot.classification.value}: {unusable_slot.reason}"
                            if unusable_slot is not None
                            else "target slot is not approved for the selected template"
                        ),
                    )
                )
            elif slot.value_owner is ValueOwner.APPLICATION_OWNED:
                unsupported.append(
                    UnmappedUserInformation(
                        source="structured_user_fact",
                        text=f"{fact.fact_id}: {fact.value}",
                        reason="target slot is application-owned",
                    )
                )
            else:
                mapped_facts.append(fact)
                occupied_targets.add(fact.target_slot_id)

        for item in request.application_values:
            slot = slots.get(item.slot_id)
            if slot is None:
                unusable_slot = unusable.get(item.slot_id)
                unsupported.append(
                    UnmappedUserInformation(
                        source="application_value",
                        text=f"{item.slot_id}: {item.value}",
                        reason=(
                            f"{unusable_slot.classification.value}: {unusable_slot.reason}"
                            if unusable_slot is not None
                            else "target slot is not approved for the selected template"
                        ),
                    )
                )
            elif slot.value_owner is not ValueOwner.APPLICATION_OWNED:
                unsupported.append(
                    UnmappedUserInformation(
                        source="application_value",
                        text=f"{item.slot_id}: {item.value}",
                        reason="target slot is not application-owned",
                    )
                )
            else:
                application_values.append(item)

        for line_number, line in enumerate(request.raw_user_input.splitlines(), start=1):
            if not line.strip():
                continue
            match = _LABELED_FACT.fullmatch(line.strip())
            if match is None:
                unsupported.append(
                    UnmappedUserInformation(
                        source="raw_user_input",
                        text=line,
                        reason="line has no exact approved slot_id label",
                    )
                )
                continue
            target_slot_id, value = match.groups()
            raw_fact = StructuredUserFact(
                fact_id=f"raw_line_{line_number}",
                target_slot_id=target_slot_id,
                value=value,
            )
            normalized_facts.append(raw_fact)
            slot = slots.get(target_slot_id)
            if slot is None:
                unusable_slot = unusable.get(target_slot_id)
                unsupported.append(
                    UnmappedUserInformation(
                        source="raw_user_input",
                        text=line,
                        reason=(
                            f"{unusable_slot.classification.value}: {unusable_slot.reason}"
                            if unusable_slot is not None
                            else "labeled destination is not an approved slot"
                        ),
                    )
                )
            elif slot.value_owner is ValueOwner.APPLICATION_OWNED:
                unsupported.append(
                    UnmappedUserInformation(
                        source="raw_user_input",
                        text=line,
                        reason="labeled destination is application-owned",
                    )
                )
            elif target_slot_id in occupied_targets:
                unsupported.append(
                    UnmappedUserInformation(
                        source="raw_user_input",
                        text=line,
                        reason="structured fact already owns this target slot",
                    )
                )
            else:
                mapped_facts.append(raw_fact)
                occupied_targets.add(target_slot_id)

        return NormalizedProjectFacts(
            raw_user_input=request.raw_user_input,
            normalized_facts=tuple(normalized_facts),
            mapped_facts=tuple(mapped_facts),
            application_values=tuple(application_values),
            unsupported_unmapped=tuple(unsupported),
        )


class FixedTemplateGenerationService:
    def __init__(
        self,
        *,
        provider: FixedTemplateSlotProvider | None = None,
        resolver: TemplateResolver | None = None,
        normalizer: FixedTemplateInputNormalizer | None = None,
        composer: SlotAwarePromptComposer | None = None,
        validator: SlotValueValidator | None = None,
        quality_gate: GenerationQualityGate | None = None,
        understanding_provider: InputUnderstandingProvider | None = None,
        understanding_composer: InputUnderstandingPromptComposer | None = None,
        understanding_validator: InputUnderstandingValidator | None = None,
        content_planner: EffectiveContentPlanner | None = None,
    ) -> None:
        self._provider = provider
        self._resolver = resolver or TemplateResolver()
        self._normalizer = normalizer or FixedTemplateInputNormalizer()
        self._composer = composer or SlotAwarePromptComposer()
        self._validator = validator or SlotValueValidator()
        self._quality_gate = quality_gate or GenerationQualityGate()
        self._understanding_provider = understanding_provider
        self._understanding_composer = (
            understanding_composer or InputUnderstandingPromptComposer()
        )
        self._understanding_validator = (
            understanding_validator or InputUnderstandingValidator()
        )
        self._content_planner = content_planner or EffectiveContentPlanner()

    def generate(
        self, request: FixedTemplateGenerationRequest
    ) -> FixedTemplateGenerationResult:
        if not isinstance(request, FixedTemplateGenerationRequest):
            raise TypeError("request must be a FixedTemplateGenerationRequest")
        resolved = self._resolver.resolve(request.template_id)
        normalized = self._normalizer.normalize(request, resolved)
        structure = TemplateStructuralAnalyzer().analyze(resolved)
        slot_contexts = {
            item.slot_id: item
            for item in SlotContextBuilder().build(resolved, structure)
        }
        if not resolved.slot_registry.slots:
            return self._result(
                request,
                normalized,
                status=GenerationStatus.NO_APPROVED_FILLABLE_SLOTS,
                deterministic=(),
                llm_values=(),
                failures=(),
                resolved=resolved,
            )
        understanding_failures: tuple[ValidationFailure, ...] = ()
        if self._should_understand(normalized):
            try:
                understanding_request = build_understanding_request(
                    request,
                    resolved,
                    already_mapped_slot_ids=tuple(
                        fact.target_slot_id for fact in normalized.mapped_facts
                    ),
                )
                prompt = self._understanding_composer.compose(understanding_request)
                assert self._understanding_provider is not None
                payload = self._understanding_provider.understand(prompt)
                understood = self._understanding_validator.validate(
                    understanding_request, payload, resolved
                )
                accepted_sources = {
                    request.raw_user_input[start:end]
                    for start, end in understood.accepted_source_spans
                }
                remaining = tuple(
                    item
                    for item in normalized.unsupported_unmapped
                    if item.source != "raw_user_input" or item.text not in accepted_sources
                )
                normalized = NormalizedProjectFacts(
                    raw_user_input=normalized.raw_user_input,
                    normalized_facts=(
                        normalized.normalized_facts + understood.accepted_facts
                    ),
                    mapped_facts=normalized.mapped_facts + understood.accepted_facts,
                    application_values=normalized.application_values,
                    unsupported_unmapped=self._deduplicate_unmapped(
                        remaining + understood.unresolved_information
                    ),
                )
            except (InputUnderstandingError, ValueError, TypeError) as error:
                understanding_failures = (
                    ValidationFailure(slot_id="input_understanding", message=str(error)),
                )

        facts_by_slot: dict[str, list[StructuredUserFact]] = {}
        for fact in normalized.mapped_facts:
            facts_by_slot.setdefault(fact.target_slot_id, []).append(fact)
        app_by_slot = {item.slot_id: item.value for item in normalized.application_values}
        authority_entries = tuple(
            adapt_structured_user_fact(item) for item in normalized.mapped_facts
        ) + tuple(
            adapt_application_slot_value(item) for item in normalized.application_values
        )
        authority_ledger = (
            FactAuthorityLedger.create(authority_entries) if authority_entries else None
        )
        deterministic: list[ValidatedSlotValue] = []
        llm_values: list[ValidatedSlotValue] = []
        failures: list[ValidationFailure] = list(understanding_failures)

        for slot in resolved.slot_registry.slots:
            try:
                if slot.value_owner is ValueOwner.APPLICATION_OWNED:
                    if slot.slot_id in app_by_slot:
                        self._require_authority(
                            authority_ledger, slot.slot_id, app_by_slot[slot.slot_id]
                        )
                        deterministic.append(
                            self._validator.validate_deterministic(
                                slot, app_by_slot[slot.slot_id], resolved
                            )
                        )
                elif slot.value_owner is ValueOwner.USER_FACT:
                    slot_facts = facts_by_slot.get(slot.slot_id, [])
                    if len(slot_facts) > 1:
                        raise SlotValueValidationError(
                            "direct scalar slot received multiple user facts"
                        )
                    if slot_facts:
                        self._require_authority(
                            authority_ledger, slot.slot_id, slot_facts[0].value
                        )
                        deterministic.append(
                            self._validator.validate_deterministic(
                                slot, slot_facts[0].value, resolved
                            )
                        )
                elif slot.value_owner is ValueOwner.LLM_WORDING:
                    slot_facts = tuple(facts_by_slot.get(slot.slot_id, ()))
                    if not slot_facts:
                        continue
                    if self._provider is None:
                        raise SlotValueValidationError(
                            "no fixed-template slot provider is configured"
                        )
                    generation_request = self._generation_request(
                        request, normalized, resolved, slot, slot_facts,
                        slot_contexts[slot.slot_id],
                        self._content_planner,
                    )
                    prompt = self._composer.compose(generation_request)
                    base_prompt = prompt

                    # Bounded generation -> validation -> quality gate -> retry loop
                    max_attempts = 3
                    validated_slot_value = None
                    last_failure_reason = "generation failed"
                    previous_candidate = ""
                    previous_word_count = 0
                    previous_paragraph_count = 0
                    for attempt in range(1, max_attempts + 1):
                        try:
                            payload = self._provider.generate_slot(prompt)
                            if isinstance(payload, dict) and isinstance(payload.get("value"), str):
                                previous_candidate = payload["value"]
                                previous_word_count = len(previous_candidate.split())
                                previous_paragraph_count = len(previous_candidate.split("\n\n"))
                            validated = self._validator.validate_provider_payload(
                                generation_request, payload, resolved
                            )
                            gate_result = self._quality_gate.validate(
                                validated.value, generation_request
                            )
                            if not gate_result.passed:
                                raise SlotValueValidationError(
                                    f"Quality gate failed: {gate_result.reason}"
                                )
                            validated_slot_value = validated
                            break
                        except Exception as attempt_error:
                            last_failure_reason = str(attempt_error)
                            if attempt == max_attempts:
                                raise GenerationError(
                                    f"Slot generation failed after {max_attempts} attempts: {last_failure_reason}"
                                ) from attempt_error
                            plan = generation_request.content_plan
                            failure_folded = last_failure_reason.casefold()
                            if "below acceptable minimum" in failure_folded:
                                failure_code = "UNDER_LENGTH"
                                deficit = max(0, plan.minimum_words - previous_word_count)
                                target_words_per_paragraph = (
                                    plan.target_words + plan.target_paragraphs - 1
                                ) // plan.target_paragraphs
                                correction = (
                                    "Revise and EXPAND the previous candidate. Do not return it unchanged. "
                                    f"Aim for approximately {plan.target_words} words while remaining between "
                                    f"{plan.minimum_words} and {plan.maximum_words} words. Preserve supported "
                                    "factual content. Add substantive section-specific explanatory prose where "
                                    "possible without introducing unsupported project facts. "
                                    f"Use approximately {target_words_per_paragraph} substantive words in each "
                                    f"of the {plan.target_paragraphs} target paragraphs, and do not stop before "
                                    f"the response reaches {plan.minimum_words} words."
                                )
                            elif "exceeds acceptable maximum" in failure_folded:
                                failure_code = "OVER_LENGTH"
                                deficit = previous_word_count - plan.maximum_words
                                correction = (
                                    "Revise and CONDENSE the previous candidate toward the target while preserving "
                                    "all supported factual content. Do not return it unchanged."
                                )
                            elif "paragraph count" in failure_folded and "below" in failure_folded:
                                failure_code = "TOO_FEW_PARAGRAPHS"
                                deficit = plan.minimum_paragraphs - previous_paragraph_count
                                correction = (
                                    "Restructure the previous valid content into the required number of substantive "
                                    "paragraphs without changing factual authority."
                                )
                            elif "paragraph count" in failure_folded and "exceeds" in failure_folded:
                                failure_code = "TOO_MANY_PARAGRAPHS"
                                deficit = previous_paragraph_count - plan.maximum_paragraphs
                                correction = (
                                    "Merge the previous content into the target paragraph structure without losing "
                                    "supported meaning."
                                )
                            elif any(marker in failure_folded for marker in (
                                "identifier or quantity", "reference-only", "exact user fact"
                            )):
                                failure_code = "GROUNDING_FAILURE"
                                deficit = 0
                                correction = (
                                    "Remove or correct unsupported claims using only the original authorized facts. "
                                    "Do not treat the previous candidate as factual authority."
                                )
                            else:
                                failure_code = "VALIDATION_FAILURE"
                                deficit = 0
                                correction = (
                                    "Correct the stated validation failure without changing factual authority or "
                                    "the registered destination contract."
                                )
                            prompt = base_prompt.model_copy(update={
                                "user_prompt": base_prompt.user_prompt + (
                                    "\n\n[TARGETED_RETRY_FEEDBACK]\n"
                                    f"Failure code: {failure_code}\n"
                                    f"Attempt {attempt} failed validation: {last_failure_reason}.\n"
                                    f"Previous candidate ({previous_word_count} words; "
                                    f"{previous_paragraph_count} paragraphs):\n{previous_candidate}\n"
                                    f"Required words: minimum {generation_request.content_plan.minimum_words}, "
                                    f"target {generation_request.content_plan.target_words}, "
                                    f"maximum {generation_request.content_plan.maximum_words}.\n"
                                    f"Required paragraphs: {generation_request.content_plan.minimum_paragraphs} "
                                    f"to {generation_request.content_plan.maximum_paragraphs}; "
                                    f"target {generation_request.content_plan.target_paragraphs}.\n"
                                    f"Deficit: {deficit}\n"
                                    f"Corrective instruction: {correction}\n"
                                    "Correct only this slot. Preserve every authoritative fact, "
                                    "meet the exact word/paragraph plan, and return the required JSON schema."
                                )
                            })

                    if validated_slot_value is not None:
                        llm_values.append(validated_slot_value)
            except (SlotValueValidationError, GenerationError, ValueError, TypeError) as error:
                failures.append(
                    ValidationFailure(slot_id=slot.slot_id, message=str(error))
                )

        populated_ids = {item.slot_id for item in deterministic + llm_values}
        failed_ids = {item.slot_id for item in failures}
        failures.extend(
            ValidationFailure(slot_id=slot.slot_id, message="MISSING_REQUIRED_FACT")
            for slot in resolved.slot_registry.slots
            if slot.required
            and slot.slot_id not in populated_ids
            and slot.slot_id not in failed_ids
        )

        values_exist = bool(deterministic or llm_values)
        if failures and values_exist:
            status = GenerationStatus.PARTIAL
        elif failures:
            status = GenerationStatus.VALIDATION_FAILED
        elif values_exist:
            status = GenerationStatus.VALIDATED_SLOT_VALUES
        else:
            status = GenerationStatus.NO_MAPPED_INPUT
        return self._result(
            request,
            normalized,
            status=status,
            deterministic=tuple(deterministic),
            llm_values=tuple(llm_values),
            failures=tuple(failures),
            resolved=resolved,
        )

    def _should_understand(self, normalized: NormalizedProjectFacts) -> bool:
        return self._understanding_provider is not None and any(
            item.source == "raw_user_input"
            for item in normalized.unsupported_unmapped
        )

    @staticmethod
    def _deduplicate_unmapped(
        items: tuple[UnmappedUserInformation, ...]
    ) -> tuple[UnmappedUserInformation, ...]:
        seen: set[tuple[str, str, str]] = set()
        result = []
        for item in items:
            identity = (item.source, item.text, item.reason)
            if identity not in seen:
                seen.add(identity)
                result.append(item)
        return tuple(result)

    @staticmethod
    def _generation_request(
        request: FixedTemplateGenerationRequest,
        normalized: NormalizedProjectFacts,
        resolved: ResolvedTemplate,
        slot: SlotDefinition,
        relevant_facts: tuple[StructuredUserFact, ...],
        template_context: TemplateSlotContext | None = None,
        content_planner: EffectiveContentPlanner | None = None,
    ) -> SlotGenerationRequest:
        references = (
            request.authoring_references
            if request.reference_usage_mode is ReferenceUsageMode.AUTHORING_CONTEXT
            else ()
        )
        outline = TemplateOutlineDiscoverer().discover(resolved)
        headings = [item for item in outline.headings if item.slot_id == slot.slot_id]
        if not headings and template_context is not None and template_context.heading_text:
            headings = [
                item for item in outline.headings
                if item.visible_text == template_context.heading_text
            ]
        if len(headings) != 1:
            raise SlotValueValidationError("slot has no unique certified outline heading")
        heading = headings[0]
        metadata_samples = tuple(
            reference.length_metadata
            for reference in references
            if reference.length_metadata is not None
        )
        guidance = AuthoringLengthSelector().select(
            metadata_samples,
            template_family=getattr(request.template_id, "value", str(request.template_id)),
            heading_path=heading.heading_path,
            semantic_role=slot.slot_id,
            heading_level=heading.heading_level,
            parent_path=heading.heading_path[:-1],
            document_type=getattr(
                resolved.descriptor.template_id,
                "value",
                str(resolved.descriptor.template_id),
            ),
        )
        if template_context is None:
            structure = TemplateStructuralAnalyzer().analyze(resolved)
            contexts = {
                item.slot_id: item
                for item in SlotContextBuilder().build(resolved, structure)
            }
            template_context = contexts[slot.slot_id]
        planner = content_planner or EffectiveContentPlanner()
        plan = planner.plan(
            slot,
            destination_capacity=template_context.capacity_evidence,
            heading_context=template_context,
            authoritative_fact_capacity=AuthoritativeFactCapacity.from_facts(
                relevant_facts
            ),
        )
        guidance = PreferredLengthGuidance(
            preferred_word_count=plan.target_words,
            acceptable_word_count_min=plan.minimum_words,
            acceptable_word_count_max=plan.maximum_words,
            reference_sample_count=guidance.reference_sample_count,
            reference_confidence=guidance.reference_confidence,
            length_guidance_source=(
                guidance.length_guidance_source
                if guidance.length_guidance_source is not LengthGuidanceSource.NONE
                else LengthGuidanceSource.EXACT_TEMPLATE_HEADING_PATH
            ),
        )
        return SlotGenerationRequest(
            request_id=request.request_id,
            template_id=request.template_id,
            template_version=resolved.descriptor.version,
            template_hash=resolved.descriptor.sha256,
            slot_id=slot.slot_id,
            slot_definition=slot,
            value_owner=slot.value_owner,
            relevant_user_facts=relevant_facts,
            raw_user_input=request.raw_user_input,
            bounded_reference_context=references,
            content_requirements=(
                slot.semantic_purpose,
                "Use only the relevant user facts supplied for this slot.",
                (
                    "Return multi-paragraph plain text with paragraphs separated by double newlines without a label or new structure."
                    if slot.content_mode.value == "narrative"
                    else "Return one plain-text paragraph without a label or new structure."
                ),
                (
                    (
                        "Use all relevant content required by the user facts without truncation. "
                        f"Use the certified {plan.content_shape.value} shape with "
                        f"{plan.minimum_paragraphs} to {plan.maximum_paragraphs} real paragraphs "
                        f"and target {plan.target_paragraphs}. Separate paragraphs with exactly "
                        "double newlines. Each paragraph or block must have a distinct technical purpose. "
                        + (
                            "Cover these required semantic blocks without repeating the template heading: "
                            + ", ".join(plan.required_subsections)
                            + "."
                            if plan.required_subsections
                            else "Do not repeat the template heading."
                        )
                    )
                    if slot.content_mode.value == "narrative"
                    else (
                        "Use all relevant content required by the user facts without truncation; natural line and page wrapping is permitted inside this one existing paragraph, but do not insert explicit breaks or continuation structures."
                        if slot.visual_overflow_policy.value == "ALLOW_NATURAL_REFLOW"
                        else "Keep the scalar concise because visual overflow must fail rather than alter template formatting."
                    )
                ),
            ),
            capacity_status=slot.capacity_status,
            unsupported_input_context=normalized.unsupported_unmapped,
            heading_id=heading.heading_id,
            heading_path=heading.heading_path,
            semantic_role=slot.slot_id,
            length_guidance=guidance,
            content_mode=slot.content_mode.value,
            template_context=template_context,
            content_plan=plan,
        )

    @staticmethod
    def _require_authority(
        ledger: FactAuthorityLedger | None, slot_id: str, value: str
    ) -> None:
        if ledger is None or not ledger.is_authorized(
            slot_id, value, slot_id=slot_id
        ):
            raise SlotValueValidationError(
                f"deterministic value lacks FactAuthorityLedger authority: {slot_id}"
            )

    @staticmethod
    def _result(
        request: FixedTemplateGenerationRequest,
        normalized: NormalizedProjectFacts,
        *,
        status: GenerationStatus,
        deterministic: tuple[ValidatedSlotValue, ...],
        llm_values: tuple[ValidatedSlotValue, ...],
        failures: tuple[ValidationFailure, ...],
        resolved: ResolvedTemplate,
    ) -> FixedTemplateGenerationResult:
        populated = {item.slot_id for item in deterministic + llm_values}
        failed = {item.slot_id for item in failures}
        excluded = tuple(
            slot.slot_id
            for slot in resolved.slot_registry.slots
            if slot.slot_id not in populated and slot.slot_id not in failed
        )
        missing = tuple(
            slot.slot_id
            for slot in resolved.slot_registry.slots
            if slot.required and slot.slot_id not in populated
        ) + tuple(
            f"{slot.slot_id}: MISSING_INLINE_PLACEHOLDER_VALUE"
            for slot in resolved.slot_registry.slots
            if isinstance(slot.locator, InlineTextPlaceholderLocator)
            and slot.required
            and slot.slot_id not in populated
            and slot.slot_id not in failed
        )
        capacity_warnings = tuple(
            f"{slot.slot_id}: capacity is UNRESOLVED"
            for slot in resolved.slot_registry.slots
            if slot.slot_id in populated and slot.capacity_status is CapacityStatus.UNRESOLVED
        )
        return FixedTemplateGenerationResult(
            request_id=request.request_id,
            template_id=request.template_id,
            raw_user_input=request.raw_user_input,
            status=status,
            normalized_facts=normalized.normalized_facts,
            mapped_user_facts=normalized.mapped_facts,
            mapped_deterministic_fields=deterministic,
            mapped_llm_slots=llm_values,
            unsupported_unmapped_input=normalized.unsupported_unmapped,
            excluded_slots=excluded,
            missing_required_facts=missing,
            unresolved_capacity_warnings=capacity_warnings,
            validation_failures=failures,
        )


__all__ = ["FixedTemplateGenerationService", "FixedTemplateInputNormalizer"]
