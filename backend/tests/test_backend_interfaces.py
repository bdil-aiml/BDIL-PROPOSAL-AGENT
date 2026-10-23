"""Actual HTTP and Anthropic adapter boundaries; no provider network calls."""
from io import BytesIO
from pathlib import Path
import importlib.util
import json
import re
import statistics
from time import perf_counter
from urllib.error import HTTPError

import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    from proposal_ai_agent.application.config import reset_settings_cache
    from proposal_ai_agent.application.persistence.db import reset_db_state
    monkeypatch.setenv('PROPOSAL_APP_DB_PATH', str(tmp_path / 'app.db'))
    monkeypatch.setenv('PROPOSAL_APP_COOKIE_SECURE', 'false')
    reset_settings_cache()
    reset_db_state()
    from fastapi.testclient import TestClient
    from proposal_ai_agent.api.app import create_app
    with TestClient(create_app()) as session:
        yield session
    reset_db_state()
    reset_settings_cache()


def test_http_startup_health_auth_validation_and_ownership(client):
    from proposal_ai_agent.application.auth.users import create_user, Role
    from proposal_ai_agent.application.auth.session import load_session
    from proposal_ai_agent.application.config import get_settings
    from proposal_ai_agent.application.services.ownership_service import create_owned_generation
    assert client.get('/api/health').json() == {'status': 'ok'}
    assert client.get('/api/proposals/' + 'b'*32).status_code == 401
    assert client.post('/api/proposals', json={}).status_code == 401
    user = create_user(name='HTTP test', email='http@example.test', password='test-pass-998', role=Role.USER)
    other = create_user(name='Other', email='other@example.test', password='test-pass-998', role=Role.USER)
    from tests.helpers.backend_session import authenticated_session
    authenticated_session(client,user.email)
    payload = load_session(client.cookies.get(get_settings().session_cookie_name))
    headers = {'X-CSRF-Token': payload['csrf']}
    assert client.post('/api/proposals', json={}, headers=headers).status_code == 422
    assert client.post('/api/proposals', json={}, headers={}).status_code == 403
    job_id = 'b'*32
    create_owned_generation(user_id=other.id, template_id='synthetic', template_version='1.0.0',
                            job_id=job_id, provider='offline', model=None, title='Owned by other user')
    # Existing ownership policy conceals foreign job existence with JOB_NOT_FOUND.
    for suffix in ('', '/artifact', '/review', '/review/preview', '/review/revisions'):
        denied = client.get('/api/proposals/' + job_id + suffix)
        assert denied.status_code == 404
        assert denied.json()['code'] == 'JOB_NOT_FOUND'
    durations = []
    for _ in range(10):
        started = perf_counter()
        assert client.get('/api/health').status_code == 200
        durations.append((perf_counter() - started) * 1000)
    print('TESTCLIENT_HEALTH_MS=' + json.dumps({'samples': 10, 'min': min(durations),
        'median': statistics.median(durations), 'max': max(durations)}))


@pytest.mark.parametrize('failure,category', [('timeout', 'TIMEOUT'), (429, 'RATE_LIMITED'), (503, 'SERVICE_UNAVAILABLE')])
def test_actual_claude_transport_failure_is_bounded_and_classified(monkeypatch, failure, category):
    from proposal_ai_agent.template_architecture import anthropic as adapter
    from proposal_ai_agent.template_architecture.provider_contracts import ProviderRequest, CompletionStatus
    from proposal_ai_agent.template_architecture.models import ContentType
    attempts = []
    def fail(*args, **kwargs):
        attempts.append(kwargs['timeout'])
        if failure == 'timeout':
            raise TimeoutError('offline timeout')
        raise HTTPError('https://offline.invalid', failure, 'stub', {}, BytesIO(b'{}'))
    monkeypatch.setattr(adapter, 'urlopen', fail)
    provider = adapter.AnthropicTextProvider(api_key='offline-placeholder', generation_authorized=True,
        sleeper=lambda _: None, jitter=lambda *args: 0)
    response = provider.generate(ProviderRequest(system_prompt='Test instructions', user_prompt='Test facts',
        visible_output_budget=100, content_type=ContentType.NARRATIVE,
        template_id='synthetic', template_version='1.0.0', slot_id='narrative'))
    assert response.completion_status is CompletionStatus.PROVIDER_FAILURE
    assert response.provider_failure.category.value == category
    expected_attempts = 1 if failure == "timeout" else 3
    assert response.provider_attempts == len(attempts) == expected_attempts
    assert attempts == [180] * expected_attempts


def test_actual_claude_malformed_response_does_not_report_success(monkeypatch):
    from proposal_ai_agent.template_architecture import anthropic as adapter
    from proposal_ai_agent.template_architecture.provider_contracts import CompletionStatus
    class Reply:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, count): return b'{not-json'
    monkeypatch.setattr(adapter, 'urlopen', lambda *args, **kwargs: Reply())
    provider = adapter.AnthropicTextProvider(api_key='offline-placeholder', generation_authorized=True,
        sleeper=lambda _: None)
    # The compatibility API propagates a classified exception for malformed JSON.
    with pytest.raises(adapter.AnthropicProviderError) as error:
        provider.generate_response(system_prompt='Test instructions', user_prompt='Test facts', output_token_budget=100)
    assert error.value.code == 'MALFORMED_PROVIDER_RESPONSE'


def test_container_secret_loading_and_unsafe_startup_rejection(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / 'deploy/entrypoint.py'
    spec = importlib.util.spec_from_file_location('container_entrypoint', path)
    entrypoint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entrypoint)
    secret = tmp_path / 'secret'
    secret.write_text('offline-secret-for-testing-only-1234567890\n')
    monkeypatch.setenv('PROPOSAL_APP_SESSION_SECRET_FILE', str(secret))
    monkeypatch.delenv('ANTHROPIC_API_KEY_FILE', raising=False)
    monkeypatch.setenv('APPLICATION_PROVIDER', 'not-anthropic')
    with pytest.raises(RuntimeError, match='requires APPLICATION_PROVIDER=anthropic'):
        entrypoint.validate_startup()
    assert __import__('os').environ['PROPOSAL_APP_SESSION_SECRET'] == secret.read_text().strip()
