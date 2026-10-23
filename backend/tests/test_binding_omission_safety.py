"""Generic negative regressions for ownership-aware paragraph omission."""
from pathlib import Path
from types import SimpleNamespace
import pytest
from lxml import etree
from proposal_ai_agent.template_architecture.named_token import NS, W, apply_named_token_batch, find_token_matches
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.publisher import TemplatePublisher
from proposal_ai_agent.template_architecture.binding_omission import paragraph_structural_removal_safe
from tests.test_optional_binding_paragraph_omission import _doc, _binding, _plain_token_para


def operation(root, token, fallback, value="", slot_id=None):
    match = find_token_matches(root, package_part="word/document.xml", token_id=token,
                              syntax="MUSTACHE", story="BODY", textbox_index=None)[0]
    return (_binding(slot_id=slot_id or token, token_id=token, match=match,
                     fallback_behavior=fallback, binding_id="binding_" + token), value)


@pytest.mark.parametrize("protected", [
    '<w:fldSimple w:instr="PAGE"/>',
    '<w:r><w:fldChar w:fldCharType="begin"/></w:r>',
    '<w:r><w:instrText> PAGE </w:instrText></w:r>',
    '<w:r><w:fldChar w:fldCharType="end"/></w:r>',
    '<w:r><w:br w:type="page"/></w:r>',
    '<w:r><w:br/></w:r>',
    '<w:r><w:cr/></w:r>',
    '<w:r><w:drawing/></w:r>',
    '<w:bookmarkStart w:id="1" w:name="kept"/><w:bookmarkEnd w:id="1"/>',
    '<w:hyperlink/>', '<w:sdt/>', '<w:ins/>', '<w:commentRangeStart w:id="1"/>',
    '<w:pPr><w:sectPr/></w:pPr>',
    '<w:pPr><w:pageBreakBefore/></w:pPr>',
])
def test_protected_structure_survives_optional_omission(protected):
    root = _doc('<w:p>' + protected + '<w:r><w:t>{{ optional }}</w:t></w:r></w:p>')
    findings = []
    apply_named_token_batch(root, (operation(root, "optional", "BLANK"),), quality_findings=findings)
    assert len(root.xpath("./w:body/w:p", namespaces=NS)) == 1
    assert not any(f["code"] == "OPTIONAL_PARAGRAPH_OMITTED" for f in findings)


@pytest.mark.parametrize("fallback, retained", [("BLANK", False), ("FAIL", True)])
def test_all_controlling_bindings_must_allow_omission(fallback, retained):
    root = _doc(_plain_token_para("first", suffix=" {{ second }}"))
    ops = (operation(root, "first", "BLANK"), operation(root, "second", fallback))
    apply_named_token_batch(root, ops, quality_findings=[])
    assert bool(root.xpath("./w:body/w:p", namespaces=NS)) is retained


def test_multiple_bindings_for_same_slot_keep_their_own_permission():
    root = _doc(_plain_token_para("first", suffix=" {{ second }}"))
    ops = (operation(root, "first", "FAIL", slot_id="shared"),
           operation(root, "second", "BLANK", slot_id="shared"))
    apply_named_token_batch(root, ops, quality_findings=[])
    assert len(root.xpath("./w:body/w:p", namespaces=NS)) == 1


def test_active_binding_retains_shared_paragraph():
    root = _doc(_plain_token_para("first", suffix=" {{ second }}"))
    ops = (operation(root, "first", "BLANK"), operation(root, "second", "FAIL", "Required content"))
    apply_named_token_batch(root, ops, quality_findings=[])
    assert root.xpath("./w:body/w:p", namespaces=NS)
    assert "Required content" in "".join(root.xpath(".//w:t/text()", namespaces=NS))


def test_last_table_cell_paragraph_is_protected():
    root = etree.fromstring(f'<w:tc xmlns:w="{W}"><w:p/></w:tc>')
    assert not paragraph_structural_removal_safe(root[0])


@pytest.mark.parametrize("family", ["technical_proposal", "shipping_policy_central"])
@pytest.mark.parametrize("mode", ["absent", "empty", "whitespace", "invalid"])
def test_required_missing_fails_end_to_end_before_output(tmp_path, family, mode):
    root = Path(__file__).resolve().parents[1]
    package = TemplateRegistry(root / "template_registry").load(family, "2.0.1")
    slot = next(s for s in package.slot_contracts if s.required)
    binding = package.binding(slot.binding_id)
    assert binding.locator_type == "NAMED_TOKEN"
    # Deliberately contradictory legacy contract: required slot with a BLANK locator.
    changed = binding.model_copy(update={"locator": {**binding.locator, "fallback_behavior": "BLANK"}})
    package = package.model_copy(update={"bindings": tuple(changed if b.binding_id == binding.binding_id else b for b in package.bindings)})
    registry = SimpleNamespace(load=lambda *args: package)
    values = {s.slot_id: "Valid resolved text" for s in package.slot_contracts}
    if mode == "absent":
        values.pop(slot.slot_id)
    else:
        values[slot.slot_id] = {"empty": "", "whitespace": "  ", "invalid": None}[mode]
    output = tmp_path / "must_not_publish.docx"
    with pytest.raises(ValueError, match="REQUIRED_MISSING"):
        TemplatePublisher(registry).publish(template_id=family, version="2.0.1",
            validated_content=values, output_path=output, enforce_narrative_contracts=False)
    assert not output.exists()



def test_non_token_owner_prevents_structural_deletion():
    root = _doc(_plain_token_para("optional"))
    paragraph = root.xpath("./w:body/w:p", namespaces=NS)[0]
    apply_named_token_batch(root, (operation(root, "optional", "BLANK"),),
                           protected_paragraphs=(paragraph,), quality_findings=[])
    assert paragraph.getparent() is not None


def test_package_required_partition_overrides_optional_slot(tmp_path):
    root = Path(__file__).resolve().parents[1]
    package = TemplateRegistry(root / "template_registry").load("technical_proposal", "2.0.1")
    slot = next(s for s in package.slot_contracts if not s.required)
    requirements = package.requirements.model_copy(update={"required_slot_ids": package.requirements.required_slot_ids + (slot.slot_id,)})
    package = package.model_copy(update={"requirements": requirements})
    values = {s.slot_id: "Valid text" for s in package.slot_contracts}
    values[slot.slot_id] = ""
    with pytest.raises(ValueError, match="REQUIRED_MISSING"):
        TemplatePublisher(SimpleNamespace(load=lambda *args: package)).publish(
            template_id="technical_proposal", version="2.0.1", validated_content=values,
            output_path=tmp_path / "not_written.docx", enforce_narrative_contracts=False)
