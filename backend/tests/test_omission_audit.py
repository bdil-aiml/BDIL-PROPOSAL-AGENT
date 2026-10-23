"""Omission findings identify contracts and source targets without user prose."""
import json
from pathlib import Path
from zipfile import ZipFile

from lxml import etree
import pytest

from proposal_ai_agent.template_architecture.named_token import apply_named_token_batch
from proposal_ai_agent.template_architecture.publisher import TemplatePublisher
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from tests.test_binding_omission_safety import operation
from tests.test_optional_binding_paragraph_omission import _doc, _plain_token_para, NS


def test_audit_keeps_all_owners_and_source_coordinates_after_prior_removal():
    root = _doc(_plain_token_para("first"), _plain_token_para("second", suffix=" {{ third }}"))
    source = etree.fromstring(etree.tostring(root))
    ops = tuple(operation(root, token, "BLANK", slot_id="shared") for token in ("first", "second", "third"))
    findings = []
    apply_named_token_batch(root, ops, quality_findings=findings)
    assert not root.xpath("./w:body/w:p", namespaces=NS)
    assert len(findings) == 2
    target = findings[1]["structural_target"]
    assert target["package_part"] == "word/document.xml"
    assert target["coordinate_space"] == "SOURCE_XML"
    paragraph = source.xpath(target["paragraph_xpath"], namespaces=target["xpath_namespaces"])
    assert len(paragraph) == 1
    assert "{{ second }}" in "".join(paragraph[0].xpath(".//w:t/text()", namespaces=NS))
    owners = findings[1]["controlling_owners"]
    assert [o["binding_id"] for o in owners] == ["binding_second", "binding_third"]
    assert all(o["slot_id"] == "shared" for o in owners)
    assert all(o["resolved_value_blank"] and o["fallback_behavior"] == "BLANK" for o in owners)
    assert all(o["requiredness_authority"] == {"status": "NOT_PROVIDED"} for o in owners)
    json.dumps(findings)  # No XML nodes or other non-serializable state.


@pytest.mark.parametrize("body,fallback,value,expected_operation", [
    (_plain_token_para("optional"), "BLANK", "", "REMOVE_PARAGRAPH"),
    ('<w:p><w:bookmarkStart w:id="1" w:name="kept"/><w:r><w:t>{{ optional }}</w:t></w:r></w:p>', "BLANK", "", "RETAIN_PARAGRAPH"),
    (_plain_token_para("optional", prefix="Keep static "), "BLANK", "", None),
    (_plain_token_para("optional"), "FAIL", "", None),
    (_plain_token_para("optional"), "BLANK", "Keep supplied content", None),
])
def test_observability_does_not_change_xml_decisions(body, fallback, value, expected_operation):
    with_audit, without_audit = _doc(body), _doc(body)
    findings = []
    apply_named_token_batch(with_audit, (operation(with_audit, "optional", fallback, value),), quality_findings=findings)
    apply_named_token_batch(without_audit, (operation(without_audit, "optional", fallback, value),))
    assert etree.tostring(with_audit) == etree.tostring(without_audit)
    if expected_operation is None:
        assert findings == []
    else:
        assert findings[0]["operation"] == expected_operation
        assert findings[0]["structural_target"]["package_part"] == "word/document.xml"


def test_publisher_finding_contains_authority_and_resolvable_source_target(tmp_path):
    registry = TemplateRegistry(Path(__file__).resolve().parents[1] / "template_registry")
    package = registry.load("technical_proposal", "2.0.1")
    # Exercise the plain-token publisher path that formerly dropped findings.
    assert all(b.operation == "REPLACE_NAMED_TOKEN" and "polish_v1" not in b.locator for b in package.bindings)
    values = {}
    for slot in package.slot_contracts:
        bindings = [package.binding(bid) for bid in (slot.binding_id,) + slot.additional_binding_ids]
        optional_blank = not slot.required and slot.slot_id not in package.requirements.required_slot_ids and all(
            b.locator_type == "NAMED_TOKEN" and b.locator.get("fallback_behavior") == "BLANK" for b in bindings
        )
        values[slot.slot_id] = "" if optional_blank else "Verified content for " + slot.slot_id
    result = TemplatePublisher(registry).publish(
        template_id="technical_proposal", version="2.0.1", validated_content=values,
        output_path=tmp_path / "audited.docx", enforce_narrative_contracts=False,
    )
    findings = [f for f in result["assembly_quality"] if f["code"] == "OPTIONAL_PARAGRAPH_OMITTED"]
    assert findings
    with ZipFile(Path(package.package_directory) / "template.docx") as zipped:
        for finding in findings:
            assert finding["omission_reason"] == "OPTIONAL_OMITTED"
            assert finding["operation"] == "REMOVE_PARAGRAPH"
            assert finding["package_hash"] == package.manifest.package_hash
            target = finding["structural_target"]
            assert target["source_template_sha256"] == package.manifest.identity.template_hash
            assert target["coordinate_space"] == "SOURCE_XML"
            source = etree.fromstring(zipped.read(target["package_part"]))
            nodes = source.xpath(target["paragraph_xpath"], namespaces=target["xpath_namespaces"])
            assert len(nodes) == 1
            text = "".join(nodes[0].xpath(".//w:t/text()", namespaces=NS))
            assert finding["binding_id"] == finding["controlling_owners"][0]["binding_id"]
            for owner in finding["controlling_owners"]:
                slot = package.slot(owner["slot_id"])
                assert owner["token_id"] in text
                assert owner["requiredness_authority"] == {
                    "status": "VERIFIED", "slot_required": False, "package_required": False,
                    "package_optional": slot.slot_id in package.requirements.optional_slot_ids,
                    "effective_required": False, "omission_policy": slot.omission_policy,
                    "source": "SlotContract.required OR TemplateRequirements.required_slot_ids",
                }
    serialized = json.dumps(findings)
    assert "Verified content for" not in serialized
