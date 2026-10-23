"""JSON API: caller usage and read-only registration inventory."""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, HTTPException, Request

from proposal_ai_agent.application.auth.service import get_current_user
from proposal_ai_agent.application.auth.users import Role
from proposal_ai_agent.application.services.template_admin_service import list_admin_templates
from proposal_ai_agent.application.services.usage_service import (
    document_usage_rows,
    usage_summary_for_user,
)

router = APIRouter(tags=["operations"])


def _current_user(request: Request):
    user = get_current_user(request)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHENTICATED", "message": "Authentication required"},
        )
    return user


@router.get("/api/usage")
def current_usage(http_request: Request):
    user = _current_user(http_request)
    summary = usage_summary_for_user(user)
    documents = document_usage_rows(user, limit=50)
    return {
        "user_id": user.id,
        "summary": {name: asdict(totals) for name, totals in summary.items()},
        "documents": [asdict(row) for row in documents],
    }


@router.get("/api/admin/templates")
def admin_template_inventory(http_request: Request):
    """Read-only inventory. Approval and activation stay on the existing admin commands."""
    user = _current_user(http_request)
    if user.role is not Role.ADMIN:
        raise HTTPException(
            status_code=403,
            detail={"code": "FORBIDDEN", "message": "Administrator access required."},
        )
    return [asdict(row) for row in list_admin_templates()]
