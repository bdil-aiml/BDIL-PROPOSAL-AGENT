"""Isolated DRAFT successor acceptance for the four template families.

Successor certification commands (hard-fail if DRAFT packages are absent)::

    pytest tests/test_pru_draft_2_0_10_acceptance.py -q --tb=short
    pytest tests/test_four_family_successor_draft_acceptance.py -q --tb=short

Approved packages are never loaded here for mutation. These tests only prove the
isolated DRAFT packages carry the proven DOCX quality corrections.
"""
from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

import pytest
from lxml import etree

from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from tests.helpers.docx_quality_assertions import NS, table_width_risk, toc_field_check

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = TemplateRegistry(ROOT / "template_registry")


@pytest.fixture(scope="module")
def technical_draft():
    path = ROOT / "template_registry" / "technical_proposal" / "2.0.2"
    assert path.is_dir(), f"missing DRAFT {path}"
    return REGISTRY.load_isolated_draft("technical_proposal", "2.0.2")


@pytest.fixture(scope="module")
def shipping_central_draft():
    path = ROOT / "template_registry" / "shipping_policy_central" / "2.0.2"
    assert path.is_dir(), f"missing DRAFT {path}"
    return REGISTRY.load_isolated_draft("shipping_policy_central", "2.0.2")


@pytest.fixture(scope="module")
def shipping_state_draft():
    path = ROOT / "template_registry" / "shipping_policy_state" / "2.0.2"
    assert path.is_dir(), f"missing DRAFT {path}"
    return REGISTRY.load_isolated_draft("shipping_policy_state", "2.0.2")


def _document_root(package):
    with ZipFile(Path(package.package_directory) / "template.docx") as zipped:
        return etree.fromstring(zipped.read("word/document.xml"))


def test_technical_draft_has_dynamic_level1_toc_field(technical_draft):
    root = _document_root(technical_draft)
    assert toc_field_check(root, True) == "PASS"
    instr = " ".join(root.xpath(".//w:instrText/text()", namespaces=NS))
    assert "TOC" in instr.upper()
    assert '\\o "1-1"' in instr or "\\o \"1-1\"" in instr or "1-1" in instr


def test_shipping_central_draft_comparison_table_fits_printable_width(shipping_central_draft):
    root = _document_root(shipping_central_draft)
    tables = root.xpath("./w:body/w:tbl", namespaces=NS)
    assert len(tables) >= 2
    # Proven correction: table 2 grid 4485+5117 = 9602 twips
    assert table_width_risk(tables[1], 9602) == "PASS"


def test_shipping_state_draft_empty_image_paragraph_is_body_outline(shipping_state_draft):
    root = _document_root(shipping_state_draft)
    body_outline = []
    for paragraph in root.xpath("./w:body/w:p", namespaces=NS):
        if not paragraph.xpath(".//w:drawing", namespaces=NS):
            continue
        text = "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)).strip()
        if text:
            continue
        style = paragraph.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
        outline = paragraph.xpath("./w:pPr/w:outlineLvl/@w:val", namespaces=NS)
        if style == ["Normal"] and outline == ["9"]:
            body_outline.append(paragraph)
    assert body_outline, "expected at least one empty drawing paragraph demoted to Normal/outline 9"


def test_successor_drafts_do_not_replace_approved_tips():
    """Approved tip versions remain loadable and distinct from DRAFT successors."""
    assert REGISTRY.load("technical_proposal", "2.0.1").manifest.identity.registration_status.value == "APPROVED"
    assert REGISTRY.load("shipping_policy_central", "2.0.1").manifest.identity.registration_status.value == "APPROVED"
    assert REGISTRY.load("shipping_policy_state", "2.0.1").manifest.identity.registration_status.value == "APPROVED"
    assert (
        REGISTRY.load_isolated_draft("technical_proposal", "2.0.2").manifest.identity.registration_status.value
        == "DRAFT"
    )
