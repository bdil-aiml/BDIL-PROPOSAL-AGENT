"""Generic package-only fact selection and prompt construction runtime."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from proposal_ai_agent.ingestion.style_egress_policy import (
    format_authoring_style_guidance_block,
)

from .models import (
    ContentType, FrozenModel, PromptRenderInput, SlotContract, TemplatePackage,
    VerifiedFactRenderItem,
)
from .prompt_engine import JinjaPromptRenderer
from .registry import TemplateRegistry


class FactSelection(FrozenModel):
    selected: dict[str, Any]
    missing: tuple[str, ...]
    action: str = "VALUE"
    provenance: dict[str, Any] = {}


class MissingFactsResult(FrozenModel):
    status: str = "MISSING_REQUIRED_FACTS"
    template_id: str
    template_version: str
    slot_id: str
    missing: tuple[str, ...]


class PromptPolicy(FrozenModel):
    policy_id: str
    content_type: ContentType
    system_template: str = "system_v1.j2"
    user_template: str
    output_preamble: str
    output_style_requirements: tuple[str, ...]
    grounding_policy: tuple[str, ...]
    craft_requirements: tuple[str, ...] = ()


class PromptCraftProfile(FrozenModel):
    """Authoring-family craft layered onto the shared evidence-only policy."""

    profile_id: str
    authoring_family: str
    requirements: tuple[str, ...] = ()


class PromptPreview(FrozenModel):
    status: str
    template_id: str
    template_version: str
    slot_id: str
    prompt_policy_id: str
    selected_facts: dict[str, Any]
    missing_facts: tuple[str, ...]
    system_prompt: str | None = None
    user_prompt: str | None = None


NARRATIVE_CRAFT_REQUIREMENTS: tuple[str, ...] = (
    "Develop each paragraph with a claim, verified support, and an implication grounded only in the supplied facts.",
    "Do not write inventory-style restatement that merely lists modules, components, or milestones as a comma series.",
    "When verified facts are list-shaped, relate the items through process, dependency, or schedule relationships already supported by those facts.",
    "For narrow stage or subsection slots, do not restate broader programme or document context owned by other sections.",
    "Prefer natural professional prose over formulaic connectors and compressed bullet-equivalent sentences.",
)

GENERIC_PROMPT_CRAFT_PROFILE = PromptCraftProfile(
    profile_id="generic_evidence_only_craft_v1",
    authoring_family="GENERIC",
    requirements=(
        "Use neutral professional terminology appropriate to the supplied evidence; do not import terminology or examples from another document family.",
    ),
)

PROMPT_CRAFT_PROFILES: dict[str, PromptCraftProfile] = {
    "project_pru": PromptCraftProfile(
        profile_id="project_pru_craft_v1",
        authoring_family="project_pru",
        requirements=(
            "Use programme and engineering language appropriate to the verified project evidence, without implying unsupported maturity or capability.",
            "For narrow stage or subsection slots, do not restart the full programme identity, objective, or airframe description already covered elsewhere.",
            'EVIDENCE SUFFICIENCY EXAMPLE - Evidence: "Tactical ISR for defense and security forces" ALLOWED: "The purpose is tactical ISR for defense and security forces." NOT ALLOWED: "The platform provides tactical ISR capabilities for defense forces."',
            'STATUS PRESERVATION EXAMPLE - Evidence: "The platform is planned for tactical ISR." BAD: "The platform is operational and provides deployed theatre support." GOOD: "The platform is planned for tactical ISR."',
        ),
    ),
    "technical_proposal": PromptCraftProfile(
        profile_id="technical_proposal_craft_v1",
        authoring_family="technical_proposal",
        requirements=(
            "Use precise technical-proposal terminology supported by the verified evidence.",
            "Explain supported design, implementation, interface, verification, and delivery relationships without importing domain assumptions.",
        ),
    ),
    "shipping_policy_proposal": PromptCraftProfile(
        profile_id="shipping_policy_proposal_craft_v1",
        authoring_family="shipping_policy_proposal",
        requirements=(
            "Use clear policy and implementation language supported by the verified evidence.",
            "Distinguish policy intent, institutional responsibilities, implementation measures, and expected outcomes without promoting planned measures to completed results.",
        ),
    ),
}


def prompt_craft_profile_for_slot(slot: SlotContract) -> PromptCraftProfile:
    """Resolve craft by certified authoring family, with a neutral fallback."""

    family = (slot.authoring_family or "").strip()
    return PROMPT_CRAFT_PROFILES.get(family, GENERIC_PROMPT_CRAFT_PROFILE)

# Slots that consume shared inventories but should not own the full enumeration.
_SECONDARY_INVENTORY_ROLES: frozenset[str] = frozenset(
    {
        "milestone_1_body",
        "milestone_2_body",
        "milestone_3_body",
        "integration_timeline",
        "level_1_completion_criteria",
    }
)

_SECONDARY_OWNERSHIP_CRAFT = (
    "This section is secondary for full hardware inventories: summarize only the "
    "module/component relationships required for this stage; do not re-enumerate "
    "entire inventories owned by dedicated modules, scope, or engineering sections."
)
_SPARSE_EVIDENCE_CRAFT = (
    "Selected evidence for this slot is sparse. Write concise grounded prose from "
    "the verified facts only. Preferred length must never force padding, restatement, "
    "or unsupported elaboration."
)


def craft_requirements_for_slot(
    slot: SlotContract,
    base: tuple[str, ...],
    *,
    selected_facts: Mapping[str, Any] | None = None,
) -> tuple[str, ...]:
    """Layer family craft and generic cross-section hints onto shared policy."""
    from .evidence_richness import evidence_is_sparse

    profile = prompt_craft_profile_for_slot(slot)
    requirements = tuple(base) + profile.requirements
    role = (slot.semantic_role or "").strip()
    if role in _SECONDARY_INVENTORY_ROLES:
        requirements = requirements + (_SECONDARY_OWNERSHIP_CRAFT,)
    if selected_facts is not None and evidence_is_sparse(selected_facts):
        requirements = requirements + (_SPARSE_EVIDENCE_CRAFT,)
    return requirements



DEFAULT_POLICIES = {
    ContentType.NARRATIVE: PromptPolicy(
        policy_id="narrative_prompt_policy_v3",
        content_type=ContentType.NARRATIVE,
        user_template="narrative_v3.j2",
        grounding_policy=(
            "Write precise professional proposal narrative using only the verified project facts supplied.",
            "Never invent specifications, quantities, dates, certifications, commitments, or capabilities.",
        ),
        output_preamble=(
            "Write developed professional paragraphs with clear section purpose and natural flow."
        ),
        output_style_requirements=(
            "Use only verified facts.",
            "Do not add a heading or bullet points.",
            "Return narrative text only; do not use Markdown, commentary, or JSON.",
        ),
        craft_requirements=NARRATIVE_CRAFT_REQUIREMENTS,
    ),
    ContentType.SCALAR: PromptPolicy(
        policy_id="scalar_prompt_policy_v1",
        content_type=ContentType.SCALAR,
        user_template="scalar_v1.j2",
        grounding_policy=(
            "Return only the requested value using the verified project facts supplied.",
            "Never invent or infer a missing value.",
        ),
        output_preamble="Return one concise plain-text value.",
        output_style_requirements=(
            "Use only verified facts.",
            "Do not add a label, heading, Markdown, commentary, or JSON.",
        ),
    ),
    ContentType.TABLE: PromptPolicy(
        policy_id="table_prompt_policy_v1",
        content_type=ContentType.TABLE,
        user_template="table_v1.j2",
        grounding_policy=(
            "Create only the requested table-cell content from verified facts.",
            "Never invent missing values and do not include publisher instructions.",
        ),
        output_preamble="Return plain text suitable for the existing table destination.",
        output_style_requirements=("Use only verified facts.",),
    ),
}


VERIFIED_FACT_FORMAT_VERSION = "lossless_json_lists_v2"


def _format_verified_fact_value(value: Any) -> str:
    """Keep strings intact and serialize structured evidence without added facts."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


