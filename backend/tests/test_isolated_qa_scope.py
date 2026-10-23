from pathlib import Path
import pytest
from proposal_ai_agent.application.qa_workflow import _ReadOnlyDraftScope
from proposal_ai_agent.template_architecture.registry import TemplateRegistry,ImmutableTemplateError
from proposal_ai_agent.application.review_policy import final_download_allowed
ROOT=Path(__file__).resolve().parents[1]

def test_isolated_scope_keeps_production_loader_closed_and_exact_hash_bound():
    registry=TemplateRegistry(ROOT/'template_registry')
    package=registry.load_isolated_draft('project_pru','2.0.10')
    with pytest.raises(ImmutableTemplateError):registry.load('project_pru','2.0.10')
    scoped=_ReadOnlyDraftScope(registry,('project_pru','2.0.10'),package.manifest.package_hash)
    assert scoped.load('project_pru','2.0.10').manifest.identity.registration_status.value=='DRAFT'
    with pytest.raises(ValueError):scoped.load('technical_proposal','2.0.2')
    with pytest.raises(ValueError):_ReadOnlyDraftScope(registry,('project_pru','2.0.10'),'0'*64).load('project_pru','2.0.10')

def test_certification_artifact_cannot_be_released_by_status_change():
    for status in ('COMPLETED','HUMAN_REVIEW_REQUIRED','RELEASED'):
        assert not final_download_allowed(status,meta={'qa_classification':'ARCHITECTURE_CERTIFICATION','qa_release_hold':True,'review_lifecycle':'human_review_v1'})
