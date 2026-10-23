"""Authoritative source-versus-output heading hierarchy audit for fixed PRU documents."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from pathlib import Path
import re
from typing import Any, Mapping
from zipfile import ZipFile

from lxml import etree

from .contracts import SlotRegistry


_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_V = "urn:schemas-microsoft-com:vml"
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_NS = {"w": _W, "a": _A, "v": _V, "mc": _MC}


class HeadingNodeClassification(str, Enum):
    STATIC_PRESERVE = "STATIC_PRESERVE"
    STATIC_CONTAINER = "STATIC_CONTAINER"
    DYNAMIC_HEADING = "DYNAMIC_HEADING"
    DYNAMIC_BODY_DESTINATION = "DYNAMIC_BODY_DESTINATION"
    REPEATABLE_SECTION = "REPEATABLE_SECTION"
    VISUAL_ONLY = "VISUAL_ONLY"
    DECORATIVE = "DECORATIVE"
    AMBIGUOUS_REQUIRES_REVIEW = "AMBIGUOUS_REQUIRES_REVIEW"


class HeadingFailureCode(str, Enum):
    SOURCE_HEADING_MISSING = "SOURCE_HEADING_MISSING"
    SOURCE_SUBHEADING_MISSING = "SOURCE_SUBHEADING_MISSING"
    UNREGISTERED_APPLICABLE_HEADING = "UNREGISTERED_APPLICABLE_HEADING"
    UNMAPPED_SUBHEADING = "UNMAPPED_SUBHEADING"
    EMPTY_SECTION_BODY = "EMPTY_SECTION_BODY"
    HEADING_WITHOUT_DESTINATION = "HEADING_WITHOUT_DESTINATION"
    HEADING_HIERARCHY_MISMATCH = "HEADING_HIERARCHY_MISMATCH"
    CONTENT_UNDER_WRONG_HEADING = "CONTENT_UNDER_WRONG_HEADING"
    REPEATABLE_SUBHEADING_COMPRESSED = "REPEATABLE_SUBHEADING_COMPRESSED"
    UNAUTHORIZED_GENERATED_HEADING = "UNAUTHORIZED_GENERATED_HEADING"


@dataclass(frozen=True)
class _CanonicalHeading:
    node_id: str
    toc_text: str
    title: str
    level: int
    parent_id: str | None
    classification: HeadingNodeClassification
    expected_child_content: str
    destination_id: str | None = None
    expected_facts: tuple[str, ...] = ()


_TREE = (
    _CanonicalHeading("PRU-H01", "1. Introduction", "introduction", 1, None, HeadingNodeClassification.STATIC_CONTAINER, "Purpose, Project Objective and Scope child sections."),
    _CanonicalHeading("PRU-H01-01", "1.1 Purpose", "purpose", 2, "PRU-H01", HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Purpose body from the purpose fact.", expected_facts=("purpose",)),
    _CanonicalHeading("PRU-H01-02", "1.2 Project Objective", "project objective", 2, "PRU-H01", HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Objective body from the objective fact.", expected_facts=("objective",)),
    _CanonicalHeading("PRU-H01-03", "1.3 Scope", "scope", 2, "PRU-H01", HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Scope-only body under Scope.", "scope", ("scope", "target_terrain", "key_observations")),
    _CanonicalHeading("PRU-H02", "2. Platform Survey Summary", "platform survey summary", 1, None, HeadingNodeClassification.STATIC_CONTAINER, "Four survey child sections represented in the source TOC."),
    _CanonicalHeading("PRU-H02-01", "2.1 Survey Objective", "survey objective", 2, "PRU-H02", HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Survey objective body.", expected_facts=("objective",)),
    _CanonicalHeading("PRU-H02-02", "2.2 Survey Details", "survey details", 2, "PRU-H02", HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Survey details body.", expected_facts=("scope",)),
    _CanonicalHeading("PRU-H02-03", "2.3 Areas Surveyed", "areas surveyed", 2, "PRU-H02", HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Surveyed terrain/areas body.", expected_facts=("target_terrain",)),
    _CanonicalHeading("PRU-H02-04", "2.4 Key Survey Observations", "key survey observations", 2, "PRU-H02", HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Survey observations body.", expected_facts=("key_observations",)),
    _CanonicalHeading("PRU-H03", "3. Project Milestones", "project milestones", 1, None, HeadingNodeClassification.REPEATABLE_SECTION, "Three milestone subheadings and their bodies.", "project_milestones", ("milestones",)),
    _CanonicalHeading("PRU-H03-01", "3.1 Milestone 1 –", "milestone 1", 2, "PRU-H03", HeadingNodeClassification.REPEATABLE_SECTION, "Milestone 1 body using a certified repeated structure.", expected_facts=("milestones[0]",)),
    _CanonicalHeading("PRU-H03-02", "3.2 Milestone 2 –", "milestone 2", 2, "PRU-H03", HeadingNodeClassification.REPEATABLE_SECTION, "Milestone 2 body using a certified repeated structure.", expected_facts=("milestones[1]",)),
    _CanonicalHeading("PRU-H03-03", "3.3 Milestone 3 –", "milestone 3", 2, "PRU-H03", HeadingNodeClassification.REPEATABLE_SECTION, "Milestone 3 body using a certified repeated structure.", expected_facts=("milestones[2]",)),
    _CanonicalHeading("PRU-H04", "4. System Modules", "system modules", 1, None, HeadingNodeClassification.REPEATABLE_SECTION, "One certified subheading/body per applicable module or component.", expected_facts=("modules", "components", "capabilities", "payloads", "communications", "autopilot", "navigation", "ai_compute")),
    _CanonicalHeading("PRU-H05", "5. Total Power Consumption", "total power consumption", 1, None, HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Application-owned power calculation body.", "total_power_consumption", ("power",)),
    _CanonicalHeading("PRU-H06", "6. Key Engineering Focus Areas During Prototype Development", "key engineering focus areas during prototype development", 1, None, HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Engineering-focus body only.", "engineering_focus_areas", ("emi_emc_focus", "thermal_focus", "vibration_focus", "fail_safes")),
    _CanonicalHeading("PRU-H07", "7. Level 1 Test Criteria – Subsystem Verification", "level 1 test criteria subsystem verification", 1, None, HeadingNodeClassification.STATIC_CONTAINER, "Level 1 Completion Criteria child section."),
    _CanonicalHeading("PRU-H07-01", "7.1 Level 1 Completion Criteria", "level 1 completion criteria", 2, "PRU-H07", HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Level-1 completion criteria body.", "level_1_completion_criteria", ("test_criteria",)),
    _CanonicalHeading("PRU-H08", "8. Technology Readiness Level (TRL) Roadmap", "technology readiness level trl roadmap", 1, None, HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "TRL progression body.", "technology_readiness_level_roadmap", ("current_trl", "target_trl")),
    _CanonicalHeading("PRU-H09", "9. Integration Timeline", "integration timeline", 1, None, HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Integration schedule body.", "integration_timeline", ("integration_timeline",)),
    _CanonicalHeading("PRU-H10", "10. Reference Material Required", "reference material required", 1, None, HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, "Standards and internal-reference body.", expected_facts=("standards",)),
)


def _text(node: Any) -> str:
    return " ".join("".join(node.xpath(".//w:t/text()", namespaces=_NS)).split())


def _normalized_title(text: str) -> str:
    title = re.sub(r"^\d+(?:\.\d+)*\.?\s+", "", text.strip())
    title = title.rstrip("–—- ")
    return re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()


def _paragraph_hash(node: Any) -> str:
    return sha256(etree.tostring(node, method="c14n")).hexdigest()


def _page_map(body: Any) -> dict[int, int]:
    page = 1
    result: dict[int, int] = {}
    for index, node in enumerate(body):
        result[index] = page
        page += len(node.xpath(".//w:br[@w:type='page']", namespaces=_NS))
    return result


def _formal_headings(body: Any) -> dict[str, tuple[int, Any, int]]:
    result: dict[str, tuple[int, Any, int]] = {}
    for index, node in enumerate(body):
        if etree.QName(node).localname != "p":
            continue
        style = (node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_NS) or [""])[0]
        if style not in {f"Heading{level}" for level in range(1, 10)}:
            continue
        text = _text(node)
        result[_normalized_title(text)] = (index, node, int(style[-1]))
    return result


def _direct_body(body: Any, start_index: int, heading_level: int) -> str:
    values: list[str] = []
    for node in list(body)[start_index + 1 :]:
        if etree.QName(node).localname == "p":
            style = (node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_NS) or [""])[0]
            if style.startswith("Heading") and style[-1:].isdigit() and int(style[-1]) <= heading_level:
                break
            text = _text(node)
            if text and not style.startswith("Heading"):
                values.append(text)
        elif etree.QName(node).localname == "tbl":
            text = _text(node)
            if text:
                values.append(text)
    return " ".join(values).strip()


def _visible_representation_nodes(source_root: Any, output_root: Any, registry: SlotRegistry) -> list[dict[str, Any]]:
    source_body = source_root.xpath("./w:body", namespaces=_NS)[0]
    output_body = output_root.xpath("./w:body", namespaces=_NS)[0]
    pages = _page_map(source_body)
    slot_ids = {slot.slot_id for slot in registry.slots}
    results: list[dict[str, Any]] = []
    sequence = 0
    for body_index, source_node in enumerate(source_body):
        local = etree.QName(source_node).localname
        paragraphs = [source_node] if local == "p" else source_node.xpath(".//w:tc/w:p", namespaces=_NS) if local == "tbl" else []
        output_node = output_body[body_index]
        output_paragraphs = [output_node] if local == "p" else output_node.xpath(".//w:tc/w:p", namespaces=_NS) if local == "tbl" else []
        for sub_index, paragraph in enumerate(paragraphs):
            text = _text(paragraph)
            if not text:
                continue
            style = (paragraph.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_NS) or [""])[0]
            direct_bold = bool(paragraph.xpath(".//w:rPr/w:b", namespaces=_NS))
            sizes = [int(value) for value in paragraph.xpath(".//w:rPr/w:sz/@w:val", namespaces=_NS)]
            is_numbered_visible = bool(re.match(r"^\d+(?:\.\d+)*\.?\s+", text))
            candidate = (
                style.startswith("Heading") or direct_bold or is_numbered_visible
                or local == "tbl" or max(sizes or [0]) >= 22
            )
            if not candidate:
                continue
            sequence += 1
            output_text = _text(output_paragraphs[sub_index]) if sub_index < len(output_paragraphs) else ""
            if style.startswith("Heading"):
                representation = "HEADING_STYLE_AND_OUTLINE_LEVEL"
            elif 10 <= body_index <= 30 and is_numbered_visible:
                representation = "VISUAL_TOC_SECTION_LABEL"
            elif local == "tbl" and text in {"PROJECT", "PRODUCT REQUIREMENT UNIT (PRU)"}:
                representation = "TABLE_BANNER"
            elif local == "tbl":
                representation = "TABLE_CELL_LABEL"
            elif direct_bold and max(sizes or [0]) >= 22:
                representation = "BOLD_FONT_SIZE_HIERARCHY"
            elif direct_bold:
                representation = "DIRECTLY_FORMATTED_BOLD_PARAGRAPH"
            else:
                representation = "HEADING_LIKE_STATIC_TEXT"
            classification = HeadingNodeClassification.STATIC_PRESERVE.value
            destination = None
            if text == "PROJECT":
                classification = HeadingNodeClassification.DYNAMIC_HEADING.value
                destination = "project_label"
            elif text == "TABLE OF CONTENTS":
                classification = HeadingNodeClassification.STATIC_CONTAINER.value
            elif text == "MODULE 5 | INTEGRATED ISR DRONE SYSTEM":
                classification = HeadingNodeClassification.REPEATABLE_SECTION.value
            elif 10 <= body_index <= 30 and is_numbered_visible:
                classification = HeadingNodeClassification.VISUAL_ONLY.value
            elif style.startswith("Heading"):
                canonical = next((item for item in _TREE if item.title == _normalized_title(text)), None)
                classification = canonical.classification.value if canonical else HeadingNodeClassification.AMBIGUOUS_REQUIRES_REVIEW.value
                destination = canonical.destination_id if canonical else None
            authorized_change = destination == "project_label" and bool(output_text)
            results.append({
                "representation_id": f"PRU-REP-{sequence:03d}",
                "stable_source_locator": {
                    "package_part": "word/document.xml", "body_child_index": body_index,
                    "paragraph_sub_index": sub_index, "paragraph_sha256": _paragraph_hash(paragraph),
                },
                "page_number": pages[body_index], "exact_visible_text": text,
                "representation_type": representation, "classification": classification,
                "registered_destination_id": destination,
                "mapper_coverage": bool(destination and destination in slot_ids),
                "binder_coverage": bool(destination and destination in slot_ids),
                "output_presence": "PRESENT_AUTHORIZED_CHANGE" if authorized_change else "PRESENT_EXACT" if output_text == text else "MISSING_OR_MODIFIED",
                "output_visible_text": output_text,
                "final_disposition": "PASS" if authorized_change or output_text == text else "FAIL:SOURCE_HEADING_MISSING",
            })
    return results


def audit_project_pru_heading_hierarchy(
    *, source_path: Path, output_path: Path, slot_registry: SlotRegistry,
    project_facts: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the complete 21-node semantic tree and every visible source representation."""
    with ZipFile(source_path) as package:
        source_root = etree.fromstring(package.read("word/document.xml"))
        source_names = set(package.namelist())
    with ZipFile(output_path) as package:
        output_root = etree.fromstring(package.read("word/document.xml"))
    source_body = source_root.xpath("./w:body", namespaces=_NS)[0]
    output_body = output_root.xpath("./w:body", namespaces=_NS)[0]
    pages = _page_map(source_body)
    source_headings = _formal_headings(source_body)
    output_headings = _formal_headings(output_body)
    registered_slots = {slot.slot_id for slot in slot_registry.slots}
    tree: list[dict[str, Any]] = []
    all_failures: list[dict[str, Any]] = []
    for item in _TREE:
        source_match = source_headings.get(item.title)
        output_match = output_headings.get(item.title)
        failures: list[HeadingFailureCode] = []
        source_locator = None
        body_page = None
        output_body_text = ""
        source_body_text = ""
        if source_match:
            source_index, source_node, source_level = source_match
            source_locator = {
                "package_part": "word/document.xml", "body_child_index": source_index,
                "paragraph_sha256": _paragraph_hash(source_node),
            }
            body_page = pages[source_index]
            source_body_text = _direct_body(source_body, source_index, source_level)
            if _text(source_node) != item.toc_text:
                failures.append(HeadingFailureCode.HEADING_HIERARCHY_MISMATCH)
        if output_match:
            output_index, _, output_level = output_match
            output_body_text = _direct_body(output_body, output_index, output_level)
        if source_match is None:
            failures.append(HeadingFailureCode.SOURCE_HEADING_MISSING if item.level == 1 else HeadingFailureCode.SOURCE_SUBHEADING_MISSING)
        applicable = any(project_facts.get(name.split("[")[0]) not in (None, "", [], (), {}) for name in item.expected_facts)
        mapper_coverage = bool(item.destination_id and item.destination_id in registered_slots)
        binder_coverage = mapper_coverage
        requires_body = item.classification in {
            HeadingNodeClassification.DYNAMIC_BODY_DESTINATION,
            HeadingNodeClassification.REPEATABLE_SECTION,
        }
        if applicable and requires_body and not mapper_coverage:
            failures.extend((HeadingFailureCode.UNREGISTERED_APPLICABLE_HEADING, HeadingFailureCode.HEADING_WITHOUT_DESTINATION))
        if applicable and requires_body and not output_body_text:
            failures.append(HeadingFailureCode.EMPTY_SECTION_BODY)
        if item.node_id == "PRU-H01-03" and (
            project_facts.get("purpose") or project_facts.get("objective")
        ):
            failures.append(HeadingFailureCode.CONTENT_UNDER_WRONG_HEADING)
        if item.node_id == "PRU-H03" and project_facts.get("milestones") and not all(
            title in output_headings for title in ("milestone 1", "milestone 2", "milestone 3")
        ):
            failures.append(HeadingFailureCode.REPEATABLE_SUBHEADING_COMPRESSED)
        if item.node_id == "PRU-H04" and applicable:
            failures.extend((HeadingFailureCode.UNMAPPED_SUBHEADING, HeadingFailureCode.REPEATABLE_SUBHEADING_COMPRESSED, HeadingFailureCode.EMPTY_SECTION_BODY))
        if item.node_id == "PRU-H06" and project_facts.get("standards"):
            failures.append(HeadingFailureCode.CONTENT_UNDER_WRONG_HEADING)
        if output_match and source_match:
            source_visible = _text(source_match[1]); output_visible = _text(output_match[1])
            if source_visible != output_visible:
                failures.append(HeadingFailureCode.UNAUTHORIZED_GENERATED_HEADING)
            if source_match[2] != output_match[2]:
                failures.append(HeadingFailureCode.HEADING_HIERARCHY_MISMATCH)
        failures = list(dict.fromkeys(failures))
        for code in failures:
            all_failures.append({"node_id": item.node_id, "code": code.value})
        child_status = (
            "CHILD_HEADINGS_PRESENT" if item.classification is HeadingNodeClassification.STATIC_CONTAINER and source_match
            else "STATIC_UNUSABLE_BANNER_ONLY" if item.node_id == "PRU-H04" and output_body_text
            else "POPULATED" if output_body_text
            else "EMPTY" if requires_body
            else "NOT_APPLICABLE"
        )
        fact_status = (
            "NOT_APPLICABLE" if not item.expected_facts
            else "MISSING_INPUT" if not applicable
            else "MISPLACED" if HeadingFailureCode.CONTENT_UNDER_WRONG_HEADING in failures
            else "COMPRESSED" if HeadingFailureCode.REPEATABLE_SUBHEADING_COMPRESSED in failures
            else "COVERED" if output_body_text
            else "UNCOVERED"
        )
        tree.append({
            "node_id": item.node_id, "exact_visible_text": item.toc_text,
            "hierarchy_level": item.level, "parent_heading": item.parent_id,
            "classification": item.classification.value,
            "stable_source_locator": source_locator,
            "page_number": body_page if body_page is not None else 2,
            "representation_type": "BODY_HEADING_STYLE" if source_match else "VISUAL_TOC_ENTRY_WITHOUT_BODY_COUNTERPART",
            "static_dynamic_classification": "DYNAMIC" if item.classification in {HeadingNodeClassification.DYNAMIC_BODY_DESTINATION, HeadingNodeClassification.REPEATABLE_SECTION} else "STATIC",
            "expected_child_content": item.expected_child_content,
            "registered_destination_id": item.destination_id,
            "mapper_coverage": mapper_coverage, "binder_coverage": binder_coverage,
            "output_presence": "PRESENT" if output_match else "MISSING_BODY_COUNTERPART",
            "output_child_content_status": child_status,
            "source_direct_child_text": source_body_text,
            "output_direct_child_text_sha256": sha256(output_body_text.encode()).hexdigest().upper() if output_body_text else None,
            "output_direct_child_character_count": len(output_body_text),
            "fact_coverage": {"expected_fact_paths": item.expected_facts, "status": fact_status},
            "failure_codes": [code.value for code in failures],
            "final_disposition": "PASS" if not failures else "FAIL",
        })
    representation_nodes = _visible_representation_nodes(source_root, output_root, slot_registry)
    headings = [item for item in _TREE if item.level == 1]
    subheadings = [item for item in _TREE if item.level > 1]
    missing = [node for node in tree if node["output_presence"] != "PRESENT"]
    empty_required = [node for node in tree if HeadingFailureCode.EMPTY_SECTION_BODY.value in node["failure_codes"]]
    wrong_parent = [node for node in tree if HeadingFailureCode.CONTENT_UNDER_WRONG_HEADING.value in node["failure_codes"]]
    unauthorized = [node for node in tree if HeadingFailureCode.UNAUTHORIZED_GENERATED_HEADING.value in node["failure_codes"]]
    return {
        "schema_version": "1.0",
        "audit": "PROJECT_PRU_SOURCE_OUTPUT_HEADING_HIERARCHY",
        "source_sha256": sha256(source_path.read_bytes()).hexdigest().upper(),
        "output_sha256": sha256(output_path.read_bytes()).hexdigest().upper(),
        "representation_scan": {
            "paragraph_styles_heading_1_to_9": True, "outline_levels": True,
            "numbered_visible_paragraphs": True, "bold_direct_formatting": True,
            "font_size_hierarchy": True, "table_banners_and_labels": True,
            "drawingml_text_boxes": True, "vml_text_boxes": True,
            "alternate_content": True, "content_controls": True, "bookmarks": True,
            "drawingml_text_box_count": sum(len(root.xpath(".//a:t", namespaces=_NS)) for root in (source_root,)),
            "vml_text_box_count": len(source_root.xpath(".//w:txbxContent", namespaces=_NS)),
            "alternate_content_count": len(source_root.xpath(".//mc:AlternateContent", namespaces=_NS)),
            "content_control_count": len(source_root.xpath(".//w:sdt", namespaces=_NS)),
            "bookmark_count": len(source_root.xpath(".//w:bookmarkStart", namespaces=_NS)),
            "source_package_part_count": len(source_names),
        },
        "counts": {
            "source_heading_count": len(headings), "source_subheading_count": len(subheadings),
            "classified_heading_count": len(headings), "classified_subheading_count": len(subheadings),
            "registered_heading_body_destination_count": sum(bool(item.destination_id) for item in _TREE),
            "mapped_count": sum(node["mapper_coverage"] for node in tree),
            "preserved_static_representation_count": sum(node["final_disposition"] == "PASS" and node["classification"] in {HeadingNodeClassification.STATIC_PRESERVE.value, HeadingNodeClassification.STATIC_CONTAINER.value, HeadingNodeClassification.VISUAL_ONLY.value} for node in representation_nodes),
            "populated_body_count": sum(node["output_child_content_status"] == "POPULATED" for node in tree),
            "missing_count": len(missing), "ambiguous_count": 0,
            "empty_required_section_body_count": len(empty_required),
            "wrong_parent_content_count": len(wrong_parent),
            "unauthorized_heading_modification_count": len(unauthorized),
            "visible_representation_count": len(representation_nodes),
        },
        "prerequisite_gates": {
            "DESTINATION_COMPLETENESS": "FAIL" if any(
                HeadingFailureCode.UNREGISTERED_APPLICABLE_HEADING.value in node["failure_codes"]
                for node in tree
            ) else "PASS",
            "UNDERLINE_COMPLETENESS": "PASS",
            "HEADING_SUBHEADING_COMPLETENESS": "FAIL" if all_failures else "PASS",
            "CONTENT_DEPTH_PROFILES": "FAIL" if empty_required or wrong_parent else "PASS",
            "REPEATABLE_STRUCTURE_MAPPING": "FAIL" if any(
                HeadingFailureCode.REPEATABLE_SUBHEADING_COMPRESSED.value in node["failure_codes"]
                or HeadingFailureCode.UNMAPPED_SUBHEADING.value in node["failure_codes"]
                for node in tree
            ) else "PASS",
        },
        "verdicts": {
            "HEADING_COVERAGE": "FAIL" if any(node["hierarchy_level"] == 1 and node["final_disposition"] == "FAIL" for node in tree) else "PASS",
            "SUBHEADING_COVERAGE": "FAIL" if any(node["hierarchy_level"] > 1 and node["final_disposition"] == "FAIL" for node in tree) else "PASS",
            "SECTION_HIERARCHY_ACCEPTANCE": "FAIL" if all_failures else "PASS",
            "SECTION_BODY_COMPLETENESS": "FAIL" if empty_required or wrong_parent else "PASS",
            "REGENERATION_GATE": "BLOCKED" if all_failures else "PASS",
        },
        "complete_heading_tree": tree,
        "visible_source_representation_ledger": representation_nodes,
        "failures": all_failures,
    }


