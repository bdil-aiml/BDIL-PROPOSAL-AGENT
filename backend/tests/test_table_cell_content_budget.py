"""Reviewer-owned repeat-cell limits exercised at the real Publisher boundary."""
from dataclasses import replace
from types import SimpleNamespace
from pathlib import Path
import pytest
from docx import Document
from proposal_ai_agent.template_architecture.publisher import TemplatePublisher
from proposal_ai_agent.template_architecture.repeat_rows import AssemblyError
from tests.test_repeat_row_registration import _table_docx, _binding, CELLS

class Registry:
    def __init__(self, package): self.package=package
    def load(self, *args): return self.package

def publish(tmp_path, text, budget):
    source=tmp_path/'template.docx'; _table_docx(source)
    cells=[dict(x) for x in CELLS]
    if budget is not None: cells[1]['content_budget']=budget
    binding=_binding(source,cells=cells)
    package=SimpleNamespace(package_directory=str(tmp_path),requirements=SimpleNamespace(required_slot_ids=()),slot_contracts=(),bindings=(binding,))
    output=tmp_path/'result.docx'
    result=TemplatePublisher(Registry(package)).publish(template_id='qa',version='1',validated_content={},output_path=output,assembly_facts={'watches':[{'watch_id':'W-01','mark':text}]})
    return output,result

@pytest.mark.parametrize('budget,text', [({'max_words':2},'one two three'),({'max_characters':8},'IDENTIFIER-12345')])
def test_over_limit_user_text_rejected_before_artifact(tmp_path,budget,text):
    with pytest.raises(AssemblyError,match='TABLE_CELL_CONTENT_BUDGET_EXCEEDED'):
        publish(tmp_path,text,budget)
    assert not (tmp_path/'result.docx').exists()

@pytest.mark.parametrize('budget', [None,{'preferred_words':2,'max_words':8,'max_characters':100}])
def test_user_value_is_not_rewritten_to_preferred_length(tmp_path,budget):
    text='Exact user supplied equipment description'
    out,result=publish(tmp_path,text,budget)
    assert Document(out).tables[0].cell(1,1).text == text
    assert result

def test_negative_budget_is_rejected(tmp_path):
    with pytest.raises(ValueError): publish(tmp_path,'ok',{'max_words':-1})
