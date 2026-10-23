"""Auth service façade used by web/API layers."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse

from .session import session_user_id
from .users import Role, UserRecord, authenticate_user, get_user_by_id, public_user_dict


@dataclass
class AuthError(Exception):
    code: str
    message: str
    status_code: int = 401


def get_current_user(request: Request) -> UserRecord | None:
    cached = getattr(request.state, "user", None)
    if cached is not None:
        return cached
    uid = session_user_id(request)
    if not uid:
        return None
    user = get_user_by_id(uid)
    if user is None or not user.may_access_application:
        return None
    request.state.user = user
    return user


def require_authenticated_user(request: Request) -> UserRecord:
    user = get_current_user(request)
    if user is None:
        raise AuthError("UNAUTHENTICATED", "Authentication required", status_code=401)
    return user


def require_admin(request: Request) -> UserRecord:
    user = require_authenticated_user(request)
    if user.role is not Role.ADMIN:
        raise AuthError("FORBIDDEN", "Administrator access required", status_code=403)
    return user


def login_redirect(request: Request) -> RedirectResponse:
    nxt = request.url.path
    if request.url.query:
        nxt = f"{nxt}?{request.url.query}"
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = "/"
    return RedirectResponse(url=f"/login?next={nxt}", status_code=303)


def api_auth_http_exception(error: AuthError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail={"code": error.code, "message": error.message})


__all__ = [
    "AuthError",
    "Role",
    "UserRecord",
    "authenticate_user",
    "api_auth_http_exception",
    "get_current_user",
    "login_redirect",
    "public_user_dict",
    "require_admin",
    "require_authenticated_user",
]
