"""Shared CSRF Form validation for Jinja browser POSTs."""

from __future__ import annotations

from fastapi import Form, HTTPException, Request

from proposal_ai_agent.application.auth.csrf import validate_csrf
from proposal_ai_agent.application.config import get_settings


def verify_form_csrf(
    request: Request,
    csrf_token: str = Form(""),
) -> None:
    """FastAPI dependency: validate hidden csrf_token on HTML form posts."""
    if validate_csrf(request, csrf_token):
        return
    # Also accept header (HTMX may send both).
    header = request.headers.get(get_settings().csrf_header_name)
    if validate_csrf(request, header):
        return
    raise HTTPException(
        status_code=403,
        detail={"code": "CSRF_FAILED", "message": "Invalid or missing CSRF token"},
    )
