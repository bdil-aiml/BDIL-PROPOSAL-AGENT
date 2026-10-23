"""Self-contained contracts for the proposed RegistrationInspector quality gate.

Mirrors ``output/.../PROPOSED_REGISTRATION_QUALITY.diff`` semantics without applying
protected production code. Future-template onboarding should fail closed on these
declared checks before Word visual acceptance.
"""
from __future__ import annotations

import re

from lxml import etree

from tests.helpers.docx_quality_assertions import (
    NS,
    W,
    active_flag,
    declared_header_check,
    declared_outline_heading_check,
    toc_field_check,
)


def xml(fragment: str):
    return etree.fromstring(
        (f'<root xmlns:w="{NS["w"]}" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
         f'xmlns:v="urn:schemas-microsoft-com:vml">{fragment}</root>').encode()
    )[0]


def inventory_header_row_indices(table) -> tuple[int, ...]:
    """Proposed inspector observation: active w:tblHeader row indices."""
    return tuple(
        index
        for index, row in enumerate(table.findall("w:tr", NS))
        if any(active_flag(flag) for flag in row.xpath("./w:trPr/w:tblHeader", namespaces=NS))
    )


def empty_heading_requires_toc_layout_review(paragraph) -> bool:
    """Advisory finding when Heading1-9 has no visible text (preserve drawings)."""
    style = (paragraph.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS) or [None])[0] or ""
    if not re.fullmatch(r"Heading[1-9]", style, re.I):
        return False
    outline = paragraph.xpath("./w:pPr/w:outlineLvl/@w:val", namespaces=NS)
    if outline == ["9"]:
        return False
    return not "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)).strip()


def floating_end_marker_requires_overlap_review(textbox) -> bool:
    text = "".join(textbox.xpath(".//*[local-name()='t']/text()"))
    if not re.search(r"\bEND\s+OF\s+DOCUMENT\b", text, re.I):
        return False
    floating = bool(textbox.xpath("ancestor::*[local-name()='anchor']")) or any(
        "position:absolute" in (shape.get("style") or "").replace(" ", "").casefold()
        for shape in textbox.xpath("ancestor::*[local-name()='shape']")
    )
    return floating


def test_header_inventory_matches_declared_header_helper():
    table = xml(
        "<w:tbl>"
        "<w:tr><w:trPr><w:tblHeader/></w:trPr><w:tc><w:p/></w:tc></w:tr>"
        "<w:tr><w:tc><w:p/></w:tc></w:tr>"
        "</w:tbl>"
    )
    assert inventory_header_row_indices(table) == (0,)
    assert declared_header_check(table, (0,), (1,)) == "PASS"


def test_required_dynamic_toc_rejects_static_visible_text():
    assert toc_field_check(xml("<w:p><w:r><w:t>1. Scope ............ 3</w:t></w:r></w:p>"), True) == "FAIL"
    field = xml(
        "<w:p><w:r><w:fldChar w:fldCharType=\"begin\"/>"
        "<w:instrText> TOC \\o \"1-1\" </w:instrText>"
        "<w:fldChar w:fldCharType=\"end\"/></w:r></w:p>"
    )
    assert toc_field_check(field, True) == "PASS"


def test_empty_heading_flags_advisory_review_without_deleting_drawing():
    paragraph = xml(
        "<w:p><w:pPr><w:pStyle w:val=\"Heading1\"/></w:pPr>"
        "<w:r><w:drawing/></w:r></w:p>"
    )
    before = etree.tostring(paragraph)
    assert empty_heading_requires_toc_layout_review(paragraph) is True
    assert declared_outline_heading_check(paragraph, 0) == "FAIL"
    assert etree.tostring(paragraph) == before


def test_body_outline_level_nine_is_not_treated_as_heading_review():
    paragraph = xml(
        "<w:p><w:pPr><w:pStyle w:val=\"Normal\"/><w:outlineLvl w:val=\"9\"/></w:pPr>"
        "<w:r><w:drawing/></w:r></w:p>"
    )
    assert empty_heading_requires_toc_layout_review(paragraph) is False


def test_floating_end_of_document_marker_requires_overlap_review():
    anchored = etree.fromstring(
        b"""<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
              xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">
             <w:r><w:drawing><wp:anchor>
               <w:txbxContent><w:p><w:r><w:t>END OF DOCUMENT</w:t></w:r></w:p></w:txbxContent>
             </wp:anchor></w:drawing></w:r></w:p>"""
    )
    textbox = anchored.xpath(".//*[local-name()='txbxContent']")[0]
    assert floating_end_marker_requires_overlap_review(textbox) is True