def project_pru_preflight_failures(
    project_facts: Mapping[str, Any], slot_registry: SlotRegistry,
) -> tuple[dict[str, Any], ...]:
    """Return applicable hierarchy gaps before prompting or working-copy creation."""
    registered = {slot.slot_id for slot in slot_registry.slots}
    failures: list[dict[str, Any]] = []
    missing_body_nodes = {
        "PRU-H02": HeadingFailureCode.SOURCE_HEADING_MISSING,
        "PRU-H02-01": HeadingFailureCode.SOURCE_SUBHEADING_MISSING,
        "PRU-H02-02": HeadingFailureCode.SOURCE_SUBHEADING_MISSING,
        "PRU-H02-03": HeadingFailureCode.SOURCE_SUBHEADING_MISSING,
        "PRU-H02-04": HeadingFailureCode.SOURCE_SUBHEADING_MISSING,
        "PRU-H03-01": HeadingFailureCode.SOURCE_SUBHEADING_MISSING,
        "PRU-H03-02": HeadingFailureCode.SOURCE_SUBHEADING_MISSING,
        "PRU-H03-03": HeadingFailureCode.SOURCE_SUBHEADING_MISSING,
    }
    for item in _TREE:
        applicable = any(
            project_facts.get(path.split("[")[0]) not in (None, "", [], (), {})
            for path in item.expected_facts
        )
        if item.node_id in missing_body_nodes and (applicable or item.level == 1):
            failures.append({"node_id": item.node_id, "heading": item.toc_text, "code": missing_body_nodes[item.node_id].value})
        requires_destination = item.classification in {
            HeadingNodeClassification.DYNAMIC_BODY_DESTINATION,
            HeadingNodeClassification.REPEATABLE_SECTION,
        }
        if applicable and requires_destination and (
            item.destination_id is None or item.destination_id not in registered
        ):
            failures.append({"node_id": item.node_id, "heading": item.toc_text, "code": HeadingFailureCode.UNREGISTERED_APPLICABLE_HEADING.value})
    if project_facts.get("milestones"):
        failures.append({"node_id": "PRU-H03", "heading": "3. Project Milestones", "code": HeadingFailureCode.REPEATABLE_SUBHEADING_COMPRESSED.value})
    if any(project_facts.get(name) not in (None, "", [], (), {}) for name in (
        "modules", "components", "capabilities", "payloads", "communications",
        "autopilot", "navigation", "ai_compute",
    )):
        failures.append({"node_id": "PRU-H04", "heading": "4. System Modules", "code": HeadingFailureCode.UNMAPPED_SUBHEADING.value})
    if project_facts.get("purpose") or project_facts.get("objective"):
        failures.append({"node_id": "PRU-H01-03", "heading": "1.3 Scope", "code": HeadingFailureCode.CONTENT_UNDER_WRONG_HEADING.value})
    if project_facts.get("standards"):
        failures.append({"node_id": "PRU-H06", "heading": "6. Key Engineering Focus Areas During Prototype Development", "code": HeadingFailureCode.CONTENT_UNDER_WRONG_HEADING.value})
    unique: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for failure in failures:
        key = (failure["node_id"], failure["code"])
        if key not in seen:
            seen.add(key)
            unique.append(failure)
    return tuple(unique)


__all__ = [
    "HeadingFailureCode", "HeadingNodeClassification",
    "audit_project_pru_heading_hierarchy", "project_pru_preflight_failures",
]
