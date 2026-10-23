"""DRAFT named-token re-baseline against final source.docx files.

Produces READY_FOR_HUMAN_REVIEW artifacts. Does not approve TemplateReview
packages, does not overwrite historical registry 1.0.0, and does not modify
source.docx. Physical token names stay distinct from semantic destination IDs.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any
from zipfile import ZipFile

from .compiler import TemplateCompiler
from .models import (
    BindingIR,
    ContentType,
    LengthContract,
    ParagraphContract,
    ReviewedSlot,
    SemanticIR,
    SemanticSectionIR,
    SlotContract,
    TemplateRequirements,
    TemplateReview,
)
from .named_token import TokenMatch, is_allowed_package_part, scan_docx_tokens
from .registry import digest_file
from .style_authoring import AUTHORING_FAMILY_BY_TEMPLATE_ID, style_template_family


ROOT = Path(__file__).resolve().parents[3]
FINAL_SOURCE_ROOT = ROOT / "documents" / "Template Document"
PROPOSED_PACKAGE_VERSION = "2.0.0"
NUMBERED_TOKEN = re.compile(r"^(?P<stem>(?=[A-Za-z0-9_]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9_]*?)_(?P<index>\d+)$")
SLOT_ID = re.compile(r"^[a-z][a-z0-9_]*$")

FINAL_TEMPLATE_IDS = (
    "project_pru",
    "technical_proposal",
    "shipping_policy_central",
    "shipping_policy_state",
)

# Same visible identity may occupy body/header/textbox. Group only these.
IDENTITY_SHARED_TOKEN_IDS = frozenset({
    "programme_name",
    "programme_name_short",
    "project_name",
    "project_title",
    "state_name",
    "COMPANY_NAME",
    "CIN",
    "GSTIN",
    "PAN",
    "DOCUMENT_ID",
    "VERSION_NUMBER",
    "document_number",
    "client_name",
    "proposal_title",
})

APPLICATION_OWNED_TOKEN_IDS = frozenset({
    "DOCUMENT_ID",
    "VERSION_NUMBER",
    "document_number",
})

NARRATIVE_STEMS = (
    "summary", "scope", "purpose", "approach", "narrative", "description",
    "methodology", "risk", "introduction", "background", "conclusion",
    "overview", "justification", "analysis", "objective", "benefit",
    "capability", "requirement", "compliance", "policy", "deliverable",
)


def final_source_path(template_id: str) -> Path:
    return FINAL_SOURCE_ROOT / template_id / "1.0.0" / "source.docx"


def sanitize_slot_id(value: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")
    if not text or not text[0].isalpha():
        text = f"token_{text}" if text else "token"
    if not SLOT_ID.fullmatch(text):
        raise ValueError(f"cannot form slot_id from {value!r}")
    return text


def numbered_series(token_id: str) -> tuple[str, int] | None:
    match = NUMBERED_TOKEN.fullmatch(token_id)
    if match is None:
        return None
    return match.group("stem"), int(match.group("index"))


def is_narrative_token(token_id: str) -> bool:
    folded = token_id.casefold()
    return any(stem in folded for stem in NARRATIVE_STEMS)


def value_owner_for_token(token_id: str) -> str:
    if token_id in APPLICATION_OWNED_TOKEN_IDS:
        return "APPLICATION_OWNED"
    if is_narrative_token(token_id):
        return "LLM_WORDING"
    return "USER_FACT"


def make_named_token_binding(
    *,
    binding_id: str,
    slot_id: str,
    match: TokenMatch,
    source_template_sha256: str,
    replace_scope: str,
    shared_value_group: str | None,
    fallback_behavior: str,
    value_owner: str,
) -> BindingIR:
    locator = {
        "package_part": match.package_part,
        "token_id": match.token_id,
        "token_syntax": match.syntax,
        "story": match.story,
        "occurrence_index": match.occurrence_index if replace_scope == "ONE" else 0,
        "occurrence_count": match.occurrence_count,
        "textbox_index": match.textbox_index,
        "preceding_visible_text": match.preceding_visible_text if replace_scope == "ONE" else "",
        "following_visible_text": match.following_visible_text if replace_scope == "ONE" else "",
        "replace_scope": replace_scope,
        "shared_value_group": shared_value_group,
        "fallback_behavior": fallback_behavior,
        "source_template_sha256": source_template_sha256,
    }
    if match.in_repeating_section:
        locator["table_decision"] = "REPEAT"
    elif match.in_table:
        locator["table_decision"] = "UNDECIDED"
    return BindingIR(
        binding_id=binding_id,
        slot_id=slot_id,
        package_part=match.package_part,
        locator_type="NAMED_TOKEN",
        locator=locator,
        operation="REPLACE_NAMED_TOKEN",
        expected_current_state="NAMED_TOKEN",
        value_owner=value_owner,  # type: ignore[arg-type]
        visual_overflow_policy="ALLOW_NATURAL_REFLOW",
        alignment_policy="PRESERVE_EXISTING",
    )


def structural_operations_for_matches(
    matches: tuple[TokenMatch, ...],
    source_template_sha256: str,
) -> tuple[tuple[BindingIR, str], ...]:
    """A3 helper: one CERTIFIED_GROUP per (part, story, textbox, token)."""
    grouped: dict[tuple[str, str, int | None, str, str], list[TokenMatch]] = defaultdict(list)
    for item in matches:
        grouped[(item.package_part, item.story, item.textbox_index, item.token_id, item.syntax)].append(item)
    operations: list[tuple[BindingIR, str]] = []
    for index, (_key, group) in enumerate(
        sorted(grouped.items(), key=lambda item: item[0]),
        start=1,
    ):
        first = group[0]
        slot_id = sanitize_slot_id(f"{first.token_id}_{first.package_part}_{first.story}_{first.textbox_index or 0}_{index}")
        value = f"VAL_{sanitize_slot_id(first.token_id)}__{index:04d}"
        binding = make_named_token_binding(
            binding_id=f"binding_{index:03d}",
            slot_id=slot_id,
            match=first,
            source_template_sha256=source_template_sha256,
            replace_scope="CERTIFIED_GROUP",
            shared_value_group=f"{first.token_id}:{first.package_part}:{first.story}:{first.textbox_index}",
            fallback_behavior="FAIL",
            value_owner="USER_FACT",
        )
        locator = dict(binding.locator)
        locator["occurrence_count"] = len(group)
        locator["occurrence_index"] = 0
        locator["preceding_visible_text"] = ""
        locator["following_visible_text"] = ""
        binding = binding.model_copy(update={"locator": locator})
        operations.append((binding, value))
    return tuple(operations)


@dataclass(frozen=True)
class DraftDestination:
    slot_id: str
    semantic_destination_id: str
    physical_token_id: str
    token_syntax: str
    grouping: str
    required: bool
    fallback_behavior: str
    content_type: str
    required_facts: tuple[str, ...]
    capacity_items: int | None
    authoring_family: str
    value_owner: str
    bindings: tuple[BindingIR, ...]
    notes: tuple[str, ...]


def _group_key(item: TokenMatch) -> tuple[str, str, int | None, str, str]:
    return (item.package_part, item.story, item.textbox_index, item.token_id, item.syntax)


def propose_destinations(
    template_id: str,
    matches: tuple[TokenMatch, ...],
    source_hash: str,
) -> tuple[DraftDestination, ...]:
    # Locked controls are protected document structure, not generation slots.
    matches = tuple(item for item in matches if not item.in_locked_control)
    family = style_template_family(template_id)
    series_capacity: dict[str, int] = defaultdict(int)
    for item in matches:
        series = numbered_series(item.token_id)
        if series is not None:
            stem, index = series
            series_capacity[stem] = max(series_capacity[stem], index)

    identity_groups: dict[str, list[TokenMatch]] = defaultdict(list)
    remaining: list[TokenMatch] = []
    for item in matches:
        if item.token_id in IDENTITY_SHARED_TOKEN_IDS:
            identity_groups[item.token_id].append(item)
        else:
            remaining.append(item)

    destinations: list[DraftDestination] = []
    binding_number = 1
    used_slot_ids: set[str] = set()

    def unique_id(base: str) -> str:
        candidate = base
        suffix = 2
        while candidate in used_slot_ids:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used_slot_ids.add(candidate)
        return candidate

    def next_bindings(group: list[TokenMatch], slot_id: str, owner: str, fallback: str, shared: str | None, scope: str) -> tuple[BindingIR, ...]:
        nonlocal binding_number
        built: list[BindingIR] = []
        grouped: dict[tuple[str, str, int | None, str, str], list[TokenMatch]] = defaultdict(list)
        for item in group:
            grouped[_group_key(item)].append(item)
        for key, items in sorted(grouped.items(), key=lambda row: row[0]):
            selected = items if scope == "ONE" else items[:1]
            for item in selected:
                locator_match = TokenMatch(
                    token_id=item.token_id,
                    syntax=item.syntax,
                    story=item.story,
                    package_part=item.package_part,
                    occurrence_index=item.occurrence_index if scope == "ONE" else 0,
                    occurrence_count=item.occurrence_count if scope == "ONE" else len(items),
                    textbox_index=item.textbox_index,
                    start=item.start,
                    end=item.end,
                    preceding_visible_text="" if scope != "ONE" else item.preceding_visible_text,
                    following_visible_text="" if scope != "ONE" else item.following_visible_text,
                    visible_token=item.visible_token,
                    in_table=item.in_table,
                    in_repeating_section=item.in_repeating_section,
                    in_locked_control=item.in_locked_control,
                )
                built.append(
                    make_named_token_binding(
                        binding_id=f"binding_{binding_number:03d}",
                        slot_id=slot_id,
                        match=locator_match,
                        source_template_sha256=source_hash,
                        replace_scope=scope,
                        shared_value_group=shared,
                        fallback_behavior=fallback,
                        value_owner=owner,
                    )
                )
                binding_number += 1
        return tuple(built)

    for token_id, group in sorted(identity_groups.items()):
        slot_id = unique_id(sanitize_slot_id(token_id))
        owner = value_owner_for_token(token_id)
        destinations.append(
            DraftDestination(
                slot_id=slot_id,
                semantic_destination_id=slot_id,
                physical_token_id=token_id,
                token_syntax=group[0].syntax,
                grouping="IDENTITY_SHARED_CERTIFIED_GROUP_DRAFT",
                required=True,
                fallback_behavior="FAIL",
                content_type=ContentType.SCALAR.value,
                required_facts=(sanitize_slot_id(token_id),),
                capacity_items=None,
                authoring_family=family,
                value_owner=owner,
                bindings=next_bindings(
                    group, slot_id, owner, "FAIL", f"identity:{token_id}", "ONE",
                ),
                notes=(
                    "Each physical occurrence keeps its own binding.",
                    "The shared identity value must stay consistent across those bindings.",
                ),
            )
        )

    remaining_groups: dict[tuple[str, str, int | None, str, str], list[TokenMatch]] = defaultdict(list)
    for item in remaining:
        remaining_groups[_group_key(item)].append(item)

    for key, group in sorted(remaining_groups.items(), key=lambda row: row[0]):
        first = group[0]
        series = numbered_series(first.token_id)
        optional = series is not None
        fallback = "BLANK" if optional else "FAIL"
        owner = value_owner_for_token(first.token_id)
        narrative = is_narrative_token(first.token_id)
        if len(group) == 1:
            scope = "ONE"
            grouping = "UNIQUE_OCCURRENCE"
            slot_base = sanitize_slot_id(
                f"{first.token_id}_{first.story.lower()}"
                if first.story != "BODY"
                else first.token_id
            )
            notes = (
                "Physical token name is not automatically the semantic destination.",
            )
        else:
            scope = "ONE"
            grouping = "CONTEXT_IDENTITY_ONE_DRAFT"
            slot_base = sanitize_slot_id(f"{first.token_id}_{first.story.lower()}_ctx")
            notes = (
                "Repeated token is NOT auto-grouped; each occurrence keeps certified context.",
                "Human may certify a shared-value group only when semantically identical.",
            )
        capacity = series_capacity.get(series[0]) if series is not None else None
        fact_path = sanitize_slot_id(series[0]) if series is not None else sanitize_slot_id(first.token_id)
        for item in group:
            slot_id = unique_id(
                slot_base if len(group) == 1 else sanitize_slot_id(
                    f"{first.token_id}_{first.story.lower()}_occ{item.occurrence_index + 1}"
                )
            )
            destinations.append(
                DraftDestination(
                    slot_id=slot_id,
                    semantic_destination_id=slot_id,
                    physical_token_id=first.token_id,
                    token_syntax=first.syntax,
                    grouping=grouping,
                    required=not optional,
                    fallback_behavior=fallback,
                    content_type=(ContentType.NARRATIVE if narrative else ContentType.SCALAR).value,
                    required_facts=() if optional else (fact_path,),
                    capacity_items=capacity if optional else None,
                    authoring_family=family,
                    value_owner=owner,
                    bindings=next_bindings(
                        [item], slot_id, owner, fallback, None, scope,
                    ),
                    notes=notes + (
                        (
                            f"Numbered optional placeholder; unused occurrences BLANK; "
                            f"series capacity {capacity}."
                        )
                        if optional else
                        "Required until human marks optional.",
                    ),
                )
            )
    return tuple(destinations)


def _reviewed_slot(destination: DraftDestination) -> ReviewedSlot:
    narrative = destination.content_type == ContentType.NARRATIVE.value
    primary, *rest = destination.bindings
    return ReviewedSlot(
        slot_id=destination.slot_id,
        display_name=destination.semantic_destination_id.replace("_", " ").title(),
        semantic_role=destination.semantic_destination_id,
        content_type=ContentType.NARRATIVE if narrative else ContentType.SCALAR,
        purpose=(
            f"DRAFT destination for physical token {destination.physical_token_id}."
        ),
        required_facts=destination.required_facts,
        # A physical token identifies placement/routing. It is not evidence and
        # therefore creates no mandatory factual prose obligation by itself.
        coverage_requirements=(),
        length=(
            LengthContract(min_words=0, preferred_words=80, max_words=250)
            if narrative
            else LengthContract(min_words=0, preferred_words=8, max_words=40)
        ),
        paragraphs=(
            ParagraphContract(min=1, preferred=1, max=3)
            if narrative
            else ParagraphContract(min=1, preferred=1, max=1)
        ),
        binding=primary,
        required=destination.required,
        additional_bindings=tuple(rest),
        capacity_items=destination.capacity_items,
    )


def draft_template_review(
    template_id: str,
    source_hash: str,
    destinations: tuple[DraftDestination, ...],
) -> TemplateReview:
    return TemplateReview(
        template_id=template_id,
        template_version=PROPOSED_PACKAGE_VERSION,
        source_template_hash=source_hash,
        reviewed_slots=tuple(_reviewed_slot(item) for item in destinations),
    )


def scan_package_inventory(source: Path) -> dict[str, Any]:
    with ZipFile(source) as package:
        parts = [
            name for name in package.namelist() if is_allowed_package_part(name)
        ]
    matches = scan_docx_tokens(source)
    unique = sorted({item.token_id for item in matches})
    return {
        "source": str(source),
        "package_parts_scanned": parts,
        "unique_token_ids": unique,
        "unique_count": len(unique),
        "occurrence_count": len(matches),
        "by_part": {
            part: sum(1 for item in matches if item.package_part == part)
            for part in parts
        },
        "stories": sorted({item.story for item in matches}),
    }


def write_draft_rebaseline(
    template_id: str,
    *,
    docs_root: Path,
    output_root: Path,
) -> dict[str, Any]:
    source = final_source_path(template_id)
    if not source.is_file():
        raise FileNotFoundError(source)
    source_hash = digest_file(source)
    compiler = TemplateCompiler()
    structural = compiler.analyze(source)
    matches = scan_docx_tokens(source)
    destinations = propose_destinations(template_id, matches, source_hash)
    review = draft_template_review(template_id, source_hash, destinations)
    slots = tuple(
        SlotContract(
            slot_id=item.slot_id,
            display_name=item.display_name,
            semantic_role=item.semantic_role,
            content_type=item.content_type,
            purpose=item.purpose,
            required_facts=item.required_facts,
            coverage_requirements=item.coverage_requirements,
            coverage_evidence_paths=item.coverage_evidence_paths,
            coverage_provenance=item.coverage_provenance,
            length=item.length,
            paragraphs=item.paragraphs,
            depends_on=item.depends_on,
            binding_id=item.binding.binding_id,
            required=item.required,
            additional_binding_ids=tuple(
                binding.binding_id for binding in item.additional_bindings
            ),
            capacity_items=item.capacity_items,
        )
        for item in review.reviewed_slots
    )
    bindings = []
    for item in review.reviewed_slots:
        bindings.append(item.binding)
        bindings.extend(item.additional_bindings)

    human_dir = docs_root / template_id
    binary_dir = output_root / template_id
    human_dir.mkdir(parents=True, exist_ok=True)
    binary_dir.mkdir(parents=True, exist_ok=True)

    inventory = scan_package_inventory(source)
    inventory["source_template_sha256"] = source_hash
    inventory["authoring_family"] = style_template_family(template_id)
    inventory["proposed_package_version"] = PROPOSED_PACKAGE_VERSION
    inventory["registration_status"] = "DRAFT"
    inventory["human_certification"] = "REQUIRED"
    inventory["slot_count"] = len(slots)
    inventory["binding_count"] = len(bindings)
    inventory["required_slots"] = sum(1 for item in slots if item.required)
    inventory["optional_slots"] = sum(1 for item in slots if not item.required)
    inventory["numbered_optional_blank"] = sum(
        1 for item in destinations if item.fallback_behavior == "BLANK"
    )
    inventory["identity_shared_slots"] = sum(
        1 for item in destinations if "IDENTITY_SHARED" in item.grouping
    )

    (human_dir / "token_inventory.json").write_text(
        json.dumps(inventory, indent=2), encoding="utf-8"
    )
    (human_dir / "structural_ir.json").write_text(
        structural.model_dump_json(indent=2), encoding="utf-8"
    )
    (human_dir / "destination_candidates.json").write_text(
        json.dumps(
            [
                {
                    "slot_id": item.slot_id,
                    "semantic_destination_id": item.semantic_destination_id,
                    "physical_token_id": item.physical_token_id,
                    "token_syntax": item.token_syntax,
                    "grouping": item.grouping,
                    "required": item.required,
                    "fallback_behavior": item.fallback_behavior,
                    "content_type": item.content_type,
                    "required_facts": list(item.required_facts),
                    "capacity_items": item.capacity_items,
                    "authoring_family": item.authoring_family,
                    "value_owner": item.value_owner,
                    "binding_ids": [binding.binding_id for binding in item.bindings],
                    "notes": list(item.notes),
                }
                for item in destinations
            ],
            indent=2,
        ),
        encoding="utf-8",
    )
    (human_dir / "slots.json").write_text(
        json.dumps([item.model_dump(mode="json") for item in slots], indent=2),
        encoding="utf-8",
    )
    (human_dir / "bindings.json").write_text(
        json.dumps([item.model_dump(mode="json") for item in bindings], indent=2),
        encoding="utf-8",
    )
    (human_dir / "template_review_DRAFT.json").write_text(
        review.model_dump_json(indent=2), encoding="utf-8"
    )
    semantic = SemanticIR(
        sections=tuple(
            SemanticSectionIR(
                slot_id=item.slot_id,
                display_name=item.display_name,
                semantic_role=item.semantic_role,
                content_type=item.content_type,
                purpose=item.purpose,
                required_facts=item.required_facts,
                coverage_requirements=item.coverage_requirements,
                coverage_evidence_paths=item.coverage_evidence_paths,
                coverage_provenance=item.coverage_provenance,
                expected_output_type=(
                    "professional narrative"
                    if item.content_type is ContentType.NARRATIVE
                    else "plain text value"
                ),
                depends_on=item.depends_on,
            )
            for item in review.reviewed_slots
        )
    )
    requirements = TemplateRequirements(
        required_slot_ids=tuple(item.slot_id for item in slots if item.required),
        optional_slot_ids=tuple(item.slot_id for item in slots if not item.required),
    )
    (human_dir / "semantic_ir.json").write_text(
        semantic.model_dump_json(indent=2), encoding="utf-8"
    )
    (human_dir / "requirements.json").write_text(
        requirements.model_dump_json(indent=2), encoding="utf-8"
    )
    (human_dir / "draft_manifest.json").write_text(
        json.dumps(
            {
                "identity": {
                    "template_id": template_id,
                    "template_version": PROPOSED_PACKAGE_VERSION,
                    "template_hash": source_hash,
                    "registration_status": "DRAFT",
                    "source_template_filename": "source.docx",
                },
                "registered": False,
                "auto_approved": False,
                "historical_package_untouched": True,
                "note": (
                    "DRAFT candidate only. Not written to template_registry. "
                    "Human TemplateReview certification is required before compile/approve."
                ),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (human_dir / "fact_policy.json").write_text(
        json.dumps(
            {
                "authoring_family": style_template_family(template_id),
                "fact_selector": "proposal_ai_agent.template_architecture.runtime.FactSelector",
                "typed_input_models": (
                    "project_facts.load_project_facts"
                    if template_id == "project_pru"
                    else "json object at CLI input boundary"
                ),
                "application_owned_tokens": sorted(APPLICATION_OWNED_TOKEN_IDS),
                "identity_shared_tokens": sorted(IDENTITY_SHARED_TOKEN_IDS),
                "optional_numbered_blank": True,
                "capacity_rule": "TEMPLATE_CAPACITY_EXCEEDED -> REVIEW_REQUIRED",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (human_dir / "omission_and_capacity_policy.json").write_text(
        json.dumps(
            {
                "unused_optional_numbered_placeholders": "BLANK",
                "never_silently_truncate_template_capacity": True,
                "facts_exceed_capacity": {
                    "code": "TEMPLATE_CAPACITY_EXCEEDED",
                    "document_state": "REVIEW_REQUIRED",
                    "provenance": ["slot_id", "fact_path", "supplied_count", "template_capacity"],
                },
                "auto_approve_template_review": False,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    semantic_lines = [
        f"# {template_id} semantic destination candidates (DRAFT)",
        "",
        "Physical token name is not the semantic destination name.",
        "Do not auto-approve. Grouping of repeated tokens is proposed only where marked.",
        "",
        f"- source_sha256: `{source_hash}`",
        f"- authoring_family: `{style_template_family(template_id)}`",
        f"- slots: {len(slots)}",
        f"- bindings: {len(bindings)}",
        "",
        "| semantic_destination | physical_token | grouping | required | fallback | facts |",
        "|---|---|---|---|---|---|",
    ]
    for item in destinations:
        semantic_lines.append(
            f"| `{item.semantic_destination_id}` | `{item.physical_token_id}` | "
            f"{item.grouping} | {item.required} | {item.fallback_behavior} | "
            f"{', '.join(item.required_facts) or '—'} |"
        )
    (human_dir / "semantic_destination_candidates.md").write_text(
        "\n".join(semantic_lines) + "\n", encoding="utf-8"
    )
    (binary_dir / "READY_FOR_HUMAN_REVIEW.json").write_text(
        json.dumps(inventory, indent=2), encoding="utf-8"
    )
    return inventory


def write_all_draft_rebaselines(
    *,
    docs_root: Path | None = None,
    output_root: Path | None = None,
) -> dict[str, Any]:
    docs_root = docs_root or (ROOT / "docs" / "stabilization" / "phase_c_rebaseline")
    output_root = output_root or (ROOT / "output" / "phase_c_draft")
    docs_root.mkdir(parents=True, exist_ok=True)
    reports = {
        template_id: write_draft_rebaseline(
            template_id, docs_root=docs_root, output_root=output_root
        )
        for template_id in FINAL_TEMPLATE_IDS
    }
    index = {
        "status": "READY_FOR_HUMAN_REVIEW",
        "auto_approved": False,
        "historical_packages_untouched": True,
        "proposed_package_version": PROPOSED_PACKAGE_VERSION,
        "authoring_family_map": dict(AUTHORING_FAMILY_BY_TEMPLATE_ID),
        "templates": {
            template_id: {
                "unique_tokens": report["unique_count"],
                "occurrences": report["occurrence_count"],
                "slots": report["slot_count"],
                "bindings": report["binding_count"],
                "required_slots": report["required_slots"],
                "optional_slots": report["optional_slots"],
                "source_template_sha256": report["source_template_sha256"],
                "authoring_family": report["authoring_family"],
            }
            for template_id, report in reports.items()
        },
    }
    (docs_root / "READY_FOR_HUMAN_REVIEW.md").write_text(
        "\n".join(
            [
                "# Phase C — four-template DRAFT re-baseline",
                "",
                "Status: **READY_FOR_HUMAN_REVIEW**. No TemplateReview was auto-approved.",
                "Historical `template_registry/*/1.0.0` packages were not overwritten.",
                "Final `source.docx` files were not modified.",
                "",
                json.dumps(index, indent=2),
                "",
            ]
        ),
        encoding="utf-8",
    )
    (docs_root / "index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")
    return index


__all__ = [
    "FINAL_TEMPLATE_IDS",
    "PROPOSED_PACKAGE_VERSION",
    "draft_template_review",
    "final_source_path",
    "make_named_token_binding",
    "propose_destinations",
    "structural_operations_for_matches",
    "write_all_draft_rebaselines",
    "write_draft_rebaseline",
]
