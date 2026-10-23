from pathlib import Path
import json
from dotenv import dotenv_values
from proposal_ai_agent.application.qa_workflow import _ReadOnlyDraftScope
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.runtime import TemplateRuntime,FactSelector
from proposal_ai_agent.template_architecture.generation_block_planner import plan_generation_blocks
from proposal_ai_agent.template_architecture.validated_generation import ValidatedTemplateGenerationService
from proposal_ai_agent.template_architecture.anthropic import AnthropicTextProvider
from proposal_ai_agent.application.services.spend_budget import SpendPolicy
r=Path.cwd();job='cbd176f698b64ea78d380db70a3a4699';real=TemplateRegistry(r/'template_registry');p=real.load_isolated_draft('project_pru','2.0.10');plan=plan_generation_blocks(p)
runtime=TemplateRuntime(_ReadOnlyDraftScope(real,('project_pru','2.0.10'),p.manifest.package_hash),fact_selector=FactSelector(application_metadata={'document_number':'QA-'+job,'issue':'QA-1','revision':'QA-0','date':'2026-10-23'}))
requests=[]
class Capture:
 provider_id='anthropic';model='claude-sonnet-5'
 def generate(self,request):requests.append(request);raise RuntimeError('CAPTURE_ONLY_NO_GENERATION')
service=ValidatedTemplateGenerationService(runtime,Capture(),enable_style_rag=False);facts=json.loads((r/'examples/pru_2_0_10_fictional_qa.json').read_text())
for b in plan.plan.blocks:
 try:list(service.generate_block('project_pru','2.0.10',b,facts,plan=plan.plan))
 except RuntimeError as e:assert str(e)=='CAPTURE_ONLY_NO_GENERATION'
key=dotenv_values(r/'.env')['ANTHROPIC_API_KEY'];provider=AnthropicTextProvider(api_key=key,generation_authorized=False)
fx=json.loads((r/'docs/final_completion/final_fx_evidence.json').read_text(encoding='utf-8-sig'))
policy=SpendPolicy(model=provider.model,input_usd_per_m='2',output_usd_per_m='10',max_cache_write_usd_per_m='4',inr_per_usd=fx['inr_per_usd'],fx_date=fx['date'],fx_source=fx['source'],price_source='https://platform.claude.com/docs/en/about-claude/pricing')
rows=[]
for request in requests:
 counted=provider.count_tokens(request)['input_tokens'];amount=policy.reserve_inr(counted,request.visible_output_budget,1)
 rows.append({'slot':request.slot_id,'input_tokens_counted':counted,'output_tokens_upper_bound':request.visible_output_budget,'one_attempt_reserved_inr':str(amount)})
total=sum(__import__('decimal').Decimal(x['one_attempt_reserved_inr']) for x in rows)
report={'job_id':job,'logical_candidate_blocks':len(plan.plan.blocks),'captured_first_chunks':len(requests),'conservative_initial_chunk_total_inr':str(total),'repair_and_additional_chunks_included':False,'inr45_above_target_consent_required':total>45,'paid_inference_calls_in_this_estimate':0,'rows':rows}
(r/'docs/final_completion/pru_live_budget_preflight.json').write_text(json.dumps(report,indent=2),encoding='utf-8');print(json.dumps({k:v for k,v in report.items() if k!='rows'},indent=2))
