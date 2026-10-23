"""Human-facing form presentation derived from a template input contract.

The presentation schema is not generation authority. Bindings, validators, and
the publisher still read facts. This module only decides which contract fields
a person should see, and how a submitted form normalizes back into facts.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping as MappingABC
from decimal import Decimal, InvalidOperation
from typing import Literal
import re
import types
from typing import Any, Mapping, Union, get_args, get_origin

from pydantic import BaseModel

from proposal_ai_agent.project_facts import ProjectFacts
from proposal_ai_agent.template_architecture.certification_gates import resolve_input_contract
from proposal_ai_agent.template_architecture.models import InputFieldContract, TemplatePackage

# Common document-identity scalars. Applied only when the resolved contract
# actually has the field. Not a template-specific form.
# Shown on a full ProjectFacts contract even when a slot does not require them.
# Package-specific identifiers such as cin/pan stay visible only when that
# template's required facts name them.
_IDENTITY_FIELDS: tuple[str, ...] = (
    "project_title",
    "project_name",
    "proposal_title",
    "proposal_subtitle",
    "document_number",
    "reference",
    "programme",
    "programme_code_line",
    "prepared_by",
    "recipient",
)

_ROLE_GROUPS: dict[str, tuple[str, str, int]] = {
    "document_identity": ("document", "Project / document", 10),
    "executive_summary": ("introduction", "Introduction", 20),
    "scope_body": ("introduction", "Introduction", 20),
    "technical_approach": ("technical", "Technical approach", 30),
}

_SYSTEM_FIELDS = frozenset({"provenance", "certified_tables"})
_MODULE_RECORD_FIELDS = frozenset(
    {
        "name",
        "short_name",
        "introduction",
        "integration",
        "bill_of_materials_bom",
        "power_consumption",
        "platform_specifications",
    }
)
_INDEX_SPLIT = re.compile(r"^(?P<stem>.+)\.(?P<index>\d+)$")


def _humanize(name: str) -> str:
    text = name.replace("_", " ").replace(".", " ").strip()
    if not text:
        return name
    return text[:1].upper() + text[1:]


def _annotation_kind(annotation: Any) -> str:
    origin = get_origin(annotation)
    if origin in {Union, types.UnionType}:
        args = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(args) == 1:
            return _annotation_kind(args[0])
        return "json"
    if origin in {tuple, list}:
        inner = get_args(annotation)
        if inner and inner[0] is str:
            return "lines"
        return "json"
    if origin in {dict, Mapping}:
        return "json"
    if annotation is str:
        return "string"
    return "json"


def _field(field_id: str, *, kind: str, label: str | None = None, required: bool = False,
           group: str = "", order: int = 0, user_visible: bool = True, advanced: bool = False,
           repeatable: bool = False, conditional_on: str = "", role: str = "PRIMARY_USER_INPUT",
           help_text: str = "", placeholder: str = "") -> dict[str, Any]:
    return {
        "field_id": field_id,
        "label": label or _humanize(field_id.split(".")[-1]),
        "description": help_text,
        "help_text": help_text,
        "input_type": kind,
        "required": required,
        "group": group,
        "order": order,
        "user_visible": user_visible,
        "advanced": advanced,
        "repeatable": repeatable,
        "conditional_on": conditional_on,
        "placeholder": placeholder or ("One item per line" if kind == "lines" else ""),
        "options": [],
        "role": role,
    }


class UnsupportedInputError(ValueError):
    """A required contract shape has no safe normal input control."""


def _unsupported(path: str) -> None:
    raise UnsupportedInputError(f"UNSUPPORTED_INPUT: {path}: required shape has no supported normal control")


def _unwrap(shape: Any) -> Any:
    if get_origin(shape) in {Union, types.UnionType}:
        args = [arg for arg in get_args(shape) if arg is not type(None)]
        if len(args) == 1:
            return _unwrap(args[0])
        structured = [arg for arg in args if get_origin(arg) in {dict, Mapping, MappingABC, list, tuple}]
        if structured:
            return structured[0]
    return shape


def _shape_kind(shape: Any) -> str:
    shape = _unwrap(shape)
    if isinstance(shape, InputFieldContract):
        return shape.kind
    origin = get_origin(shape)
    if origin in {list, tuple}:
        return "array"
    if origin in {dict, Mapping, MappingABC} or (isinstance(shape, type) and issubclass(shape, BaseModel)):
        return "object"
    if origin is Literal:
        return _shape_kind(type(get_args(shape)[0]))
    if shape is bool:
        return "boolean"
    if shape is int:
        return "integer"
    if shape in {float, Decimal}:
        return "number"
    return "string"


def _shape_children(shape: Any) -> dict[str, Any]:
    shape = _unwrap(shape)
    if isinstance(shape, InputFieldContract):
        return shape.properties
    if isinstance(shape, type) and issubclass(shape, BaseModel):
        return {name: field.annotation for name, field in shape.model_fields.items() if name != "source_id"}
    return {}


def _shape_item(shape: Any) -> Any:
    shape = _unwrap(shape)
    if isinstance(shape, InputFieldContract):
        return shape.items
    args = get_args(shape)
    return args[0] if args else None


def _shape_at(contract: Any, path: str) -> Any:
    shape = contract if isinstance(contract, InputFieldContract) or isinstance(contract, type) or get_origin(contract) else ProjectFacts
    for part in path.split(".") if path else []:
        shape = _unwrap(shape)
        children = _shape_children(shape)
        if part in children:
            shape = children[part]
        elif _shape_kind(shape) == "array" and part.isdigit():
            shape = _shape_item(shape)
        elif get_origin(shape) in {dict, Mapping, MappingABC}:
            shape = get_args(shape)[1]
        else:
            return None
    return shape


def _typed_field(path: str, shape: Any, *, required: bool = False) -> dict[str, Any]:
    kind = _shape_kind(shape)
    if kind == "array" and _shape_kind(_shape_item(shape)) not in {"object", "array", "json"}:
        kind = "lines"
    spec = _field(path, kind=kind, label=_humanize(path), required=required)
    shape = _unwrap(shape)
    if isinstance(shape, InputFieldContract):
        spec["options"] = list(shape.allowed_values or ())
    elif get_origin(shape) is Literal:
        spec["options"] = list(get_args(shape))
    if kind == "boolean":
        allowed = shape.allowed_values if isinstance(shape, InputFieldContract) else None
        spec["options"] = [str(value).lower() for value in allowed] if allowed else ["true", "false"]
    if _unwrap(shape) is Decimal:
        spec["numeric_type"] = "decimal"
    if kind == "lines" and _shape_kind(shape) == "array":
        spec["item_spec"] = _typed_field(path, _shape_item(shape))
    return spec


def _record_controls(shape: Any, required_paths: set[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    fields: list[dict[str, Any]] = []
    nested: list[dict[str, Any]] = []

    def walk(path: str, node: Any) -> None:
        kind = _shape_kind(node)
        required = any(p == path or p.startswith(path + ".") for p in required_paths)
        if kind == "object":
            children = _shape_children(node)
            # Open mappings expose only keys named by the package selectors.
            if not children:
                keys = {p[len(path) + 1:].split(".")[0] for p in required_paths if p.startswith(path + ".")}
                children = {key: _shape_at(node, key) for key in sorted(keys)}
            for name, child in children.items():
                walk(path + "." + name if path else name, child)
        elif kind == "array" and _shape_kind(_shape_item(node)) == "object":
            prefixes = {p[len(path) + 1:].split(".", 1)[-1] for p in required_paths if p.startswith(path + ".")}
            columns, grandchildren = _record_controls(_shape_item(node), prefixes)
            if grandchildren:
                _unsupported(path)
            if columns:
                nested.append({"field_id": path, "label": _humanize(path), "columns": columns,
                               "optional": not required, "conditional_on": [], "role": "STRUCTURED_COLLECTION"})
        elif kind == "array" and _shape_kind(_shape_item(node)) == "array":
            indexes = {p[len(path) + 1:].split(".")[0] for p in required_paths if p.startswith(path + ".")}
            if not indexes and required:
                _unsupported(path)
            for index in sorted(indexes, key=int):
                walk(path + "." + index, _shape_item(node))
        elif kind == "array" and _shape_kind(_shape_item(node)) not in {"object", "array", "json"}:
            indexes = {p[len(path) + 1:].split(".")[0] for p in required_paths if p.startswith(path + ".")}
            if indexes and path not in required_paths:
                for index in sorted(indexes, key=int):
                    walk(path + "." + index, _shape_item(node))
            else:
                fields.append(_typed_field(path, node, required=required))
        elif kind not in {"object", "array", "json"}:
            fields.append(_typed_field(path, node, required=required))
        elif required:
            _unsupported(path)
    for name, child in _shape_children(shape).items():
        walk(name, child)
    return fields, nested


def assembly_collection_names(package: TemplatePackage) -> set[str]:
    """Top-level fact names owned by certified assembly bindings, not ProjectFacts."""

    names: set[str] = set()
    model_fields = set(ProjectFacts.model_fields)
    for binding in package.bindings:
        if binding.operation not in {"REPEAT_SECTION_GROUP_V1", "REPEAT_TABLE_ROW_V1"}:
            continue
        path = binding.locator.get("collection_path")
        if not isinstance(path, str) or not path:
            continue
        root = path.split(".", 1)[0]
        if root not in model_fields:
            names.add(root)
    return names


def accepted_extra_roots(package: TemplatePackage) -> set[str]:
    """Fact roots this package declares outside the ProjectFacts model."""

    roots = set(assembly_collection_names(package))
    model_fields = set(ProjectFacts.model_fields)
    for slot in package.slot_contracts:
        for path in slot.required_facts:
            root = path.split(".", 1)[0]
            if root not in model_fields:
                roots.add(root)
    return roots


def input_contract_fields(package: TemplatePackage) -> list[dict[str, str]]:
    """Return template-specific fields: name, kind, required.

    Kept for callers that still read the raw contract outline. The proposal
    form renders ``build_form_presentation`` instead.
    """

    contract = resolve_input_contract(package)
    if isinstance(contract, InputFieldContract):
        rows: list[dict[str, str]] = []
        for name, node in contract.properties.items():
            if node.kind == "string":
                kind = "string"
            elif node.kind == "array" and node.items is not None and node.items.kind == "string":
                kind = "lines"
            else:
                kind = "json"
            rows.append({"name": name, "kind": kind, "required": "no", "label": name.replace("_", " ")})
        return rows + _assembly_field_rows(package, {item["name"] for item in rows})
    if contract is ProjectFacts:
        rows = []
        for name, field in ProjectFacts.model_fields.items():
            if name == "provenance":
                continue
            rows.append(
                {
                    "name": name,
                    "kind": _annotation_kind(field.annotation),
                    "required": "yes" if field.is_required() else "no",
                    "label": name.replace("_", " "),
                }
            )
        return rows + _assembly_field_rows(package, {item["name"] for item in rows})
    return _assembly_field_rows(package, set())


def _assembly_field_rows(package: TemplatePackage, present: set[str]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for binding in package.bindings:
        if binding.operation not in {"REPEAT_SECTION_GROUP_V1", "REPEAT_TABLE_ROW_V1"}:
            continue
        path = binding.locator.get("collection_path")
        if not isinstance(path, str) or not path:
            continue
        root = path.split(".", 1)[0]
        if root in present or root in ProjectFacts.model_fields:
            continue
        present.add(root)
        required = "yes" if binding.locator.get("empty_policy") == "NEEDS_INPUT" else "no"
        rows.append(
            {
                "name": root,
                "kind": "json",
                "required": required,
                "label": root.replace("_", " "),
            }
        )
    return rows


def _contract_kind(contract: Any, name: str) -> str | None:
    if isinstance(contract, InputFieldContract):
        node = contract.properties.get(name)
        if node is None:
            return None
        if node.kind == "string":
            return "string"
        if node.kind == "array" and node.items is not None and node.items.kind == "string":
            return "lines"
        return "json"
    if contract is ProjectFacts or name in ProjectFacts.model_fields:
        field = ProjectFacts.model_fields.get(name)
        if field is None:
            return "string"
        return _annotation_kind(field.annotation)
    return "string"


def _section_label(collection_path: str, group_label: str) -> str:
    raw = group_label or collection_path
    cleaned: list[str] = []
    for word in raw.replace("_", " ").split():
        if word.isupper() and len(word) <= 5:
            continue
        if word.lower() in {"optional", "remove", "legacy"}:
            continue
        if word.upper().endswith("V1"):
            continue
        cleaned.append(word)
    text = " ".join(cleaned).strip()
    return _humanize(text or collection_path.split(".")[-1])


def _is_legacy_group(locator: Mapping[str, Any]) -> bool:
    label = str(locator.get("group_label") or "").lower()
    if "remove" in label or "legacy" in label:
        return True
    subsections = locator.get("subsections") or []
    presence: list[str] = []
    for subsection in subsections:
        if isinstance(subsection, Mapping):
            presence.extend(str(item) for item in (subsection.get("presence_paths") or []))
    content = locator.get("content_bindings") or []
    nested = locator.get("nested_row_bindings") or []
    return (
        "remove" in label
        and not content
        and not nested
        and set(presence) <= {"keep"}
    )


def _column_fields(cells: list[Any]) -> list[dict[str, Any]]:
    columns: list[dict[str, Any]] = []
    for cell in cells:
        if not isinstance(cell, Mapping):
            continue
        item_path = cell.get("item_path")
        if not isinstance(item_path, str) or not item_path or cell.get("serial"):
            continue
        columns.append(
            _field(item_path, kind="string", role="STRUCTURED_COLLECTION", repeatable=True)
        )
    return columns


def _item_fields_from_group(locator: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for binding in locator.get("content_bindings") or []:
        if not isinstance(binding, Mapping):
            continue
        item_path = binding.get("item_path")
        if not isinstance(item_path, str) or not item_path:
            continue
        match = _INDEX_SPLIT.match(item_path)
        stem = match.group("stem") if match else item_path
        optional = bool(binding.get("optional"))
        if stem not in grouped:
            grouped[stem] = {"optional_flags": [], "indexed": bool(match)}
            order.append(stem)
        grouped[stem]["optional_flags"].append(optional)
        grouped[stem]["indexed"] = grouped[stem]["indexed"] or bool(match)

    subsection_ids: list[str] = []
    for subsection in locator.get("subsections") or []:
        if isinstance(subsection, Mapping) and isinstance(subsection.get("subsection_id"), str):
            subsection_ids.append(subsection["subsection_id"])

    title_field = None
    for heading in locator.get("heading_bindings") or []:
        if not isinstance(heading, Mapping):
            continue
        title_path = heading.get("title_item_path")
        if isinstance(title_path, str) and title_path and heading.get("role") == "group":
            title_field = _field(
                title_path,
                kind="string",
                label="Title",
                required=True,
                role="STRUCTURED_COLLECTION",
                placeholder="Module title",
            )
            break

    primary: list[dict[str, Any]] = []
    optional_fields: list[dict[str, Any]] = []
    for index, stem in enumerate(order):
        info = grouped[stem]
        kind = "lines" if info["indexed"] or stem in {"introduction", "integration", "power_consumption", "bill_of_materials_bom"} else "string"
        # Later subsections are optional parts of the item. Leaving them blank
        # omits that subsection instead of asking for raw JSON.
        later = stem in subsection_ids and subsection_ids.index(stem) >= 2
        spec = _field(
            stem,
            kind=kind if kind == "lines" or info["indexed"] else "lines",
            role="STRUCTURED_COLLECTION",
            required=not later and not all(info["optional_flags"]),
            help_text="Optional for this module." if later else "",
        )
        if later:
            optional_fields.append(spec)
        else:
            primary.append(spec)
    return primary, optional_fields, title_field


def _nested_editors(locator: Mapping[str, Any]) -> list[dict[str, Any]]:
    editors: list[dict[str, Any]] = []
    for nested in locator.get("nested_row_bindings") or []:
        if not isinstance(nested, Mapping):
            continue
        path = nested.get("collection_path")
        if not isinstance(path, str) or not path:
            continue
        columns = _column_fields(list(nested.get("cells") or []))
        if not columns:
            continue
        editors.append(
            {
                "field_id": path,
                "label": _humanize(path),
                "columns": columns,
                "optional": nested.get("empty_policy") != "NEEDS_INPUT",
                "conditional_on": next((list(section.get("presence_paths") or []) for section in locator.get("subsections") or [] if section.get("subsection_id") == nested.get("subsection_id")), []),
                "role": "STRUCTURED_COLLECTION",
            }
        )
    return editors


def _structured_collection(locator: Mapping[str, Any]) -> bool:
    if _is_legacy_group(locator):
        return False
    subsections = [item for item in (locator.get("subsections") or []) if isinstance(item, Mapping)]
    real_presence = False
    for subsection in subsections:
        paths = [str(item) for item in (subsection.get("presence_paths") or [])]
        if paths and set(paths) != {"keep"}:
            real_presence = True
    title = any(
        isinstance(item, Mapping) and item.get("title_item_path") and item.get("role") == "group"
        for item in (locator.get("heading_bindings") or [])
    )
    max_items = locator.get("max_items")
    many = max_items is None or (isinstance(max_items, int) and max_items > 1)
    return bool(real_presence and (title or many or len(subsections) > 1))


def _required_path_roles(package: TemplatePackage) -> dict[str, str]:
    roles: dict[str, str] = {}
    for slot in package.slot_contracts:
        for path in slot.required_facts:
            current = roles.get(path)
            if current == "document_identity":
                continue
            if path not in roles or slot.semantic_role == "document_identity":
                roles[path] = slot.semantic_role
    return roles


def _required_slot_paths(package: TemplatePackage) -> set[str]:
    required: set[str] = set()
    for slot in package.slot_contracts:
        if slot.required:
            required.update(slot.required_facts)
    return required


def _projection_plan(required_paths: set[str], item_field_ids: set[str]) -> tuple[str, list[str]] | None:
    instances: dict[str, set[str]] = {}
    for path in required_paths:
        parts = path.split(".")
        if len(parts) < 4 or not parts[3].isdigit():
            continue
        root, instance, field = parts[0], parts[1], parts[2]
        if field not in item_field_ids and field not in _MODULE_RECORD_FIELDS:
            continue
        if field in item_field_ids or field in {"name", "short_name"}:
            instances.setdefault(root, set()).add(instance)
    if not instances:
        return None
    root = max(instances, key=lambda key: len(instances[key]))
    ordered = sorted(instances[root], key=lambda name: (int(name.rsplit("_", 1)[-1]) if name.rsplit("_", 1)[-1].isdigit() else 999, name))
    return root, ordered


def _section_matches_field(section_id: str, field_id: str) -> bool:
    if "." in field_id:
        return False
    if field_id == section_id or field_id.startswith(section_id + "_") or section_id.startswith(field_id + "_"):
        return True
    if section_id and section_id in field_id:
        return True
    stem = section_id.split("_")[0]
    if stem.endswith("s") and len(stem) > 3:
        stem = stem[:-1]
    if len(stem) < 3:
        return False
    return stem in field_id.split("_")


def _collection_label(path: str) -> str:
    leaf = path.split(".")[-1]
    if leaf.endswith("_collection"):
        leaf = leaf[: -len("_collection")]
    label = _humanize(leaf)
    if not label.endswith("s"):
        label += "s"
    return label


def _record_item_fields(field_id: str) -> list[dict[str, Any]] | None:
    """Derive a repeatable row editor from a ProjectFacts tuple-of-records field."""

    field = ProjectFacts.model_fields.get(field_id)
    if field is None:
        return None
    annotation = field.annotation
    origin = get_origin(annotation)
    if origin in {Union, types.UnionType}:
        args = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(args) != 1:
            return None
        annotation = args[0]
        origin = get_origin(annotation)
    if origin not in {tuple, list}:
        return None
    inner = get_args(annotation)
    if not inner:
        return None
    model = inner[0]
    if not isinstance(model, type) or not issubclass(model, BaseModel):
        return None
    columns, _ = _record_controls(model, set())
    return columns or None


def _append_record_collection(
    collections: list[dict[str, Any]],
    *,
    field_id: str,
    required: bool,
) -> bool:
    item_fields = _record_item_fields(field_id)
    if not item_fields:
        return False
    label = _collection_label(field_id)
    collections.append(
        {
            "field_id": field_id,
            "label": label,
            "add_label": "Add " + (label[:-1] if label.endswith("s") else label).lower(),
            "repeatable": True,
            "required": required,
            "role": "STRUCTURED_COLLECTION",
            "user_visible": True,
            "title_field": None,
            "item_fields": item_fields,
            "optional_item_fields": [],
            "nested": [],
            "projects_to": None,
            "instance_ids": [],
        }
    )
    return True


def empty_presentation() -> dict[str, Any]:
    return {
        "groups": [],
        "collections": [],
        "repeat_rows": [],
        "optional_sections": [],
        "advanced_fields": [],
        "hidden_field_ids": [],
        "accepted_roots": [],
    }


def build_form_presentation(package: TemplatePackage) -> dict[str, Any]:
    """Derive groups, repeatable editors, and visibility from package semantics."""

    contract = resolve_input_contract(package)
    model_fields = set(ProjectFacts.model_fields)
    path_roles = _required_path_roles(package)
    required_paths = _required_slot_paths(package)
    required_roots = {path.split(".", 1)[0] for path in required_paths}
    owned_paths = set(_SYSTEM_FIELDS)
    for slot in package.slot_contracts:
        if slot.application_value is not None:
            owned_paths.add(slot.slot_id)
            if slot.application_value.strategy == "METADATA":
                owned_paths.add(slot.application_value.metadata_key)

    def application_owned(path: str) -> bool:
        return any(path == owner or path.startswith(owner + ".") for owner in owned_paths)

    legacy_ids: list[str] = []
    collections: list[dict[str, Any]] = []
    optional_sections: list[dict[str, Any]] = []
    repeat_rows: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for binding in package.bindings:
        if binding.operation not in {"REPEAT_SECTION_GROUP_V1", "REPEAT_TABLE_ROW_V1"}:
            continue
        locator = binding.locator
        path = locator.get("collection_path")
        if not isinstance(path, str) or not path or path in seen_paths:
            continue
        seen_paths.add(path)
        if binding.operation == "REPEAT_TABLE_ROW_V1":
            columns = _column_fields(list(locator.get("cells") or []))
            if not columns:
                continue
            required = locator.get("empty_policy") == "NEEDS_INPUT"
            repeat_rows.append(
                {
                    "field_id": path,
                    "name_key": path.replace(".", "__"),
                    "label": _humanize(path),
                    "columns": columns,
                    "required": required,
                    "user_visible": True,
                    "advanced": not required,
                    "repeatable": True,
                    "role": "STRUCTURED_COLLECTION" if required else "OPTIONAL_SECTION",
                    "conditional_on": "",
                }
            )
            continue
        if _is_legacy_group(locator):
            legacy_ids.append(path)
            continue
        if _structured_collection(locator):
            primary, optional_item_fields, title_field = _item_fields_from_group(locator)
            item_ids = {title_field["field_id"]} if title_field else set()
            item_ids.update(item["field_id"] for item in primary)
            item_ids.update(item["field_id"] for item in optional_item_fields)
            plan = _projection_plan(required_paths, item_ids)
            label = _collection_label(path)
            collections.append(
                {
                    "field_id": path,
                    "label": label,
                    "add_label": "Add " + (label[:-1] if label.endswith("s") else label).lower(),
                    "repeatable": True,
                    "required": locator.get("empty_policy") == "NEEDS_INPUT",
                    "role": "STRUCTURED_COLLECTION",
                    "user_visible": True,
                    "title_field": title_field,
                    "item_fields": primary,
                    "optional_item_fields": optional_item_fields,
                    "nested": _nested_editors(locator),
                    "projects_to": plan[0] if plan else None,
                    "instance_ids": plan[1] if plan else [],
                }
            )
            continue
        if locator.get("empty_policy") == "REMOVE_GROUP":
            nested = _nested_editors(locator)
            optional_sections.append(
                {
                    "field_id": path,
                    "label": _section_label(path, str(locator.get("group_label") or "")),
                    "role": "OPTIONAL_SECTION",
                    "storage": "model" if path.split(".", 1)[0] in model_fields else "assembly",
                    "fields": [],
                    "rows": nested[0] if len(nested) == 1 else None,
                    "nested": nested,
                    "user_visible": True,
                }
            )

    covered_roots = {item["field_id"].split(".", 1)[0] for item in collections}
    covered_roots.update(item["projects_to"] for item in collections if item.get("projects_to"))
    for row in repeat_rows:
        covered_roots.add(row["field_id"].split(".", 1)[0])
    for collection in collections:
        stem = collection["field_id"]
        if stem.endswith("_collection"):
            stem = stem[: -len("_collection")]
        covered_roots.add(stem)
        covered_roots.add(stem + "s")

    hidden: list[dict[str, str]] = []
    for legacy_id in legacy_ids:
        hidden.append({"field_id": legacy_id, "role": "LEGACY_COMPATIBILITY"})

    grouped: dict[str, dict[str, Any]] = {}
    placed: set[str] = set()
    advanced_bucket: list[dict[str, Any]] = []

    def _add_scalar(field_id: str, *, required: bool, role_name: str, advanced: bool, role: str) -> None:
        if field_id in placed or field_id in _SYSTEM_FIELDS or field_id in covered_roots:
            return
        shape = _shape_at(contract, field_id)
        typed_kind = _typed_field(field_id, shape)["input_type"]
        kind = typed_kind if typed_kind not in {"object", "array"} else "json"
        if kind == "json":
            if _append_record_collection(collections, field_id=field_id, required=required):
                covered_roots.add(field_id)
                placed.add(field_id)
                return
            if required:
                _unsupported(field_id)
            hidden.append({"field_id": field_id, "role": "DERIVED_INTERNAL"})
            placed.add(field_id)
            return
        group_id, group_label, order = _ROLE_GROUPS.get(
            role_name, ("details", _humanize(role_name or "details"), 50)
        )
        if advanced:
            group_id, group_label, order = ("advanced", "Advanced fields", 80)
        spec = _field(
            field_id,
            kind=kind or "string",
            label=_humanize(field_id) if "." in field_id else None,
            required=required,
            group=group_id,
            order=order,
            advanced=advanced,
            user_visible=True,
            role=role,
        )
        typed = _typed_field(field_id, _shape_at(contract, field_id), required=required)
        if typed["input_type"] not in {"object", "array", "json"}:
            spec["input_type"] = typed["input_type"]
            spec["options"] = typed["options"]
            for key in ("numeric_type", "item_spec"):
                if key in typed:
                    spec[key] = typed[key]
        if application_owned(field_id):
            spec["application_owned"] = True
            spec["placeholder"] = "Assigned by the application"
        placed.add(field_id)
        if advanced:
            advanced_bucket.append(spec)
            return
        bucket = grouped.setdefault(group_id, {"id": group_id, "label": group_label, "order": order, "fields": []})
        bucket["fields"].append(spec)

    def add_structure(path: str, shape: Any, paths: set[str]) -> None:
        if application_owned(path):
            return
        kind = _shape_kind(shape)
        if kind == "object":
            children = _shape_children(shape)
            if not children:
                keys = {p[len(path) + 1:].split(".")[0] for p in paths if p.startswith(path + ".")}
                children = {key: _shape_at(shape, key) for key in sorted(keys)}
                if not children and path in paths:
                    if str in get_args(shape):
                        add_structure(path, str, paths)
                        return
                    if path in required_paths:
                        _unsupported(path)
            for name, child in children.items():
                add_structure(path + "." + name, child, paths)
            return
        if kind == "array" and _shape_kind(_shape_item(shape)) == "object":
            relative = {p[len(path) + 1:].split(".", 1)[-1] for p in paths if p.startswith(path + ".")}
            fields, nested = _record_controls(_shape_item(shape), relative)
            if fields or nested:
                label = _humanize(path)
                collections.append({"field_id": path, "label": label, "add_label": "Add item", "repeatable": True,
                                    "required": any(p == path or p.startswith(path + ".") for p in required_paths),
                                    "role": "STRUCTURED_COLLECTION", "user_visible": True, "title_field": None,
                                    "item_fields": fields, "optional_item_fields": [], "nested": nested,
                                    "projects_to": None, "instance_ids": []})
            return
        if kind == "array":
            item_kind = _shape_kind(_shape_item(shape))
            indexes = {p[len(path) + 1:].split(".")[0] for p in paths if p.startswith(path + ".")}
            if indexes and item_kind != "string" and path not in paths:
                for index in sorted(indexes, key=int):
                    add_structure(path + "." + index, _shape_item(shape), paths)
                return
            if item_kind in {"object", "array", "json"}:
                if any(p == path or p.startswith(path + ".") for p in required_paths):
                    _unsupported(path)
                return
        spec = _typed_field(path, shape, required=any(p == path or p.startswith(path + ".") for p in required_paths))
        if spec["input_type"] in {"object", "array", "json"}:
            if any(p == path or p.startswith(path + ".") for p in required_paths):
                _unsupported(path)
            return
        root = path.split(".")[0]
        bucket = grouped.setdefault(root, {"id": root, "label": _humanize(root), "order": 40, "fields": []})
        bucket["fields"].append(spec)

    structure_roots = set()
    for path in path_roles:
        root = path.split(".")[0]
        if _shape_at(contract, root) is not None and root not in covered_roots and root not in _SYSTEM_FIELDS and ("." in path or _shape_kind(_shape_at(contract, root)) in {"object", "array"}):
            structure_roots.add(root)
    if isinstance(contract, InputFieldContract):
        structure_roots.update(name for name, node in contract.properties.items() if node.kind in {"object", "array"} and name not in covered_roots and not application_owned(name))
    for root in sorted(structure_roots):
        add_structure(root, _shape_at(contract, root), set(path_roles))
        placed.add(root)
        covered_roots.add(root)

    scalar_paths = [path for path in sorted(required_paths) if "." not in path]
    for path in scalar_paths:
        _add_scalar(
            path,
            required=path in required_paths,
            role_name=path_roles.get(path, "document_identity"),
            advanced=False,
            role="PRIMARY_USER_INPUT",
        )

    # Indexed required paths with a small leaf set become repeatable rows when
    # no binding editor already covers that root.
    leaves: dict[str, set[str]] = {}
    leaf_roles: dict[str, str] = {}
    for path, role_name in path_roles.items():
        parts = path.split(".")
        if len(parts) < 2 or parts[0] in covered_roots or parts[0] in placed:
            continue
        if parts[1].isdigit():
            leaf = ".".join(parts[2:])
            if leaf:
                leaves.setdefault(parts[0], set()).add(leaf)
                leaf_roles.setdefault(parts[0], role_name)
        elif parts[0] not in required_roots:
            continue
        else:
            leaves.setdefault(parts[0], set()).add(".".join(parts[1:]))
            leaf_roles.setdefault(parts[0], role_name)

    for root, leaf_set in sorted(leaves.items()):
        if root in covered_roots or root in placed:
            continue
        simple = [leaf for leaf in sorted(leaf_set) if leaf and "." not in leaf]
        if 0 < len(simple) <= 12 and len(simple) == len(leaf_set) and all(path.split(".")[1].isdigit() for path in path_roles if path.startswith(root + ".")):
            collections.append(
                {
                    "field_id": root,
                    "label": _collection_label(root),
                    "add_label": "Add " + _humanize(root).lower(),
                    "repeatable": True,
                    "required": root in required_roots,
                    "role": "STRUCTURED_COLLECTION",
                    "user_visible": True,
                    "title_field": None,
                    "item_fields": [
                        _field(leaf, kind="string", role="STRUCTURED_COLLECTION", repeatable=True)
                        for leaf in simple
                    ],
                    "optional_item_fields": [],
                    "nested": [],
                    "projects_to": None,
                    "instance_ids": [],
                }
            )
            covered_roots.add(root)
            placed.add(root)
        else:
            for path in sorted(path_roles):
                if path.startswith(root + "."):
                    _add_scalar(path, required=path in required_paths, role_name=path_roles[path], advanced=False, role="PRIMARY_USER_INPUT")
            placed.add(root)

    if contract is ProjectFacts:
        for name in _IDENTITY_FIELDS:
            if name in ProjectFacts.model_fields:
                _add_scalar(
                    name,
                    required=name in required_paths,
                    role_name="document_identity",
                    advanced=False,
                    role="PRIMARY_USER_INPUT",
                )
        for name, field in ProjectFacts.model_fields.items():
            if name in placed or name in covered_roots:
                continue
            kind = _annotation_kind(field.annotation)
            if name in _SYSTEM_FIELDS:
                hidden.append({"field_id": name, "role": "SYSTEM_METADATA"})
                placed.add(name)
                continue
            if kind == "json":
                if _append_record_collection(
                    collections, field_id=name, required=name in required_roots
                ):
                    covered_roots.add(name)
                    placed.add(name)
                    continue
                if name in required_roots:
                    advanced_bucket.append(
                        _field(
                            name,
                            kind="json",
                            required=True,
                            group="advanced",
                            order=90,
                            advanced=True,
                            role="STRUCTURED_COLLECTION",
                            help_text="Expert JSON for this required structure.",
                            placeholder="JSON object or array",
                        )
                    )
                    placed.add(name)
                    continue
                hidden.append({"field_id": name, "role": "DERIVED_INTERNAL"})
                placed.add(name)
                continue
            _add_scalar(
                name,
                required=False,
                role_name="details",
                advanced=True,
                role="OPTIONAL_SECTION",
            )
    elif isinstance(contract, InputFieldContract):
        for name, node in contract.properties.items():
            if name in placed or name in covered_roots:
                continue
            kind = "string" if node.kind == "string" else "lines" if node.kind == "array" else "json"
            if kind == "json":
                hidden.append({"field_id": name, "role": "DERIVED_INTERNAL"})
                continue
            _add_scalar(name, required=name in required_paths, role_name="details", advanced=False, role="OPTIONAL_SECTION")

    # Move uncommon fields that belong to an optional section behind that section.
    claimable = list(advanced_bucket)
    advanced_bucket = []
    claimed: set[str] = set()
    for section in optional_sections:
        for spec in claimable:
            if spec["field_id"] in claimed or spec["required"] or spec["input_type"] == "json":
                continue
            if _section_matches_field(section["field_id"], spec["field_id"]):
                spec["conditional_on"] = section["field_id"]
                spec["advanced"] = False
                spec["group"] = section["field_id"]
                spec["role"] = "OPTIONAL_SECTION"
                section["fields"].append(spec)
                claimed.add(spec["field_id"])
    for spec in claimable:
        if spec["field_id"] not in claimed:
            advanced_bucket.append(spec)

    preferred_order = {name: index for index, name in enumerate(_IDENTITY_FIELDS)}
    preferred_order.update({"purpose": 0, "objective": 1, "scope": 2})
    for group in grouped.values():
        group["fields"] = [item for item in group["fields"] if item["field_id"] not in claimed]
        for field in group["fields"]:
            if field["field_id"] in preferred_order:
                field["order"] = preferred_order[field["field_id"]]
        group["fields"].sort(key=lambda item: (item["order"], item["label"]))

    groups = [group for group in grouped.values() if group["fields"]]
    groups.sort(key=lambda item: item["order"])

    # Collection item fields that correspond to a derived fact root stay hidden
    # as raw contract keys.
    for collection in collections:
        if collection.get("projects_to"):
            hidden.append({"field_id": collection["projects_to"], "role": "DERIVED_INTERNAL"})

    hidden_ids = []
    seen_hidden: set[str] = set()
    for item in hidden:
        if item["field_id"] in seen_hidden:
            continue
        seen_hidden.add(item["field_id"])
        hidden_ids.append(item)

    presentation = {
        "groups": groups,
        "collections": collections,
        "repeat_rows": repeat_rows,
        "optional_sections": optional_sections,
        "advanced_fields": advanced_bucket,
        "hidden_field_ids": hidden_ids,
        "accepted_roots": sorted(accepted_extra_roots(package) | (set(contract.properties) if isinstance(contract, InputFieldContract) else set())),
        "input_contract": contract.model_dump(mode="json") if isinstance(contract, InputFieldContract) else None,
        "application_owned_paths": sorted(owned_paths),
    }
    presentation["import_paths"] = _import_paths(path_roles, presentation, contract)
    return presentation


def default_visible_field_ids(presentation: Mapping[str, Any]) -> list[str]:
    ids: list[str] = []
    for group in presentation.get("groups") or []:
        for field in group.get("fields") or []:
            if field.get("user_visible") and not field.get("advanced") and not field.get("conditional_on"):
                ids.append(field["field_id"])
    for collection in presentation.get("collections") or []:
        if collection.get("user_visible", True):
            ids.append(collection["field_id"])
    for row in presentation.get("repeat_rows") or []:
        if row.get("required"):
            ids.append(row["field_id"])
    return ids


def parse_contract_overlay(
    form: Mapping[str, Any], fields: list[dict[str, str]]
) -> dict[str, Any]:
    """Read non-empty ``cf_<field>`` values. Empty fields stay absent."""

    by_name = {item["name"]: item for item in fields}
    overlay: dict[str, Any] = {}
    getter = getattr(form, "get", None)
    if getter is None:
        return overlay
    for name, spec in by_name.items():
        raw = getter(f"cf_{name}")
        if raw is None:
            continue
        text = str(raw).strip()
        if not text:
            continue
        kind = spec["kind"]
        if kind == "string":
            overlay[name] = text
        elif kind == "lines":
            overlay[name] = [line.strip() for line in text.splitlines() if line.strip()]
        else:
            try:
                overlay[name] = json.loads(text)
            except json.JSONDecodeError as error:
                raise ValueError(f"{name} must be JSON") from error
    return overlay


def _form_get(form: Mapping[str, Any], key: str) -> str:
    getter = getattr(form, "get", None)
    if getter is None:
        return ""
    raw = getter(key)
    if raw is None:
        return ""
    return str(raw).strip()


def _assign_path(target: dict[str, Any], path: str, value: Any, contract: Any = None) -> None:
    parts = path.split(".")
    cursor: Any = target
    for index, part in enumerate(parts):
        key: Any = int(part) if isinstance(cursor, list) else part
        if isinstance(cursor, list):
            while len(cursor) <= key:
                cursor.append(None)
        if index == len(parts) - 1:
            cursor[key] = value
            return
        current = cursor[key] if isinstance(cursor, list) else cursor.get(key)
        if not isinstance(current, (dict, list)):
            shape = _shape_at(contract, ".".join(parts[:index + 1]))
            current = [] if _shape_kind(shape) == "array" else {}
            cursor[key] = current
        cursor = current


def _parse_scalar(spec: Mapping[str, Any], text: str) -> Any:
    kind = spec.get("input_type") or spec.get("kind")
    if kind == "lines":
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        item_spec = spec.get("item_spec")
        return [_parse_scalar(item_spec, line) for line in lines] if item_spec else lines
    if kind == "json":
        try:
            return json.loads(text)
        except json.JSONDecodeError as error:
            raise ValueError(f"{spec.get('field_id') or spec.get('name')} must be JSON") from error
    options = spec.get("options") or []
    if options and text not in [str(value) for value in options]:
        raise ValueError(f"{spec['field_id']} must be one of the declared choices")
    if kind == "boolean":
        if text not in {"true", "false"}:
            raise ValueError(f"{spec['field_id']} must be true or false")
        return text == "true"
    if kind in {"integer", "number"}:
        try:
            if kind == "integer":
                return int(text)
            if spec.get("numeric_type") == "decimal":
                value = Decimal(text)
                if not value.is_finite():
                    raise ValueError("non-finite value")
            else:
                value = float(text)
                if not math.isfinite(value):
                    raise ValueError("non-finite value")
            return value
        except (InvalidOperation, ValueError, OverflowError) as error:
            raise ValueError(f"{spec['field_id']} must be a finite {kind}") from error
    return text


def _iter_indexes(form: Mapping[str, Any], prefix: str) -> list[int]:
    keys = list(form.keys()) if hasattr(form, "keys") else []
    found: set[int] = set()
    head = prefix
    for key in keys:
        if not isinstance(key, str) or not key.startswith(head):
            continue
        rest = key[len(head):]
        index = rest.split("_", 1)[0]
        if index.isdigit():
            found.add(int(index))
    return sorted(found)


def _project_collection(facts: dict[str, Any], collection: Mapping[str, Any]) -> None:
    target = collection.get("projects_to")
    instances = list(collection.get("instance_ids") or [])
    items = facts.get(collection["field_id"])
    if not target or not instances or not isinstance(items, list):
        return
    projected: dict[str, Any] = {}
    for index, item in enumerate(items):
        if index >= len(instances) or not isinstance(item, dict):
            continue
        record: dict[str, Any] = {}
        for key, value in item.items():
            if key not in _MODULE_RECORD_FIELDS or value in (None, "", [], {}):
                continue
            record[key] = value
        title = item.get("short_name") or item.get("name")
        if isinstance(title, str) and title.strip():
            record.setdefault("short_name", title.strip())
            record.setdefault("name", title.strip())
        if record:
            projected[instances[index]] = record
    if projected:
        facts[target] = projected



def _import_controls(presentation: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    controls = []
    for bucket in [*presentation["groups"], {"fields": presentation["advanced_fields"]}, *presentation["optional_sections"]]:
        controls.extend((f["field_id"], f) for f in bucket.get("fields", []))
    for collection in presentation["collections"]:
        prefix = collection["field_id"] + ".*."
        fields = ([collection["title_field"]] if collection.get("title_field") else [])
        fields += collection["item_fields"] + collection["optional_item_fields"]
        controls.extend((prefix + f["field_id"], f) for f in fields)
        if collection.get("title_field"):
            controls.append((prefix + "name", {"input_type": "string"}))
        for nested in collection["nested"]:
            controls.extend((prefix + nested["field_id"] + ".*." + c["field_id"], c) for c in nested["columns"])
    for rows in presentation["repeat_rows"]:
        controls.extend((rows["field_id"] + ".*." + c["field_id"], c) for c in rows["columns"])
    for section in presentation["optional_sections"]:
        if section.get("storage") == "assembly":
            controls.append((section["field_id"] + ".*.keep", {"input_type": "boolean"}))
            if section.get("rows"):
                controls.extend((section["field_id"] + ".*.rows.*." + c["field_id"], c) for c in section["rows"]["columns"])
    return controls


def _import_paths(selectors: Mapping[str, str], presentation: Mapping[str, Any], contract: Any) -> list[str]:
    """Declared paths supplement closed typed records at open mapping/assembly sites."""
    paths = set(selectors)
    for path, spec in _import_controls(presentation):
        paths.add(path)
        if spec["input_type"] == "lines":
            paths.add(path + ".*")
    normalized = set()
    for path in paths:
        parts = path.split(".")
        normalized.add(".".join("*" if p.isdigit() and _shape_kind(_shape_at(contract, ".".join(parts[:i]))) == "array" else p for i, p in enumerate(parts)))
    return sorted(normalized)


def _normalize_import(raw: Mapping[str, Any], presentation: Mapping[str, Any], contract: Any) -> dict[str, Any]:
    paths = [p.split(".") for p in presentation.get("import_paths", [])]
    owned = set(presentation.get("application_owned_paths", [])) | set(_SYSTEM_FIELDS)
    hints = _import_controls(presentation)

    def check_owned(value: Any, path: str = "") -> None:
        # Check even explicitly open/JSON branches before accepting their capability.
        if any(path == owner or path.startswith(owner + ".") for owner in owned):
            raise ValueError(f"Imported data contains application-owned path: {path}")
        if isinstance(value, Mapping):
            for key, child in value.items():
                check_owned(child, path + "." + str(key) if path else str(key))
        elif isinstance(value, (list, tuple)):
            for i, child in enumerate(value):
                check_owned(child, path + "." + str(i))

    check_owned(raw)

    def plain_json(value: Any) -> Any:
        if isinstance(value, Decimal):
            number = float(value)  # Unconstrained JSON numbers have no Decimal authority.
            if not math.isfinite(number):
                raise ValueError("Imported data contains non-finite JSON numbers")
            return number
        if isinstance(value, Mapping):
            return {key: plain_json(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [plain_json(item) for item in value]
        return value

    def field_shape(spec: Mapping[str, Any]) -> InputFieldContract:
        kind = spec["input_type"]
        if kind == "lines":
            return InputFieldContract(kind="array", items=field_shape(spec.get("item_spec") or {"input_type": "string"}))
        return InputFieldContract(kind=kind, allowed_values=tuple(spec["options"]) if spec.get("options") and kind != "boolean" else None)

    def permitted(path: str, *, prefix: bool = False) -> bool:
        parts = path.split(".")
        return any((len(pattern) >= len(parts) if prefix else len(pattern) == len(parts)) and all(a == b or (b == "*" and a.isdigit()) for a, b in zip(parts, pattern)) for pattern in paths)

    def normalize(value: Any, shape: Any, path: str) -> Any:
        if any(path == p or path.startswith(p + ".") for p in owned):
            raise ValueError(f"Imported data contains application-owned path: {path}")
        if shape is None:
            parts = path.split(".")
            spec = next((spec for pattern, spec in hints if len(pattern.split(".")) == len(parts) and all(a == b or (b == "*" and a.isdigit()) for a, b in zip(parts, pattern.split(".")))), None)
            if spec is not None:
                shape = field_shape(spec)
        # Choose a declared union alternative without erasing permitted scalar/list semantics.
        if get_origin(shape) in {Union, types.UnionType}:
            candidates = [a for a in get_args(shape) if a is not type(None)]
            if value is None:
                return None
            wanted = "object" if isinstance(value, Mapping) else "array" if isinstance(value, (list, tuple)) else "string" if isinstance(value, str) else None
            shape = next((a for a in candidates if _shape_kind(a) == wanted), _unwrap(shape))
        shape = _unwrap(shape)
        kind = _shape_kind(shape) if shape is not None else None
        if kind == "json":  # An explicitly declared JSON/additional-properties capability.
            return plain_json(value)
        if isinstance(value, Mapping):
            if kind not in {None, "object"}:
                raise ValueError(f"Imported data has invalid object at: {path}")
            children = _shape_children(shape)
            if isinstance(shape, type) and issubclass(shape, BaseModel):
                children = {name: field.annotation for name, field in shape.model_fields.items()}
            result = {}
            for key, item in value.items():
                if not isinstance(key, str) or "." in key or key == "*":
                    raise ValueError(f"Imported data contains invalid property at: {path}")
                child_path = path + "." + key if path else key
                child = children.get(key)
                if key not in children:
                    if isinstance(shape, InputFieldContract) and shape.additional_properties:
                        child = InputFieldContract(kind="json")
                    elif not (permitted(child_path, prefix=True) or (get_origin(shape) in {dict, Mapping, MappingABC} and permitted(path))):
                        raise ValueError(f"Imported data contains undeclared path: {child_path}")
                    else:
                        child = _shape_at(shape, key) if shape is not None else None
                result[key] = normalize(item, child, child_path)
            return result
        if isinstance(value, (list, tuple)):
            if kind not in {None, "array"}:
                raise ValueError(f"Imported data has invalid array at: {path}")
            return [normalize(item, _shape_item(shape) if kind == "array" else None, path + "." + str(i)) for i, item in enumerate(value)]
        if shape is None:
            if not permitted(path):
                raise ValueError(f"Imported data contains undeclared path: {path}")
            return value
        if value is None:
            return None  # Completeness/requiredness remains the existing server gate's decision.
        spec = _typed_field(path, shape)
        if kind == "boolean":
            if not isinstance(value, bool):
                raise ValueError(f"Imported data has invalid boolean at: {path}")
            text = str(value).lower()
        elif kind in {"number", "integer"}:
            if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
                raise ValueError(f"Imported data has invalid number at: {path}")
            text = str(value)
        else:
            if not isinstance(value, str):
                raise ValueError(f"Imported data has invalid string at: {path}")
            text = value
        return _parse_scalar(spec, text)

    return normalize(raw, contract or ProjectFacts, "")


def facts_from_submission(form: Mapping[str, Any], presentation: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a presented form into facts. Blank controls stay absent."""

    facts: dict[str, Any] = {}
    contract = InputFieldContract.model_validate(presentation["input_contract"]) if presentation.get("input_contract") else None
    accepted = set(presentation.get("accepted_roots") or [])
    accepted.update(ProjectFacts.model_fields)

    imported = _form_get(form, "advanced_import")
    if imported:
        try:
            raw = json.loads(imported, parse_float=Decimal, parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Imported data contains non-finite numbers")))
        except json.JSONDecodeError as error:
            raise ValueError("Imported structured data must be JSON") from error
        if not isinstance(raw, dict):
            raise ValueError("Imported structured data must be a JSON object")
        normalized_provenance = None
        if raw.get("input_format") == "BDIL_PROJECT_BRIEF_V1":
            from proposal_ai_agent.user_input import normalize_human_project_brief

            raw = normalize_human_project_brief(raw).project_facts
            if hasattr(raw, "model_dump"):
                raw = raw.model_dump(mode="json")
            # These fixture labels are produced by the strict existing adapter,
            # rather than accepted as caller-controlled authority metadata.
            normalized_provenance = raw.pop("provenance", None)
        facts.update(_normalize_import(raw, presentation, contract))
        if normalized_provenance is not None:
            facts["provenance"] = normalized_provenance

    scalar_specs: list[dict[str, Any]] = []
    for group in presentation.get("groups") or []:
        scalar_specs.extend(group.get("fields") or [])
    scalar_specs.extend(presentation.get("advanced_fields") or [])
    for section in presentation.get("optional_sections") or []:
        if _form_get(form, f"sec_{section['field_id']}") != "yes":
            continue
        scalar_specs.extend(section.get("fields") or [])

    for spec in scalar_specs:
        field_id = spec["field_id"]
        if any(field_id == owner or field_id.startswith(owner + ".") for owner in presentation.get("application_owned_paths", [])):
            continue
        if spec.get("conditional_on") and _form_get(form, f"sec_{spec['conditional_on']}") != "yes":
            continue
        text = _form_get(form, f"cf_{field_id}")
        if not text:
            continue
        _assign_path(facts, field_id, _parse_scalar(spec, text), contract)

    for collection in presentation.get("collections") or []:
        collection_id = collection["field_id"]
        items: list[dict[str, Any]] = []
        prefix = f"col_{collection_id}_"
        field_specs = []
        if collection.get("title_field"):
            field_specs.append(collection["title_field"])
        field_specs.extend(collection.get("item_fields") or [])
        field_specs.extend(collection.get("optional_item_fields") or [])
        item_contract = _shape_at(contract, collection_id + ".0")
        for index in _iter_indexes(form, prefix):
            item: dict[str, Any] = {}
            for spec in field_specs:
                text = _form_get(form, f"{prefix}{index}_{spec['field_id']}")
                if text:
                    _assign_path(item, spec["field_id"], _parse_scalar(spec, text), item_contract)
            for nested in collection.get("nested") or []:
                rows: list[dict[str, str]] = []
                row_prefix = f"{prefix}{index}_{nested['field_id']}_"
                row_contract = _shape_at(item_contract, nested["field_id"] + ".0")
                for row_index in _iter_indexes(form, row_prefix):
                    row: dict[str, str] = {}
                    for column in nested.get("columns") or []:
                        text = _form_get(form, f"{row_prefix}{row_index}_{column['field_id']}")
                        if text:
                            _assign_path(row, column["field_id"], _parse_scalar(column, text), row_contract)
                    if row:
                        rows.append(row)
                if rows:
                    _assign_path(item, nested["field_id"], rows, item_contract)
            if item:
                if collection.get("title_field") and item.get("short_name") and "name" not in item:
                    item["name"] = item["short_name"]
                items.append(item)
        if items:
            _assign_path(facts, collection_id, items, contract)
            _project_collection(facts, collection)

    for section in presentation.get("optional_sections") or []:
        if _form_get(form, f"sec_{section['field_id']}") != "yes":
            continue
        if section.get("storage") != "assembly":
            continue
        entry: dict[str, Any] = {"keep": True}
        rows_spec = section.get("rows")
        if rows_spec:
            rows = []
            row_prefix = f"secrow_{section['field_id']}_"
            for row_index in _iter_indexes(form, row_prefix):
                row = {}
                for column in rows_spec.get("columns") or []:
                    text = _form_get(form, f"{row_prefix}{row_index}_{column['field_id']}")
                    if text:
                        _assign_path(row, column["field_id"], _parse_scalar(column, text))
                if row:
                    rows.append(row)
            if rows:
                entry["rows"] = rows
        facts[section["field_id"]] = [entry]

    for table in presentation.get("repeat_rows") or []:
        rows = []
        prefix = f"drow_{table['name_key']}_"
        for row_index in _iter_indexes(form, prefix):
            row = {}
            for column in table.get("columns") or []:
                text = _form_get(form, f"{prefix}{row_index}_{column['field_id']}")
                if text:
                    _assign_path(row, column["field_id"], _parse_scalar(column, text))
            if row:
                rows.append(row)
        if rows:
            _assign_path(facts, table["field_id"], rows, contract)

    def json_value(value: Any) -> Any:
        # Decimal-authoritative values travel as exact JSON strings. ProjectFacts
        # restores Decimal; the existing JSON contract gate must never see floats here.
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, dict):
            return {key: json_value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [json_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(json_value(item) for item in value)
        return value

    return json_value({key: value for key, value in facts.items() if key in accepted or key in ProjectFacts.model_fields})


def submission_summary(facts: Mapping[str, Any], presentation: Mapping[str, Any]) -> dict[str, Any]:
    """Human summary of supplied collections and selected optional sections."""

    collections = []
    for collection in presentation.get("collections") or []:
        value = facts.get(collection["field_id"])
        if isinstance(value, list) and value:
            collections.append({"label": collection["label"], "count": len(value)})
    selected = []
    for section in presentation.get("optional_sections") or []:
        value = facts.get(section["field_id"])
        if value not in (None, "", [], {}):
            selected.append(section["label"])
            continue
        for field in section.get("fields") or []:
            if facts.get(field["field_id"]) not in (None, "", [], {}):
                selected.append(section["label"])
                break
    return {"collections": collections, "optional_sections": selected}
