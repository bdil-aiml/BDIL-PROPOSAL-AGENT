"""Explicitly authorized QA execution; dry-run unless --execute-live is present."""
from pathlib import Path
import json,hashlib,uuid,sys
from decimal import Decimal
from datetime import datetime,timezone
from dotenv import dotenv_values
from proposal_ai_agent.application.brief_input import process_brief_input
from proposal_ai_agent.application.contracts import BriefInput
from proposal_ai_agent.application.qa_workflow import run_isolated_draft_qa
from proposal_ai_agent.application.services.spend_budget import SpendPolicy,JobSpendLedger,SpendGuardedProvider
from proposal_ai_agent.application.live_testing_budget import budget_for_provider
from proposal_ai_agent.template_architecture.anthropic import AnthropicTextProvider
from proposal_ai_agent.template_architecture.provider_retry import ProviderRetryPolicy
ROOT=Path(__file__).resolve().parents[1]
SAMPLE=ROOT/'examples/pru_2_0_10_fictional_qa.json'
EXPECTED='0f1b2dc2ba457c489a776af89eb433dd5ae05aeed1e505128bed63898f18171d'
PACKAGE='b64ddd01c1075b7df2c32daf0a5405484aa13182371040c05fe8f26397f731c2'
assert hashlib.sha256(SAMPLE.read_bytes()).hexdigest()==EXPECTED
raw=SAMPLE.read_text(encoding='utf-8')
# Match the existing package-aware API boundary: ProjectFacts validates global
# facts, while only package-declared assembly roots survive alongside them.
from proposal_ai_agent.project_facts import ProjectFacts
from proposal_ai_agent.application.contract_form import accepted_extra_roots
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.certification_gates import input_shape_errors
package=TemplateRegistry(ROOT/'template_registry').load_isolated_draft('project_pru','2.0.10')
submitted=json.loads(raw);core=set(ProjectFacts.model_fields);assembly=accepted_extra_roots(package)
assert not (set(submitted)-core-assembly),'Undeclared input fields'
facts,mode,note=process_brief_input(BriefInput(structured_facts={k:v for k,v in submitted.items() if k in core}),exclude_unset=True)
facts.update({k:v for k,v in submitted.items() if k in assembly and k not in core})
assert not input_shape_errors(package,facts),'Invalid package assembly shape'
assert all('fictional' in str(v).lower() or 'CERTIFICATION_FIXTURE' in str(v) for k,v in facts.items() if k=='provenance')
resume_job=sys.argv[sys.argv.index('--resume-job')+1] if '--resume-job' in sys.argv else None
job_id=resume_job or uuid.uuid4().hex;live='--execute-live' in sys.argv
record=ROOT/'docs/final_completion'/('live_qa_attempt.json' if live else 'qa_dry_run.json')
key=dotenv_values(ROOT/'.env')['ANTHROPIC_API_KEY']
fx=json.loads((ROOT/'docs/final_completion/final_fx_evidence.json').read_text(encoding='utf-8-sig'))
assert 0 <= (datetime.now(timezone.utc).date()-datetime.fromisoformat(fx['date']).date()).days <= 7
calls=[]
if live:
 budget=budget_for_provider(key);assert float(budget.remaining_admissible_usd())>0,'No safe global budget admission'
 provider=AnthropicTextProvider(api_key=key,model='claude-sonnet-5',generation_authorized=True,retry_policy=ProviderRetryPolicy(max_attempts=1))
 policy=SpendPolicy(model=provider.model,input_usd_per_m='2',output_usd_per_m='10',max_cache_write_usd_per_m='4',inr_per_usd=fx['inr_per_usd'],fx_date=fx['date'],fx_source=fx['source'],price_source='https://platform.claude.com/docs/en/about-claude/pricing')
 ledger=JobSpendLedger(ROOT/'output/live_testing/jobs'/f'{job_id}.sqlite',job_id=job_id,policy=policy,authorize_above_target=False)
 if '--document-limit-inr' in sys.argv:
  limit=Decimal(sys.argv[sys.argv.index('--document-limit-inr')+1])
  ledger.authorize_document_limit(limit,authorization='User direct message 2026-10-23: keep 80 rs limit for per doc generation')
 recovered=None;recorded_request=None
 if resume_job:
  from proposal_ai_agent.template_architecture.provider_contracts import ProviderResponse
  from proposal_ai_agent.template_architecture.checkpoint import CheckpointStore
  import sqlite3
  folder=ROOT/'output/authorized_qa'/job_id
  events=[json.loads(x) for x in (folder/'checkpoints'/f'{job_id}.attempts.jsonl').read_text().splitlines()]
  event=next(x for x in events if x.get('stage')=='TRANSPORT_ATTEMPT' and x.get('raw_provider_response'))
  payload_hash=hashlib.sha256(json.dumps(event['provider_request_payload'],sort_keys=True).encode()).hexdigest()
  with sqlite3.connect(ROOT/'output/live_testing/budget.sqlite') as db:
   claim=db.execute("SELECT actual,request_id FROM claims WHERE payload_hash=? AND state='MEASURED'",(payload_hash,)).fetchone()
  assert claim and claim[1], 'Only a measured, hash-matched known response can be recovered'
  recovered=ProviderResponse.model_validate_json((folder/'recovered_provider_response.json').read_text())
  from proposal_ai_agent.template_architecture.provider_contracts import StructuredProviderRequest
  original_request=StructuredProviderRequest.model_validate(event['request']).model_copy(update={'max_provider_attempts':1})
  original_hash=hashlib.sha256(json.dumps({'body':provider.build_messages_body(original_request),'output_budget':original_request.visible_output_budget},sort_keys=True).encode()).hexdigest()
  ledger.reconcile_known_response(original_hash,actual_inr=Decimal(claim[0])/1000000*policy.inr_per_usd,provider_request_id=recovered.metrics['provider_request_id'])
  recorded_request=dict(event['request']);recorded_request['max_provider_attempts']=1
  recovered=recovered.model_copy(update={'metrics':{**recovered.metrics,'recovered_durable_response':True,'http_request_id':claim[1]}})
  store=CheckpointStore(folder/'checkpoints')
  if event['logical_call_id'] in store.unconfirmed_provider_calls(job_id):
   store.append_attempt_event(job_id,{'stage':'PROVIDER_RESPONSE','logical_call_id':event['logical_call_id'],'parsed_provider_response':recovered.model_dump(mode='json'),'reconciliation':'EXACT_DURABLE_MEASURED_RESPONSE_NO_RESEND'})
 class CapturingProvider(SpendGuardedProvider):
  def generate(self,request):
   request=request.model_copy(update={'max_provider_attempts':1})
   global recovered
   if recovered is not None:
    assert request.model_dump(mode='json')==recorded_request,'Recorded response may only match this same job and exact request'
    response=recovered;recovered=None
    calls.append({'slot':request.slot_id,'recovered_from_same_job':True,'new_paid_send':False,'input_tokens':response.input_tokens,'output_tokens':response.visible_output_tokens,'metrics':response.metrics})
    return response
   if resume_job:
    calls.append({'slot':request.slot_id,'new_paid_send':False,'blocked':'RESUME_BLOCKS_NEW_PROVIDER_SEND'})
    raise RuntimeError('RESUME_BLOCKS_NEW_PROVIDER_SEND')
   try:
    response=super().generate(request)
   except Exception as e:
    calls.append({'slot':request.slot_id,'exception_type':type(e).__name__,'reason':str(e)[:200]});raise
   calls.append({'slot':request.slot_id,'completion_status':response.completion_status.value,'input_tokens':response.input_tokens,'output_tokens':response.visible_output_tokens,'metrics':response.metrics})
   record.write_text(json.dumps({'job_id':job_id,'partial_calls':calls},indent=2,default=str),encoding='utf-8')
   return response
 provider=CapturingProvider(provider,ledger)
