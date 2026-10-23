"""Fidelity and safety tests for low-level template-preserving DOCX edits.

PRU-confidential document dependencies were removed. Structural cases use the
sanitized publisher fixture; run-aware replacement remains fully synthetic.
"""

from pathlib import Path

from docx import Document
from docx.shared import RGBColor
from lxml import etree
import pytest

from proposal_ai_agent.proposal_generation.publishing import (
    OpenXmlEditor,
    ReusableComponent,
    SemanticField,
    UnsafeOpenXmlOperation,
    assert_footer_contract,
    file_sha256,
)

from tests.helpers.publisher_structural_map import (
    FIXTURE,
    FOOTER_BRANDING,
    publisher_structural_semantic_map,
)

TEMPLATE = FIXTURE


def test_run_aware_replacement_preserves_run_and_paragraph_properties(tmp_path: Path) -> None:
    fixture = Document()
    paragraph = fixture.add_paragraph()
    first = paragraph.add_run("Formatted ")
    first.bold = True
    first.font.color.rgb = RGBColor(0xE9, 0x6F, 0x30)
    second = paragraph.add_run("project title")
    second.italic = True
    source_rpr = [etree.tostring(run._r.rPr) for run in paragraph.runs]
    source_ppr = None if paragraph._p.pPr is None else etree.tostring(paragraph._p.pPr)

    OpenXmlEditor._replace_in_container(paragraph._p, "Formatted project title", "New proposal heading")

    assert paragraph.text == "New proposal heading"
    assert [etree.tostring(run._r.rPr) for run in paragraph.runs] == source_rpr
    assert (None if paragraph._p.pPr is None else etree.tostring(paragraph._p.pPr)) == source_ppr


def test_structural_fixture_safe_edits_preserve_package_contracts(tmp_path: Path) -> None:
    source_hash = file_sha256(TEMPLATE)
    semantic_map = publisher_structural_semantic_map(TEMPLATE)
    editor = OpenXmlEditor(TEMPLATE, tmp_path / "working.docx", semantic_map)

    metadata_table = editor.document.tables[0]
    table_properties = etree.tostring(metadata_table._tbl.tblPr) if metadata_table._tbl.tblPr is not None else b""
    value_cell = metadata_table.rows[0].cells[1]
    cell_properties = etree.tostring(value_cell._tc.tcPr) if value_cell._tc.tcPr is not None else b""
    editor.replace_table_cell_text(
        semantic_map.target(SemanticField.DOCUMENT_NUMBER).locators[0], "SYN-TEST-001"
    )
    assert (etree.tostring(metadata_table._tbl.tblPr) if metadata_table._tbl.tblPr is not None else b"") == table_properties
    assert (etree.tostring(value_cell._tc.tcPr) if value_cell._tc.tcPr is not None else b"") == cell_properties

    bom = editor.document.tables[3]
    prototype_row = bom.rows[1]._tr
    prototype_trpr = etree.tostring(prototype_row.trPr) if prototype_row.trPr is not None else b""
    cloned_row = editor.clone_table_row(3, 1)
    assert (etree.tostring(cloned_row.trPr) if cloned_row.trPr is not None else b"") == prototype_trpr

    banner_locator = semantic_map.prototype(ReusableComponent.MODULE_BANNER).locator
    banner_node = editor.resolve_body_node(banner_locator)
    banner_clone = editor.clone_banner(banner_locator)
    editor.insert_body_node(banner_node, banner_clone, "after")
    editor.replace_drawing_text(banner_locator, "MODULE Z | SYNTHETIC EDIT")

    for locator in semantic_map.target(SemanticField.HEADER_PROJECT_TEXT).locators:
        assert editor.replace_drawing_text(locator, "TEST PROGRAMME — STRUCTURAL FIXTURE") >= 1
    editor.assert_footers_preserved(FOOTER_BRANDING)

    output = editor.save(tmp_path / "edited.docx")
    reopened = Document(output)
    assert_footer_contract(reopened, FOOTER_BRANDING)
    assert reopened.tables[0].rows[0].cells[1].text == "SYN-TEST-001"
    assert file_sha256(TEMPLATE) == source_hash


def test_source_template_cannot_be_used_as_working_or_output_path(tmp_path: Path) -> None:
    semantic_map = publisher_structural_semantic_map(TEMPLATE)
    with pytest.raises(ValueError):
        OpenXmlEditor(TEMPLATE, TEMPLATE, semantic_map)

    editor = OpenXmlEditor(TEMPLATE, tmp_path / "working.docx", semantic_map)
    with pytest.raises(UnsafeOpenXmlOperation):
        editor.save(TEMPLATE)
