"""Independent synthetic QA registry; automated mapping is never human production approval."""
from pathlib import Path
from zipfile import ZipFile
import json,hashlib
import pytest
from docx import Document
from docx.oxml import OxmlElement
from lxml import etree
from fastapi.testclient import TestClient
from tests.test_future_template_registration import app_env
from tests.test_destination_aware_released_download import _login
from tests.helpers.destination_aware_offline_provider import DestinationAwareOfflineProvider
from proposal_ai_agent.application.auth.users import Role,create_user
from proposal_ai_agent.application.services import template_admin_service as admin
from proposal_ai_agent.application.services import guided_review_service as guided
from proposal_ai_agent.application.services.template_service import TemplateService
from proposal_ai_agent.application.services.preflight_service import PreflightService
from proposal_ai_agent.application.services.proposal_service import ProposalService
from proposal_ai_agent.application.services.job_service import JobService
from proposal_ai_agent.application.contracts import ProposalCreateRequest
from proposal_ai_agent.template_architecture.models import TemplateReview
from proposal_ai_agent.template_architecture.registry import TemplateRegistry,digest_file
from proposal_ai_agent.template_architecture.generation_block_planner import GenerationBlockPlanStore
from proposal_ai_agent.template_architecture.checkpoint import CheckpointStore
from proposal_ai_agent.template_architecture.generation_job import CheckpointedGenerationJob
from proposal_ai_agent.template_architecture.runtime import TemplateRuntime
from proposal_ai_agent.template_architecture.validated_generation import ValidatedTemplateGenerationService

