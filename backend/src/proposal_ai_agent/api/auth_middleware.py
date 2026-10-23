"""HTTP auth gate and CSRF header checks for the application shell."""

from __future__ import annotations

import os
from typing import Callable
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

from proposal_ai_agent.application.auth.csrf import (
    ensure_csrf_in_session,
    validate_csrf,
)
from proposal_ai_agent.application.auth.service import get_current_user
from proposal_ai_agent.application.auth.session import (
    SESSION_CSRF_KEY,
    SESSION_USER_KEY,
    clear_session,
    read_session,
    write_session,
)
from proposal_ai_agent.application.auth.users import Role, public_user_dict
from proposal_ai_agent.application.config import get_settings
from proposal_ai_agent.application.persistence.db import ensure_database

PUBLIC_EXACT = frozenset({"/api/health", "/api/auth/csrf", "/api/auth/login", "/api/auth/signup"})
PUBLIC_PREFIXES = ()
ADMIN_PREFIXES = ("/admin",)
# Login/signup CSRF is validated in the route after parsing the form body.
# Public does NOT bypass CSRF â€” only defers middleware header enforcement.
CSRF_DEFER_PATHS = frozenset()


def _normalize_path(path: str) -> str:
    """Strip trailing slash so /signup and /signup/ share the same allowlist entry."""
    if not path:
        return "/"
    if path != "/" and path.endswith("/"):
        return path.rstrip("/") or "/"
    return path


def _is_public(path: str) -> bool:
    normalized = _normalize_path(path)
    if normalized in PUBLIC_EXACT:
        return True
    # Prefix match uses the raw path so /static/... continues to work.
    return any(path.startswith(prefix) for prefix in PUBLIC_PREFIXES)


def _is_admin_path(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in ADMIN_PREFIXES)


def _wants_json(request: Request) -> bool:
    """The backend exposes JSON responses and never redirects to removed HTML pages."""
    return True


class AuthGateMiddleware(BaseHTTPMiddleware):
    """Require authentication; enforce admin paths; CSRF via header when present.

    Browser HTML forms also submit a hidden csrf_token field. Middleware accepts
    either the ``X-CSRF-Token`` header or, for non-login routes, relies on route
    handlers that declare ``csrf_token: str = Form(...)`` â€” HTMX is configured
    in ``base.html`` to send the header automatically.
    """

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        ensure_database()
        path = request.url.path
        normalized = _normalize_path(path)
        method = request.method.upper()

        session = read_session(request)
        csrf_token = ensure_csrf_in_session(session)
        request.state.session_payload = session
        request.state.csrf_token = csrf_token

        user = None
        if session.get(SESSION_USER_KEY):
            user = get_current_user(request)

        request.state.user = user
        request.state.current_user = public_user_dict(user) if user else None
        request.state.is_admin = bool(user and user.role is Role.ADMIN)
        if (
            method in {"POST", "PUT", "PATCH", "DELETE"}
            and normalized not in {"/api/health"}
            and normalized not in CSRF_DEFER_PATHS
            and user is not None
        ):
            settings = get_settings()
            header_token = request.headers.get(settings.csrf_header_name)
            # JSON routes never read a form csrf field. A cookie-authenticated
            # form post to /api/ must not skip the header check.
            if path.startswith("/api/"):
                if not validate_csrf(request, header_token):
                    return JSONResponse(
                        status_code=403,
                        content={
                            "code": "CSRF_FAILED",
                            "message": "Invalid or missing CSRF token",
                        },
                    )
            elif not validate_csrf(request, header_token):
                # Allow missing header when Content-Type is form â€” route Form field.
                content_type = request.headers.get("content-type", "")
                is_form = (
                    "application/x-www-form-urlencoded" in content_type
                    or "multipart/form-data" in content_type
                )
                if not is_form or header_token is not None:
                    if _wants_json(request) or path.startswith("/api/"):
                        return JSONResponse(
                            status_code=403,
                            content={
                                "code": "CSRF_FAILED",
                                "message": "Invalid or missing CSRF token",
                            },
                        )
                    return RedirectResponse(url="/login?error=csrf", status_code=303)
                request.state.csrf_form_required = True

        if not _is_public(path):
            if user is None:
                if _wants_json(request) or path.startswith("/api/"):
                    return JSONResponse(
                        status_code=401,
                        content={
                            "code": "UNAUTHENTICATED",
                            "message": "Authentication required",
                        },
                    )
                nxt = quote(
                    path + (f"?{request.url.query}" if request.url.query else ""),
                    safe="/?=&",
                )
                return RedirectResponse(url=f"/login?next={nxt}", status_code=303)
            if _is_admin_path(path) and user.role is not Role.ADMIN:
                if _wants_json(request) or path.startswith("/api/"):
                    return JSONResponse(
                        status_code=403,
                        content={
                            "code": "FORBIDDEN",
                            "message": "Administrator access required",
                        },
                    )
                return Response("Forbidden", status_code=403)

        response = await call_next(request)
        if path.startswith("/api/auth/"):
            response.headers["Cache-Control"] = "no-store"

        if getattr(request.state, "clear_session", False):
            clear_session(response)
        else:
            payload = getattr(request.state, "session_payload", None)
            if isinstance(payload, dict):
                payload.setdefault(SESSION_CSRF_KEY, csrf_token)
                write_session(response, payload)
        return response

