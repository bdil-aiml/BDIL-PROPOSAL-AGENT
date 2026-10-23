"""Failure-injected approval boundaries in isolated synthetic QA registries."""
from contextlib import contextmanager
from pathlib import Path
import json
import pytest
from docx import Document
from tests.test_future_template_registration import app_env
from proposal_ai_agent.application.auth.users import Role,create_user
from proposal_ai_agent.application.services import template_admin_service as admin
from proposal_ai_agent.application.services.guided_review_service import seed_guided_review_from_named_tokens,update_guided_slot,save_guided_review
from proposal_ai_agent.template_architecture.compiler import TemplateCompiler
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.package_lifecycle import PackageLifecycleStore,LifecycleStatus,assert_active_for_new_job,record_lifecycle_status,retire_package
from proposal_ai_agent.application.services.template_service import TemplateService

ID='atomic_qa_report'; VERSION='0.1.0'
@pytest.fixture
def draft(app_env):
 actor=create_user(name='QA administrator',email='atomic@example.test',password='test-password-123',role=Role.ADMIN)
 doc=Document();doc.add_heading('Isolated QA report',level=1);doc.add_paragraph('{{ project_name }}')
 source=app_env/'atomic.docx';doc.save(source);registry=TemplateRegistry(app_env/'registry')
 admin.upload_template(actor=actor,display_name='Atomic QA',template_id=ID,version=VERSION,filename=source.name,content=source.read_bytes(),registry=registry)
 seed_guided_review_from_named_tokens(actor=actor,template_id=ID,version=VERSION)
 update_guided_slot(actor=actor,template_id=ID,version=VERSION,slot_id='project_name',required=True,confirm=True)
 save_guided_review(actor=actor,template_id=ID,version=VERSION)
 admin.compile_template(actor=actor,template_id=ID,version=VERSION,registry_root=registry.root)
 return actor,registry

def approve(draft):
 actor,registry=draft
 return admin.approve_template(actor=actor,template_id=ID,version=VERSION,registry_root=registry.root)

def status(registry):
 return json.loads((registry.root/ID/VERSION/'manifest.json').read_text())['identity']['registration_status']

def test_lifecycle_failure_leaves_draft_and_retry_is_safe(draft,monkeypatch):
 actor,registry=draft
 with monkeypatch.context() as m:
  m.setattr(PackageLifecycleStore,'append',lambda *a,**kw:(_ for _ in ()).throw(OSError('lifecycle unavailable')))
  with pytest.raises(Exception):approve(draft)
 assert status(registry)=='DRAFT'
 assert not TemplateService(registry).list_approved()
 approve(draft)
 assert status(registry)=='APPROVED'
 assert registry.lifecycle_status(ID,VERSION) is LifecycleStatus.NOT_ACTIVATED
 assert not TemplateService(registry).list_approved()

def test_manifest_failure_keeps_not_activated_and_reapproval_safe(draft,monkeypatch):
 import proposal_ai_agent.template_architecture.checkpoint as cp
 actor,registry=draft
 with monkeypatch.context() as m:
  original=cp.os.replace
  def fail_manifest(source,destination):
   if Path(destination).name=='manifest.json':raise OSError('manifest unavailable')
   return original(source,destination)
  m.setattr(cp.os,'replace',fail_manifest)
  with pytest.raises(Exception):approve(draft)
 assert status(registry)=='DRAFT'
 assert registry.lifecycle_status(ID,VERSION) is LifecycleStatus.NOT_ACTIVATED
 approve(draft)
 assert not TemplateService(registry).list_approved()
 assert len(PackageLifecycleStore(registry.root).history_for(ID,VERSION))==1

def test_failed_compiler_preconditions_do_not_write_lifecycle(draft):
 actor,registry=draft
 p=registry.root/ID/VERSION/'slots.json';p.write_bytes(p.read_bytes()+b' ')
 with pytest.raises(Exception):approve(draft)
 assert status(registry)=='DRAFT'
 assert not PackageLifecycleStore(registry.root).events_path.exists()

def test_database_failure_after_approval_is_reconcilable(draft,monkeypatch):
 actor,registry=draft
 @contextmanager
 def unavailable():raise OSError('admin database unavailable');yield
 with monkeypatch.context() as m:
  # Skip only validation's audit/database writes; its compiler preconditions still run.
  m.setattr(admin,'validate_template',lambda **kw:{'ok':True})
  m.setattr(admin,'record_audit_event',lambda **kw:None)
  m.setattr(admin,'transaction',unavailable)
  with pytest.raises(OSError):approve(draft)
 assert status(registry)=='APPROVED'
 assert registry.lifecycle_status(ID,VERSION) is LifecycleStatus.NOT_ACTIVATED
 assert not TemplateService(registry).list_approved()
 assert approve(draft).status=='APPROVED'

def test_active_reapproval_never_downgrades_and_retired_stays_blocked(draft):
 actor,registry=draft;approve(draft)
 admin.activate_template(actor=actor,template_id=ID,version=VERSION,registry_root=registry.root)
 before=(registry.root/ID/VERSION/'manifest.json').read_bytes()
 assert approve(draft).status=='ACTIVE'
 assert registry.lifecycle_status(ID,VERSION) is LifecycleStatus.ACTIVE
 assert (registry.root/ID/VERSION/'manifest.json').read_bytes()==before
 retire_package(registry,ID,VERSION,actor=actor.email,reason='isolated QA retirement')
 with pytest.raises(Exception):approve(draft)
 assert registry.lifecycle_status(ID,VERSION) is LifecycleStatus.RETIRED

def test_activation_database_failure_uses_lifecycle_authority_and_retry(draft,monkeypatch):
 actor,registry=draft;approve(draft)
 @contextmanager
 def unavailable():raise OSError('admin database unavailable');yield
 with monkeypatch.context() as m:
  m.setattr(admin,'transaction',unavailable)
  with pytest.raises(OSError):admin.activate_template(actor=actor,template_id=ID,version=VERSION,registry_root=registry.root)
 assert registry.lifecycle_status(ID,VERSION) is LifecycleStatus.ACTIVE
 assert admin.get_template_record(ID,VERSION).status=='APPROVED'
 assert TemplateService(registry).list_approved()
 assert admin.activate_template(actor=actor,template_id=ID,version=VERSION,registry_root=registry.root).status=='ACTIVE'
 assert len(PackageLifecycleStore(registry.root).history_for(ID,VERSION))==2

def test_legacy_approved_missing_lifecycle_remains_selectable(draft):
 actor,registry=draft
 # An exact isolated historical fixture: original compiler behavior produced APPROVED without lifecycle.
 from proposal_ai_agent.template_architecture.models import RegistrationStatus
 from proposal_ai_agent.template_architecture.registry import canonical_json,manifest_package_hash
 p=registry.root/ID/VERSION/'manifest.json';m=json.loads(p.read_text());m['identity']['registration_status']='APPROVED';m.pop('package_hash');m['package_hash']=manifest_package_hash(m);p.write_bytes(canonical_json(m))
 assert registry.load(ID,VERSION).manifest.identity.registration_status is RegistrationStatus.APPROVED
 assert registry.lifecycle_status(ID,VERSION) is LifecycleStatus.ACTIVE
 assert TemplateService(registry).list_approved()
