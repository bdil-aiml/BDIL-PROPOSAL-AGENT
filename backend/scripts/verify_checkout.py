import hashlib,importlib.metadata,json,os,socket,sys
from pathlib import Path
root=Path(__file__).resolve().parents[1];os.chdir(root)
os.environ['PROPOSAL_APP_ROOT']=str(root)
os.environ['PROPOSAL_APP_DB_PATH']=str(root/'output/smoke/app.db')
os.environ['APPLICATION_PROVIDER']='offline'
os.environ.pop('ANTHROPIC_GENERATION_AUTHORIZED',None)
os.environ.pop('GEMINI_GENERATION_AUTHORIZED',None)
real_connect=socket.socket.connect;real_create=socket.create_connection
def connect(sock,address,*args,**kwargs):
    if address[0] not in {'127.0.0.1','::1','localhost'}:raise AssertionError('External networking disabled')
    return real_connect(sock,address,*args,**kwargs)
def create(address,*args,**kwargs):
    if address[0] not in {'127.0.0.1','::1','localhost'}:raise AssertionError('External networking disabled')
    return real_create(address,*args,**kwargs)
socket.socket.connect=connect;socket.create_connection=create
import proposal_ai_agent
from proposal_ai_agent.api.app import app
from proposal_ai_agent.application.paths import ROOT,APPLICATION_JOBS_ROOT
from proposal_ai_agent.template_architecture.compiler import TemplateCompiler
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.anthropic import AnthropicTextProvider
from fastapi.testclient import TestClient
report={'python':sys.executable,'package_paths':list(proposal_ai_agent.__path__),'app_root':str(ROOT),'jobs_root':str(APPLICATION_JOBS_ROOT)}
assert all(Path(p).is_relative_to(root) for p in proposal_ai_agent.__path__)
assert ROOT==root
direct=json.loads(importlib.metadata.distribution('proposal-ai-agent').read_text('direct_url.json'))
assert direct['dir_info']['editable'] and direct['url'].endswith('/backend')
report['editable_install']=direct
with TestClient(app) as client:
    report['health_status']=client.get('/api/health').status_code
    report['removed_login_status']=client.get('/login',follow_redirects=False).status_code
    report['unauthenticated_proposals_status']=client.get('/api/proposals/'+'a'*32).status_code
    report['openapi_status']=client.get('/openapi.json',follow_redirects=False).status_code
    report['api_routes']=sorted(app.openapi()['paths'])
assert report['health_status']==200
assert report['removed_login_status']==401
assert report['unauthenticated_proposals_status']==401
registry=TemplateRegistry(root/'template_registry');packages=[]
for family,version in [('project_pru','2.0.10'),('technical_proposal','2.0.2'),('shipping_policy_central','2.0.2'),('shipping_policy_state','2.0.2')]:
    package=registry.load_isolated_draft(family,version)
    ir=TemplateCompiler().analyze(root/'template_registry'/family/version/'template.docx')
    packages.append({'template':family,'version':version,'status':package.manifest.identity.registration_status.value,'package_hash':package.manifest.package_hash,'analyzed_tables':len(ir.tables)})
report['packages']=packages
provider=AnthropicTextProvider(api_key='offline-placeholder',generation_authorized=False)
report['claude_configuration_only']={'model':provider.model,'generation_authorized':provider.generation_authorized}
report['paid_provider_calls']=0
report['registered_openapi_path_count']=len(app.openapi()['paths'])
report['registered_api_operation_count']=sum(method in {'get','post','put','delete','patch','head','options'} for methods in app.openapi()['paths'].values() for method in methods)
report['endpoints']=[method.upper()+' '+path for path,methods in app.openapi()['paths'].items() for method in methods if method in {'get','post','put','delete','patch','head','options'}]
(root/'docs/smoke.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
print(json.dumps(report,indent=2))
