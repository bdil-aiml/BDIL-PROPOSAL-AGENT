"""Auth account lifecycle — signup, approval, promotion, last-admin protection."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from proposal_ai_agent.api.app import create_app
from proposal_ai_agent.application.auth.passwords import verify_password
from proposal_ai_agent.application.auth.users import (
    ApprovalStatus,
    Role,
    authenticate_with_status,
    count_active_admins,
    create_user,
    get_user_by_email,
    get_user_by_id,
    register_public_signup,
)
from proposal_ai_agent.application.config import reset_settings_cache
from proposal_ai_agent.application.persistence.db import (
    get_connection,
    initialize_database,
    reset_db_state,
)
from proposal_ai_agent.application.services import account_admin_service as aas
from proposal_ai_agent.application.services.exceptions import ApplicationException

_CSRF_RE = re.compile(
    r'name=["\']csrf_token["\'][^>]*value=["\']([^"\']+)["\']'
    r'|value=["\']([^"\']+)["\'][^>]*name=["\']csrf_token["\']'
)


def _extract_csrf(html: bytes | str) -> str:
    text = html.decode() if isinstance(html, bytes) else html
    match = _CSRF_RE.search(text)
    assert match
    return match.group(1) or match.group(2)


@pytest.fixture()
def app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PROPOSAL_APP_DB_PATH", str(tmp_path / "auth_life.db"))
    monkeypatch.setenv("PROPOSAL_APP_SESSION_SECRET", "test-auth-lifecycle-secret")
    monkeypatch.setenv("PROPOSAL_APP_COOKIE_SECURE", "false")
    reset_settings_cache()
    reset_db_state()
    initialize_database()
    yield tmp_path
    reset_db_state()
    reset_settings_cache()


@pytest.fixture()
def client(app_env) -> TestClient:
    return TestClient(create_app())


def _login(client: TestClient, email: str, password: str):
    page = client.get("/login")
    csrf = _extract_csrf(page.content)
    return client.post(
        "/login",
        data={"email": email, "password": password, "csrf_token": csrf, "next": "/"},
        follow_redirects=False,
    )
















def test_promote_demote_and_last_admin_protection(app_env) -> None:
    admin = create_user(
        name="Admin", email="boss@example.com", password="admin-pass-99", role=Role.ADMIN
    )
    user = create_user(
        name="Op", email="op@example.com", password="secure-pass-1", role=Role.USER
    )
    promoted = aas.promote_to_admin(actor=admin, target_user_id=user.id)
    assert promoted.role is Role.ADMIN

    # Demote the second admin (safe)
    demoted = aas.demote_to_user(actor=admin, target_user_id=promoted.id)
    assert demoted.role is Role.USER

    # Cannot demote the sole remaining admin
    with pytest.raises(ApplicationException) as caught:
        aas.demote_to_user(actor=admin, target_user_id=admin.id)
    assert caught.value.error.code == "LAST_ADMIN_PROTECTED"
    assert count_active_admins() == 1

    # Promoted admin can authenticate after promotion
    aas.promote_to_admin(actor=admin, target_user_id=user.id)
    outcome = authenticate_with_status("op@example.com", "secure-pass-1")
    assert outcome.ok
    assert outcome.user is not None
    assert outcome.user.role is Role.ADMIN


def test_promote_requires_approved_active(app_env) -> None:
    admin = create_user(
        name="Admin", email="boss2@example.com", password="admin-pass-99", role=Role.ADMIN
    )
    pending = register_public_signup(
        name="Pend",
        email="pend2@example.com",
        password="secure-pass-1",
        password_confirm="secure-pass-1",
    )
    with pytest.raises(ApplicationException):
        aas.promote_to_admin(actor=admin, target_user_id=pending.id)




def test_approval_column_migration_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROPOSAL_APP_DB_PATH", str(tmp_path / "migrate.db"))
    monkeypatch.setenv("PROPOSAL_APP_SESSION_SECRET", "migrate-secret")
    monkeypatch.setenv("PROPOSAL_APP_COOKIE_SECURE", "false")
    reset_settings_cache()
    reset_db_state()
    initialize_database()
    initialize_database()
    cols = {
        row[1] for row in get_connection().execute("PRAGMA table_info(users)").fetchall()
    }
    assert "approval_status" in cols


def test_activate_deactivate_and_last_admin_protection(app_env) -> None:
    admin = create_user(
        name="Admin", email="act-admin@example.com", password="admin-pass-99", role=Role.ADMIN
    )
    user = create_user(
        name="Op", email="act-op@example.com", password="secure-pass-1", role=Role.USER
    )
    deactivated = aas.deactivate_user(actor=admin, target_user_id=user.id)
    assert deactivated.is_active is False
    reactivated = aas.activate_user(actor=admin, target_user_id=user.id)
    assert reactivated.is_active is True

    with pytest.raises(ApplicationException) as caught:
        aas.deactivate_user(actor=admin, target_user_id=admin.id)
    assert caught.value.error.code == "LAST_ADMIN_PROTECTED"






