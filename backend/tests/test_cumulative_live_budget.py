import pytest
from concurrent.futures import ThreadPoolExecutor
from proposal_ai_agent.application.live_testing_budget import LiveTestingBudget,BudgetBlocked

def budget(tmp_path,balance='10'):
    return LiveTestingBudget.create(tmp_path/'budget.db',balance_usd=balance,key_fingerprint='test-key',source='provider-console-test',verified_at=None)

def test_cap_reconciliation_and_persistence(tmp_path):
    b=budget(tmp_path);claim=b.reserve('6','payload-a')
    b.finish(claim,actual_usd='2',request_id='req-1')
    b=LiveTestingBudget(tmp_path/'budget.db','test-key')
    claim=b.reserve('6','payload-b');b.finish(claim,actual_usd='6',request_id='req-2')
    assert b.exposure_usd()=='8.000000'
    with pytest.raises(BudgetBlocked):b.reserve('0.01','payload-c')

def test_protected_reserve_independent_of_eight_dollar_cap(tmp_path):
    b=budget(tmp_path,'3')
    with pytest.raises(BudgetBlocked):b.reserve('1.01','payload')
    assert b.reserve('1','payload')

def test_ambiguous_or_missing_usage_never_refunds_or_resends(tmp_path):
    b=budget(tmp_path);claim=b.reserve('1','payload')
    b.finish(claim,actual_usd=None,request_id='req-unknown')
    assert b.exposure_usd()=='1.000000'
    with pytest.raises(BudgetBlocked):b.reserve('0.1','other-job')

def test_atomic_concurrent_admission(tmp_path):
    b=budget(tmp_path)
    def reserve(_):
        try:b.reserve('5','same-payload');return True
        except BudgetBlocked:return False
    with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(reserve,range(4)))
    assert sum(results)==1
    assert b.exposure_usd()=='5.000000'

def test_key_binding_and_no_reinitialize(tmp_path):
    b=budget(tmp_path)
    with pytest.raises(BudgetBlocked):LiveTestingBudget(tmp_path/'budget.db','other-key').reserve('1','payload')
    with pytest.raises(BudgetBlocked):budget(tmp_path)

def test_invalid_amounts_rejected(tmp_path):
    b=budget(tmp_path)
    for amount in ['NaN','Infinity','-1','0']:
        with pytest.raises(BudgetBlocked):b.reserve(amount,'payload')


def test_late_reconciliation_allowed_but_stale_balance_blocks_new_admission(tmp_path):
    import sqlite3,time
    b=budget(tmp_path);claim=b.reserve('1','payload')
    with sqlite3.connect(tmp_path/'budget.db') as db:db.execute('UPDATE policy SET verified=?',(time.time()-4000,))
    b.finish(claim,actual_usd='0.01',request_id='late-request')
    assert b.exposure_usd()=='0.010000'
    with pytest.raises(BudgetBlocked):b.reserve('1','new')

def test_paid_transport_timeout_is_durable_and_never_automatically_resent(tmp_path,monkeypatch):
    from decimal import Decimal
    from proposal_ai_agent.application import live_testing_budget as billing
    from proposal_ai_agent.template_architecture import anthropic
    from proposal_ai_agent.template_architecture.provider_contracts import ProviderRequest
    from proposal_ai_agent.template_architecture.models import ContentType
    b=budget(tmp_path);sends=[]
    monkeypatch.setattr(billing,'budget_for_provider',lambda key:b)
    def fail(*args,**kwargs):sends.append(1);raise TimeoutError('Ambiguous synthetic send')
    monkeypatch.setattr(anthropic,'urlopen',fail)
    provider=anthropic.AnthropicTextProvider(api_key='offline',generation_authorized=True,sleeper=lambda _:None)
    request=ProviderRequest(system_prompt='Fictional test',user_prompt='Fictional evidence',visible_output_budget=100,content_type=ContentType.NARRATIVE,template_id='qa',template_version='1.0.0',slot_id='body')
    response=provider.generate(request)
    assert response.provider_attempts==1 and len(sends)==1
    assert b.exposure_usd()=='0.100000'
    with pytest.raises(BudgetBlocked):provider.generate(request)
    assert len(sends)==1

def test_transport_reconciles_complete_provider_usage_and_request_id(tmp_path,monkeypatch):
    import json
    from proposal_ai_agent.application import live_testing_budget as billing
    from proposal_ai_agent.template_architecture import anthropic
    from proposal_ai_agent.template_architecture.provider_contracts import ProviderRequest
    from proposal_ai_agent.template_architecture.models import ContentType
    b=budget(tmp_path);monkeypatch.setattr(billing,'budget_for_provider',lambda key:b)
    class Reply:
        headers={'request-id':'req-measured'}
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def read(self,size):return json.dumps({'id':'msg-measured','stop_reason':'end_turn','content':[{'type':'text','text':'Fictional result'}],'usage':{'input_tokens':10,'output_tokens':20,'cache_creation_input_tokens':0,'cache_read_input_tokens':0}}).encode()
    monkeypatch.setattr(anthropic,'urlopen',lambda *a,**k:Reply())
    provider=anthropic.AnthropicTextProvider(api_key='offline',generation_authorized=True,sleeper=lambda _:None)
    request=ProviderRequest(system_prompt='Fictional test',user_prompt='Fictional evidence',visible_output_budget=100,content_type=ContentType.NARRATIVE,template_id='qa',template_version='1.0.0',slot_id='body')
    response=provider.generate(request)
    assert response.text=='Fictional result'
    assert b.exposure_usd()=='0.000220'

def test_balance_refresh_preserves_cumulative_claims(tmp_path):
    b=budget(tmp_path)
    claim=b.reserve('2','one');b.finish(claim,actual_usd='2',request_id='req-refresh')
    b.refresh_balance(balance_usd='5',source='https://platform.claude.com/settings/billing',verified_at=__import__('time').time())
    assert b.exposure_usd()=='2.000000'
    assert b.remaining_admissible_usd()=='3.000000'
    with pytest.raises(BudgetBlocked):b.reserve('3.01','too-high')

def test_refresh_never_releases_unknown_send(tmp_path):
    b=budget(tmp_path);claim=b.reserve('1','unknown');b.finish(claim,actual_usd=None)
    b.refresh_balance(balance_usd='20',source='https://platform.claude.com/settings/billing',verified_at=__import__('time').time())
    assert b.remaining_admissible_usd()=='0.000000'
    with pytest.raises(BudgetBlocked):b.reserve('.01','another')
