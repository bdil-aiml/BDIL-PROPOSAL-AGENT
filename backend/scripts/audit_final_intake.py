"""Agent audit against unapproved labels; no human certification is created."""
from pathlib import Path
import json,hashlib,re
from proposal_ai_agent.application.brief_input import process_brief_input
from proposal_ai_agent.application.contracts import BriefInput
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.runtime import FactSelector,PromptEngine
from proposal_ai_agent.template_architecture.generation_block_planner import plan_generation_blocks

def flat(v,p=''):
    if isinstance(v,dict):
        return {k:val for a,b in v.items() for k,val in flat(b,p+'.'+a if p else a).items()}
    return {p:v}

def audit(root):
    data=root/'tests/fixtures/intake_evaluation/DRAFT_PROMPT_EXPECTED_FACTS.json'
    cases=json.loads(data.read_text(encoding='utf-8'));registry=TemplateRegistry(root/'template_registry');out=[]
    for c in cases:
        assert c['status']=='PENDING_HUMAN_REVIEW' and c['fictional_non_sensitive'] is True
        facts,mode,note=process_brief_input(BriefInput(project_brief=c['prompt']),exclude_unset=True)
        provenance=facts.get('provenance',{});span_errors=[]
        for path,raw in provenance.items():
            e=json.loads(raw)
            if c['prompt'][e['start']:e['end']]!=e['source_text']:span_errors.append(path)
        expected=flat(c['expected_facts']);actual=flat({k:v for k,v in facts.items() if k!='provenance'})
        diff=[{'path':k,'draft_expected':v,'actual':actual.get(k),'classification':'MISSING_MAPPING' if k not in actual else 'VALUE_OR_REPRESENTATION_DIFFERENCE'} for k,v in expected.items() if actual.get(k)!=v]
        draft_span_errors=[e['field'] for e in c['field_evidence'] if c['prompt'][e['source_start']:e['source_end']]!=e['source_text']]
        package=registry.load_isolated_draft(c['template_id'],c['template_version']);planner=plan_generation_blocks(package)
        selector=FactSelector();engine=PromptEngine();ready=[];missing=[]
        for slot in package.slot_contracts:
            selection=selector.select(slot,facts)
            if selection.missing:missing.append({'slot':slot.slot_id,'facts':list(selection.missing)});continue
            if not selection.selected:continue
            policy,system,user=engine.build(slot,selection.selected)
            ready.append({'slot':slot.slot_id,'policy':policy,'prompt_sha256':hashlib.sha256((system+'\n'+user).encode()).hexdigest(),'selected_keys':list(selection.selected)})
        out.append({'id':c['id'],'split':c['split'],'human_status':c['status'],'agent_reviewed':True,'mode':mode,'facts':facts,'source_span_errors':span_errors,'draft_label_span_errors':draft_span_errors,'draft_label_differences':diff,'declared_ambiguities_preserved_in_brief':c['ambiguities'],'missing_facts_not_synthesized':c['missing_facts'],'planner_status':planner.approval_status.value,'plan_hash':planner.plan_hash,'ready_prompts':ready,'blocked_missing_slots':missing,'advisory':note})
    report={'agent_reviewed_cases':len(out),'human_approved_cases':0,'human_pending_cases':len(out),'held_out_cases':sum(c['split']=='HELD_OUT' for c in out),'dataset_sha256':hashlib.sha256(data.read_bytes()).hexdigest(),'extractor_sha256':hashlib.sha256((root/'src/proposal_ai_agent/application/prose_intake.py').read_bytes()).hexdigest(),'semantic_accuracy_certified':False,'held_out_independence':'All cases inspected as requested; this is acceptance debugging, not an untouched held-out accuracy measurement','cases':out}
    assert len(out)==24 and report['held_out_cases']==6
    assert not any(c['source_span_errors'] for c in out)
    return report
if __name__=='__main__':
    root=Path(__file__).resolve().parents[1]
    report=audit(root);target=root/'docs/final_completion/final_intake_acceptance.json';target.write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='cases'},indent=2))
    for c in report['cases']:print(c['id'],'draft differences',len(c['draft_label_differences']),'ready prompts',len(c['ready_prompts']),'span errors',len(c['source_span_errors']))
