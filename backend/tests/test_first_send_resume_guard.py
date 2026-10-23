import pytest
from tests.test_future_template_full_acceptance import app_env,independent,facts,ID,V
from tests.helpers.destination_aware_offline_provider import DestinationAwareOfflineProvider
from proposal_ai_agent.template_architecture.runtime import TemplateRuntime
from proposal_ai_agent.template_architecture.generation_job import CheckpointedGenerationJob
from proposal_ai_agent.template_architecture.checkpoint import CheckpointStore
from proposal_ai_agent.template_architecture.validated_generation import ValidatedTemplateGenerationService

def test_interrupted_first_provider_send_is_not_redriven_on_resume(independent):
    actor,registry,plans,package,plan,root=independent
    sends=[]
    class InterruptedProvider(DestinationAwareOfflineProvider):
        interrupt=True
        def generate(self,request):
            sends.append(request.slot_id)
            if self.interrupt:raise KeyboardInterrupt('simulated process loss after durable reservation')
            return super().generate(request)
    store=CheckpointStore(root/'interrupted_cp');output=root/'interrupted.docx'
    def engine(provider):
        runtime=TemplateRuntime(registry)
        return CheckpointedGenerationJob(runtime,provider,checkpoint_store=store,generation_service=ValidatedTemplateGenerationService(runtime,provider,enable_style_rag=False),execution_strategy='GENERATION_BLOCK',block_plan=plan.plan)
    with pytest.raises(KeyboardInterrupt):engine(InterruptedProvider()).run(template_id=ID,version=V,facts=facts(1),output_path=output,generation_id='interrupted',generation_mode='ARCHITECTURE_CERTIFICATION')
    assert len(sends)==1 and not output.exists()
    provider=InterruptedProvider();provider.interrupt=False
    result=engine(provider).run(template_id=ID,version=V,facts=facts(1),output_path=output,generation_id='interrupted',resume=True,generation_mode='ARCHITECTURE_CERTIFICATION')
    assert result['status']=='PROVIDER_SEND_UNCONFIRMED'
    assert result['published'] is False
    assert result['human_reconciliation_required'] is True
    assert len(sends)==1
    assert not output.exists()


def test_confirmed_failure_response_does_not_become_ambiguous(tmp_path):
    from proposal_ai_agent.template_architecture.provider_contracts import ProviderResponse
    store=CheckpointStore(tmp_path)
    store.append_attempt_event('job',{'stage':'PROVIDER_BUDGET','logical_call_id':'one','budget_decision':{'action':'ALLOW'}})
    assert store.unconfirmed_provider_calls('job') == ('one',)
    response=ProviderResponse(text='',completion_status='PROVIDER_FAILURE',stop_reason='PROVIDER_FAILURE',provider_attempts=1,provider='anthropic',model='claude-sonnet-5',provider_failure={'category':'TIMEOUT','code':'TIMEOUT','retryable':True,'attempts':1})
    store.append_attempt_event('job',{'stage':'PROVIDER_RESPONSE','logical_call_id':'one','parsed_provider_response':response.model_dump(mode='json')})
    assert store.unconfirmed_provider_calls('job') == ()


def test_malformed_response_does_not_settle_a_send_reservation(tmp_path):
    store=CheckpointStore(tmp_path)
    store.append_attempt_event('job',{'stage':'PROVIDER_BUDGET','logical_call_id':'one','budget_decision':{'action':'ALLOW'}})
    store.append_attempt_event('job',{'stage':'PROVIDER_RESPONSE','logical_call_id':'one','parsed_provider_response':{}})
    assert store.unconfirmed_provider_calls('job') == ('one',)


def test_corrupt_attempt_history_stops_resume_safely(tmp_path):
    from proposal_ai_agent.template_architecture.checkpoint import ResumeConfigurationMismatch
    store=CheckpointStore(tmp_path);store.attempt_trace_path_for('job').write_text('{truncated',encoding='utf-8')
    with pytest.raises(ResumeConfigurationMismatch,match='RESUME_ATTEMPT_HISTORY_UNREADABLE'):store.unconfirmed_provider_calls('job')
