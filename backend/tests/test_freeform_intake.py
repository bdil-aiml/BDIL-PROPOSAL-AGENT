import json
from proposal_ai_agent.application.brief_input import process_brief_input
from proposal_ai_agent.application.contracts import BriefInput

def parse(text):return process_brief_input(BriefInput(project_brief=text),exclude_unset=True)

def test_explicit_freeform_relations_have_exact_source_provenance():
    prompt='The fictional project is Cedar Workshop. Its purpose is technician training. Scope is indoor bench trials.'
    facts,mode,note=parse(prompt)
    assert facts['project_name']=='Cedar Workshop'
    assert facts['purpose']=='technician training'
    assert facts['scope']=='indoor bench trials'
    provenance=json.loads(facts['provenance']['purpose'])
    assert prompt[provenance['start']:provenance['end']]=='technician training'
    assert mode=='FREEFORM_EXTRACTED'

def test_conflicting_prose_values_stay_missing():
    facts,mode,note=parse('The project name is Cedar. The project name is Aspen. Purpose is supervised training.')
    assert not facts.get('project_name')
    assert facts['purpose']=='supervised training'
    assert 'conflict' in note.lower()

def test_module_relationship_and_target_modality_preserved():
    prompt='Module 1 is Bench Instrumentation. Its introduction is supervised training only. Its platform voltage specification is 12 V. The maximum takeoff weight target is 4 kg.'
    facts,mode,note=parse(prompt)
    assert facts['module_facts']['module_1']['name']=='Bench Instrumentation'
    assert facts['module_facts']['module_1']['platform_specifications']['voltage']=='12 V'
    assert 'target' in facts['mtow'].lower()
    assert json.loads(facts['provenance']['mtow'])['modality']=='REQUESTED_TARGET'
    assert 'bom' not in facts


def test_incidental_prose_colon_is_not_an_unknown_structured_label():
    facts,mode,note=parse('The project name is Cedar. Scope is indoor trials. Note: quantities are unconfirmed.')
    assert facts['project_name']=='Cedar'
    assert facts['scope']=='indoor trials'
    assert not facts.get('bom')
