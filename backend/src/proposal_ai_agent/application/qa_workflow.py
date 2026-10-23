"""Explicit isolated DRAFT architecture QA; never a production registry or route.

Uses the existing hash-verified admin/test loader. No manifest, lifecycle, plan
approval or application authority is modified. Every artifact has a release hold.
"""
from pathlib import Path
import json
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.runtime import TemplateRuntime,FactSelector
from proposal_ai_agent.template_architecture.generation_job import CheckpointedGenerationJob
from proposal_ai_agent.template_architecture.validated_generation import ValidatedTemplateGenerationService
from proposal_ai_agent.template_architecture.checkpoint import CheckpointStore
from proposal_ai_agent.template_architecture.generation_block_planner import plan_generation_blocks
from proposal_ai_agent.template_architecture.generation_blocks import ExecutionStrategy

class _ReadOnlyDraftScope:
    def __init__(self,registry,coordinate,package_hash):
        self.registry,self.coordinate,self.package_hash=registry,coordinate,package_hash
        self.root=registry.root
    def load(self,template_id,version):
        if (template_id,version)!=self.coordinate:raise ValueError('QA coordinate mismatch')
        p=self.registry.load_isolated_draft(template_id,version)
        if p.manifest.package_hash!=self.package_hash:raise ValueError('QA package hash mismatch')
        return p
    def assert_active_for_new_job(self,template_id,version,**kwargs):
        # This adapter admits only explicit isolated DRAFT certification. It is
        # never passed to application jobs or used to claim an ACTIVE lifecycle.
        self.load(template_id,version)


def run_isolated_draft_qa(*,root,template_id,version,package_hash,facts,provider,job_id,resume=False):
    root=Path(root).resolve()
    if len(job_id)!=32 or any(c not in '0123456789abcdef' for c in job_id):raise ValueError('Invalid QA job identity')
    folder=root/'output/authorized_qa'/job_id
    folder.mkdir(parents=True,exist_ok=resume)
    hold={'job_id':job_id,'qa_classification':'ARCHITECTURE_CERTIFICATION','qa_release_hold':True,'review_lifecycle':'human_review_v1','template_id':template_id,'template_version':version,'package_hash':package_hash,'production_approval':False}
    if resume:
        existing=json.loads((folder/'meta.json').read_text(encoding='utf-8'))
        if existing!=hold:raise ValueError('QA authority identity changed')
    else:
        (folder/'meta.json').write_text(json.dumps(hold,indent=2),encoding='utf-8')
    registry=_ReadOnlyDraftScope(TemplateRegistry(root/'template_registry'),(template_id,version),package_hash)
    package=registry.load(template_id,version)
    plan=plan_generation_blocks(package)
    (folder/'candidate_plan.json').write_text(plan.model_dump_json(indent=2),encoding='utf-8')
    runtime=TemplateRuntime(registry,fact_selector=FactSelector(application_metadata={'document_number':'QA-'+job_id,'issue':'QA-1','revision':'QA-0','date':'2026-10-23'}))
    class StopBeforePaidRepair(ValidatedTemplateGenerationService):
        def repair_block_destination(self,*args,**kwargs):
            raise RuntimeError("QA_STOP_LOCAL_FIX_REQUIRED_BEFORE_PAID_REPAIR")
    service=StopBeforePaidRepair(runtime,provider,enable_style_rag=False)
    job=CheckpointedGenerationJob(runtime,provider,generation_service=service,checkpoint_store=CheckpointStore(folder/'checkpoints'),architecture_certification=True,execution_strategy=ExecutionStrategy.GENERATION_BLOCK,block_plan=plan.plan)
    try:
        result=job.run(template_id=template_id,version=version,facts=facts,output_path=folder/'qa_document.docx',generation_id=job_id,resume=resume,generation_mode='ARCHITECTURE_CERTIFICATION')
    except Exception as error:
        result={'status':'QA_EXECUTION_BLOCKED','exception_type':type(error).__name__,'message':str(error)[:400]}
    result.update(qa_classification=hold['qa_classification'],qa_release_hold=True,delivery_ready=False,production_approved=False)
    (folder/'result.json').write_text(json.dumps(result,indent=2,default=str),encoding='utf-8')
    return folder,result
