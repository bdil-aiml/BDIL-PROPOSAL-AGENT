"""Proposed replay semantics through real ownership SQLite and HTTP boundaries."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
from types import SimpleNamespace as NS

import pytest

from proposal_ai_agent.application.auth.users import create_user, Role
from proposal_ai_agent.application.contracts import ProposalCreateRequest, ProposalJob, ProposalJobStatus
from proposal_ai_agent.application.services.proposal_service import ProposalService
from proposal_ai_agent.application.services.exceptions import ApplicationException
from proposal_ai_agent.application.persistence.db import reset_db_state
from tests.test_backend_interfaces import client


class Jobs:
    """File-persisted job-launch test double; never calls an engine/provider."""
    provider_name = 'offline'
    def __init__(self, root):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.calls = 0
        self.lock = threading.Lock()
        self.started = None
        self.release = None
        self.fail = False

    def create(self, request, *, job_id):
        with self.lock: self.calls += 1
        if self.started is not None:
            self.started.set()
            assert self.release.wait(timeout=5)
        if self.fail: raise RuntimeError('simulated launch failure')
        now = datetime.now(timezone.utc)
        job = ProposalJob(job_id=job_id, status=ProposalJobStatus.QUEUED,
            template_id=request.template_id, template_version=request.template_version,
            created_at=now, updated_at=now)
        (self.root / (job_id + '.json')).write_text(job.model_dump_json(), encoding='utf-8')
        return job

    def get(self, job_id):
        return ProposalJob.model_validate_json((self.root / (job_id + '.json')).read_text())

    def filesystem_job_exists(self, job_id):
        return (self.root / (job_id + '.json')).is_file()


def service(root):
    jobs = Jobs(root)
    preflight = NS(analyze=lambda _: NS(can_generate=True, display_name='Synthetic'))
    return ProposalService(preflight_service=preflight, job_service=jobs), jobs


@pytest.fixture
def env(tmp_path, monkeypatch):
    from proposal_ai_agent.application.config import reset_settings_cache
    monkeypatch.setenv('PROPOSAL_APP_DB_PATH', str(tmp_path / 'app.db'))
    reset_settings_cache()
    reset_db_state()
    owner = create_user(name='Owner', email='owner@example.test', password='test-password-99', role=Role.USER)
    other = create_user(name='Other', email='other@example.test', password='test-password-99', role=Role.USER)
    facade, jobs = service(tmp_path / 'jobs')
    yield NS(owner=owner, other=other, facade=facade, jobs=jobs, root=tmp_path / 'jobs')
    reset_db_state()
    reset_settings_cache()


def request(text='first'):
    return ProposalCreateRequest(template_id='synthetic', template_version='1.0.0', project_brief=text)


def test_no_header_preserves_independent_submissions(env):
    first = env.facade.create(request(), owner=env.owner)
    second = env.facade.create(request(), owner=env.owner)
    assert first.job_id != second.job_id and env.jobs.calls == 2


def test_replay_same_owner_and_key_returns_original_job(env):
    first = env.facade.create(request(), owner=env.owner, idempotency_key='same')
    second = env.facade.create(request(), owner=env.owner, idempotency_key='same')
    assert first.job_id == second.job_id and env.jobs.calls == 1


def test_conflicting_payload_is_rejected_before_another_launch(env):
    env.facade.create(request(), owner=env.owner, idempotency_key='same')
    with pytest.raises(ApplicationException) as exc:
        env.facade.create(request('different'), owner=env.owner, idempotency_key='same')
    assert exc.value.error.code == 'IDEMPOTENCY_CONFLICT' and env.jobs.calls == 1


def test_key_is_scoped_to_authenticated_owner(env):
    first = env.facade.create(request(), owner=env.owner, idempotency_key='same')
    second = env.facade.create(request(), owner=env.other, idempotency_key='same')
    assert first.job_id != second.job_id and env.jobs.calls == 2


@pytest.mark.parametrize('key', ['', 'with space', 'x'*129, '\n', '\u2603'])
def test_invalid_key_is_rejected_without_launch(env, key):
    with pytest.raises(ApplicationException) as exc:
        env.facade.create(request(), owner=env.owner, idempotency_key=key)
    assert exc.value.error.code == 'VALIDATION_ERROR' and env.jobs.calls == 0


def test_simultaneous_pending_request_does_not_launch_twice(env):
    env.jobs.started, env.jobs.release = threading.Event(), threading.Event()
    def launch():
        try: return env.facade.create(request(), owner=env.owner, idempotency_key='race')
        finally: reset_db_state()
    with ThreadPoolExecutor(1) as worker:
        first = worker.submit(launch)
        try:
            assert env.jobs.started.wait(timeout=5)
            with pytest.raises(ApplicationException) as exc:
                env.facade.create(request(), owner=env.owner, idempotency_key='race')
            assert exc.value.error.code == 'SERVICE_UNAVAILABLE'
        finally: env.jobs.release.set()
        original = first.result(timeout=5)
    replay = env.facade.create(request(), owner=env.owner, idempotency_key='race')
    assert replay.job_id == original.job_id and env.jobs.calls == 1


def test_reconstruction_replays_persisted_job_without_new_launch(env):
    first = env.facade.create(request(), owner=env.owner, idempotency_key='restart')
    reset_db_state()
    rebuilt, jobs = service(env.root)
    second = rebuilt.create(request(), owner=env.owner, idempotency_key='restart')
    assert first.job_id == second.job_id and jobs.calls == 0


def test_failed_submission_is_not_silently_redriven(env):
    env.jobs.fail = True
    with pytest.raises(RuntimeError):
        env.facade.create(request(), owner=env.owner, idempotency_key='failed')
    reset_db_state()
    rebuilt, jobs = service(env.root)
    with pytest.raises(ApplicationException) as exc:
        rebuilt.create(request(), owner=env.owner, idempotency_key='failed')
    assert exc.value.error.code == 'SERVICE_UNAVAILABLE'
    assert env.jobs.calls == 1 and jobs.calls == 0


def test_pending_reservation_survives_reconstruction_without_launch(env):
    from proposal_ai_agent.application.services.idempotency_service import reserve
    from proposal_ai_agent.template_architecture.fingerprints import canonical_hash
    reserve(env.owner.id, 'interrupted', canonical_hash(request().model_dump(mode='json')))
    reset_db_state()
    rebuilt, jobs = service(env.root)
    with pytest.raises(ApplicationException) as exc:
        rebuilt.create(request(), owner=env.owner, idempotency_key='interrupted')
    assert exc.value.error.code == 'SERVICE_UNAVAILABLE' and jobs.calls == 0


def test_replay_rechecks_job_ownership_even_if_reservation_is_corrupted(env):
    from proposal_ai_agent.application.persistence.db import get_connection
    env.facade.create(request(), owner=env.owner, idempotency_key='owner-key')
    foreign = env.facade.create(request(), owner=env.other, idempotency_key='other-key')
    get_connection().execute('UPDATE request_idempotency SET job_id=? WHERE user_id=?',
                             (foreign.job_id, env.owner.id))
    with pytest.raises(ApplicationException) as exc:
        env.facade.create(request(), owner=env.owner, idempotency_key='owner-key')
    assert exc.value.error.code == 'JOB_NOT_FOUND' and env.jobs.calls == 2


def test_real_http_header_replays_and_conflicting_payload_returns_409(client, tmp_path):
    from proposal_ai_agent.api.deps import get_proposal_service
    from proposal_ai_agent.application.auth.session import load_session
    from proposal_ai_agent.application.config import get_settings
    owner = create_user(name='HTTP', email='idempotency@example.test', password='test-password-99', role=Role.USER)
    facade, jobs = service(tmp_path / 'http-jobs')
    client.app.dependency_overrides[get_proposal_service] = lambda: facade
    from tests.helpers.backend_session import authenticated_session
    authenticated_session(client,owner.email,'test-password-99')
    session = load_session(client.cookies.get(get_settings().session_cookie_name))
    headers = {'X-CSRF-Token': session['csrf'], 'Idempotency-Key': 'http-key'}
    body = request().model_dump(mode='json')
    first = client.post('/api/proposals', json=body, headers=headers)
    second = client.post('/api/proposals', json=body, headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json()['job_id'] == second.json()['job_id'] and jobs.calls == 1
    conflicting = client.post('/api/proposals', json={**body, 'project_brief': 'different'}, headers=headers)
    assert conflicting.status_code == 409 and conflicting.json()['code'] == 'IDEMPOTENCY_CONFLICT'
