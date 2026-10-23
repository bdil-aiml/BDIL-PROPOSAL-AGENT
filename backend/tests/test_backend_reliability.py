"""Offline regression cases for backend storage and bounded transport waits."""
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from proposal_ai_agent.application.contracts import ProposalCreateRequest
from proposal_ai_agent.application.services import job_service as jobs
from proposal_ai_agent.application.services.exceptions import ApplicationException
from proposal_ai_agent.template_architecture.provider_contracts import ProviderFailureCategory
from proposal_ai_agent.template_architecture.provider_retry import (
    ProviderRetryPolicy, ProviderTransportError, ProviderAttemptsExhausted)


def test_failed_atomic_replace_preserves_previous_complete_json(tmp_path, monkeypatch):
    target = tmp_path / 'meta.json'
    target.write_text('{"state":"old"}', encoding='utf-8')
    def interrupted(*args):
        raise OSError('simulated publication failure')
    monkeypatch.setattr('os.replace', interrupted)
    with pytest.raises(OSError):
        jobs._write_json(target, {'state': 'new'})
    assert json.loads(target.read_text()) == {'state': 'old'}
    assert list(tmp_path.iterdir()) == [target]


def test_existing_job_cannot_overwrite_facts_or_execute_twice(tmp_path, monkeypatch):
    service = object.__new__(jobs.JobService)
    service.jobs_root = tmp_path
    service.preflight = NS(analyze=lambda _: NS(can_generate=True, combined_brief='new', prepared_facts={'value': 'new'}))
    service.templates = NS(load_package=lambda *args: object())
    service.provider_name = 'offline'
    service.run_inline = True
    service._execute = Mock()
    service._observe_ownership = Mock()
    service.get = lambda job_id: NS(job_id=job_id)
    monkeypatch.setattr(jobs, 'require_approved_production_plan', lambda *args: NS(blocks=[]))
    job_id = 'a' * 32
    directory = tmp_path / job_id
    directory.mkdir()
    (directory / 'facts.json').write_text('{"value":"original"}', encoding='utf-8')
    request = ProposalCreateRequest(template_id='synthetic', template_version='1.0.0')
    with pytest.raises(ApplicationException) as exc:
        service.create(request, job_id=job_id)
    assert exc.value.error.code == 'JOB_ALREADY_EXISTS'
    assert json.loads((directory / 'facts.json').read_text()) == {'value': 'original'}
    service._execute.assert_not_called()


@pytest.mark.parametrize('retry_after', [86400.0, float('inf')])
def test_unbounded_retry_after_fails_without_early_retry_or_sleep(retry_after):
    calls, sleeps = [], []
    def operation():
        calls.append(1)
        raise ProviderTransportError(category=ProviderFailureCategory.RATE_LIMITED,
            code='RATE_LIMITED', retryable=True, status_code=429,
            retry_after_seconds=retry_after)
    with pytest.raises(ProviderAttemptsExhausted):
        ProviderRetryPolicy().execute(operation, sleeper=sleeps.append, jitter=lambda *args: 0)
    assert len(calls) == 1
    assert sleeps == []


def test_transient_retry_succeeds_within_budget():
    calls, sleeps = [], []
    def operation():
        calls.append(1)
        if len(calls) < 3:
            raise ProviderTransportError(category=ProviderFailureCategory.TIMEOUT,
                code='TIMEOUT', retryable=True)
        return 'ok'
    assert ProviderRetryPolicy().execute(operation, sleeper=sleeps.append, jitter=lambda *args: 0) == ('ok', 3)
    assert sleeps == [1.0, 2.0]


def test_two_jobs_are_bounded_isolated_and_shutdown_drains(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from proposal_ai_agent.application.background_jobs import BackgroundJobs, JobCapacityError
    closed = []
    monkeypatch.setattr('proposal_ai_agent.application.background_jobs.close_thread_connection', lambda: closed.append(1))
    workers = BackgroundJobs(2)
    both_started = threading.Barrier(3)
    finish = threading.Event()
    seen = {}
    def work(key, value):
        seen[key] = value
        both_started.wait(timeout=5)
        assert finish.wait(timeout=5)
        return seen[key]
    first = workers.submit(work, 'job1', 'facts-one')
    second = workers.submit(work, 'job2', 'facts-two')
    try:
        both_started.wait(timeout=5)
        with pytest.raises(JobCapacityError):
            workers.submit(lambda: None)
        with ThreadPoolExecutor(1) as shutdown_thread:
            shutdown = shutdown_thread.submit(workers.shutdown)
            assert not shutdown.done()
            finish.set()
            shutdown.result(timeout=5)
        assert first.result() == 'facts-one'
        assert second.result() == 'facts-two'
        assert len(closed) == 2
    finally:
        finish.set()
        workers.shutdown()
