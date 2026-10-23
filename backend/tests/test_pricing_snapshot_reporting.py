from types import SimpleNamespace
import pytest
from proposal_ai_agent.application.provider_accounting import diagnostic_usage

# 10k uncached + 4k five-minute writes + 2k reads + 1k output: $0.0404 at legacy rates, double at this fixture's rates.
RATES={'input':4,'output':20,'cache_write_5m':5,'cache_write_1h':8,'cache_read':.4}
def diagnostic(model='claude-sonnet-5',snapshot_model=None,rates=None):
    return SimpleNamespace(provider='anthropic',model=model,prompt_token_count=10000,candidate_token_count=1000,total_token_count=None,provider_metrics={'cache_creation_input_tokens':4000,'cache_creation_5m_input_tokens':4000,'cache_creation_1h_input_tokens':0,'cache_read_input_tokens':2000,'pricing_snapshot':{'model':snapshot_model or model,'source':'https://example.test/approved-test-rate-card','rates_usd_per_m':RATES if rates is None else rates},'fx_snapshot':{'inr_per_usd':'100','date':'2026-10-21','source':'https://example.test/fx'}})

@pytest.mark.parametrize('model',['claude-sonnet-5','claude-future-test-model'])
def test_new_call_uses_its_model_bound_price_snapshot(model):
    result=diagnostic_usage(diagnostic(model))
    assert result['estimated_total_cost_usd']==pytest.approx(.0808)
    assert result['estimated_total_cost_inr']==pytest.approx(8.08)
    assert result['fx_date']=='2026-10-21'
    assert result['pricing_calculation_version'].startswith('anthropic_snapshot_v1:')

def test_wrong_model_snapshot_is_not_silently_priced_with_default_rates():
    result=diagnostic_usage(diagnostic(snapshot_model='other'))
    assert result['estimated_total_cost_usd'] is None
    assert result['pricing_status']=='MODEL_RATE_UNAVAILABLE'

@pytest.mark.parametrize('rates',[{}, {**RATES,'input':float('nan')},{**RATES,'cache_read':-1}])
def test_invalid_snapshot_is_unpriced_and_preserves_usage(rates):
    result=diagnostic_usage(diagnostic(rates=rates))
    assert result['estimated_total_cost_usd'] is None
    assert result['input_tokens']==10000

def test_legacy_call_without_snapshot_retains_repository_rate_card():
    item=diagnostic();item.provider_metrics.pop('pricing_snapshot');item.provider_metrics.pop('fx_snapshot')
    result=diagnostic_usage(item)
    assert result['estimated_total_cost_usd']==pytest.approx(.0404)
    assert result['pricing_calculation_version']=='anthropic_uncached_v2_repository_rates'


def test_closed_billing_snapshots_survive_checkpoint_sanitization():
    from proposal_ai_agent.template_architecture.generation_job import _safe_provider_metrics
    from proposal_ai_agent.template_architecture.checkpoint import validate_billing_snapshot
    safe=_safe_provider_metrics(diagnostic().provider_metrics)
    assert safe['pricing_snapshot']['model']=='claude-sonnet-5'
    assert safe['fx_snapshot']['inr_per_usd']==100
    for kind in ('pricing_snapshot','fx_snapshot'):assert validate_billing_snapshot(kind,safe[kind])==safe[kind]

@pytest.mark.parametrize('change',[{'api_key':'never-store-this'}, {'source':'https://example.test/?api_key=never-store-this'}, {'source':'https://user:password@example.test/'}])
def test_billing_metadata_does_not_open_a_secret_string_escape(change):
    from proposal_ai_agent.template_architecture.generation_job import _safe_provider_metrics
    from proposal_ai_agent.template_architecture.checkpoint import validate_billing_snapshot
    snapshot={**diagnostic().provider_metrics['pricing_snapshot'],**change}
    with pytest.raises(ValueError):validate_billing_snapshot('pricing_snapshot',snapshot)
    assert 'pricing_snapshot' not in _safe_provider_metrics({'pricing_snapshot':snapshot})


from tests.test_accounting_review_regressions import ledger

def test_existing_ledger_row_never_migrates_to_new_price_snapshot(ledger):
    ledger.harvest()
    before=ledger.db.execute('SELECT estimated_cost, metadata_json FROM usage_events').fetchone()
    original=ledger.calls[0]
    ledger.calls=[{**original,'output_tokens':1001,'provider_metrics':{**original['provider_metrics'],'output_tokens':1001,'usage_finalized':True,'pricing_snapshot':diagnostic().provider_metrics['pricing_snapshot'],'fx_snapshot':diagnostic().provider_metrics['fx_snapshot']}}]
    ledger.harvest()
    after=ledger.db.execute('SELECT estimated_cost, metadata_json FROM usage_events').fetchone()
    assert tuple(after)==tuple(before)

def test_new_snapshot_row_refines_only_with_same_snapshot(ledger):
    original=ledger.calls[0]
    metrics={**original['provider_metrics'],'pricing_snapshot':diagnostic().provider_metrics['pricing_snapshot'],'fx_snapshot':diagnostic().provider_metrics['fx_snapshot']}
    ledger.calls=[{**original,'provider_metrics':metrics}]
    assert ledger.harvest()==1
    assert ledger.db.execute('SELECT estimated_cost FROM usage_events').fetchone()[0]==pytest.approx(.0838)
    ledger.calls=[{**original,'output_tokens':1001,'provider_metrics':{**metrics,'output_tokens':1001,'usage_finalized':True}}]
    ledger.harvest()
    assert ledger.db.execute('SELECT estimated_cost FROM usage_events').fetchone()[0]==pytest.approx(.08382)
