"""Explicitly synthetic grounding probes; no confidential or user provenance."""
import pytest
from proposal_ai_agent.template_architecture.benchmark import _unsupported_elaboration_failures, NarrativeValidator

@pytest.mark.parametrize('verb',['uses','use'])
@pytest.mark.parametrize('prefix',['The platform','The proposed platforms'])
def test_unevidenced_use_capability_rejected(verb,prefix):
    failures=_unsupported_elaboration_failures(
        f'{prefix} {verb} satellite communications and redundant navigation.',
        {'purpose':'The platform is proposed for coastal survey.'},sparse=True)
    assert failures==('GROUNDING_FAILURE:UNSUPPORTED_ELABORATION',)

@pytest.mark.parametrize('sparse',[True,False])
def test_evidenced_use_capability_preserved(sparse):
    text='The platform uses satellite communications and redundant navigation.'
    assert _unsupported_elaboration_failures(text,{'capabilities':text},sparse=sparse)==()

def test_hyphenated_non_operational_is_not_a_positive_status_claim():
    from proposal_ai_agent.template_architecture.benchmark import _qualitative_status_failures
    denial = 'The scope is explicitly non-operational.'
    facts = {'status': 'fictional software mapping evidence only'}
    assert _qualitative_status_failures(denial, facts) == ()
    assert _qualitative_status_failures('The scope is operational.', facts) == (
        'GROUNDING_FAILURE:STATUS_STRENGTHENING:operational',
    )
    assert _qualitative_status_failures(
        'The scope is operational.',
        {'status': 'The scope is non-operational.'},
    ) == ('GROUNDING_FAILURE:STATUS_STRENGTHENING:operational',)

def test_use_predicate_policy_invalidates_old_validation_fingerprints():
    assert NarrativeValidator.policy_version=='narrative_grounding_v9_negated_status_compound'

def test_actual_destination_requires_review_for_unevidenced_use():
    from tests import test_generation_blocks as t
    setup=t.setup.__wrapped__(t.package.__wrapped__())
    text='The platform uses satellite communications and redundant navigation.'
    setup[1].mutate=lambda rows,request:[{**r,'content':text} if i==0 else r for i,r in enumerate(rows)]
    result=t.run_block(setup)['purpose_1']
    # Committed severity policy makes this a mandatory human-review finding.
    assert result['status']=='VALIDATED'
    assert result['severity_requires_review'] is True
    assert set(result['review_findings'])=={
        'GROUNDING_FAILURE:UNSUPPORTED_ELABORATION',
        'GROUNDING_FAILURE:NON_RESPONSIVE_TO_DESTINATION_EVIDENCE',
        'BELOW_PREFERRED_DEPTH',
    }
    assert result['hard_fail_findings']==[]
