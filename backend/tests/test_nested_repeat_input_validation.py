"""Nested collection types must be checked before optional-band omission."""
from pathlib import Path
import pytest
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.section_groups import project_section_instances
from proposal_ai_agent.template_architecture.repeat_rows import AssemblyError

@pytest.mark.parametrize("value",[None,False,0,"",{}])
def test_explicit_nested_non_collection_is_not_silently_omitted(value):
    package=TemplateRegistry(Path(__file__).resolve().parents[1]/"template_registry").load_isolated_draft("project_pru","2.0.10")
    binding=package.binding("binding_88064")
    with pytest.raises(AssemblyError,match="REPEAT_ROW_INVALID_COLLECTION"):
        project_section_instances(binding,{"fixed_module_4":[{"equipment_rows":value}]})

@pytest.mark.parametrize("item",[{}, {"equipment_rows":[]}])
def test_optional_missing_and_explicit_empty_nested_rows_remain_omittable(item):
    package=TemplateRegistry(Path(__file__).resolve().parents[1]/"template_registry").load_isolated_draft("project_pru","2.0.10")
    assert project_section_instances(package.binding("binding_88064"),{"fixed_module_4":[item]}) == []

@pytest.mark.parametrize("rows",[[None],[{}],[""]])
def test_malformed_nested_records_are_checked_before_omission(rows):
    package=TemplateRegistry(Path(__file__).resolve().parents[1]/"template_registry").load_isolated_draft("project_pru","2.0.10")
    with pytest.raises(AssemblyError):
        project_section_instances(package.binding("binding_88064"),{"fixed_module_4":[{"equipment_rows":rows}]})