ID='independent_watch_report';V='0.1.0';NS={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
EVIDENCE='The harbour watch recorded calm water and clear visibility before the morning handover.'

def facts(n,annex=True):
 d={'project_name':'Harbour Watch','watch_cycle_evidence':EVIDENCE,'watches':[{'watch_id':f'W{i:02d}','mark':f'Mark{i:02d}'} for i in range(1,n+1)]}
 if annex:d['annex_note']='Morning handover annex.'
 return d

def field(paragraph,code):
 f=OxmlElement('w:fldSimple');f.set('{'+NS['w']+'}instr',code);paragraph._p.append(f)

@pytest.fixture
def independent(app_env,monkeypatch):
 actor=create_user(name='Synthetic QA reviewer',email='independent@example.test',password='test-pass-998',role=Role.ADMIN)
 doc=Document();doc.sections[0].header.paragraphs[0].text='QA report | {{ project_name }}'
 doc.sections[0].footer.paragraphs[0].text='Protected footer | ';field(doc.sections[0].footer.paragraphs[0],' PAGE ')
 doc.add_heading('Independent watch report',0);doc.add_paragraph('{{ project_name }}')
 doc.add_heading('Watch summary',1);doc.add_paragraph('{{ watch_narrative }}')
 doc.add_paragraph('{{ annex_note }}');field(doc.add_paragraph(),r' TOC \o "1-2" \h \z \u ')
 table=doc.add_table(rows=2,cols=2);table.style='Table Grid'
 table.cell(0,0).text='Watch';table.cell(0,1).text='Marker';table.cell(1,0).text='{{ watch_id }}';table.cell(1,1).text='Fast'
 table.cell(1,0).paragraphs[0].runs[0].bold=True
 table.rows[0]._tr.get_or_add_trPr().append(OxmlElement('w:tblHeader'))
 table.rows[1]._tr.get_or_add_trPr().append(OxmlElement('w:cantSplit'))
 doc.add_paragraph('Protected static certification line.');doc.add_paragraph('END')
 source=app_env/'independent.docx';doc.save(source);source_sha=digest_file(source)
 registry=TemplateRegistry(app_env/'registry');plans=GenerationBlockPlanStore(app_env/'plans')
 admin.upload_template(actor=actor,template_id=ID,version=V,display_name='Independent QA',filename=source.name,content=source.read_bytes(),registry=registry)
 guided.seed_guided_review_from_named_tokens(actor=actor,template_id=ID,version=V)
 for slot,required in [('project_name',True),('annex_note',False)]:guided.update_guided_slot(actor=actor,template_id=ID,version=V,slot_id=slot,required=required,confirm=True)
 guided.update_guided_slot(actor=actor,template_id=ID,version=V,slot_id='watch_narrative',required=True,confirm=True,value_owner='LLM_WORDING',content_type='narrative',required_facts='watch_cycle_evidence',semantic_role='watch_cycle',purpose='Summarize the selected watch evidence.')
 guided.attach_reviewed_repeat_row(actor=actor,template_id=ID,version=V,destination_id='watch_rows',table_index=0,table_label='Watch',prototype_row_index=1,collection_path='watches',cells=[{'cell_index':0,'token':'watch_id','item_path':'watch_id'},{'cell_index':1,'fixed_text':'Fast','item_path':'mark'}],empty_policy='REMOVE_REPEAT_ROWS',header_row_indexes=[0],max_items=12,confirm=True)
 # An explicit QA mapping JSON declares every v2 decision and target. No inferred targets.
 payload=guided._load_draft(ID,V).model_dump(mode='json')
 payload['contract_version']='2';payload['toc_human_update_required']=True;payload['generation_blocks']=[{'block_id':'WATCH_SUMMARY','destination_slot_ids':['watch_narrative']}]
 for s in payload['reviewed_slots']:
  narrative=s['slot_id']=='watch_narrative'
  s.update(classification='NARRATIVE' if narrative else 'DIRECT_FACT',render_shape='NARRATIVE_PARAGRAPHS' if narrative else 'SCALAR',review_required=True,delivery_required=True)
  if narrative:s.update(selector=None,generation_block_id='WATCH_SUMMARY',target_words=20,length={'min_words':1,'preferred_words':20,'max_words':80},paragraphs={'min':1,'preferred':1,'max':2})
  else:s.update(selector={'strategy':'EXACT','fact_paths':s['required_facts']},generation_block_id=None)
 payload['input_contract']={'kind':'object','properties':{'provenance':{'kind':'object','additional_properties':True},'project_name':{'kind':'string'},'annex_note':{'kind':'string'},'watch_cycle_evidence':{'kind':'string'},'watches':{'kind':'array','items':{'kind':'object','properties':{'watch_id':{'kind':'string'},'mark':{'kind':'string'}}}}}}
 review=TemplateReview.model_validate(payload);guided._write_draft(ID,V,review)
 assert guided.validate_guided_review(actor=actor,template_id=ID,version=V)['ok']
 guided.save_guided_review(actor=actor,template_id=ID,version=V)
 admin.compile_template(actor=actor,template_id=ID,version=V,registry_root=registry.root)
 assert not TemplateService(registry).list_approved()
 admin.approve_template(actor=actor,template_id=ID,version=V,registry_root=registry.root)
 package=registry.load(ID,V)
 assert not TemplateService(registry).list_approved()
 plan=plans.approve_candidate(package,actor='synthetic QA mapping fixture')
 admin.activate_template(actor=actor,template_id=ID,version=V,registry_root=registry.root)
 assert package.semantic_ir.contract_version=='2'
 section=next(s for s in package.semantic_ir.sections if s.slot_id=='watch_narrative')
 assert section.target_words==20
 assert len(package.slot('project_name').additional_binding_ids)==1
 assert digest_file(source)==source_sha
 return actor,registry,plans,package,plan,app_env

@pytest.mark.parametrize('n',[0,1,3,12])
def test_independent_real_engine_repeat_rows(independent,n):
 actor,registry,plans,package,plan,root=independent
 runtime=TemplateRuntime(registry);provider=DestinationAwareOfflineProvider()
 job=CheckpointedGenerationJob(runtime,provider,checkpoint_store=CheckpointStore(root/'checkpoints'),generation_service=ValidatedTemplateGenerationService(runtime,provider,enable_style_rag=False),execution_strategy='GENERATION_BLOCK',block_plan=plan.plan)
 output=root/f'rows_{n}.docx';before=digest_file(Path(package.package_directory)/'template.docx')
 result=job.run(template_id=ID,version=V,facts=facts(n,annex=n!=0),output_path=output,generation_id=f'case{n}',generation_mode='ARCHITECTURE_CERTIFICATION')
 assert result['published'] is True,result
 assert not result.get('release_eligible'),result
 assert len(provider.requests)==1
 envelope=json.loads(provider.requests[0].user_prompt)
 assert len(envelope['destinations'])==1
 assert EVIDENCE in envelope['destinations'][0]['narrative_contract']
 assert 'Mark01' not in envelope['destinations'][0]['narrative_contract']
 z=ZipFile(output);body=etree.fromstring(z.read('word/document.xml'));table=body.xpath('.//w:tbl',namespaces=NS)[0]
 rows=[[''.join(c.xpath('.//w:t/text()',namespaces=NS)) for c in row.findall('w:tc',NS)] for row in table.findall('w:tr',NS)]
 assert rows==[['Watch','Marker']]+[[f'W{i:02d}',f'Mark{i:02d}'] for i in range(1,n+1)]
 assert len(table.xpath('./w:tr[position()>1]/w:trPr/w:cantSplit',namespaces=NS))==n
 assert len(table.xpath('./w:tr[position()>1]/w:tc[1]//w:rPr/w:b',namespaces=NS))==n
 xml=z.read('word/document.xml');assert b'{{' not in xml
 assert b'Protected static certification line.' in xml and b'TOC' in xml
 assert ('Morning handover annex.' in xml.decode())==(n!=0)
 assert b'Harbour Watch' in z.read('word/header1.xml') and b'PAGE' in z.read('word/footer1.xml')
 assert digest_file(Path(package.package_directory)/'template.docx')==before

@pytest.mark.parametrize('bad',['overflow','missing','null','string','unknown','nested_unknown','known_global_null'])
def test_independent_invalid_input_before_provider(independent,bad):
 actor,registry,plans,package,plan,root=independent;calls=[]
 def forbidden():calls.append(1);raise AssertionError('provider must not be constructed')
 from proposal_ai_agent.application.services.exceptions import ApplicationException
 templates=TemplateService(registry);preflight=PreflightService(templates);jobs=JobService(jobs_root=root/'jobs',template_service=templates,preflight_service=preflight,provider_factory=forbidden,run_inline=True)
 data=facts(13 if bad=='overflow' else 1)
 if bad=='missing':data.pop('watches')
 elif bad=='null':data['watches']=None
 elif bad=='string':data['watches']='invalid'
 elif bad=='unknown':data['undeclared']='invalid'
 elif bad=='nested_unknown':data['watches'][0]['undeclared']='invalid'
 elif bad=='known_global_null':data['endurance']=None
 with pytest.raises(ApplicationException):jobs.create(ProposalCreateRequest(template_id=ID,template_version=V,structured_facts=data,confirm_generate=True))
 assert calls==[]

def test_independent_authenticated_submission_executes_real_job(independent,monkeypatch):
 actor,registry,plans,package,plan,root=independent
 import proposal_ai_agent.application.services.job_service as jm
 monkeypatch.setattr(jm,'REGISTRY_ROOT',registry.root);monkeypatch.setattr(jm,'RUNTIME_PLANS_ROOT',plans.root)
 templates=TemplateService(registry);preflight=PreflightService(templates);providers=[]
 def factory():p=DestinationAwareOfflineProvider();providers.append(p);return p
 jobs=JobService(jobs_root=root/'http_jobs',template_service=templates,preflight_service=preflight,provider_factory=factory,run_inline=True,provider_name='offline')
 proposals=ProposalService(preflight_service=preflight,job_service=jobs)
 from proposal_ai_agent.api.app import create_app
 from proposal_ai_agent.api.deps import get_job_service,get_proposal_service,get_template_service,get_preflight_service
 app=create_app()
 for dep,value in [(get_job_service,jobs),(get_proposal_service,proposals),(get_template_service,templates),(get_preflight_service,preflight)]:app.dependency_overrides[dep]=lambda value=value:value
 with TestClient(app) as client:
  token=_login(client,actor.email)
  for data in [facts(13),{**facts(1),'watches':None},{**facts(1),'endurance':None}]:
   response=client.post('/api/proposals',json={'template_id':ID,'template_version':V,'structured_facts':data,'confirm_generate':True},headers={'X-CSRF-Token':token})
   assert response.status_code==400,response.text
   assert response.json()['code']=='INPUT_INCOMPLETE'
   assert providers==[]
  response=client.post('/api/proposals',json={'template_id':ID,'template_version':V,'structured_facts':facts(3),'confirm_generate':True},headers={'X-CSRF-Token':token})
  assert response.status_code==200,(response.text,preflight.analyze(ProposalCreateRequest(template_id=ID,template_version=V,structured_facts=facts(3))).model_dump(mode='json'))
  job=jobs.get(response.json()['job_id']);assert job.status.value=='HUMAN_REVIEW_REQUIRED',job
  assert len(providers)==1 and len(providers[0].requests)==1
  result=json.loads((root/'http_jobs'/job.job_id/'engine_result.json').read_text())
  assert result['published'] is True and result['docx_acceptance']['accepted'] is True,result
  state_path=root/'http_jobs'/job.job_id/'human_review_state.json'
  assert state_path.is_file(),'Human review must initialize using the same registry as generation'
  state=json.loads(state_path.read_text())
  assert state['slots']['watch_narrative']['disposition']=='PENDING'
  assert state['slots']['watch_narrative']['content_hash']
