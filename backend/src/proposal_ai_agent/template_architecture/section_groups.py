"""Certified body-range section-group cloning for the existing OOXML binder."""
from __future__ import annotations

from hashlib import sha256
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from lxml import etree

from .assembly_contracts import RepeatRowV1, RepeatSectionGroupV1
from .repeat_rows import AssemblyError, fingerprint


def _clone_node(node):
    """Clone OOXML preserving c14n fingerprint (lxml deepcopy does not)."""
    return etree.fromstring(etree.tostring(node))

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}
TOKEN = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")
NUMBER_PREFIX = re.compile(r"^\s*(?:MODULE\s+)?\d+(?:\.\d+)*\s*[|:.\-–—]?\s*", re.I)
# TOC / field lookup: bind runtime needles via $vars — never interpolate into quotes.
INSTR_TEXT_CONTAINS_XPATH = './/*[local-name()="instrText" and contains(., $needle)]'
TEXT_CONTAINS_XPATH = ".//*[contains(., $needle)]"


def safe_xpath(node, expression: str, namespaces: Mapping[str, str] | None = None, **variables: Any):
    """Evaluate XPath with bound variables. Never build quoted literals from runtime text.

    On failure, raise AssemblyError with the expression and variable *names* only —
    not document content or large variable values.
    """
    ns = dict(namespaces or {})
    try:
        compiled = etree.XPath(expression, namespaces=ns)
        return compiled(node, **variables)
    except (etree.XPathEvalError, etree.XPathSyntaxError) as exc:
        raise AssemblyError(
            "XPATH_EVAL_ERROR",
            {
                "expression": expression,
                "variable_names": sorted(variables),
                "error": str(exc),
            },
        ) from exc


def find_instr_text_containing(root, needle: str):
    """Locate Word field instructions containing needle without quoting needle into XPath."""
    return safe_xpath(root, INSTR_TEXT_CONTAINS_XPATH, needle=needle)


def find_nodes_containing_text(root, needle: str, namespaces: Mapping[str, str] | None = None):
    """Locate nodes whose string-value contains needle (variable-bound)."""
    return safe_xpath(root, TEXT_CONTAINS_XPATH, namespaces=namespaces, needle=needle)


def _text(node):
    return "".join(safe_xpath(node, ".//w:t/text()", namespaces=NS))


def _body_children(root):
    body = root.find("w:body", NS)
    if body is None:
        raise AssemblyError("SECTION_GROUP_STRUCTURE_MISMATCH", {"differences": ["document body is absent"]})
    return [child for child in list(body) if etree.QName(child).localname != "sectPr"], body


def group_structure(nodes: Sequence):
    return {
        "child_count": len(nodes),
        "children": [
            {
                "tag": etree.QName(node).localname,
                "text": _text(node),
                "tokens": TOKEN.findall(_text(node)),
                "fingerprint": fingerprint(node),
                "style": (
                    node.find("w:pPr/w:pStyle", NS).get(f"{{{W}}}val")
                    if etree.QName(node).localname == "p" and node.find("w:pPr/w:pStyle", NS) is not None
                    else None
                ),
            }
            for node in nodes
        ],
    }


def structural_diff(expected, actual, prefix=""):
    from .repeat_rows import structural_diff as _diff

    return _diff(expected, actual, prefix)


def group_fingerprint(nodes: Sequence) -> str:
    payload = b"".join(etree.tostring(node, method="c14n") for node in nodes)
    return sha256(payload).hexdigest()


