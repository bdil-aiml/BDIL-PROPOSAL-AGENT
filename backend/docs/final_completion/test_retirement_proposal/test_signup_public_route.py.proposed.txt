"""Signup/login must be public; no auth redirect loop."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from proposal_ai_agent.api.app import create_app
from proposal_ai_agent.api.auth_middleware import PUBLIC_EXACT, _is_public
from proposal_ai_agent.application.config import reset_settings_cache
from proposal_ai_agent.application.persistence.db import initialize_database, reset_db_state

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
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("PROPOSAL_APP_DB_PATH", str(tmp_path / "signup_public.db"))
    monkeypatch.setenv("PROPOSAL_APP_SESSION_SECRET", "test-signup-public-secret")
    monkeypatch.setenv("PROPOSAL_APP_COOKIE_SECURE", "false")
    reset_settings_cache()
    reset_db_state()
    initialize_database()
    yield TestClient(create_app())
    reset_db_state()
    reset_settings_cache()












