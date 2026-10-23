"""User corrections must not erase unrelated explicit input via model defaults."""
import pytest
from proposal_ai_agent.application.brief_input import process_brief_with_supplement

@pytest.mark.parametrize("supplement,expected", [
    ('{"objective":"Inspect the fictional workshop"}', "Cedar"),
    ('{"project_name":null}', None),
])
def test_supplement_only_overrides_explicit_fields(supplement, expected):
    facts, mode, note, raw = process_brief_with_supplement(
        project_brief="", structured_facts={"project_name":"Cedar", "purpose":"Training", "bom":{"sensor":{"quantity":2,"unit":"items"}}},
        supplemental_brief=supplement)
    assert facts["project_name"] == expected
    assert facts["purpose"] == "Training"
    assert facts["bom"] == {"sensor":{"quantity":2,"unit":"items"}}
    assert mode == "MERGED_INPUT"
    assert supplement in raw

def test_nested_supplement_preserves_sibling_user_values():
    facts, *_ = process_brief_with_supplement(project_brief="", structured_facts={"bom":{"sensor":{"quantity":2,"unit":"items"}}}, supplemental_brief='{"bom":{"sensor":{"quantity":3}}}')
    assert facts["bom"] == {"sensor":{"quantity":3,"unit":"items"}}

def test_prose_identity_does_not_invent_equipment_specifications():
    raw = "For the fictional Cedar workshop, supply two sensors rated at 12 V."
    facts, mode, note, combined = process_brief_with_supplement(project_brief=raw)
    assert facts["project_name"] == "Cedar workshop"
    assert not facts.get("bom")
    assert mode == "FREEFORM_EXTRACTED"
    assert "unresolved" in note
    assert combined == raw


def test_explicit_empty_identity_retains_existing_rejection_contract():
    with pytest.raises(ValueError, match="project_name must be non-empty"):
        process_brief_with_supplement(project_brief="", structured_facts={"project_name":"Cedar"}, supplemental_brief='{"project_name":""}')