def _populated(value: Any) -> bool:
    if value is None or value == "" or value == [] or value == {} or value == ():
        return False
    if isinstance(value, Mapping):
        return any(_populated(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_populated(item) for item in value)
    if isinstance(value, float) and not math.isfinite(value):
        return False
    return True


def _resolve_item(item: Mapping, path: str) -> Any:
    from .runtime import FactSelector

    found, value = FactSelector._resolve(item, path)
    if not found:
        return None
    return value


def prepare_section_group(root, binding):
    """Verify the certified body range before any mutation."""
    rule = RepeatSectionGroupV1.model_validate(binding.locator)
    children, body = _body_children(root)
    if rule.end_body_index > len(children):
        raise AssemblyError(
            "SECTION_GROUP_STRUCTURE_MISMATCH",
            {"group": rule.group_label, "differences": ["certified body range extends past the document"]},
        )
    band = children[rule.start_body_index:rule.end_body_index]
    actual = group_structure(band)
    differences = structural_diff(rule.expected_structure, actual)
    if group_fingerprint(band) != rule.group_sha256:
        differences.append("group identity fingerprint changed")
    if differences:
        raise AssemblyError(
            "SECTION_GROUP_STRUCTURE_MISMATCH",
            {
                "group": rule.group_label,
                "start_body_index": rule.start_body_index,
                "end_body_index": rule.end_body_index,
                "expected": rule.expected_structure,
                "actual": actual,
                "differences": differences,
            },
        )
    # Freeze certified clones now so later slot fills against the live band cannot
    # corrupt nested-row fingerprints or prototype tokens before section apply.
    certified_prototype = [_clone_node(node) for node in band]
    return rule, body, band, certified_prototype


def _item_has_bindable_content(rule: RepeatSectionGroupV1, item: Mapping) -> bool:
    """True when the item carries content that content/nested bindings can consume."""
    for content in rule.content_bindings or ():
        if content.serial:
            return True
        if _populated(_resolve_item(item, content.item_path)):
            return True
    for nested in rule.nested_row_bindings or ():
        raw = _resolve_item(item, nested.collection_path)
        if isinstance(raw, (list, tuple)) and any(_populated(row) for row in raw):
            return True
        if _populated(raw) and not isinstance(raw, (list, tuple)):
            return True
    return False


def project_section_instances(binding, facts) -> list[dict[str, Any]]:
    """Deterministic instances from facts only. LLM never chooses structure."""
    rule = RepeatSectionGroupV1.model_validate(binding.locator)
    value = facts
    try:
        for part in rule.collection_path.split("."):
            value = value[part] if isinstance(value, Mapping) else value[int(part)]
    except (KeyError, IndexError, TypeError, ValueError):
        if rule.empty_policy == "REMOVE_GROUP":
            return []
        raise AssemblyError("SECTION_GROUP_NEEDS_INPUT", {"path": rule.collection_path}) from None
    if not isinstance(value, (list, tuple)):
        raise AssemblyError("SECTION_GROUP_INVALID_COLLECTION", {"path": rule.collection_path})
    if rule.max_items is not None and len(value) > rule.max_items:
        raise AssemblyError(
            "TEMPLATE_CAPACITY_EXCEEDED",
            {"path": rule.collection_path, "supplied_count": len(value), "capacity": rule.max_items},
        )
    if rule.min_items is not None and len(value) < rule.min_items:
        raise AssemblyError(
            "SECTION_GROUP_NEEDS_INPUT",
            {"path": rule.collection_path, "reason": "below min_items", "supplied_count": len(value)},
        )
    # Validate explicitly supplied nested collection types before optional-band
    # filtering. Null/false/mapping values are malformed lists, not omissions.
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            continue  # Existing invalid-item handling below remains authoritative.
        for nested in rule.nested_row_bindings:
            selected = item
            try:
                for part in nested.collection_path.split("."):
                    selected = selected[part] if isinstance(selected, Mapping) else selected[int(part)]
            except (KeyError, IndexError):
                continue
            except (TypeError, ValueError):
                selected = None
            if not isinstance(selected, (list, tuple)):
                raise AssemblyError("REPEAT_ROW_INVALID_COLLECTION", {
                    "path": rule.collection_path + "." + str(index) + "." + nested.collection_path,
                    "destination_id": binding.slot_id,
                })
            if selected:
                from types import SimpleNamespace
                from .repeat_rows import project_rows
                locator = nested.model_dump(exclude={"table_body_offset", "subsection_id"})
                locator.update(package_part=rule.package_part, table_index=0)
                project_rows(SimpleNamespace(locator=locator, slot_id=binding.slot_id), item)
    # Presence-only ``{keep: true}`` shells with nothing bindable must not keep
    # empty REMOVE_GROUP bands (prototype token debris / blank tables).
    if rule.empty_policy == "REMOVE_GROUP" and value:
        value = [
            item
            for item in value
            if not isinstance(item, Mapping) or _item_has_bindable_content(rule, item)
        ]
    if not value:
        if rule.empty_policy == "NEEDS_INPUT":
            raise AssemblyError("SECTION_GROUP_NEEDS_INPUT", {"path": rule.collection_path, "reason": "empty collection"})
        if rule.empty_policy == "REMOVE_GROUP":
            return []
        return [{"index": 0, "item": {}, "kept_subsections": tuple(rule.subsection_order), "keep_prototype": True}]
    instances = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise AssemblyError("SECTION_GROUP_INVALID_ITEM", {"path": rule.collection_path, "index": index})
        kept = []
        for subsection_id in rule.subsection_order:
            subsection = next(s for s in rule.subsections if s.subsection_id == subsection_id)
            if any(_populated(_resolve_item(item, path)) for path in subsection.presence_paths):
                kept.append(subsection_id)
        if not kept:
            raise AssemblyError(
                "SECTION_GROUP_NEEDS_INPUT",
                {"path": rule.collection_path, "index": index, "reason": "no populated subsections"},
            )
        instances.append({
            "index": index,
            "item": item,
            "kept_subsections": tuple(kept),
            "keep_prototype": False,
        })
    return instances


@dataclass(frozen=True)
class DocumentInstancePlan:
    """Concrete structure resolved before any provider call."""

    binding_id: str
    collection_path: str
    instances: tuple[dict[str, Any], ...]
    destinations: tuple[dict[str, Any], ...]
    numbering: tuple[dict[str, str], ...]


def resolve_document_instance_plan(
    binding,
    facts,
    *,
    display_parent_number: str | None = None,
) -> DocumentInstancePlan:
    rule = RepeatSectionGroupV1.model_validate(binding.locator)
    instances = project_section_instances(binding, facts)
    destinations = []
    numbering = []
    enriched = []
    # Display parent overrides package semantic parent_number after optional removal.
    parent_number = display_parent_number or rule.numbering.parent_number
    for instance in instances:
        numbers = {}
        module_serial = instance["index"] + 1
        group_number = f"{parent_number}.{module_serial}"
        numbers["group"] = group_number
        numbers["module_serial"] = str(module_serial)
        numbers["semantic_parent"] = rule.numbering.parent_number
        numbers["display_parent"] = parent_number
        sub_index = 0
        for subsection_id in instance["kept_subsections"]:
            sub_index += 1
            numbers[subsection_id] = f"{group_number}.{sub_index}"
            destinations.append({
                "destination_id": f"{binding.slot_id}_i{instance['index']}_{subsection_id}",
                "instance_index": instance["index"],
                "subsection_id": subsection_id,
                "collection_path": rule.collection_path,
                "item_namespace": f"{rule.collection_path}.{instance['index']}",
            })
        numbering.append(numbers)
        enriched.append({**instance, "numbers": numbers})
    return DocumentInstancePlan(
        binding_id=binding.binding_id,
        collection_path=rule.collection_path,
        instances=tuple(enriched),
        destinations=tuple(destinations),
        numbering=tuple(numbering),
    )


_LEADING_SECTION_NUMBER = re.compile(r"^(\d+)((?:\.\d+)*)(.*)$", re.DOTALL)
_TC_LABEL = re.compile(
    r'^(\s*TC\s+")([^"]+)("\s*\\f\s+\S+\s*\\l\s+[23]\s*)$',
    re.IGNORECASE,
)
_HANDOVER_TITLE_NEEDLE = "Requirements & Acceptance Criteria for Handover"
# Template seed: ``1. Title``; after display rewrite: ``{parent}.{n} Title``.
_HANDOVER_CATEGORY_TITLE = re.compile(
    r"^\s*\d+(?:\.\d+)?\.?\s+(Systems & Platform Requirements|Operational & Maintenance Requirements|"
    r"Diagrams, Documentation & Manuals)\s*$"
)
_HANDOVER_CATEGORY_PREFIX = re.compile(r"^\s*\d+(?:\.\d+)?\.?\s+")
_CONFIDENTIAL_WATERMARK_CLOSED_PATHS = 12
_CONFIDENTIAL_WATERMARK_FILL = "#d7d7d7"
_CONFIDENTIAL_WATERMARK_SRGB = "D7D7D7"
_VML_NS = {"v": "urn:schemas-microsoft-com:vml"}
_DML_NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "w": W,
}


