"""Deterministic structure-override seam for compiled template packages.

The production default deliberately calls this resolver with no override.  In
that case the exact package and approved plan objects are returned unchanged.
Physical Word mutation is outside this seam.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Any, Mapping

from .fingerprints import canonical_hash
from .models import ContentType, TemplatePackage


class StructureChangeClass(str, Enum):
    NO_OVERRIDE = "NO_OVERRIDE"
    DISPLAY_CHANGE = "DISPLAY_CHANGE"
    STRUCTURE_CHANGED = "STRUCTURE_CHANGED"


@dataclass(frozen=True)
class StructureOverride:
    """Explicit user intent; no field is inferred by an LLM or retriever."""

    heading_text: Mapping[str, str] | None = None
    heading_order: tuple[str, ...] | None = None
    destination_display_names: Mapping[str, str] | None = None
    destination_order: tuple[str, ...] | None = None
    semantic_roles: Mapping[str, str] | None = None
    content_kinds: Mapping[str, ContentType | str] | None = None


@dataclass(frozen=True)
class ApprovedTemplateStructure:
    package: TemplatePackage
    canonical_payload: Mapping[str, Any]
    topology_payload: Mapping[str, Any]
    canonical_structure_hash: str
    topology_hash: str
    module_order: tuple[str, ...]
    heading_order: tuple[str, ...]
    destination_order: tuple[str, ...]
    publisher_inputs: Mapping[str, Any]


@dataclass(frozen=True)
class ResolvedStructure:
    approved: ApprovedTemplateStructure
    package: TemplatePackage
    approved_plan: Any | None
    classification: StructureChangeClass
    canonical_payload: Mapping[str, Any]
    topology_payload: Mapping[str, Any]
    canonical_structure_hash: str
    topology_hash: str
    plan_reusable: bool
    live_structural_override: bool


_MODULE_HEADING = re.compile(r"\bmodule\s+\d+\b", re.IGNORECASE)


def _destination_payload(package: TemplatePackage) -> list[dict[str, Any]]:
    return [
        {
            "slot_id": slot.slot_id,
            "display_name": slot.display_name,
            "semantic_role": slot.semantic_role,
            "content_kind": slot.content_type.value,
            "binding_ids": [slot.binding_id, *slot.additional_binding_ids],
        }
        for slot in package.slot_contracts
    ]


def approved_template_structure(package: TemplatePackage) -> ApprovedTemplateStructure:
    headings = [heading.model_dump(mode="json") for heading in package.structural_ir.headings]
    destinations = _destination_payload(package)
    publisher_inputs = {
        "bindings": [binding.model_dump(mode="json") for binding in package.bindings],
        "requirements": package.requirements.model_dump(mode="json"),
        "physical_regions": {
            "paragraph_regions": [item.model_dump(mode="json") for item in package.structural_ir.paragraph_regions],
            "tables": [item.model_dump(mode="json") for item in package.structural_ir.tables],
            "sections": [item.model_dump(mode="json") for item in package.structural_ir.sections],
            "headers_footers": [item.model_dump(mode="json") for item in package.structural_ir.headers_footers],
        },
    }
    canonical_payload = {
        "template_id": package.manifest.identity.template_id,
        "template_version": package.manifest.identity.template_version,
        "headings": headings,
        "destinations": destinations,
        "publisher_inputs": publisher_inputs,
    }
    topology_payload = {
        "headings": [
            {
                "heading_id": item["heading_id"],
                "level": item["level"],
                "parent_heading_id": item["parent_heading_id"],
                "body_index": item["body_index"],
            }
            for item in headings
        ],
        "destinations": [
            {
                "slot_id": item["slot_id"],
                "semantic_role": item["semantic_role"],
                "content_kind": item["content_kind"],
                "binding_ids": item["binding_ids"],
            }
            for item in destinations
        ],
        "publisher_inputs": publisher_inputs,
    }
    return ApprovedTemplateStructure(
        package=package,
        canonical_payload=canonical_payload,
        topology_payload=topology_payload,
        canonical_structure_hash=canonical_hash(canonical_payload),
        topology_hash=canonical_hash(topology_payload),
        module_order=tuple(
            item["heading_id"] for item in headings if _MODULE_HEADING.search(item["text"])
        ),
        heading_order=tuple(item["heading_id"] for item in headings),
        destination_order=tuple(item["slot_id"] for item in destinations),
        publisher_inputs=publisher_inputs,
    )


def resolve_template_structure(
    package: TemplatePackage,
    override: StructureOverride | None = None,
    *,
    approved_plan: Any | None = None,
) -> ResolvedStructure:
    approved = approved_template_structure(package)
    if override is None:
        return ResolvedStructure(
            approved=approved,
            package=package,
            approved_plan=approved_plan,
            classification=StructureChangeClass.NO_OVERRIDE,
            canonical_payload=approved.canonical_payload,
            topology_payload=approved.topology_payload,
            canonical_structure_hash=approved.canonical_structure_hash,
            topology_hash=approved.topology_hash,
            plan_reusable=True,
            live_structural_override=False,
        )

    headings = [dict(item) for item in approved.canonical_payload["headings"]]
    destinations = [dict(item) for item in approved.canonical_payload["destinations"]]
    heading_by_id = {item["heading_id"]: item for item in headings}
    destination_by_id = {item["slot_id"]: item for item in destinations}
    structural = False

    for heading_id, text in (override.heading_text or {}).items():
        if heading_id not in heading_by_id or not str(text).strip():
            raise ValueError(f"unknown or blank heading display override: {heading_id}")
        heading_by_id[heading_id]["text"] = str(text).strip()
    if override.heading_order is not None:
        approved_heading_order = approved.heading_order
        structural = structural or override.heading_order != approved_heading_order
        ordered_headings = [heading_by_id[item] for item in override.heading_order if item in heading_by_id]
        if len(ordered_headings) == len(headings) and set(override.heading_order) == set(approved_heading_order):
            headings = ordered_headings
    for slot_id, text in (override.destination_display_names or {}).items():
        if slot_id not in destination_by_id or not str(text).strip():
            raise ValueError(f"unknown or blank destination display override: {slot_id}")
        destination_by_id[slot_id]["display_name"] = str(text).strip()
    for slot_id, role in (override.semantic_roles or {}).items():
        if slot_id not in destination_by_id:
            structural = True
            continue
        if destination_by_id[slot_id]["semantic_role"] != role:
            destination_by_id[slot_id]["semantic_role"] = role
            structural = True
    for slot_id, kind in (override.content_kinds or {}).items():
        if slot_id not in destination_by_id:
            structural = True
            continue
        value = ContentType(kind).value
        if destination_by_id[slot_id]["content_kind"] != value:
            destination_by_id[slot_id]["content_kind"] = value
            structural = True
    if override.destination_order is not None:
        structural = structural or override.destination_order != approved.destination_order
        ordered = [destination_by_id[item] for item in override.destination_order if item in destination_by_id]
        if len(ordered) != len(destinations) or set(override.destination_order) != set(approved.destination_order):
            structural = True
        else:
            destinations = ordered

    canonical_payload = {
        **approved.canonical_payload,
        "headings": headings,
        "destinations": destinations,
    }
    topology_payload = {
        **approved.topology_payload,
        "headings": [
            {
                "heading_id": item["heading_id"],
                "level": item["level"],
                "parent_heading_id": item["parent_heading_id"],
                "body_index": item["body_index"],
            }
            for item in headings
        ],
        "destinations": [
            {
                "slot_id": item["slot_id"],
                "semantic_role": item["semantic_role"],
                "content_kind": item["content_kind"],
                "binding_ids": item["binding_ids"],
            }
            for item in destinations
        ],
    }
    changed = canonical_hash(canonical_payload) != approved.canonical_structure_hash
    classification = (
        StructureChangeClass.STRUCTURE_CHANGED
        if structural
        else StructureChangeClass.DISPLAY_CHANGE
        if changed
        else StructureChangeClass.NO_OVERRIDE
    )
    return ResolvedStructure(
        approved=approved,
        package=package,
        approved_plan=approved_plan if classification is not StructureChangeClass.STRUCTURE_CHANGED else None,
        classification=classification,
        canonical_payload=canonical_payload,
        topology_payload=topology_payload,
        canonical_structure_hash=canonical_hash(canonical_payload),
        topology_hash=canonical_hash(topology_payload),
        plan_reusable=classification is not StructureChangeClass.STRUCTURE_CHANGED,
        live_structural_override=classification is StructureChangeClass.STRUCTURE_CHANGED,
    )


def resolved_configuration_fingerprint(
    existing_fingerprint: str, resolution: ResolvedStructure
) -> str:
    """Preserve old identity for no override; bind explicit overrides to new runs."""

    if resolution.classification is StructureChangeClass.NO_OVERRIDE:
        return existing_fingerprint
    return canonical_hash({
        "existing_generation_configuration_fingerprint": existing_fingerprint,
        "resolved_structure_hash": resolution.canonical_structure_hash,
        "classification": resolution.classification.value,
    })


__all__ = [
    "ApprovedTemplateStructure", "ResolvedStructure", "StructureChangeClass",
    "StructureOverride", "approved_template_structure",
    "resolve_template_structure", "resolved_configuration_fingerprint",
]