else:
 class DryProvider:
  provider_id='anthropic';model='claude-sonnet-5';execution_policy_version='QA_DRY_RUN_NO_NETWORK';attempt_observer=None
  def generation_fingerprint_settings(self):return {'mode':'QA_DRY_RUN_NO_NETWORK'}
  def generate(self,request):
   calls.append({'slot':request.slot_id,'prompt_sha256':hashlib.sha256((request.system_prompt+request.user_prompt).encode()).hexdigest(),'visible_output_budget':request.visible_output_budget})
   raise RuntimeError('QA_DRY_RUN_STOP_BEFORE_NETWORK')
 provider=DryProvider()
folder,result=run_isolated_draft_qa(root=ROOT,template_id='project_pru',version='2.0.10',package_hash=PACKAGE,facts=facts,provider=provider,job_id=job_id,resume=bool(resume_job))
report={'live_execution_requested':live,'job_id':job_id,'folder':str(folder),'sample_sha256':EXPECTED,'input_mode':mode,'credential_source':'explicit backend/.env; global environment unchanged','calls':calls,'result':result,'qa_release_hold':True}
if live:report.update(cumulative_exposure_usd=budget.exposure_usd(),remaining_admissible_usd=budget.remaining_admissible_usd())
record.write_text(json.dumps(report,indent=2,default=str),encoding='utf-8')
print(json.dumps({'live':live,'job_id':job_id,'status':result['status'],'calls_observed':len(calls),'folder':str(folder)},indent=2))
