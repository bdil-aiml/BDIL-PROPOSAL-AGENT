"""Focused coverage for cd52c8c parameterized XPath / authority flags.

Uses the sanitized structural fixture only — no confidential PRU DOCX.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document
from docx.oxml.ns import qn
from lxml import etree

from proposal_ai_agent.proposal_generation import docx_compiler
from proposal_ai_agent.proposal_generation.publishing import (
    LocatorMismatch,
    OpenXmlEditor,
    certified_binding,
    openxml_editor,
)
from proposal_ai_agent.proposal_generation.publishing.template_map import (
    ElementKind,
    Story,
    StructuralLocator,
)

from tests.helpers.publisher_structural_map import (
    FIXTURE,
    publisher_structural_semantic_map,
)


def test_docx_compiler_is_marked_legacy_non_authority() -> None:
    assert docx_compiler.PRODUCTION_RUNTIME_AUTHORITY is False
    assert docx_compiler.COMPONENT_ROLE == "LEGACY_GENERIC_RENDERER"


def test_openxml_editor_module_documents_legacy_role() -> None:
    assert "LEGACY" in (openxml_editor.__doc__ or "")
    assert "Not a production publisher" in (openxml_editor.__doc__ or "")


def test_drawing_by_name_uses_parameterized_xpath_and_rejects_missing(tmp_path: Path) -> None:
    semantic_map = publisher_structural_semantic_map(FIXTURE)
    editor = OpenXmlEditor(FIXTURE, tmp_path / "working.docx", semantic_map)
    root = editor.document.element.body
    found = OpenXmlEditor._drawing_by_name(root, "Textbox Banner")
    assert found is not None
    # Quote characters in the name must not change XPath structure (parameterized).
    with pytest.raises(LocatorMismatch, match="drawing did not resolve uniquely"):
        OpenXmlEditor._drawing_by_name(root, 'Textbox Banner"]')


def test_certified_binding_drawing_by_name_parameterized() -> None:
    xml = etree.fromstring(
        """
        <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                    xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">
          <w:body>
            <w:p>
              <w:drawing>
                <wp:inline>
                  <wp:docPr id="1" name="Safe Drawing"/>
                </wp:inline>
              </w:drawing>
            </w:p>
          </w:body>
        </w:document>
        """
    )
    node = certified_binding.CertifiedTemplateBinding._drawing_by_name(xml, "Safe Drawing")
    assert node.tag.endswith("drawing")
    with pytest.raises(certified_binding.LocatorMismatch):
        certified_binding.CertifiedTemplateBinding._drawing_by_name(xml, 'Safe Drawing"]')


def test_apply_existing_numbering_parameterized_xpath(tmp_path: Path) -> None:
    semantic_map = publisher_structural_semantic_map(FIXTURE)
    editor = OpenXmlEditor(FIXTURE, tmp_path / "working.docx", semantic_map)
    paragraph = Document().add_paragraph()._p
    editor.apply_existing_numbering(paragraph, num_id=1, level=3, expected_format="bullet")
    assert paragraph.xpath("./w:pPr/w:numPr/w:numId/@w:val") == ["1"]
    assert paragraph.xpath("./w:pPr/w:numPr/w:ilvl/@w:val") == ["3"]
    with pytest.raises(LocatorMismatch):
        editor.apply_existing_numbering(paragraph, num_id=999, level=3)


def test_openxml_safe_table_cell_edit_preserves_unrelated_structure(tmp_path: Path) -> None:
    semantic_map = publisher_structural_semantic_map(FIXTURE)
    source_hash = FIXTURE.stat().st_size
    editor = OpenXmlEditor(FIXTURE, tmp_path / "working.docx", semantic_map)
    locator = StructuralLocator(
        story=Story.BODY,
        element_kind=ElementKind.TABLE_CELL,
        table_index=0,
        row_index=0,
        cell_index=1,
        surrounding_label="Document No.",
        expected_text="TEST-001",
    )
    table = editor.document.tables[0]
    tbl_pr = etree.tostring(table._tbl.tblPr) if table._tbl.tblPr is not None else b""
    editor.replace_table_cell_text(locator, "SYN-EDIT-001")
    assert editor.document.tables[0].rows[0].cells[1].text == "SYN-EDIT-001"
    assert (etree.tostring(table._tbl.tblPr) if table._tbl.tblPr is not None else b"") == tbl_pr
    out = editor.save(tmp_path / "edited.docx")
    assert out.is_file()
    assert FIXTURE.stat().st_size == source_hash
