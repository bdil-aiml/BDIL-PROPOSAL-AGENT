from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
import json, sqlite3
import pytest
from proposal_ai_agent.application.services.spend_budget import SpendPolicy,JobSpendLedger,SpendGuardedProvider,load_spend_policy,JobSpendAdmissionError
from proposal_ai_agent.application.contracts import ProposalCreateRequest
from proposal_ai_agent.template_architecture.provider_contracts import ProviderRequest,ProviderResponse,CompletionStatus
from proposal_ai_agent.template_architecture.models import ContentType

def policy(**changes):
    return SpendPolicy(**{'model':'claude-sonnet-5','input_usd_per_m':Decimal('2'),'output_usd_per_m':Decimal('10'),'max_cache_write_usd_per_m':Decimal('4'),'inr_per_usd':Decimal('100'),'fx_date':'2026-10-21','fx_source':'https://example.test/fx','price_source':'https://platform.claude.com/docs/en/about-claude/pricing',**changes})

class Provider:
    generation_authorized=True;provider_id='anthropic';model='claude-sonnet-5';execution_policy_version='test';attempt_observer=None
    def __init__(self,tokens=10000,fail=False):self.tokens=tokens;self.calls=0;self.fail=fail
    def generation_fingerprint_settings(self):return {'fixture':True}
    def count_tokens(self,request):return {'input_tokens':self.tokens}
    def build_messages_body(self,request):return {'model':self.model,'system':request.system_prompt,'user':request.user_prompt}
    def generate(self,request):
        self.calls+=1
        if self.fail:raise TimeoutError('ambiguous test send')
        return ProviderResponse(text='fictional result',completion_status=CompletionStatus.COMPLETE,stop_reason=CompletionStatus.COMPLETE,provider_attempts=1,provider='anthropic',model=self.model)

def request():return ProviderRequest(system_prompt='Fictional instructions',user_prompt='Fictional evidence',visible_output_budget=1000,content_type=ContentType.NARRATIVE,template_id='qa',template_version='1.0.0',slot_id='summary')

def test_unknown_usage_retains_retry_bound_across_reconstruction(tmp_path):
    p=Provider();ledger=JobSpendLedger(tmp_path/'budget.sqlite',job_id='one',policy=policy());guard=SpendGuardedProvider(p,ledger)
    assert guard.generate(request()).input_tokens is None
    assert p.calls==1
    ledger2=JobSpendLedger(tmp_path/'budget.sqlite',job_id='one',policy=policy())
    # 10k input at worst cache-write rate + 1k output, times 3 attempts = INR15.
    with ledger2.connect() as db:assert Decimal(db.execute('select reserved_inr from spend_reservations').fetchone()[0])==15

def test_over_target_requires_explicit_this_job_consent(tmp_path):
    p=Provider(tokens=50000);g=SpendGuardedProvider(p,JobSpendLedger(tmp_path/'a.sqlite',job_id='a',policy=policy()))
    with pytest.raises(JobSpendAdmissionError,match='OVER_TARGET_AUTHORIZATION_REQUIRED'):g.generate(request())
    assert p.calls==0
    p2=Provider(tokens=50000);g2=SpendGuardedProvider(p2,JobSpendLedger(tmp_path/'b.sqlite',job_id='b',policy=policy(),authorize_above_target=True))
    assert g2.generate(request()).completion_status is CompletionStatus.COMPLETE;assert p2.calls==1

def test_ambiguous_send_never_refunds_reservation(tmp_path):
    p=Provider(fail=True);g=SpendGuardedProvider(p,JobSpendLedger(tmp_path/'a.sqlite',job_id='a',policy=policy()))
    with pytest.raises(TimeoutError):g.generate(request())
    with g.ledger.connect() as db:assert db.execute('select count(*) from spend_reservations').fetchone()[0]==1

@pytest.mark.parametrize('tokens',[None,True,-1,200001])
def test_unknown_or_out_of_tier_estimate_blocks_before_generation(tmp_path,tokens):
    p=Provider(tokens);g=SpendGuardedProvider(p,JobSpendLedger(tmp_path/'a.sqlite',job_id='a',policy=policy(),authorize_above_target=True))
    with pytest.raises(JobSpendAdmissionError,match='SPEND_ESTIMATE_UNAVAILABLE'):g.generate(request())
    assert p.calls==0

def test_concurrent_reservations_do_not_overshoot_without_consent(tmp_path):
    path=tmp_path/'a.sqlite';ledgers=[JobSpendLedger(path,job_id='a',policy=policy()) for _ in range(2)]
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda ledger:ledger.reserve('request-hash',Decimal(30)),ledgers))
    assert sum(x[0] for x in results)==1
    with ledgers[0].connect() as db:assert db.execute('select count(*) from spend_reservations').fetchone()[0]==1

def test_policy_consent_and_job_identity_cannot_change_on_reconstruction(tmp_path):
    path=tmp_path/'a.sqlite';JobSpendLedger(path,job_id='a',policy=policy())
    for changes in [{'job_id':'b'},{'authorize_above_target':True},{'policy':policy(inr_per_usd=101)}]:
        args={'job_id':'a','policy':policy(),**changes}
        with pytest.raises(ValueError,match='identity mismatch'):JobSpendLedger(path,**args)

def test_authorization_is_strict_and_not_implicit():
    assert ProposalCreateRequest(template_id='qa',template_version='1.0.0').authorize_above_target is False
    with pytest.raises(ValueError):ProposalCreateRequest(template_id='qa',template_version='1.0.0',authorize_above_target='yes')

