"""JSON review mutations must reject a cookie session that omits the CSRF header."""

import re

import pytest

from proposal_ai_agent.application.auth.session import load_session
from proposal_ai_agent.application.auth.users import Role, create_user
from proposal_ai_agent.application.config import get_settings


@pytest.fixture
def client(tmp_path, monkeypatch):
    from proposal_ai_agent.application.config import reset_settings_cache
    from proposal_ai_agent.application.persistence.db import reset_db_state

    monkeypatch.setenv("PROPOSAL_APP_DB_PATH", str(tmp_path / "csrf.db"))
    monkeypatch.setenv("PROPOSAL_APP_COOKIE_SECURE", "false")
    reset_settings_cache()
    reset_db_state()
    from fastapi.testclient import TestClient
    from proposal_ai_agent.api.app import create_app

    with TestClient(create_app()) as session:
        yield session
    reset_db_state()
    reset_settings_cache()


def _login(client):
    create_user(
        name="CSRF reviewer",
        email="csrf-review@example.test",
        password="test-pass-998",
        role=Role.USER,
    )
    from tests.helpers.backend_session import authenticated_session
    return authenticated_session(client,"csrf-review@example.test")


def test_form_encoded_review_mutation_without_header_is_rejected(client):
    csrf = _login(client)
    job_id = "c" * 32
    target = f"/api/proposals/{job_id}/review/approve-document"
    blocked = client.post(target, data={}, headers={})
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "CSRF_FAILED"
    allowed = client.post(target, headers={"X-CSRF-Token": csrf})
    assert allowed.status_code != 403
    assert allowed.json().get("code") != "CSRF_FAILED"
