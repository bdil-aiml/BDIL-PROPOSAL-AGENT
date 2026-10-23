"""Offline request-reservation probes; never an external provider send."""
import pytest
from proposal_ai_agent.template_architecture.provider_execution_chunking import destination_needs_block_provider_redrive as needs

@pytest.mark.parametrize('status',['PENDING','FAILED_CONTENT','FAILED_PROVIDER'])
@pytest.mark.parametrize('codes',[('WORD_COUNT_ABOVE_MAXIMUM',),('PROVIDER_FAILURE',)])
def test_unconfirmed_repair_reservation_never_auto_redrives(status,codes):
    assert needs(status_name=status,block_initial_received=True,
                 pending_block_output='retained original narrative',block_repair_started=True,
                 hard_fail_findings=codes,failure_codes=codes,content_repair_count=0) is False

@pytest.mark.parametrize('status',['FAILED_CONTENT','FAILED_PROVIDER'])
def test_confirmed_completed_failure_keeps_existing_explicit_resume_policy(status):
    assert needs(status_name=status,block_initial_received=True,
                 pending_block_output=None,block_repair_started=True,
                 hard_fail_findings=('WORD_COUNT_ABOVE_MAXIMUM',),
                 failure_codes=('WORD_COUNT_ABOVE_MAXIMUM',),content_repair_count=1) is True

def test_unreserved_first_pass_transport_failure_still_redrives():
    assert needs(status_name='FAILED_PROVIDER',block_initial_received=False,
                 pending_block_output=None,block_repair_started=False,
                 hard_fail_findings=('PROVIDER_FAILURE',),failure_codes=('PROVIDER_FAILURE',),
                 content_repair_count=0) is True
