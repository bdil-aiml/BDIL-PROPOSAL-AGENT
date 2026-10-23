"""Slot-aware prompt composition isolated from the generic proposal composer."""

from __future__ import annotations

# Deprecated compatibility composer. New prompts are built by the central
# template_architecture PromptEngine and exclude internal publishing metadata.
LEGACY_COMPATIBILITY_ONLY = True

import json

from .contracts import ValueOwner
from .generation_contracts import (
    NarrativeSlotValueResponse,
    SlotGenerationRequest,
    SlotPromptPackage,
    SlotValueResponse,
)
from .contracts import template_identity_value


class SlotAwarePromptComposer:
    _SCALAR_SYSTEM_PROMPT = "\n".join(
        (
            "Return exactly one JSON object conforming to the supplied SlotValueResponse schema.",
            "The user facts are the highest and only authority for current-project facts.",
            "Return content only for the named existing template slot.",
            "Do not create headings, sections, tables, lists, modules, diagrams, or explanations.",
            "Do not output Markdown or include the slot label.",
            "Do not use any current-project fact absent from the supplied user facts.",
            "Do not number paragraphs or introduce digits, identifiers, quantities, dates, or technical values unless that exact token appears in the supplied user facts.",
            "Reference context is optional, stylistic, and subordinate; never copy its facts, names, identifiers, quantities, specifications, dates, prices, components, or performance values.",
            "Return one plain-text value inside the existing paragraph and obey the target slot's visual overflow policy.",
        )
    )

    _NARRATIVE_SYSTEM_PROMPT = "\n".join(
        (
            "Return exactly one JSON object conforming to the supplied NarrativeSlotValueResponse schema.",
            "The user facts are the highest and only authority for current-project facts.",
            "Return content only for the named existing template slot.",
            "Do not create headings, sections, tables, lists, modules, diagrams, or explanations.",
            "Do not output Markdown or include the slot label.",
            "Do not use any current-project fact absent from the supplied user facts.",
            "Do not number paragraphs or introduce digits, identifiers, quantities, dates, or technical values unless that exact token appears in the supplied user facts.",
            "Reference context is optional, stylistic, and subordinate; never copy its facts, names, identifiers, quantities, specifications, dates, prices, components, or performance values.",
            "Return multi-paragraph plain-text content with paragraphs separated by double newlines (\\n\\n) and obey the target slot's visual overflow policy.",
        )
    )

    def compose(self, request: SlotGenerationRequest) -> SlotPromptPackage:
        if not isinstance(request, SlotGenerationRequest):
            raise TypeError("request must be a SlotGenerationRequest")
        if request.value_owner is not ValueOwner.LLM_WORDING:
            raise ValueError("only LLM_WORDING slots may be composed")
        facts = "\n".join(
            f"- {fact.fact_id}: {fact.value}" for fact in request.relevant_user_facts
        )
        references = (
            "Validated style controls are supplied separately; raw historical text is withheld."
            if request.generation_style_context is not None
            else "None. USER_ONLY authority applies; raw historical text is withheld."
        )
        requirements = "\n".join(
            f"- {requirement}" for requirement in request.content_requirements
        )
        is_narrative = request.content_mode == "narrative"
        expected_output_model = (
            NarrativeSlotValueResponse if is_narrative else SlotValueResponse
        )
        system_prompt = (
            self._NARRATIVE_SYSTEM_PROMPT if is_narrative else self._SCALAR_SYSTEM_PROMPT
        )
        context = request.template_context
        plan = request.content_plan
        user_prompt = "\n\n".join(
            (
                "\n".join(
                    (
                        "[TARGET_SLOT]",
                        f"TemplateKey: {template_identity_value(request.template_id)}",
                        f"Template version: {request.template_version}",
                        f"Template hash: {request.template_hash}",
                        f"Slot ID: {request.slot_id}",
                        f"Heading ID: {request.heading_id}",
                        f"Heading path: {' / '.join(request.heading_path)}",
                        f"Semantic role: {request.semantic_role}",
                        f"Semantic purpose: {request.slot_definition.semantic_purpose}",
                        f"Expected content shape: {plan.content_shape.value if plan else request.content_mode}",
                        f"Parent heading: {context.heading_text if context and context.heading_text else 'NONE'}",
                        f"Parent heading level: {context.heading_level if context else 'NONE'}",
                        f"Parent subheading ID: {context.parent_subheading_id if context and context.parent_subheading_id else 'NONE'}",
                        f"Content mode: {request.content_mode}",
                        f"Capacity: {request.capacity_status.value}",
                        f"Visual overflow policy: {request.slot_definition.visual_overflow_policy.value}",
                        f"Preferred word count: {request.length_guidance.preferred_word_count}",
                        f"Acceptable word count: {request.length_guidance.acceptable_word_count_min} to {request.length_guidance.acceptable_word_count_max}",
                        f"Length guidance source: {request.length_guidance.length_guidance_source.value}",
                        (
                            "Paragraph plan: "
                            f"minimum {plan.minimum_paragraphs}, target {plan.target_paragraphs}, "
                            f"maximum {plan.maximum_paragraphs}."
                            if plan else "Paragraph plan: use the existing slot mode."
                        ),
                        (
                            f"Target word count: {request.length_guidance.preferred_word_count} (acceptable: {request.length_guidance.acceptable_word_count_min} to {request.length_guidance.acceptable_word_count_max}). "
                            "These are enforced quality gate constraints. Do not use filler, repetition, invented facts, unsupported claims, or artificial padding. Do not truncate relevant supported facts merely to satisfy a count."
                            if request.length_guidance.acceptable_word_count_min is not None
                            else "Length constraints are strictly enforced: do not invent, repeat, copy reference facts, or truncate supported facts."
                        ),
                    )
                ),
                "[RELEVANT_USER_FACTS]\n" + facts,
                "[STYLE_CONTEXT]\nStylistic controls only; never factual authority.\n" + references,
                "[CONTENT_REQUIREMENTS]\n" + requirements,
                "[OUTPUT_SCHEMA]\n" + json.dumps(
                    expected_output_model.model_json_schema(), sort_keys=True
                ),
            )
        )
        return SlotPromptPackage(
            request_id=request.request_id,
            template_id=request.template_id,
            template_version=request.template_version,
            template_hash=request.template_hash,
            slot_id=request.slot_id,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            expected_output_model=expected_output_model,
            heading_id=request.heading_id,
            heading_path=request.heading_path,
            semantic_role=request.semantic_role,
            assigned_user_facts=tuple(fact.value for fact in request.relevant_user_facts),
            approved_technical_evidence=request.approved_technical_evidence,
            preferred_word_count=request.length_guidance.preferred_word_count,
            acceptable_word_count_min=request.length_guidance.acceptable_word_count_min,
            acceptable_word_count_max=request.length_guidance.acceptable_word_count_max,
            reference_sample_count=request.length_guidance.reference_sample_count,
            reference_confidence=request.length_guidance.reference_confidence,
            length_guidance_source=request.length_guidance.length_guidance_source.value,
            unsupported_missing_facts=tuple(item.text for item in request.unsupported_input_context),
            alignment_policy=request.alignment_policy,
            overflow_policy=request.slot_definition.visual_overflow_policy.value,
            minimum_paragraphs=plan.minimum_paragraphs if plan else 1,
            target_paragraphs=plan.target_paragraphs if plan else 1,
            maximum_paragraphs=plan.maximum_paragraphs if plan else 1,
        )


__all__ = ["SlotAwarePromptComposer"]
