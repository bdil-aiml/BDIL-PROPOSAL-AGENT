"""PRU DRAFT project_pru/2.0.10 acceptance — not part of the generic owner-guard commit gate.

Successor certification command (requires the isolated DRAFT package on disk)::

    pytest tests/test_pru_draft_2_0_10_acceptance.py -q --tb=short

This module must not be silently skipped or xfailed. Absence of DRAFT 2.0.10 is a
hard failure until the package is present for certification.
"""
from __future__ import annotations

import re
from pathlib import Path
from zipfile import ZipFile

import pytest
from lxml import etree

from proposal_ai_agent.template_architecture.ooxml_binding import mutate_package_xml
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.section_groups import project_section_instances
from tests.helpers.docx_quality_assertions import (
    NS,
    declared_page_start_check,
    extract_equipment_rows,
)

ROOT = Path(__file__).resolve().parents[1]
DRAFT_DIR = ROOT / "template_registry" / "project_pru" / "2.0.10"


@pytest.fixture(scope="module")
def draft_package():
    assert DRAFT_DIR.is_dir(), (
        "PRU DRAFT project_pru/2.0.10 is required for successor certification "
        f"(missing {DRAFT_DIR})"
    )
    return TemplateRegistry(ROOT / "template_registry").load_isolated_draft(
        "project_pru", "2.0.10"
    )


def test_draft_nested_equipment_ownership_contract(draft_package):
    section = draft_package.binding("binding_88064")
    nested = section.locator.get("nested_row_bindings") or []
    assert len(nested) == 1
    assert nested[0]["collection_path"] == "equipment_rows"
    assert nested[0]["table_body_offset"] == 154
    assert nested[0]["subsection_id"] == "equipment_block"
    subsections = {
        item["subsection_id"]: item for item in section.locator.get("subsections") or []
    }
    assert set(subsections) == {"shell", "equipment_block"}
    assert subsections["shell"]["end_offset"] == 151
    assert "keep" not in subsections["shell"]["presence_paths"]
    assert "equipment_rows" in subsections["equipment_block"]["presence_paths"]
    with pytest.raises(KeyError):
        draft_package.binding("binding_99015")


def test_draft_module_banners_declare_page_break_before(draft_package):
    with ZipFile(Path(draft_package.package_directory) / "template.docx") as zipped:
        root = etree.fromstring(zipped.read("word/document.xml"))
    body = root.find("w:body", NS)
    children = [c for c in list(body) if etree.QName(c).localname != "sectPr"]
    for n in range(1, 7):
        hits = [
            node
            for node in children
            if etree.QName(node).localname == "p"
            and re.match(
                rf"^\s*MODULE\s+{n}\b",
                "".join(node.xpath(".//w:t/text()", namespaces=NS)),
                re.I,
            )
        ]
        assert hits, n
        assert declared_page_start_check(hits[0], True) == "PASS"


@pytest.mark.parametrize("n", [1, 3, 50])
def test_draft_nested_equipment_retains_exact_row_count(draft_package, n):
    """Apply nested equipment under binding_88064 only — no output/ evidence DOCX."""
    section = draft_package.binding("binding_88064")
    with ZipFile(Path(draft_package.package_directory) / "template.docx") as zipped:
        source = zipped.read("word/document.xml")
    rows = [
        {
            "equipment_subsystem": f"QA_ONLY_EQUIPMENT_{i}",
            "quantity": "1",
            "voltage_rating": "V",
            "remarks": "R",
        }
        for i in range(n)
    ]
    facts = {"fixed_module_4": [{"keep": True, "equipment_rows": rows}]}
    instances = project_section_instances(section, facts)
    assert len(instances) == 1
    assert instances[0]["kept_subsections"] == ("equipment_block",)
    out, _changed = mutate_package_xml(
        source,
        operations=(),
        section_operations=((section, instances),),
    )
    root = etree.fromstring(out)
    values = extract_equipment_rows(root, name_prefix="QA_ONLY_EQUIPMENT_")
    assert values == [f"QA_ONLY_EQUIPMENT_{i}" for i in range(n)]
    # No empty MODULE 4 remnant after shell subsection removal.
    body = root.find("w:body", NS)
    texts = [
        "".join(node.xpath(".//w:t/text()", namespaces=NS))
        for node in list(body)
        if etree.QName(node).localname != "sectPr"
    ]
    assert not any(
        re.search(r"MODULE\s+4\s*\|\s*MODULE\s+4", text) and "QA_MODULE" not in text
        for text in texts
    )
