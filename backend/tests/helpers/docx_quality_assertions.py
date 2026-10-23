"""Test-only assertions for declared DOCX expectations; no certification authority.

These consume existing package/binding expectations. Unknown layout intent is
NOT_VERIFIED, and structural checks never establish Word visual acceptance.
"""
from __future__ import annotations

from hashlib import sha256
from typing import Any, Iterable, Mapping, Sequence

from lxml import etree

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
W = "{" + NS["w"] + "}"


def active_flag(node):
    return node is not None and node.get(W + "val", "1").lower() not in {"0", "false", "off"}


def declared_header_check(table, expected_rows=None, prototype_rows=()):
    actual = tuple(
        i
        for i, row in enumerate(table.findall("w:tr", NS))
        if active_flag(row.find("w:trPr/w:tblHeader", NS))
    )
    if expected_rows is None:
        return "NOT_VERIFIED"
    contiguous = actual == tuple(range(len(actual)))
    return (
        "PASS"
        if actual == tuple(expected_rows)
        and contiguous
        and not set(actual).intersection(prototype_rows)
        else "FAIL"
    )


def toc_field_check(root, required=None):
    if required is None:
        return "NOT_VERIFIED"
    if not required:
        return "N/A"
    stack = []
    for node in root.iter():
        if node.tag == W + "fldSimple" and node.get(W + "instr", "").lstrip().upper().startswith(
            "TOC "
        ):
            return "PASS"
        if node.tag == W + "fldChar":
            kind = node.get(W + "fldCharType")
            if kind == "begin":
                stack.append("")
            elif kind == "end" and stack:
                if stack.pop().lstrip().upper().startswith("TOC "):
                    return "PASS"
        elif node.tag == W + "instrText" and stack:
            stack[-1] += node.text or ""
    return "FAIL"


def declared_outline_heading_check(paragraph, effective_outline_level):
    """Caller must resolve style inheritance; direct style names are insufficient."""
    if effective_outline_level is None:
        return "NOT_VERIFIED"
    if effective_outline_level >= 9:
        return "N/A"
    return (
        "PASS"
        if "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)).strip()
        else "FAIL"
    )


def table_width_risk(table, available_twips=None):
    """Caller supplies section/column/nested-cell available width, not whole page."""
    if available_twips is None:
        return "NOT_VERIFIED"
    widths = table.xpath("./w:tblGrid/w:gridCol/@w:w", namespaces=NS)
    if not widths:
        return "NOT_VERIFIED"
    try:
        total = sum(int(value) for value in widths)
    except ValueError:
        return "FAIL"
    return "FAIL" if total <= 0 or total > available_twips else "PASS"


def fixed_cell_check(before, after):
    return (
        "PASS"
        if etree.tostring(before, method="c14n") == etree.tostring(after, method="c14n")
        else "FAIL"
    )


def declared_page_start_check(paragraph, required=None):
    if required is None:
        return "NOT_VERIFIED"
    if not required:
        return "N/A"
    if active_flag(paragraph.find("w:pPr/w:pageBreakBefore", NS)):
        return "PASS"
    # Other valid strategies (section break, inherited style) need caller evidence.
    return "NOT_VERIFIED"


def word_acceptance_identity_check(evidence, package_hash, raw_bytes, review_bytes):
    if not evidence:
        return "NOT_VERIFIED"
    if (
        evidence.get("package_hash") != package_hash
        or evidence.get("raw_sha256") != sha256(raw_bytes).hexdigest()
        or evidence.get("review_sha256") != sha256(review_bytes).hexdigest()
    ):
        return "FAIL"
    return "PASS" if evidence.get("human_visual_verdict") == "PASS" else "NOT_VERIFIED"


def populated_rows_lost_to_omitted_owner(
    *,
    supplied_row_count: int,
    owner_instance_count: int,
    output_value_row_count: int,
) -> str:
    """Detect silent loss: rows supplied and processed, owner omitted, values absent."""
    if supplied_row_count <= 0:
        return "N/A"
    if owner_instance_count == 0 and output_value_row_count == 0:
        return "FAIL"
    if output_value_row_count == supplied_row_count:
        return "PASS"
    return "FAIL"


def table_header_preservation_check(
    table,
    *,
    expected_header_texts: Sequence[str] | None = None,
) -> str:
    rows = table.findall("w:tr", NS)
    if not rows:
        return "FAIL"
    if expected_header_texts is None:
        return "NOT_VERIFIED"
    header = [
        "".join(cell.xpath(".//w:t/text()", namespaces=NS)).strip()
        for cell in rows[0].findall("w:tc", NS)
    ]
    return "PASS" if header == list(expected_header_texts) else "FAIL"


def footer_overlap_risk_from_word_evidence(evidence: Mapping[str, Any] | None) -> str:
    """Word-rendered footer/table overlap requires human or measured evidence."""
    if not evidence:
        return "NOT_VERIFIED"
    if evidence.get("table_footer_overlap") is True:
        return "FAIL"
    if evidence.get("table_footer_overlap") is False and evidence.get("row_clipping") is False:
        return "PASS"
    return "NOT_VERIFIED"


def extract_equipment_rows(root, *, name_prefix: str) -> list[str]:
    """Return equipment value cells from the Equipment / Sub-System table."""
    for table in root.xpath(".//w:tbl", namespaces=NS):
        rows = table.findall("w:tr", NS)
        if not rows:
            continue
        header = "".join(rows[0].xpath(".//w:t/text()", namespaces=NS))
        if "Equipment" not in header or "Sub-System" not in header:
            continue
        values = []
        for row in rows[1:]:
            cells = [
                "".join(cell.xpath(".//w:t/text()", namespaces=NS))
                for cell in row.findall("w:tc", NS)
            ]
            if len(cells) >= 2 and cells[1].startswith(name_prefix):
                values.append(cells[1])
        return values
    return []


def owner_omission_should_fail_closed(
    *,
    supplied_row_count: int,
    owner_instances: int,
    table_inside_omitted_band: bool,
) -> bool:
    """Mirror of PROPOSED_ROW_OWNER_GUARD.diff semantics (test-only).

    Populated top-level rows + omitted owner band containing the table → fail closed.
    Empty optional removal (no supplied rows) → do not reject.
    """
    if supplied_row_count <= 0:
        return False
    if owner_instances:
        return False
    return bool(table_inside_omitted_band)
