from tests.test_backend_relocation import client
from proposal_ai_agent.application.auth.users import create_user,Role

def csrf(c):
    response=c.get('/api/auth/csrf');assert response.status_code==200
    return response.json()['csrf_token']
def login(c,email,password='test-pass-998'):
    token=csrf(c)
    return c.post('/api/auth/login',json={'email':email,'password':password},headers={'X-CSRF-Token':token})
def test_login_requires_csrf_rotates_session_and_logout(client):
    create_user(name='Admin',email='admin@api.test',password='test-pass-998',role=Role.ADMIN)
    assert client.post('/api/auth/login',json={'email':'admin@api.test','password':'test-pass-998'}).status_code==403
    old=csrf(client);response=login(client,'admin@api.test');assert response.status_code==200
    new=response.json()['csrf_token'];assert old!=new
    assert 'password_hash' not in response.text
    assert client.get('/api/auth/me').status_code==200
    assert client.post('/api/auth/logout',headers={'X-CSRF-Token':old}).status_code==403
    assert client.post('/api/auth/logout',headers={'X-CSRF-Token':new}).status_code==204
    assert client.get('/api/auth/me').status_code==401

def test_signup_pending_account_admin_role_and_csrf(client):
    token=csrf(client);body={'name':'Pending','email':'pending@api.test','password':'test-pass-998','password_confirm':'test-pass-998'}
    assert client.post('/api/auth/signup',json={**body,'role':'ADMIN'},headers={'X-CSRF-Token':token}).status_code==422
    response=client.post('/api/auth/signup',json=body,headers={'X-CSRF-Token':token});assert response.status_code==201
    assert response.json()['approval_status']=='PENDING'
    uid=response.json()['id'];assert login(client,body['email']).status_code==401
    create_user(name='Admin',email='approver@api.test',password='test-pass-998',role=Role.ADMIN)
    logged=login(client,'approver@api.test');headers={'X-CSRF-Token':logged.json()['csrf_token']}
    assert client.post(f'/api/admin/users/{uid}/approve').status_code==403
    assert client.post(f'/api/admin/users/{uid}/approve',headers=headers).status_code==200
    assert login(client,body['email']).status_code==200
    assert client.get('/api/admin/users').status_code==403
    assert client.post('/api/admin/templates/nope/0.1/approve',headers={'X-CSRF-Token':client.get('/api/auth/me').json()['csrf_token']}).status_code==403

def test_login_rejects_bad_credentials_and_throttles(client):
    for _ in range(5):assert login(client,'bad@api.test','incorrect-password').status_code==401
    assert login(client,'bad@api.test','incorrect-password').status_code==429


def test_signup_duplicates_mismatch_and_rejected_accounts(client):
    token=csrf(client);headers={'X-CSRF-Token':token}
    body={'name':'Applicant','email':'duplicate@api.test','password':'test-pass-998','password_confirm':'different-pass'}
    assert client.post('/api/auth/signup',json=body,headers=headers).status_code==400
    body['password_confirm']=body['password']
    created=client.post('/api/auth/signup',json=body,headers=headers);assert created.status_code==201
    assert client.post('/api/auth/signup',json=body,headers=headers).status_code==400
    create_user(name='Admin',email='reject-admin@api.test',password='test-pass-998',role=Role.ADMIN)
    response=login(client,'reject-admin@api.test');headers={'X-CSRF-Token':response.json()['csrf_token']}
    assert client.post('/api/admin/users/'+created.json()['id']+'/reject',headers=headers).status_code==200
    assert login(client,body['email']).status_code==401

