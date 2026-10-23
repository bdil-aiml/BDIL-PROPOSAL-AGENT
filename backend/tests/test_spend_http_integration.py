import json,sqlite3
from datetime import datetime,timezone
import pytest
from fastapi.testclient import TestClient
from tests.test_future_template_full_acceptance import app_env,independent,facts,ID,V
from tests.test_destination_aware_released_download import _login
from tests.helpers.destination_aware_offline_provider import DestinationAwareOfflineProvider
from proposal_ai_agent.application.services.template_service import TemplateService
from proposal_ai_agent.application.services.preflight_service import PreflightService
from proposal_ai_agent.application.services.job_service import JobService
from proposal_ai_agent.application.services.proposal_service import ProposalService

@pytest.mark.parametrize('authorize,tokens,success',[(False,100,True),(True,50000,True),(False,50000,False)])
def test_authenticated_job_spend_policy_reaches_real_engine(independent,monkeypatch,authorize,tokens,success):
    actor,registry,plans,package,plan,root=independent
    import proposal_ai_agent.application.services.job_service as jm
    monkeypatch.setattr(jm,'REGISTRY_ROOT',registry.root);monkeypatch.setattr(jm,'RUNTIME_PLANS_ROOT',plans.root)
    monkeypatch.setenv('APPLICATION_USD_INR_RATE','100');monkeypatch.setenv('APPLICATION_USD_INR_RATE_DATE',datetime.now(timezone.utc).date().isoformat());monkeypatch.setenv('APPLICATION_USD_INR_RATE_SOURCE','https://example.test/offline-fx-fixture')
    class OfflineClaude(DestinationAwareOfflineProvider):
        generation_authorized=True;provider_id='anthropic';model='claude-sonnet-5';execution_policy_version='offline-claude-test';attempt_observer=None
        def count_tokens(self,request):return {'input_tokens':tokens}
        def generation_fingerprint_settings(self):return {'offline_fixture':True}
        def build_messages_body(self,request):return {'system':request.system_prompt,'user':request.user_prompt,'schema':getattr(request,'response_schema',None)}
    provider=OfflineClaude();templates=TemplateService(registry);preflight=PreflightService(templates)
    jobs=JobService(jobs_root=root/'spend_http_jobs',template_service=templates,preflight_service=preflight,provider_factory=lambda:provider,provider_name='anthropic',run_inline=True)
    proposals=ProposalService(preflight_service=preflight,job_service=jobs)
    from proposal_ai_agent.api.app import create_app
    from proposal_ai_agent.api.deps import get_job_service,get_proposal_service,get_template_service,get_preflight_service
    app=create_app()
    for dep,value in [(get_job_service,jobs),(get_proposal_service,proposals),(get_template_service,templates),(get_preflight_service,preflight)]:app.dependency_overrides[dep]=lambda value=value:value
    with TestClient(app) as client:
        csrf=_login(client,actor.email)
        body={'template_id':ID,'template_version':V,'structured_facts':facts(1),'authorize_above_target':authorize}
        assert client.post('/api/proposals',json=body).status_code==403
        response=client.post('/api/proposals',json=body,headers={'X-CSRF-Token':csrf,'Idempotency-Key':'spend-consent-test'})
        assert response.status_code==200,response.text
        job_id=response.json()['job_id'];directory=root/'spend_http_jobs'/job_id
        before_calls=len(provider.requests)
        replay=client.post('/api/proposals',json=body,headers={'X-CSRF-Token':csrf,'Idempotency-Key':'spend-consent-test'})
        assert replay.status_code==200 and replay.json()['job_id']==job_id
        conflict=client.post('/api/proposals',json={**body,'authorize_above_target':not authorize},headers={'X-CSRF-Token':csrf,'Idempotency-Key':'spend-consent-test'})
        assert conflict.status_code==409
        assert len(provider.requests)==before_calls
        meta=json.loads((directory/'meta.json').read_text(encoding='utf-8'))
        assert meta['authorize_above_target'] is authorize
        engine=json.loads((directory/'engine_result.json').read_text(encoding='utf-8'))
        assert bool(engine.get('published')) is success,engine
        if success:
            assert len(provider.requests)==1
            from proposal_ai_agent.template_architecture.checkpoint import CheckpointStore
            checkpoint=CheckpointStore(directory/'checkpoints').load(job_id)
            diagnostics=[d for slot in checkpoint.slots.values() for d in slot.provider_diagnostics]
            assert diagnostics and diagnostics[0].provider_metrics['pricing_snapshot']['model']=='claude-sonnet-5'
            assert diagnostics[0].provider_metrics['fx_snapshot']['source']=='https://example.test/offline-fx-fixture'
            assert jobs.get(job_id).status.value=='HUMAN_REVIEW_REQUIRED'
            with sqlite3.connect(directory/'spend_budget.sqlite') as db:
                assert db.execute('select count(*) from spend_reservations').fetchone()[0]==1
        else:
            assert provider.requests==[]
            assert not (directory/f'{ID}_{V}.docx').exists()