class FactSelector:
    """Select exact paths declared by one slot contract; never dump the input object."""

    def __init__(self, application_metadata: Mapping[str, str] | None = None):
        self.application_metadata = dict(application_metadata or {})

    @staticmethod
    def _resolve(facts: Mapping[str, Any], path: str) -> tuple[bool, Any]:
        current: Any = facts
        for component in path.split("."):
            if isinstance(current, (list, tuple)) and component.isdecimal():
                if int(component) >= len(current):
                    return False, None
                current = current[int(component)]
                continue
            if not isinstance(current, Mapping) or component not in current:
                return False, None
            current = current[component]
        if current is None or current == "" or current == [] or current == {} or current == ():
            return False, None
        return True, current

    def select(self, slot: SlotContract, facts: Mapping[str, Any]) -> FactSelection:
        if slot.application_value is not None:
            try:
                value = self._application_value(slot, facts)
                return FactSelection(selected={slot.slot_id: value}, missing=(), provenance={"authority": "APPLICATION_OWNED"})
            except (ValueError, InvalidOperation, KeyError, TypeError):
                return FactSelection(selected={}, missing=("APPLICATION_AUTHORITY_INVALID",), action="NEEDS_INPUT")
        if slot.omission_policy == "BLANK_UNUSED_ROW":
            found, rows = self._resolve(facts, slot.collection_path or "")
            if (not found) or (isinstance(rows, (list, tuple)) and slot.row_index >= len(rows)):
                return FactSelection(selected={}, missing=(), action="BLANK")
        selected: dict[str, Any] = {}
        missing: list[str] = []
        for path in slot.required_facts:
            found, value = self._resolve(facts, path)
            if found:
                selected[path] = value
            else:
                missing.append(path)
        if not slot.required_facts:
            missing.append("UNRESOLVED_FACT_AUTHORITY")
        if missing and slot.omission_policy == "BLANK_IF_MISSING" and not selected:
            return FactSelection(selected={}, missing=(), action="BLANK")
        if slot.content_type is not ContentType.NARRATIVE and not missing:
            if len(selected) != 1:
                missing.append("SCALAR_PROJECTION_REQUIRED")
            else:
                path, value = next(iter(selected.items()))
                if isinstance(value, (tuple, list)) and slot.scalar_separator is not None and all(isinstance(v, str) and v.strip() for v in value):
                    selected[path] = slot.scalar_separator.join(value)
                elif isinstance(value, Mapping) and {"value", "unit", "modality"} <= set(value):
                    selected[path] = f"{value['value']} {value['unit']} ({value['modality']})"
                elif (
                    isinstance(value, (tuple, list))
                    and value
                    and all(isinstance(v, Mapping) and ("reference" in v or "title" in v) for v in value)
                ):
                    # TechnicalReference tuples for SCALAR destinations (e.g. consolidated_references_list).
                    parts = []
                    for item in value:
                        reference = str(item.get("reference") or "").strip()
                        title = str(item.get("title") or "").strip()
                        if reference and title and title.casefold() not in reference.casefold():
                            parts.append(f"{title}: {reference}")
                        elif reference:
                            parts.append(reference)
                        elif title:
                            parts.append(title)
                    if parts:
                        selected[path] = "; ".join(parts)
                    else:
                        missing.append("SCALAR_PROJECTION_REQUIRED")
                elif isinstance(value, (tuple, list, Mapping)):
                    missing.append("SCALAR_PROJECTION_REQUIRED")
                if isinstance(selected[path], str) and selected[path].strip().upper() == "N/A" and not slot.allow_na:
                    missing.append("NA_NOT_CERTIFIED")
        source_provenance = facts.get("provenance", {})
        # Missing historical provenance → LEGACY_UNKNOWN, never verified USER_INPUT.
        from .evidence_provenance import EvidenceOrigin, parse_legacy_label

        path_labels: dict[str, str] = {}
        for path in selected:
            if isinstance(source_provenance, Mapping) and path in source_provenance:
                path_labels[path] = parse_legacy_label(
                    path, source_provenance[path]
                ).as_legacy_label()
            elif isinstance(source_provenance, Mapping) and slot.collection_path in source_provenance:
                path_labels[path] = parse_legacy_label(
                    path, source_provenance[slot.collection_path]
                ).as_legacy_label()
            else:
                path_labels[path] = EvidenceOrigin.LEGACY_UNKNOWN.value
        return FactSelection(
            selected=selected,
            missing=tuple(missing),
            action="NEEDS_INPUT" if missing else "VALUE",
            provenance={
                "paths": path_labels,
                "collection_path": slot.collection_path,
                "row_index": slot.row_index,
                "capacity_items": slot.capacity_items,
            },
        )

    def _application_value(self, slot: SlotContract, facts: Mapping[str, Any]) -> str:
        rule = slot.application_value
        if rule.strategy == "METADATA":
            if self._resolve(facts, rule.metadata_key)[0] or self._resolve(facts, slot.slot_id)[0]:
                raise ValueError("caller cannot override application metadata")
            value = self.application_metadata[rule.metadata_key]
            if not value.strip():
                raise ValueError("missing controlled metadata")
            return value
        if rule.strategy == "CONSTANT":
            if self._resolve(facts, slot.slot_id)[0]:
                raise ValueError("caller cannot override certified label")
            return rule.constant
        operands = []
        for path in rule.operand_paths:
            found, value = self._resolve(facts, path)
            if not found or not isinstance(value, Mapping):
                raise ValueError("sum operand must declare value, unit and modality")
            amount = Decimal(str(value["value"]))
            if not amount.is_finite() or amount < 0:
                raise ValueError("invalid operand")
            operands.append((amount, value["unit"], value["modality"]))
        unit, modality = operands[0][1:]
        if unit not in {"W", "INR", "INR_crore"} or not modality or any(v[1:] != (unit, modality) for v in operands):
            raise ValueError("incompatible quantities; elapsed duration is not additive")
        total = sum((v[0] for v in operands), Decimal(0))
        if rule.reconciliation_path:
            found, supplied = self._resolve(facts, rule.reconciliation_path)
            if found and (not isinstance(supplied, Mapping) or Decimal(str(supplied["value"])) != total or supplied.get("unit") != unit or supplied.get("modality") != modality):
                raise ValueError("contradictory supplied total")
        elif self._resolve(facts, slot.slot_id)[0]:
            raise ValueError("caller cannot override computed total")
        return f"{format(total, 'f')} {unit} ({modality})"


