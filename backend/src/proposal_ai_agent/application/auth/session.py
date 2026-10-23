"""Signed session cookie helpers. Cookie is signed, not encrypted."""

from __future__ import annotations

from typing import Any

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from starlette.requests import Request
from starlette.responses import Response

from ..config import get_settings

SESSION_USER_KEY = "uid"
SESSION_CSRF_KEY = "csrf"


def _serializer() -> URLSafeTimedSerializer:
    settings = get_settings()
    return URLSafeTimedSerializer(
        settings.session_secret,
        salt="proposal-ai-agent-session-v1",
    )


def dump_session(payload: dict[str, Any]) -> str:
    return _serializer().dumps(payload)


def load_session(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    settings = get_settings()
    try:
        data = _serializer().loads(token, max_age=settings.session_max_age_seconds)
    except (BadSignature, SignatureExpired, TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def read_session(request: Request) -> dict[str, Any]:
    settings = get_settings()
    raw = request.cookies.get(settings.session_cookie_name)
    data = load_session(raw)
    return dict(data) if data else {}


def write_session(response: Response, payload: dict[str, Any]) -> None:
    settings = get_settings()
    # Only identity + CSRF belong in the signed cookie.
    safe = {
        key: payload[key]
        for key in (SESSION_USER_KEY, SESSION_CSRF_KEY)
        if key in payload and payload[key]
    }
    token = dump_session(safe)
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=settings.session_max_age_seconds,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def clear_session(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(
        settings.session_cookie_name,
        path="/",
        samesite="lax",
        secure=settings.cookie_secure,
        httponly=True,
    )


def session_user_id(request: Request) -> str | None:
    data = read_session(request)
    uid = data.get(SESSION_USER_KEY)
    return str(uid) if uid else None