def test_fx_must_be_sourced_current_and_pricing_model_specific(monkeypatch):
    monkeypatch.setenv('APPLICATION_USD_INR_RATE','94.47');monkeypatch.setenv('APPLICATION_USD_INR_RATE_DATE','2026-10-21');monkeypatch.setenv('APPLICATION_USD_INR_RATE_SOURCE','https://www.ecb.europa.eu/')
    assert load_spend_policy('claude-sonnet-5',today=date(2026,10,22)).inr_per_usd==Decimal('94.47')
    with pytest.raises(ValueError):load_spend_policy('other-model',today=date(2026,10,22))
    with pytest.raises(ValueError):load_spend_policy('claude-sonnet-5',today=date(2026,11,22))
    monkeypatch.setenv('APPLICATION_USD_INR_RATE','NaN')
    with pytest.raises(ValueError):load_spend_policy('claude-sonnet-5',today=date(2026,10,22))

def test_attempt_observer_reaches_real_delegate(tmp_path):
    p=Provider();g=SpendGuardedProvider(p,JobSpendLedger(tmp_path/'a.sqlite',job_id='a',policy=policy()))
    callback=lambda item:None;g.attempt_observer=callback;assert p.attempt_observer is callback


def test_existing_paid_authorization_gate_precedes_token_count_egress(tmp_path):
    p=Provider();p.generation_authorized=False
    def forbidden(request):raise AssertionError("token-count egress before authorization")
    p.count_tokens=forbidden
    g=SpendGuardedProvider(p,JobSpendLedger(tmp_path/'a.sqlite',job_id='a',policy=policy(),authorize_above_target=True))
    with pytest.raises(JobSpendAdmissionError,match='ANTHROPIC_GENERATION_NOT_AUTHORIZED'):g.generate(request())
    assert p.calls==0


def test_model_price_file_cannot_raise_the_advisory_target(tmp_path,monkeypatch):
    monkeypatch.setenv('APPLICATION_USD_INR_RATE','100');monkeypatch.setenv('APPLICATION_USD_INR_RATE_DATE','2026-10-21');monkeypatch.setenv('APPLICATION_USD_INR_RATE_SOURCE','https://example.test/fx')
    price=tmp_path/'prices.json';price.write_text(json.dumps({'claude-sonnet-5':{'input_usd_per_m':'2','output_usd_per_m':'10','max_cache_write_usd_per_m':'4','price_source':'https://example.test/prices','target_inr':'999'}}),encoding='utf-8')
    monkeypatch.setenv('APPLICATION_CLAUDE_PRICE_FILE',str(price))
    with pytest.raises(ValueError,match='cannot override'):load_spend_policy('claude-sonnet-5',today=date(2026,10,22))


@pytest.mark.parametrize('metadata',[{'provider':'offline'},{'provider':'anthropic','authorize_above_target':'false'}])
def test_job_identity_or_corrupt_consent_cannot_enable_paid_provider(tmp_path,metadata):
    from proposal_ai_agent.application.services.spend_budget import guard_job_provider
    p=Provider()
    with pytest.raises(JobSpendAdmissionError):guard_job_provider(p,job_dir=tmp_path,job_id='one',metadata=metadata)
    assert p.calls==0

def test_document_hard_cap_is_80_even_with_above_target_consent(tmp_path):
    ledger=JobSpendLedger(tmp_path/'hard.sqlite',job_id='hard',policy=policy(),authorize_above_target=True)
    assert ledger.reserve('a',Decimal('60'))[0]
    assert not ledger.reserve('b',Decimal('20.01'))[0]

def test_explicit_document_consent_preserves_history_and_caps_80(tmp_path):
    ledger=JobSpendLedger(tmp_path/'consent.sqlite',job_id='consent',policy=policy())
    assert ledger.reserve('a',Decimal('40'))[0]
    ledger.authorize_document_limit(Decimal('80'),authorization='User explicitly authorized INR80 for this document')
    assert ledger.reserve('b',Decimal('39'))[0]
    assert not ledger.reserve('c',Decimal('2'))[0]
    with pytest.raises(ValueError):ledger.authorize_document_limit(Decimal('81'),authorization='invalid cap')

def test_measured_reconciliation_preserves_original_reservation_and_unknowns(tmp_path):
    ledger=JobSpendLedger(tmp_path/'actual.sqlite',job_id='actual',policy=policy())
    assert ledger.reserve('measured',Decimal('20'))[0]
    assert ledger.reserve('unknown',Decimal('10'))[0]
    ledger.reconcile_known_response('measured',actual_inr=Decimal('4'),provider_request_id='msg-actual')
    ledger.reconcile_known_response('measured',actual_inr=Decimal('4'),provider_request_id='msg-actual')
    assert ledger.exposure_inr()==Decimal('14')
    with ledger.connect() as db:assert db.execute('select sum(cast(reserved_inr as real)) from spend_reservations').fetchone()[0]==30
    with pytest.raises(ValueError):ledger.reconcile_known_response('missing',actual_inr=Decimal('1'),provider_request_id='msg-other')

def test_concurrent_document_reservations_cannot_exceed_80(tmp_path):
    path=tmp_path/'concurrent80.sqlite'
    ledgers=[JobSpendLedger(path,job_id='one',policy=policy(),authorize_above_target=True) for _ in range(3)]
    with ThreadPoolExecutor(3) as pool:results=list(pool.map(lambda ledger:ledger.reserve('req',Decimal('40')),ledgers))
    assert sum(r[0] for r in results)==2
    assert ledgers[0].exposure_inr()==Decimal('80')
