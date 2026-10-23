"""Accounting review regressions using the existing isolated SQLite fixture."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
import pytest
from tests import test_recorded_accounting as recorded
from proposal_ai_agent.application.services.usage_service import _extract_calls_from_checkpoint as real_extract

@pytest.fixture
def ledger():
    case = recorded.Ledger()
    case.setUp()
    try:
        yield case
    finally:
        case.tearDown()

def test_late_ttl_breakdown_completes_price_without_token_change(ledger):
    original = ledger.calls[0].copy()
    partial = {k: v for k, v in original['provider_metrics'].items() if k != 'cache_creation'}
    ledger.calls = [{**original, 'provider_metrics': partial}]
    assert ledger.harvest() == 1
    assert ledger.db.execute('SELECT estimated_cost FROM usage_events').fetchone()[0] is None
    ledger.calls = [original]
    ledger.harvest()
    assert ledger.db.execute('SELECT estimated_cost FROM usage_events').fetchone()[0] == pytest.approx(.0419)

def test_legacy_cost_frozen_when_tokens_refined(ledger):
    ledger.harvest()
    ledger.db.execute("UPDATE usage_events SET estimated_cost=123.0, metadata_json='{}'")
    ledger.calls = [{**ledger.calls[0], 'output_tokens': 1001,
                     'provider_metrics': {**recorded.PAYLOAD, 'output_tokens': 1001, 'usage_finalized': True}}]
    ledger.harvest()
    assert ledger.db.execute('SELECT estimated_cost FROM usage_events').fetchone()[0] == 123.0

def test_job_summary_counts_same_response_once():
    from proposal_ai_agent.application.services import proposal_human_review_service as mod
    service = object.__new__(mod.ProposalHumanReviewService)
    service.jobs_root = Path('.')
    d = recorded.diag(m={**recorded.PAYLOAD, 'provider_request_id': 'req1'})
    service._checkpoint = lambda _: NS(slots={'a': NS(provider_diagnostics=[d]), 'b': NS(provider_diagnostics=[d])})
    with patch.object(mod, 'harvest_job_usage', return_value=1), patch.object(mod, 'owned_billable_request_ids', return_value={'req1'}):
        result = service.job_usage_summary('j')
    assert result['provider_calls'] == 1
    assert result['estimated_total_cost_usd'] == pytest.approx(.0419)

def test_measured_usage_independent_of_unknown_ttl_price():
    from proposal_ai_agent.application.provider_accounting import diagnostic_usage
    payload = {k: v for k, v in recorded.PAYLOAD.items() if k != 'cache_creation'}
    result = diagnostic_usage(recorded.diag(m=payload))
    assert result['total_processed_tokens'] == 17000
    assert result['estimated_total_cost_usd'] is None
    assert result['usage_state'] == 'MEASURED'

def test_response_checkpoint_extraction_ledger_roundtrip(ledger):
    from proposal_ai_agent.template_architecture.anthropic import AnthropicTextProvider
    from proposal_ai_agent.template_architecture.generation_job import _safe_provider_metrics
    from proposal_ai_agent.template_architecture.checkpoint import (
        CheckpointStore, GenerationCheckpoint, GenerationJobStatus,
        ProviderCallDiagnostics, ResumeFingerprint, SlotCheckpoint, SlotCheckpointStatus)
    from proposal_ai_agent.template_architecture.fingerprints import RegenerationMode, SlotFingerprintStatus, SlotValueOrigin
    from proposal_ai_agent.template_architecture.provider_contracts import CompletionStatus
    provider = AnthropicTextProvider(api_key='offline-test', generation_authorized=True)
    response = provider._parse_response(
        envelope={'id': 'msg_roundtrip', 'content': [{'type': 'text', 'text': 'test'}],
                  'stop_reason': 'end_turn', 'usage': recorded.PAYLOAD},
        attempts=1, duration=.1, visible_budget=100, execution_budget=100)
    diagnostic = ProviderCallDiagnostics(
        provider='anthropic', model='claude-sonnet-5', prompt_token_count=10000,
        candidate_token_count=1000, total_token_count=17000,
        completion_status=CompletionStatus.COMPLETE, provider_attempt_count=1,
        provider_metrics=_safe_provider_metrics(response.metrics))
    checkpoint = GenerationCheckpoint(
        generation_id='j', job_status=GenerationJobStatus.RUNNING,
        regeneration_mode=RegenerationMode.AUTO_CHANGED_SLOTS,
        fingerprint=ResumeFingerprint(template_id='future_synthetic', template_version='1.0.0',
            template_hash='a'*64, input_hash='b'*64, prompt_policy_version='v1',
            provider='anthropic', model='claude-sonnet-5'),
        slots={'a': SlotCheckpoint(slot_id='a', status=SlotCheckpointStatus.VALIDATED,
            origin=SlotValueOrigin.GENERATED, fingerprint_status=SlotFingerprintStatus.DIRTY,
            accepted_value='test', provider_diagnostics=(diagnostic,))})
    CheckpointStore(ledger.root / 'j' / 'checkpoints').save_atomic(checkpoint)
    with patch.object(ledger.u, '_extract_calls_from_checkpoint', real_extract):
        assert ledger.harvest() == 1
        assert ledger.harvest() == 0
    row = ledger.db.execute('SELECT * FROM usage_events').fetchone()
    assert row['provider_request_id'] == 'msg_roundtrip'
    assert row['estimated_cost'] == pytest.approx(.0419)
