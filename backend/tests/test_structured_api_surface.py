"""Structured JSON routes over the existing proposal, template and usage services."""
from __future__ import annotations

import re

import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    from proposal_ai_agent.application.config import reset_settings_cache
    from proposal_ai_agent.application.persistence.db import reset_db_state

    monkeypatch.setenv("PROPOSAL_APP_DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("PROPOSAL_APP_COOKIE_SECURE", "false")
    reset_settings_cache()
    reset_db_state()
    from fastapi.testclient import TestClient
    from proposal_ai_agent.api.app import create_app

    with TestClient(create_app()) as session:
        yield session
    reset_db_state()
    reset_settings_cache()


def _login(client, email: str, password: str) -> dict[str, str]:
    from proposal_ai_agent.application.auth.session import load_session
    from proposal_ai_agent.application.config import get_settings

    page = client.get("/login")
    token = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page.text).group(1)
    response = client.post(
        "/login",
        data={"email": email, "password": password, "csrf_token": token, "next": "/"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    payload = load_session(client.cookies.get(get_settings().session_cookie_name))
    return {"X-CSRF-Token": payload["csrf"]}


def test_structured_routes_require_auth_and_keep_drafts_unselectable(client):
    from proposal_ai_agent.application.auth.users import Role, create_user

    assert client.get("/api/usage").status_code == 401
    assert client.get("/api/admin/templates").status_code == 401
    assert client.get("/api/templates/project_pru/2.0.9/input-contract").status_code == 401
    assert client.get("/api/proposals/" + "c" * 32 + "/review").status_code == 401

    user = create_user(
        name="API user", email="api-user@example.test", password="test-pass-998", role=Role.USER
    )
    admin = create_user(
        name="API admin", email="api-admin@example.test", password="test-pass-998", role=Role.ADMIN
    )
    headers = _login(client, user.email, "test-pass-998")
    catalog = client.get("/api/templates")
    assert catalog.status_code == 200
    identities = {(row["template_id"], row["version"]) for row in catalog.json()}
    assert ("project_pru", "2.0.9") in identities
    assert ("project_pru", "2.0.10") not in identities
    assert ("technical_proposal", "2.0.2") not in identities

    contract = client.get("/api/templates/project_pru/2.0.9/input-contract")
    assert contract.status_code == 200
    body = contract.json()
    assert body["registration_status"] == "APPROVED"
    assert body["presentation"]["groups"] or body["presentation"]["collections"]

    draft = client.get("/api/templates/project_pru/2.0.10/input-contract")
    assert draft.status_code == 400
    assert draft.json()["code"] == "TEMPLATE_NOT_APPROVED"

    usage = client.get("/api/usage")
    assert usage.status_code == 200
    assert set(usage.json()["summary"]) == {"week", "month", "all_time"}
    denied = client.get("/api/admin/templates")
    assert denied.status_code == 403

    client.post("/logout", headers=headers, follow_redirects=False)
    admin_headers = _login(client, admin.email, "test-pass-998")
    inventory = client.get("/api/admin/templates", headers=admin_headers)
    assert inventory.status_code == 200
    rows = {(row["template_id"], row["version"]): row for row in inventory.json()}
    assert rows[("project_pru", "2.0.10")]["selectable"] is False
    assert rows[("project_pru", "2.0.10")]["registry_status"] == "DRAFT"
    assert rows[("project_pru", "2.0.9")]["selectable"] is True