def test_human_rewrite_uses_same_job_spend_consent(independent,monkeypatch):
    from proposal_ai_agent.application.contracts import ProposalCreateRequest
    from proposal_ai_agent.application.services.proposal_human_review_service import ProposalHumanReviewService
    from proposal_ai_agent.template_architecture.registry import digest_file
    actor,registry,plans,package,plan,root=independent
    import proposal_ai_agent.application.services.job_service as jm
    import proposal_ai_agent.application.services.proposal_human_review_service as rm
    for module in (jm,rm):
        monkeypatch.setattr(module,'REGISTRY_ROOT',registry.root);monkeypatch.setattr(module,'RUNTIME_PLANS_ROOT',plans.root)
    monkeypatch.setenv('APPLICATION_USD_INR_RATE','100');monkeypatch.setenv('APPLICATION_USD_INR_RATE_DATE',datetime.now(timezone.utc).date().isoformat());monkeypatch.setenv('APPLICATION_USD_INR_RATE_SOURCE','https://example.test/offline-fx-fixture')
    class OfflineClaude(DestinationAwareOfflineProvider):
        generation_authorized=True;provider_id='anthropic';model='claude-sonnet-5';execution_policy_version='offline-claude-test';attempt_observer=None;tokens=100
        def count_tokens(self,request):return {'input_tokens':self.tokens}
        def generation_fingerprint_settings(self):return {'offline_fixture':True}
        def build_messages_body(self,request):return {'system':request.system_prompt,'user':request.user_prompt,'schema':getattr(request,'response_schema',None)}
    initial=OfflineClaude();expensive=OfflineClaude();expensive.tokens=50000
    templates=TemplateService(registry);preflight=PreflightService(templates)
    jobs=JobService(jobs_root=root/'rewrite_jobs',template_service=templates,preflight_service=preflight,provider_factory=lambda:initial,provider_name='anthropic',run_inline=True)
    proposal=ProposalService(preflight_service=preflight,job_service=jobs).create(ProposalCreateRequest(template_id=ID,template_version=V,structured_facts=facts(1)),owner=actor)
    assert proposal.status.value=='HUMAN_REVIEW_REQUIRED'
    doc=root/'rewrite_jobs'/proposal.job_id/f'{ID}_{V}.docx';original_hash=digest_file(doc)
    review=ProposalHumanReviewService(job_service=jobs,template_service=templates,jobs_root=root/'rewrite_jobs',provider_factory=lambda:expensive)
    result=review.request_rewrite(proposal.job_id,'watch_narrative',instruction='Retain the exact supported facts and use concise wording.',reviewer=actor.email)
    row=result['slot']
    assert expensive.requests==[],'Review must not bypass the original job consent'
    assert row['disposition']=='REWRITE_FAILED'
    assert 'OVER_TARGET_AUTHORIZATION_REQUIRED' in row['last_error']
    assert digest_file(doc)==original_hash
    with sqlite3.connect(root/'rewrite_jobs'/proposal.job_id/'spend_budget.sqlite') as db:
        identity=json.loads(db.execute('select identity from spend_policy').fetchone()[0])
        assert identity['job_id']==proposal.job_id
        assert identity['authorize_above_target'] is False
        assert identity['policy']['model']=='claude-sonnet-5'
        assert db.execute('select count(*) from spend_reservations').fetchone()[0]==1