def resolve_display_section_numbers(section_bindings: Sequence, facts) -> dict[str, str]:
    """Map semantic parent_number → continuous display number after optional removal.

    Introduction is always display ``1``. Each distinct package ``parent_number`` that
    still has a retained main-section band receives the next integer. Package
    ``parent_number`` remains the stable semantic identity (e.g. Section 10).
    """
    representatives: dict[str, Any] = {}
    for binding in section_bindings:
        rule = RepeatSectionGroupV1.model_validate(binding.locator)
        parent = rule.numbering.parent_number
        existing = representatives.get(parent)
        if existing is None:
            representatives[parent] = binding
            continue
        existing_rule = RepeatSectionGroupV1.model_validate(existing.locator)
        # Prefer the live module collection over fixed REMOVE_GROUP shells that
        # share the same semantic parent (SYSTEM MODULES).
        if rule.schema_version == "MODULE_COLLECTION_V1":
            representatives[parent] = binding
        elif (
            existing_rule.schema_version != "MODULE_COLLECTION_V1"
            and rule.start_body_index < existing_rule.start_body_index
        ):
            representatives[parent] = binding

    display = {"1": "1"}
    next_number = 1
    for parent, binding in sorted(
        representatives.items(),
        key=lambda item: RepeatSectionGroupV1.model_validate(item[1].locator).start_body_index,
    ):
        rule = RepeatSectionGroupV1.model_validate(binding.locator)
        # §10 heading is outside category REMOVE_GROUP bands and remains in the body.
        if parent == "10":
            retained = True
        else:
            retained = bool(project_section_instances(binding, facts))
        if not retained:
            continue
        next_number += 1
        display[parent] = str(next_number)
    return display


def remap_display_number_prefix(text: str, display_by_semantic: Mapping[str, str]) -> str:
    """Rewrite a leading semantic section number to its post-retention display number."""
    match = _LEADING_SECTION_NUMBER.match(text)
    if not match:
        return text
    semantic, rest_numbers, suffix = match.group(1), match.group(2), match.group(3)
    display = display_by_semantic.get(semantic)
    if display is None or display == semantic:
        return text
    return f"{display}{rest_numbers}{suffix}"


