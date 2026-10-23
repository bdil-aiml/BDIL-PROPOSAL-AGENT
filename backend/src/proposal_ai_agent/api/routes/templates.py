"""JSON API: approved templates and their dynamic input contracts."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from proposal_ai_agent.api.deps import get_template_service
from proposal_ai_agent.application.auth.service import get_current_user
from proposal_ai_agent.application.contract_form import build_form_presentation
from proposal_ai_agent.application.contracts import TemplateSummary
from proposal_ai_agent.application.services.template_service import TemplateService

router = APIRouter(prefix="/api/templates", tags=["templates"])


def _current_user(request: Request):
    user = get_current_user(request)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHENTICATED", "message": "Authentication required"},
        )
    return user


@router.get("", response_model=list[TemplateSummary])
def list_templates(
    service: TemplateService = Depends(get_template_service),
) -> list[TemplateSummary]:
    return service.list_approved()


@router.get("/{template_id}/{version}/input-contract")
def template_input_contract(
    template_id: str,
    version: str,
    http_request: Request,
    service: TemplateService = Depends(get_template_service),
):
    """Dynamic input contract for one approved, active package."""
    _current_user(http_request)
    detail = service.resolve_approved(template_id, version)
    package = service.registry.load(template_id, version)
    return {
        "template_id": detail.template_id,
        "version": detail.version,
        "registration_status": detail.registration_status,
        "selectable_for_new_proposal": True,
        "presentation": build_form_presentation(package),
    }
