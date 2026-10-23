"""Minimal CSRF protection for browser state-changing requests."""

from __future__ import annotations

import secrets
from typing import Any

from starlette.requests import Request

from ..config import get_settings
from .session import SESSION_CSRF_KEY, read_session


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def ensure_csrf_in_session(session: dict[str, Any]) -> str:
    token = session.get(SESSION_CSRF_KEY)
    if not isinstance(token, str) or len(token) < 16:
        token = new_csrf_token()
        session[SESSION_CSRF_KEY] = token
    return token


def extract_csrf_from_request(request: Request, form: dict[str, Any] | None = None) -> str | None:
    settings = get_settings()
    header = request.headers.get(settings.csrf_header_name)
    if header:
        return header.strip()
    if form:
        value = form.get(settings.csrf_form_field)
        if isinstance(value, str):
            return value.strip()
    return None


def validate_csrf(request: Request, submitted: str | None) -> bool:
    session = read_session(request)
    expected = session.get(SESSION_CSRF_KEY)
    if not isinstance(expected, str) or not expected:
        return False
    if not isinstance(submitted, str) or not submitted:
        return False
    return secrets.compare_digest(expected, submitted)
