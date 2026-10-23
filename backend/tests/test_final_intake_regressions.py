from proposal_ai_agent.application.prose_intake import extract_prose


def test_sentence_initial_fictional_identity_has_exact_span():
    text='Fictional Juniper Study has the challenge of recording workshop logs.'
    facts,_=extract_prose(text)
    assert facts['project_name']=='Juniper Study'
    import json
    p=json.loads(facts['provenance']['project_name'])
    assert text[p['start']:p['end']]==p['source_text']=='Juniper Study'


def test_explicit_shipping_relations_keep_units_and_approval_separate():
    text=('Fictional Juniper Port proposed locations are Site Blue and Site Green. '
          'Site Green is explicitly approved for the fictional exercise. '
          'It has jurisdiction Test Region. Total elapsed duration is 8 months.')
    facts,_=extract_prose(text)
    shipping=facts['shipping_facts']
    assert shipping['proposed_locations']==['Site Blue','Site Green']
    assert shipping['approved_locations']==['Site Green']
    assert shipping['jurisdiction']=='Test Region'
    assert shipping['total_elapsed_duration']=='8 months'


def test_negated_approval_and_conflicting_duration_are_not_promoted():
    facts,_=extract_prose('Fictional Juniper Site proposes Site Blue. No site is approved. Total elapsed duration is 3 months. Total elapsed duration is 9 months.')
    assert facts['shipping_facts']['proposed_locations']==['Site Blue']
    assert 'approved_locations' not in facts['shipping_facts']
    assert 'total_elapsed_duration' not in facts['shipping_facts']


def test_explicit_purpose_of_subject_relation():
    facts,_=extract_prose('The purpose of fictional Juniper Review is supervised familiarisation.')
    assert facts['project_name']=='Juniper Review'
    assert facts['purpose']=='supervised familiarisation'

def test_location_qualifier_is_not_a_third_location():
    facts,_=extract_prose('Fictional Juniper Port proposed locations are Site Blue and Site Green, with no approved locations yet.')
    assert facts['shipping_facts']['proposed_locations']==['Site Blue','Site Green']
    assert facts['shipping_facts']['approved_locations']==[]

def test_multiple_explicit_site_values_keep_clean_keys():
    facts,_=extract_prose('Fictional Juniper Site lists site requirement values: lane width is 5 m and storage area is 60 square metres.')
    assert facts['shipping_facts']['site_requirement_values']=={'lane width':'5 m','storage area':'60 square metres'}

def test_provenance_offsets_refer_to_original_untrimmed_brief():
    import json
    from proposal_ai_agent.application.brief_input import process_brief_input
    from proposal_ai_agent.application.contracts import BriefInput
    text='\n   The fictional project is Juniper Lab. Its purpose is training.  \n'
    facts,_,_=process_brief_input(BriefInput(project_brief=text),exclude_unset=True)
    for raw in facts['provenance'].values():
        p=json.loads(raw)
        assert text[p['start']:p['end']]==p['source_text']