_SERIES_INDEX = re.compile(r"\s+\d+$")


def model_facing_section_label(display_name: str) -> str:
    """Strip orchestration series indexes from model-facing section labels."""
    label = _SERIES_INDEX.sub("", (display_name or "").strip())
    return label or display_name


def split_coverage_requirements(
    coverage: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split certified coverage into semantic requirements vs routing metadata.

    Trailing destination ordinals / occurrence labels (``integration 10``,
    ``scope 1``) are routing metadata, not factual propositions the model must
    echo unless independently present in destination evidence.
    """
    semantic: list[str] = []
    routing: list[str] = []
    for item in coverage:
        raw = (item or "").strip()
        if not raw:
            continue
        cleaned = _SERIES_INDEX.sub("", raw).strip()
        if cleaned and cleaned != raw:
            routing.append(raw)
            if cleaned not in semantic:
                semantic.append(cleaned)
        elif raw not in semantic:
            semantic.append(raw)
    return tuple(semantic), tuple(routing)


def model_facing_coverage(coverage: tuple[str, ...]) -> tuple[str, ...]:
    """Expose semantic coverage phrases without destination indexes."""
    semantic, _routing = split_coverage_requirements(coverage)
    return semantic if semantic else coverage


def model_facing_purpose(slot: SlotContract) -> str:
    """Never send physical token / slot IDs as writing purpose."""
    label = model_facing_section_label(slot.display_name)
    return f"Write the {label} section using only verified facts."


class PromptEngine:
    def __init__(
        self,
        policies: Mapping[ContentType, PromptPolicy] | None = None,
        renderer: JinjaPromptRenderer | None = None,
    ):
        self._policies = dict(policies or DEFAULT_POLICIES)
        self._renderer = renderer or JinjaPromptRenderer()

    def build(
        self,
        slot: SlotContract,
        facts: Mapping[str, Any],
        *,
        style_contract: Mapping[str, Any] | None = None,
        target_words: int | None = None,
    ) -> tuple[str, str, str]:
        from .evidence_richness import effective_length_slot
        from .length_flexibility import resolve_narrative_length
        slot = effective_length_slot(slot, selected_facts=facts)
        policy = self._policies[slot.content_type]
        verified_facts = tuple(
            VerifiedFactRenderItem(
                label=key.replace("_", " ").replace(".", " / ").title(),
                value=_format_verified_fact_value(value),
            )
            for key, value in facts.items()
        )
        style_guidance_block = None
        if slot.content_type is ContentType.NARRATIVE:
            style_guidance_block = format_authoring_style_guidance_block(
                slot.semantic_role,
                style_contract=style_contract,
            )
        bounds = resolve_narrative_length(
            content_type=slot.content_type.value,
            min_words=slot.length.min_words,
            preferred_words=slot.length.preferred_words,
            max_words=slot.length.max_words,
            target_words=target_words,
        )
        preferred_words = (
            bounds.target_words
            if bounds.target_words is not None
            else slot.length.preferred_words
        )
        preferred_min_words = (
            bounds.preferred_min_words if bounds.mode == "FLEXIBLE_TARGET" else None
        )
        preferred_max_words = (
            bounds.preferred_max_words if bounds.mode == "FLEXIBLE_TARGET" else None
        )
        render_input = PromptRenderInput(
            section_display_name=model_facing_section_label(slot.display_name),
            semantic_purpose=model_facing_purpose(slot),
            required_coverage=model_facing_coverage(slot.coverage_requirements),
            verified_facts=verified_facts,
            minimum_words=bounds.hard_min_words,
            preferred_words=preferred_words,
            maximum_words=bounds.hard_max_words,
            preferred_min_words=preferred_min_words,
            preferred_max_words=preferred_max_words,
            minimum_paragraphs=slot.paragraphs.min,
            preferred_paragraphs=slot.paragraphs.preferred,
            maximum_paragraphs=slot.paragraphs.max,
            output_preamble=policy.output_preamble,
            output_style_requirements=policy.output_style_requirements,
            grounding_policy=policy.grounding_policy,
            craft_requirements=craft_requirements_for_slot(
                slot, policy.craft_requirements, selected_facts=facts,
            ),
            style_guidance_block=style_guidance_block,
        )
        rendered = self._renderer.render(
            policy_id=policy.policy_id,
            system_template=policy.system_template,
            user_template=policy.user_template,
            render_input=render_input,
        )
        return rendered.policy_id, rendered.system_prompt, rendered.user_prompt


class TemplateRuntime:
    """Runtime boundary: loads compiled JSON and never imports compiler/analyzer code."""

    def __init__(
        self,
        registry: TemplateRegistry,
        *,
        fact_selector: FactSelector | None = None,
        prompt_engine: PromptEngine | None = None,
        style_retriever: Any | None = None,
    ):
        self.registry = registry
        self.fact_selector = fact_selector or FactSelector()
        self.prompt_engine = prompt_engine or PromptEngine()
        # Optional Style-RAG port. None → facts-only / role STYLE_GUIDANCE.
        self.style_retriever = style_retriever

    def preview_prompt(
        self,
        template_id: str,
        version: str,
        slot_id: str,
        facts: Mapping[str, Any],
        *,
        style_contract: Mapping[str, Any] | None = None,
        resolve_style: bool = True,
    ) -> PromptPreview:
        package = self.registry.load(template_id, version)
        slot = package.slot(slot_id)
        selection = self.fact_selector.select(slot, facts)
        if selection.missing:
            return PromptPreview(
                status="MISSING_REQUIRED_FACTS",
                template_id=template_id,
                template_version=version,
                slot_id=slot_id,
                prompt_policy_id=self.prompt_engine._policies[slot.content_type].policy_id,
                selected_facts=selection.selected,
                missing_facts=selection.missing,
            )
        contract = style_contract
        if contract is None and resolve_style and self.style_retriever is not None:
            from .style_authoring import resolve_style_authoring_bundle

            bundle = resolve_style_authoring_bundle(
                slot=slot,
                template_id=template_id,
                style_retriever=self.style_retriever,
            )
            contract = bundle.style_contract
        semantic = package.semantic_section(slot_id)
        policy_id, system, user = self.prompt_engine.build(
            slot,
            selection.selected,
            style_contract=contract,
            target_words=getattr(semantic, "target_words", None),
        )
        return PromptPreview(
            status="READY",
            template_id=template_id,
            template_version=version,
            slot_id=slot_id,
            prompt_policy_id=policy_id,
            selected_facts=selection.selected,
            missing_facts=(),
            system_prompt=system,
            user_prompt=user,
        )

    def load_package(self, template_id: str, version: str) -> TemplatePackage:
        return self.registry.load(template_id, version)


__all__ = [
    "DEFAULT_POLICIES", "FactSelection", "FactSelector", "MissingFactsResult",
    "GENERIC_PROMPT_CRAFT_PROFILE", "NARRATIVE_CRAFT_REQUIREMENTS",
    "PROMPT_CRAFT_PROFILES", "PromptCraftProfile", "PromptEngine",
    "PromptPolicy", "PromptPreview", "prompt_craft_profile_for_slot",
    "TemplateRuntime", "model_facing_coverage", "model_facing_purpose",
    "model_facing_section_label",
]