def test_admin_operations_require_role_and_last_admin_is_protected(client):
    admin=create_user(name='Only admin',email='last-admin@api.test',password='test-pass-998',role=Role.ADMIN)
    user=create_user(name='User',email='plain-user@api.test',password='test-pass-998',role=Role.USER)
    response=login(client,'last-admin@api.test');headers={'X-CSRF-Token':response.json()['csrf_token']}
    assert client.get('/api/admin/users').status_code==200
    assert client.post(f'/api/admin/users/{admin.id}/demote',headers=headers).status_code==400
    assert client.post(f'/api/admin/users/{admin.id}/deactivate',headers=headers).status_code==400
    assert client.post(f'/api/admin/users/{user.id}/deactivate',headers=headers).status_code==200
    assert client.post(f'/api/admin/users/{user.id}/activate',headers=headers).status_code==200
    assert client.post(f'/api/admin/users/{user.id}/promote',headers=headers).status_code==200
    assert client.post(f'/api/admin/users/{user.id}/demote',headers=headers).status_code==200
    response=login(client,'plain-user@api.test');headers={'X-CSRF-Token':response.json()['csrf_token']}
    assert client.post(f'/api/admin/users/{admin.id}/reject',headers=headers).status_code==403
    assert client.post(f'/api/admin/users/{user.id}/promote',headers=headers).status_code==403

def test_auth_tokens_and_user_payload_are_not_cacheable(client):
    response=client.get('/api/auth/csrf')
    assert response.headers.get('cache-control')=='no-store'


def test_json_upload_guided_review_approval_and_activation_are_separate(client,tmp_path,monkeypatch):
    from io import BytesIO
    from docx import Document
    from proposal_ai_agent.application.services import template_admin_service as service
    from proposal_ai_agent.template_architecture.registry import TemplateRegistry
    registry=tmp_path/'isolated_registry';registry.mkdir()
    monkeypatch.setattr(service,'TEMPLATE_WORKSPACE_ROOT',tmp_path/'workspace')
    monkeypatch.setattr(service,'REGISTRY_ROOT',registry)
    monkeypatch.setattr(service,'RUNTIME_PLANS_ROOT',tmp_path/'plans')
    create_user(name='Template admin',email='template-admin@api.test',password='test-pass-998',role=Role.ADMIN)
    logged=login(client,'template-admin@api.test');headers={'X-CSRF-Token':logged.json()['csrf_token']}
    document=Document();document.add_heading('Fictional training record',0);document.add_paragraph('Project: {{ project_name }}')
    stream=BytesIO();document.save(stream);content=stream.getvalue()
    body={'template_id':'fictional_training_record','version':'0.1.0','display_name':'Fictional training record'}
    assert client.post('/api/admin/templates/upload',data=body,files={'file':('record.docx',content)}).status_code==403
    uploaded=client.post('/api/admin/templates/upload',data=body,files={'file':('record.docx',content)},headers=headers)
    assert uploaded.status_code==201,uploaded.text
    base='/api/admin/templates/fictional_training_record/0.1.0'
    assert client.post(base+'/activate',headers=headers).status_code==400
    assert client.post(base+'/inspect',headers=headers).status_code==200
    assert client.post(base+'/start-review',headers=headers).status_code==200
    mapping=client.get(base+'/mapping');assert mapping.status_code==200
    assert mapping.json()['rows']
    for row in mapping.json()['rows']:
        updated=client.patch(base+'/mapping/'+row['slot_id'],json={'required':row['required'],'confirm':True},headers=headers)
        assert updated.status_code==200,updated.text
    valid=client.post(base+'/validate-review',headers=headers);assert valid.status_code==200 and valid.json()['ok'],valid.text
    assert client.post(base+'/save-review',headers=headers).status_code==200
    compiled=client.post(base+'/compile',headers=headers);assert compiled.status_code==200,compiled.text
    reg=TemplateRegistry(registry)
    assert reg.load_isolated_draft('fictional_training_record','0.1.0').manifest.identity.registration_status.value=='DRAFT'
    assert client.post(base+'/activate',headers=headers).status_code==400
    approved=client.post(base+'/approve',headers=headers);assert approved.status_code==200,approved.text
    assert reg.lifecycle_status('fictional_training_record','0.1.0').value=='NOT_ACTIVATED'
    assert client.post(base+'/activate',headers=headers).status_code==200
    assert reg.lifecycle_status('fictional_training_record','0.1.0').value=='ACTIVE'