def apply_display_section_numbers(root, display_by_semantic: Mapping[str, str]) -> None:
    """Rewrite retained body headings, banners, TC labels, and handover categories.

    Does not alter bindings, slot IDs, or semantic parent_number identity in the package.
    Handover category titles always become ``{handover_display}.{n} …`` from retained order.
    """
    body = root.find("w:body", NS)
    if body is None:
        return
    identity_only = not display_by_semantic or all(
        display_by_semantic.get(key, key) == key for key in display_by_semantic
    )
    if not identity_only:
        for paragraph in body.iter(f"{{{W}}}p"):
            # TC labels (may be split across instrText runs).
            stack: list[list] = []
            for node in paragraph.iter():
                if node.tag == f"{{{W}}}fldChar":
                    kind = node.get(f"{{{W}}}fldCharType")
                    if kind == "begin":
                        stack.append([])
                    elif kind == "end" and stack:
                        nodes = stack.pop()
                        instruction = "".join(n.text or "" for n in nodes)
                        tc = _TC_LABEL.match(instruction)
                        if not tc:
                            continue
                        new_label = remap_display_number_prefix(tc.group(2), display_by_semantic)
                        if new_label == tc.group(2):
                            continue
                        new_instruction = f"{tc.group(1)}{new_label}{tc.group(3)}"
                        nodes[0].text = new_instruction
                        nodes[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                        for extra in nodes[1:]:
                            extra.text = ""
                elif node.tag == f"{{{W}}}instrText" and stack:
                    stack[-1].append(node)

            boxes = paragraph.xpath('.//*[local-name()="txbxContent"]')
            if boxes:
                title = "".join(boxes[0].xpath(".//w:t/text()", namespaces=NS))
                if title.strip():
                    rewritten = remap_display_number_prefix(title, display_by_semantic)
                    if rewritten != title:
                        _set_textbox_titles(paragraph, rewritten)
                continue

            style = paragraph.find("w:pPr/w:pStyle", NS)
            style_val = style.get(f"{{{W}}}val") if style is not None else None
            text = _text(paragraph)
            if not text.strip():
                continue
            if style_val in ("Heading1", "Heading2", None):
                rewritten = remap_display_number_prefix(text, display_by_semantic)
                if rewritten != text:
                    _rewrite_paragraph_text(paragraph, rewritten)

    _apply_handover_category_display_numbers(root, display_by_semantic)


def _apply_handover_category_display_numbers(
    root, display_by_semantic: Mapping[str, str]
) -> None:
    """Renumber retained §10 category table titles as ``{parent}.{n} Title``."""
    handover_display = display_by_semantic.get("10")
    body = root.find("w:body", NS)
    if body is None:
        return
    children = [c for c in list(body) if etree.QName(c).localname != "sectPr"]
    handover_i = None
    for index, node in enumerate(children):
        text = _text(node)
        boxes = node.xpath('.//*[local-name()="txbxContent"]')
        box_text = "".join(boxes[0].xpath(".//w:t/text()", namespaces=NS)) if boxes else ""
        if _HANDOVER_TITLE_NEEDLE in text or _HANDOVER_TITLE_NEEDLE in box_text:
            handover_i = index
            # Prefer live heading number if already rewritten.
            headed = box_text or text
            match = _LEADING_SECTION_NUMBER.match(headed.strip())
            if match:
                handover_display = match.group(1)
            break
    if handover_i is None or not handover_display:
        return
    serial = 0
    for node in children[handover_i + 1 :]:
        if etree.QName(node).localname != "tbl":
            if "END OF DOCUMENT" in _text(node):
                break
            continue
        rows = node.findall("w:tr", NS)
        if not rows:
            continue
        title_cell = rows[0].findall("w:tc", NS)
        if not title_cell:
            continue
        title = "".join(title_cell[0].xpath(".//w:t/text()", namespaces=NS)).strip()
        if not _HANDOVER_CATEGORY_TITLE.match(title):
            # Stop at non-category tables after handover.
            if title:
                break
            continue
        serial += 1
        bare = _HANDOVER_CATEGORY_PREFIX.sub("", title).strip()
        new_title = f"{handover_display}.{serial} {bare}"
        if new_title != title:
            _set_table_cell_text(title_cell[0], new_title)
        # TOC2 via TC only (table title is not outline Heading). Label = final display text.
        _ensure_handover_category_tc(title_cell[0], new_title)


def _ensure_handover_category_tc(cell, label: str) -> None:
    """Publish/refresh a hidden TC \\f P \\l 2 on the category title paragraph."""
    paragraph = cell.find("w:p", NS)
    if paragraph is None:
        paragraphs = cell.xpath(".//w:p", namespaces=NS)
        if not paragraphs:
            paragraph = etree.SubElement(cell, f"{{{W}}}p")
        else:
            paragraph = paragraphs[0]
    _clear_leading_tc_fields(paragraph)
    _insert_tc_field(paragraph, label, level=2, table_id="P")
    _ensure_ppr_first(paragraph)
    # Never outline-source category titles (even if a Heading style leaks in).
    _set_outline_level(paragraph, 9)


def _set_table_cell_text(cell, text: str) -> None:
    nodes = cell.xpath(".//w:t", namespaces=NS)
    if not nodes:
        paragraph = cell.find("w:p", NS)
        if paragraph is None:
            paragraph = etree.SubElement(cell, f"{{{W}}}p")
        run = etree.SubElement(paragraph, f"{{{W}}}r")
        node = etree.SubElement(run, f"{{{W}}}t")
        node.text = text
        node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        return
    nodes[0].text = text
    nodes[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    for node in nodes[1:]:
        node.text = ""


def _set_keep_with_next(paragraph) -> None:
    props = paragraph.find("w:pPr", NS)
    if props is None:
        props = etree.Element(f"{{{W}}}pPr")
        paragraph.insert(0, props)
    else:
        _ensure_ppr_first(paragraph)
        props = paragraph.find("w:pPr", NS)
    if props.find("w:keepNext", NS) is None:
        etree.SubElement(props, f"{{{W}}}keepNext")


def _normalize_body_left_indent(paragraph, left_twips: str) -> None:
    props = paragraph.find("w:pPr", NS)
    if props is None:
        props = etree.Element(f"{{{W}}}pPr")
        paragraph.insert(0, props)
    else:
        _ensure_ppr_first(paragraph)
        props = paragraph.find("w:pPr", NS)
    ind = props.find("w:ind", NS)
    if ind is None:
        ind = etree.SubElement(props, f"{{{W}}}ind")
    ind.set(f"{{{W}}}left", left_twips)
    if f"{{{W}}}hanging" in ind.attrib:
        del ind.attrib[f"{{{W}}}hanging"]


def _module_reference_body_left(clones: Sequence) -> str | None:
    """Prefer Introduction body left indent as the module content grid edge."""
    for node in clones:
        if etree.QName(node).localname != "p":
            continue
        style = (node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS) or [None])[0]
        if style in {"Heading1", "Heading2", "Heading3", "TableParagraph"}:
            continue
        if node.xpath('.//*[local-name()="txbxContent"]'):
            continue
        text = _text(node).strip()
        if not text:
            continue
        ind = node.find("w:pPr/w:ind", NS)
        if ind is not None and ind.get(f"{{{W}}}left"):
            return ind.get(f"{{{W}}}left")
        return None
    return None


def _normalize_module_content_left_indent(clones: Sequence, paragraph) -> None:
    reference = _module_reference_body_left(clones)
    if reference is None:
        # Still drop hanging indent so body does not tuck under heading underline.
        props = paragraph.find("w:pPr", NS)
        if props is None:
            return
        ind = props.find("w:ind", NS)
        if ind is not None and f"{{{W}}}hanging" in ind.attrib:
            del ind.attrib[f"{{{W}}}hanging"]
        return
    _normalize_body_left_indent(paragraph, reference)


def _strip_table_fixed_row_heights(table) -> None:
    for height in table.xpath(".//w:trPr/w:trHeight", namespaces=NS):
        parent = height.getparent()
        if parent is not None:
            parent.remove(height)


def _vml_closed_path_count(path: str) -> int:
    return len(re.findall(r"[xX]", path or ""))


def is_confidential_watermark_shape(shape) -> bool:
    """True for the diagonal CONFIDENTIAL VML path mark (12 letter outlines, gray fill)."""
    fill = (shape.get("fillcolor") or "").strip().lower()
    if fill != _CONFIDENTIAL_WATERMARK_FILL:
        return False
    path = shape.get("path") or ""
    return _vml_closed_path_count(path) == _CONFIDENTIAL_WATERMARK_CLOSED_PATHS


def is_confidential_watermark_drawingml(wsp) -> bool:
    """True for DrawingML freeform CONFIDENTIAL (12 paths, gray sRGB fill)."""
    paths = wsp.xpath(".//a:path", namespaces=_DML_NS)
    if len(paths) != _CONFIDENTIAL_WATERMARK_CLOSED_PATHS:
        return False
    srgb = wsp.xpath(".//a:solidFill/a:srgbClr/@val", namespaces=_DML_NS)
    return any(val.upper() == _CONFIDENTIAL_WATERMARK_SRGB for val in srgb)


def remove_confidential_watermarks(root) -> int:
    """Remove CONFIDENTIAL DrawingML + VML marks only. Preserve branding/token groups."""
    removed = 0
    # DrawingML: drop only the watermark shape node, never a whole group that also
    # carries branding text or named tokens (cover Group 4).
    for wsp in list(root.xpath(".//wps:wsp", namespaces=_DML_NS)):
        if not is_confidential_watermark_drawingml(wsp):
            continue
        parent = wsp.getparent()
        if parent is None:
            continue
        parent.remove(wsp)
        removed += 1
        while parent is not None and etree.QName(parent).localname in {
            "graphicData",
            "spTree",
            "grpSp",
            "wgp",
        }:
            if len(parent):
                break
            grand = parent.getparent()
            if grand is None:
                break
            if etree.QName(grand).localname == "AlternateContent":
                break
            grand.remove(parent)
            parent = grand

    for shape in list(root.xpath(".//v:shape", namespaces=_VML_NS)):
        if not is_confidential_watermark_shape(shape):
            continue
        parent = shape.getparent()
        if parent is None:
            continue
        parent.remove(shape)
        removed += 1
        while parent is not None and etree.QName(parent).localname in {"pict", "group", "r"}:
            if len(parent) or (parent.text and parent.text.strip()):
                break
            grand = parent.getparent()
            if grand is None:
                break
            if etree.QName(grand).localname == "AlternateContent":
                break
            grand.remove(parent)
            parent = grand
    return removed


def _strip_run_char_spacing(paragraph) -> None:
    """Remove direct character spacing so Word TOC does not inherit cramped kerning.

    Preserves color, bold, size, underline, and other run properties.
    """
    for spacing in paragraph.xpath(".//w:rPr/w:spacing", namespaces=NS):
        parent = spacing.getparent()
        if parent is not None:
            parent.remove(spacing)


def _set_outline_level(paragraph, level: int) -> None:
    """Set direct outlineLvl (0-based) so TOC field maps the paragraph to TOC{level+1}."""
    props = paragraph.find("w:pPr", NS)
    if props is None:
        props = etree.Element(f"{{{W}}}pPr")
        paragraph.insert(0, props)
    else:
        _ensure_ppr_first(paragraph)
        props = paragraph.find("w:pPr", NS)
    for existing in props.findall("w:outlineLvl", NS):
        props.remove(existing)
    node = etree.SubElement(props, f"{{{W}}}outlineLvl")
    node.set(f"{{{W}}}val", str(level))


def _rewrite_paragraph_text(paragraph, text: str) -> None:
    """Replace paragraph visible text while preserving the first run's formatting."""
    nodes = [
        node
        for node in safe_xpath(paragraph, ".//w:t", namespaces=NS)
        if not node.xpath('ancestor::*[local-name()="txbxContent"]')
        and not node.xpath('ancestor::*[local-name()="instrText"]')
    ]
    if not nodes:
        # Fall back to any text node (including textboxes) only when no body run exists.
        nodes = safe_xpath(paragraph, ".//w:t", namespaces=NS)
    if not nodes:
        run = etree.SubElement(paragraph, f"{{{W}}}r")
        node = etree.SubElement(run, f"{{{W}}}t")
        node.text = text
        node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        return
    nodes[0].text = text
    nodes[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    for node in nodes[1:]:
        parent = node.getparent()
        node.text = ""
        if parent is not None and etree.QName(parent).localname == "r":
            if not parent.xpath(".//w:t[normalize-space(text())!='']", namespaces=NS):
                grand = parent.getparent()
                if grand is not None and etree.QName(grand).localname == "p":
                    # Only drop empty sibling body runs; never delete textbox runs here.
                    if not parent.xpath('ancestor::*[local-name()="txbxContent"]'):
                        grand.remove(parent)


def _set_textbox_titles(paragraph, text: str) -> None:
    """Write the same title into every banner textbox (DrawingML + VML), matching source."""
    boxes = paragraph.xpath('.//*[local-name()="txbxContent"]')
    for box in boxes:
        nodes = box.xpath(".//w:t", namespaces=NS)
        if not nodes:
            continue
        nodes[0].text = text
        nodes[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        for node in nodes[1:]:
            node.text = ""


def _clear_non_textbox_body_text(paragraph) -> None:
    """Remove duplicate body-run titles so only the orange banner text is visible."""
    for node in paragraph.xpath(".//w:t", namespaces=NS):
        if node.xpath('ancestor::*[local-name()="txbxContent"]'):
            continue
        if node.xpath('ancestor::*[local-name()="instrText"]'):
            continue
        node.text = ""


def _ppr_insert_index(paragraph) -> int:
    """OOXML requires w:pPr as the first child when present."""
    props = paragraph.find("w:pPr", NS)
    if props is None:
        return 0
    return list(paragraph).index(props) + 1


def _ensure_ppr_first(paragraph) -> None:
    props = paragraph.find("w:pPr", NS)
    if props is None:
        return
    if list(paragraph).index(props) != 0:
        paragraph.remove(props)
        paragraph.insert(0, props)


def _insert_tc_field(
    paragraph,
    entry_text: str,
    *,
    level: int = 1,
    table_id: str = "P",
) -> None:
    """Insert a hidden TC field as TOC authority (PRU table id P by default)."""
    safe = entry_text.replace('"', "'")
    runs = []

    begin_run = etree.Element(f"{{{W}}}r")
    begin = etree.SubElement(begin_run, f"{{{W}}}fldChar")
    begin.set(f"{{{W}}}fldCharType", "begin")
    runs.append(begin_run)

    instr_run = etree.Element(f"{{{W}}}r")
    instr = etree.SubElement(instr_run, f"{{{W}}}instrText")
    instr.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    # \f <id> scopes this entry to TOC \f <id>; \l sets TOC paragraph level.
    instr.text = f' TC "{safe}" \\f {table_id} \\l {level} '
    runs.append(instr_run)

    sep_run = etree.Element(f"{{{W}}}r")
    separate = etree.SubElement(sep_run, f"{{{W}}}fldChar")
    separate.set(f"{{{W}}}fldCharType", "separate")
    runs.append(sep_run)

    end_run = etree.Element(f"{{{W}}}r")
    end = etree.SubElement(end_run, f"{{{W}}}fldChar")
    end.set(f"{{{W}}}fldCharType", "end")
    runs.append(end_run)

    # Keep pPr first; Word drops misplaced paragraph properties on TOC update.
    insert_at = _ppr_insert_index(paragraph)
    for offset, run in enumerate(runs):
        paragraph.insert(insert_at + offset, run)


def _ensure_paragraph_style(paragraph, style_id: str) -> None:
    props = paragraph.find("w:pPr", NS)
    if props is None:
        props = etree.Element(f"{{{W}}}pPr")
        paragraph.insert(0, props)
    else:
        _ensure_ppr_first(paragraph)
        props = paragraph.find("w:pPr", NS)
    node = props.find("w:pStyle", NS)
    if node is None:
        node = etree.SubElement(props, f"{{{W}}}pStyle")
    node.set(f"{{{W}}}val", style_id)
    # Banner must not participate in outline-based TOC.
    for outline in props.findall("w:outlineLvl", NS):
        props.remove(outline)


def _clear_leading_tc_fields(paragraph) -> None:
    """Remove prior TC/field runs at the paragraph head (before drawings/visible text)."""
    for run in list(paragraph.findall("w:r", NS)):
        if run.find("w:drawing", NS) is not None or run.find("w:pict", NS) is not None:
            break
        if run.find("w:t", NS) is not None and (run.find("w:t", NS).text or "").strip():
            break
        if run.find("w:fldChar", NS) is not None or run.find("w:instrText", NS) is not None:
            paragraph.remove(run)


def _rewrite_module_banner(paragraph, banner_text: str, toc_text: str) -> None:
    """Source-faithful orange banner title + hidden TC TOC entry."""
    _ensure_paragraph_style(paragraph, "BodyText")
    _set_textbox_titles(paragraph, banner_text)
    _clear_non_textbox_body_text(paragraph)
    _clear_leading_tc_fields(paragraph)
    # TOC2 = module titles (TOC1 = main sections, TOC3 = module subsections).
    _insert_tc_field(paragraph, toc_text, level=2)
    _strip_num_pr(paragraph)
    _ensure_ppr_first(paragraph)
    _ensure_paragraph_style(paragraph, "BodyText")


def _apply_token_or_text(node, binding_token: str | None, value: str) -> None:
    text = _text(node)
    if binding_token:
        if binding_token not in TOKEN.findall(text):
            raise AssemblyError(
                "SECTION_GROUP_TOKEN_MISMATCH",
                {"token": binding_token, "found": TOKEN.findall(text)},
            )
        replaced = TOKEN.sub(lambda m: value if m.group(1) == binding_token else m.group(0), text)
        _rewrite_paragraph_text(node, replaced)
        return
    _rewrite_paragraph_text(node, value)


def _render_value(value: Any, join_with: str) -> str:
    if isinstance(value, (list, tuple)):
        parts = [str(item).strip() for item in value if _populated(item)]
        return join_with.join(parts)
    if isinstance(value, Mapping):
        if {"value", "unit"} <= set(value):
            parts = [value.get("value"), value.get("unit"), value.get("modality")]
            return " ".join(str(part) for part in parts if part not in (None, ""))
        parts = [str(item).strip() for item in value.values() if _populated(item)]
        return join_with.join(parts) if parts else str(value)
    return str(value)


def _title_for_heading(binding, item: Mapping) -> str:
    if binding.title_fixed is not None:
        return binding.title_fixed
    value = _resolve_item(item, binding.title_item_path)
    if not _populated(value):
        raise AssemblyError("SECTION_GROUP_NEEDS_INPUT", {"item_path": binding.title_item_path})
    return _render_value(value, " ")


def _unique_para_ids(clone, salt_prefix: str, used=None) -> None:
    para_id = "{http://schemas.microsoft.com/office/word/2010/wordml}paraId"
    used = used if used is not None else set()
    for p_index, paragraph in enumerate(clone.iter(f"{{{W}}}p")):
        if paragraph.get(para_id) is None:
            continue
        salt = 0
        while True:
            identity = f"{salt_prefix}:{p_index}:{salt}"
            candidate = f"{int(sha256(identity.encode()).hexdigest()[:8], 16) & 0x7fffffff:08X}"
            if candidate != "00000000" and candidate not in used:
                break
            salt += 1
        paragraph.set(para_id, candidate)
        used.add(candidate)


def _strip_num_pr(paragraph) -> None:
    """Remove Word automatic numbering so literal certified numbers are not doubled."""
    props = paragraph.find("w:pPr", NS)
    if props is None:
        return
    for num_pr in props.findall("w:numPr", NS):
        props.remove(num_pr)


def _strip_uncertified_section_properties(node) -> None:
    """Section-group clones must not invent Word sections/page setup.

    Document-level ``w:body/w:sectPr`` stays authoritative. Paragraph-level
    ``w:pPr/w:sectPr`` inside a repeated prototype is stripped unless a future
    package contract explicitly certifies cloning section breaks.
    """
    for sect in node.xpath(".//w:pPr/w:sectPr", namespaces=NS):
        parent = sect.getparent()
        if parent is not None:
            parent.remove(sect)


def apply_section_group(prepared, instances: Sequence[dict[str, Any]]) -> None:
    rule, body, band, certified_prototype = prepared
    insert_at = body.index(band[0])
    for node in band:
        body.remove(node)
    if not instances:
        return
    root = body.getroottree().getroot()
    para_id = '{http://schemas.microsoft.com/office/word/2010/wordml}paraId'
    used_ids = {p.get(para_id) for p in root.iter(f'{{{W}}}p') if p.get(para_id)}
    drawing_ids = {int(n.get('id')) for n in root.xpath('.//*[local-name()="docPr"]') if (n.get('id') or '').isdigit()}
    next_drawing_id = max(drawing_ids, default=0) + 1
    for instance in instances:
        removed = set()
        if not instance.get("keep_prototype"):
            for subsection in rule.subsections:
                if subsection.subsection_id not in instance["kept_subsections"]:
                    removed.update(range(subsection.start_offset, subsection.end_offset))
        # Nested rows need the full prototype offsets before subsection removal.
        pre_remove = [_clone_node(node) for node in certified_prototype]
        pre_map = {offset: offset for offset in range(len(band))}
        if not instance.get("keep_prototype"):
            _apply_nested_rows(pre_remove, pre_map, rule, instance)
        clones = [node for offset, node in enumerate(pre_remove) if offset not in removed]
        offset_map = {}
        cursor = 0
        for offset in range(len(band)):
            if offset in removed:
                continue
            offset_map[offset] = cursor
            cursor += 1
        item = instance.get("item") or {}
        numbers = instance.get("numbers") or {}
        for heading in rule.heading_bindings:
            if heading.role == "subsection" and heading.subsection_id not in instance["kept_subsections"]:
                continue
            if heading.body_offset not in offset_map:
                continue
            node = clones[offset_map[heading.body_offset]]
            if instance.get("keep_prototype"):
                title = NUMBER_PREFIX.sub("", _text(node)).strip()
            else:
                title = _title_for_heading(heading, item)
            if heading.role == "group":
                module_serial = numbers.get("module_serial") or str(instance["index"] + 1)
                template = rule.numbering.group_heading_template
                # Prefer MODULE N | title for banner fidelity; fall back to {number}/{title}.
                try:
                    rendered = template.format(
                        number=numbers.get("group", rule.numbering.parent_number),
                        title=title,
                        module_serial=module_serial,
                    )
                except KeyError:
                    rendered = template.format(
                        number=numbers.get("group", rule.numbering.parent_number),
                        title=title,
                    )
                boxes = node.xpath('.//*[local-name()="txbxContent"]')
                if boxes:
                    _rewrite_module_banner(node, rendered, toc_text=rendered)
                else:
                    _rewrite_paragraph_text(node, rendered)
                    if "{number}" in template or "{module_serial}" in template:
                        _strip_num_pr(node)
                # Keep banner with following subsection content to avoid orphaned banners.
                _set_keep_with_next(node)
            else:
                number = numbers[heading.subsection_id]
                label = heading.title_fixed or title
                template = rule.numbering.subsection_heading_template
                rendered = template.format(number=number, title=label)
                # Preserve prototype Heading2 run formatting (orange color, size).
                # Strip character spacing so Word TOC update does not inherit cramped kerning.
                _rewrite_paragraph_text(node, rendered)
                _strip_run_char_spacing(node)
                if "{number}" in template:
                    _strip_num_pr(node)
                # Exclude from outline TOC (Heading2 would otherwise land in TOC2) and
                # publish a hidden TC level-3 entry so module subsections map to TOC3.
                _set_outline_level(node, 9)
                _clear_leading_tc_fields(node)
                _insert_tc_field(node, rendered, level=3)
                _ensure_ppr_first(node)
                # Keep subsection heading with its first body paragraph.
                _set_keep_with_next(node)
        for content in rule.content_bindings:
            if content.body_offset not in offset_map:
                continue
            if instance.get("keep_prototype"):
                continue
            node = clones[offset_map[content.body_offset]]
            if content.serial:
                value = str(instance["index"] + 1)
            else:
                raw = _resolve_item(item, content.item_path)
                if not _populated(raw):
                    if content.optional:
                        value = ""
                    else:
                        raise AssemblyError(
                            "SECTION_GROUP_NEEDS_INPUT",
                            {"index": instance["index"], "item_path": content.item_path},
                        )
                else:
                    value = _render_value(raw, content.join_with)
            _apply_token_or_text(node, content.token, value)
            # Module narrative bodies share one content left edge (Intro/Integration).
            if rule.schema_version == "MODULE_COLLECTION_V1" and etree.QName(node).localname == "p":
                _normalize_module_content_left_indent(clones, node)
        if rule.schema_version == "MODULE_COLLECTION_V1" and not instance.get("keep_prototype"):
            for nested in rule.nested_row_bindings or []:
                if nested.table_body_offset not in offset_map:
                    continue
                table = clones[offset_map[nested.table_body_offset]]
                if etree.QName(table).localname == "tbl":
                    _strip_table_fixed_row_heights(table)
        for clone in clones:
            _clear_remaining_tokens(clone)
            _strip_uncertified_section_properties(clone)
        if rule.schema_version == "MODULE_COLLECTION_V1" and not instance.get("keep_prototype"):
            clones = _drop_unused_placeholder_paragraphs(clones)
        for clone_index, clone in enumerate(clones):
            _unique_para_ids(clone, f"{rule.group_sha256}:{instance['index']}:{clone_index}", used_ids)
            for drawing in clone.xpath('.//*[local-name()="docPr"]'):
                drawing.set('id', str(next_drawing_id))
                next_drawing_id += 1
            body.insert(insert_at, clone)
            insert_at += 1


def _drop_unused_placeholder_paragraphs(clones: list) -> list:
    """Remove unused empty BodyText placeholders from cloned module instances.

    Keeps headings, tables, table-trailing paragraphs, banners with visible
    textbox titles, and any paragraph that still carries visible text. Empty
    drawing-only leftovers (no textbox text) are dropped. Does not alter
    paragraph spacing properties on retained nodes.
    """
    kept = []
    for node in clones:
        if etree.QName(node).localname != "p":
            kept.append(node)
            continue
        style = (node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS) or [None])[0]
        if style in {"Heading1", "Heading2", "Heading3", "TableParagraph"}:
            kept.append(node)
            continue
        if node.xpath(".//w:pPr/w:sectPr", namespaces=NS):
            kept.append(node)
            continue
        if _text(node).strip():
            kept.append(node)
            continue
        boxes = node.xpath('.//*[local-name()="txbxContent"]')
        if boxes and any("".join(box.xpath(".//w:t/text()", namespaces=NS)).strip() for box in boxes):
            kept.append(node)
            continue
        # Unused empty placeholder (including empty drawing-only leftovers) — drop.
    return kept


def _clear_remaining_tokens(node) -> None:
    """Fail-soft leftover prototype tokens after certified binds (e.g. secondary BOM).

    Mustache tokens are often split across adjacent ``w:t`` runs in Word OOXML
    (``{{ integration`` + ``_9 }}``). Clear at paragraph granularity using the
    same concatenated-text rewrite path as certified binds so leftovers cannot
    survive run fragmentation.
    """
    local = etree.QName(node).localname
    paragraphs = [node] if local == "p" else list(node.xpath(".//w:p", namespaces=NS))
    for paragraph in paragraphs:
        text = _text(paragraph)
        if "{{" not in text or not TOKEN.search(text):
            continue
        cleared = TOKEN.sub("", text)
        if cleared != text:
            _rewrite_paragraph_text(paragraph, cleared)


def _apply_nested_rows(clones: list, offset_map: dict[int, int], rule, instance: Mapping) -> None:
    """Compose REPEAT_TABLE_ROW_V1 inside one cloned section instance."""
    from .models import BindingIR
    from .repeat_rows import apply_repeat_rows, project_rows, structure

    if not rule.nested_row_bindings:
        return
    item = instance.get("item") or {}
    kept = set(instance.get("kept_subsections") or ())
    for nested in rule.nested_row_bindings:
        if nested.subsection_id is not None and nested.subsection_id not in kept:
            continue
        if nested.table_body_offset not in offset_map:
            continue
        table = clones[offset_map[nested.table_body_offset]]
        if etree.QName(table).localname != "tbl":
            raise AssemblyError(
                "SECTION_GROUP_NESTED_ROW_MISMATCH",
                {"table": nested.table_label, "differences": ["table_body_offset does not address a table"]},
            )
        if fingerprint(table) != nested.table_sha256:
            raise AssemblyError(
                "SECTION_GROUP_NESTED_ROW_MISMATCH",
                {
                    "table": nested.table_label,
                    "differences": ["nested table fingerprint changed before row compose"],
                },
            )
        rows = table.findall("w:tr", NS)
        if nested.prototype_row_index >= len(rows):
            raise AssemblyError(
                "SECTION_GROUP_NESTED_ROW_MISMATCH",
                {"table": nested.table_label, "differences": ["prototype row is absent"]},
            )
        prototype = rows[nested.prototype_row_index]
        if fingerprint(prototype) != nested.prototype_sha256:
            raise AssemblyError(
                "SECTION_GROUP_NESTED_ROW_MISMATCH",
                {"table": nested.table_label, "differences": ["prototype row fingerprint changed"]},
            )
        actual = structure(table, prototype)
        differences = structural_diff(nested.expected_structure, actual)
        if differences:
            raise AssemblyError(
                "SECTION_GROUP_NESTED_ROW_MISMATCH",
                {"table": nested.table_label, "differences": differences},
            )
        locator = {
            "schema_version": "REPEAT_TABLE_ROW_V1",
            "package_part": rule.package_part,
            "table_index": 0,
            "table_label": nested.table_label,
            "table_sha256": nested.table_sha256,
            "prototype_row_index": nested.prototype_row_index,
            "prototype_sha256": nested.prototype_sha256,
            "replace_row_count": nested.replace_row_count,
            "expected_cell_count": nested.expected_cell_count,
            "expected_structure": nested.expected_structure,
            "collection_path": nested.collection_path,
            "cells": [cell.model_dump(mode="json") for cell in nested.cells],
            "serial_start": nested.serial_start,
            "empty_policy": nested.empty_policy,
            "row_split_policy": nested.row_split_policy,
            "max_items": nested.max_items,
        }
        binding = BindingIR(
            binding_id=f"binding_{88100 + nested.table_body_offset}",
            slot_id=f"nested_rows_{nested.table_body_offset}",
            package_part=rule.package_part,
            locator_type="REPEAT_TABLE_ROW_V1",
            locator=locator,
            operation="REPEAT_TABLE_ROW_V1",
            expected_current_state="CERTIFIED_PROTOTYPE_ROW",
            value_owner="USER_FACT",
            visual_overflow_policy="ALLOW_NATURAL_REFLOW",
            alignment_policy="PRESERVE_EXISTING",
        )
        values = project_rows(binding, item)
        band = rows[nested.prototype_row_index : nested.prototype_row_index + nested.replace_row_count]
        prepared = (RepeatRowV1.model_validate(locator), table, prototype, list(band))
        apply_repeat_rows(prepared, values)


def collapse_system_modules_lead_in(root) -> int:
    """Drop empty spacer paragraphs between SYSTEM MODULES H1 and the first module banner.

    Template lineage left a large empty BodyText run after the main-section heading.
    That alone produces a near-empty page even when ``keepNext`` is set on the H1.
    """
    body = root.find("w:body", NS)
    if body is None:
        return 0
    children = [c for c in list(body) if etree.QName(c).localname != "sectPr"]
    system_i = None
    for index, node in enumerate(children):
        styles = node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
        text = _text(node)
        if styles and styles[0] == "Heading1" and "SYSTEM MODULES" in text.upper():
            system_i = index
            break
    if system_i is None:
        return 0
    module_i = None
    for index in range(system_i + 1, len(children)):
        node = children[index]
        boxes = node.xpath('.//*[local-name()="txbxContent"]')
        if not boxes:
            continue
        title = "".join(boxes[0].xpath(".//w:t/text()", namespaces=NS)).strip()
        if re.match(r"^MODULE\s+\d+\s*\|", title, re.I):
            module_i = index
            break
    if module_i is None or module_i <= system_i + 1:
        return 0
    removed = 0
    for node in children[system_i + 1 : module_i]:
        if etree.QName(node).localname != "p":
            # Non-paragraph content between H1 and banner — stop collapsing.
            break
        if _text(node).strip():
            break
        boxes = node.xpath('.//*[local-name()="txbxContent"]')
        if boxes and any(
            "".join(box.xpath(".//w:t/text()", namespaces=NS)).strip() for box in boxes
        ):
            break
        if node.xpath(".//w:br[@w:type='page']", namespaces=NS) or node.xpath(
            "./w:pPr/w:pageBreakBefore", namespaces=NS
        ):
            break
        # Empty BodyText / ListParagraph / drawing-only / orphan sectPr spacers.
        # An empty para carrying sectPr between H1 and the first banner isolates
        # SYSTEM MODULES into its own near-empty section/page — drop it.
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)
            removed += 1
    if removed:
        # Re-assert keep-with-next so H1 stays with the now-adjacent module banner.
        system = children[system_i]
        _set_keep_with_next(system)
    return removed


def ensure_update_fields_on_open(settings_xml: bytes) -> bytes:
    """Ask Word to refresh fields (including TOC) on open. Does not rewrite TOC text."""
    root = etree.fromstring(settings_xml)
    existing = root.find("w:updateFields", NS)
    if existing is None:
        node = etree.Element(f"{{{W}}}updateFields")
        node.set(f"{{{W}}}val", "true")
        root.insert(0, node)
    else:
        existing.set(f"{{{W}}}val", "true")
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def rebuild_generation_blocks_for_destinations(package, destination_ids: Sequence[str] | None = None):
    """Reuse the deterministic planner. Section destinations are not LLM-planned.

    Structure must already be resolved into concrete destinations. This never asks
    an LLM to invent module count, subsections, or blocks.
    """
    from .generation_block_planner import plan_generation_blocks

    plan = plan_generation_blocks(package)
    if destination_ids is None:
        return plan
    slot_ids = {s.slot_id for s in package.slot_contracts}
    section_only = [item for item in destination_ids if item not in slot_ids]
    # Section-group destinations are USER_FACT / assembly-owned; they must not
    # appear as missing package slots for the LLM block planner.
    if section_only and not all("_i" in item for item in section_only):
        missing = [item for item in destination_ids if item not in slot_ids]
        raise ValueError(f"resolved destinations are not package slots: {missing[:5]}")
    return plan


def materialize_structure_bound_plan(package, document_plan: DocumentInstancePlan) -> dict[str, Any]:
    """Pair static GenerationBlocks with already-resolved section destinations."""
    return {
        "generation_blocks": rebuild_generation_blocks_for_destinations(
            package, [d["destination_id"] for d in document_plan.destinations]
        ),
        "section_destinations": list(document_plan.destinations),
        "section_numbering": list(document_plan.numbering),
        "structure_resolved_before_generation": True,
        "dynamic_llm_planner": False,
    }


__all__ = [
    "DocumentInstancePlan",
    "INSTR_TEXT_CONTAINS_XPATH",
    "TEXT_CONTAINS_XPATH",
    "apply_display_section_numbers",
    "apply_section_group",
    "collapse_system_modules_lead_in",
    "ensure_update_fields_on_open",
    "find_instr_text_containing",
    "find_nodes_containing_text",
    "group_fingerprint",
    "group_structure",
    "is_confidential_watermark_drawingml",
    "is_confidential_watermark_shape",
    "materialize_structure_bound_plan",
    "prepare_section_group",
    "project_section_instances",
    "rebuild_generation_blocks_for_destinations",
    "remap_display_number_prefix",
    "remove_confidential_watermarks",
    "resolve_display_section_numbers",
    "resolve_document_instance_plan",
    "safe_xpath",
]
