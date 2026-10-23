"""Admin-only account approval and role management (application layer)."""

from __future__ import annotations

from proposal_ai_agent.application.auth.users import (
    ApprovalStatus,
    Role,
    UserRecord,
    count_active_admins,
    get_user_by_id,
    set_approval_status,
    set_user_active,
    set_user_role,
)
from proposal_ai_agent.application.services.audit_service import record_audit_event
from proposal_ai_agent.application.services.exceptions import raise_app_error


def approve_user(*, actor: UserRecord, target_user_id: str) -> UserRecord:
    if actor.role is not Role.ADMIN:
        raise_app_error("FORBIDDEN", message="Administrator access required.")
    target = get_user_by_id(target_user_id)
    if target is None:
        raise_app_error("NOT_FOUND", message="User not found.")
    if target.approval_status is not ApprovalStatus.PENDING:
        raise_app_error(
            "VALIDATION_ERROR",
            message="Only pending accounts can be approved.",
        )
    updated = set_approval_status(
        target.id,
        approval_status=ApprovalStatus.APPROVED,
        is_active=True,
    )
    record_audit_event(
        action="USER_APPROVED",
        actor_user_id=actor.id,
        entity_type="user",
        entity_id=updated.id,
        metadata={"email": updated.email, "role": updated.role.value},
    )
    return updated


def reject_user(*, actor: UserRecord, target_user_id: str) -> UserRecord:
    if actor.role is not Role.ADMIN:
        raise_app_error("FORBIDDEN", message="Administrator access required.")
    target = get_user_by_id(target_user_id)
    if target is None:
        raise_app_error("NOT_FOUND", message="User not found.")
    if target.role is Role.ADMIN and count_active_admins(excluding_user_id=target.id) == 0:
        raise_app_error(
            "LAST_ADMIN_PROTECTED",
            message="Cannot reject or deactivate the last active administrator.",
        )
    updated = set_approval_status(
        target.id,
        approval_status=ApprovalStatus.REJECTED,
        is_active=False,
    )
    record_audit_event(
        action="USER_REJECTED",
        actor_user_id=actor.id,
        entity_type="user",
        entity_id=updated.id,
        metadata={"email": updated.email, "role": updated.role.value},
    )
    return updated


def promote_to_admin(*, actor: UserRecord, target_user_id: str) -> UserRecord:
    if actor.role is not Role.ADMIN:
        raise_app_error("FORBIDDEN", message="Administrator access required.")
    target = get_user_by_id(target_user_id)
    if target is None:
        raise_app_error("NOT_FOUND", message="User not found.")
    if target.role is Role.ADMIN:
        raise_app_error("VALIDATION_ERROR", message="User is already an administrator.")
    if (
        target.approval_status is not ApprovalStatus.APPROVED
        or not target.is_active
    ):
        raise_app_error(
            "VALIDATION_ERROR",
            message="Only approved active users can be promoted.",
        )
    updated = set_user_role(target.id, role=Role.ADMIN)
    record_audit_event(
        action="USER_PROMOTED_TO_ADMIN",
        actor_user_id=actor.id,
        entity_type="user",
        entity_id=updated.id,
        metadata={"email": updated.email, "from_role": "USER", "to_role": "ADMIN"},
    )
    return updated


def demote_to_user(*, actor: UserRecord, target_user_id: str) -> UserRecord:
    if actor.role is not Role.ADMIN:
        raise_app_error("FORBIDDEN", message="Administrator access required.")
    target = get_user_by_id(target_user_id)
    if target is None:
        raise_app_error("NOT_FOUND", message="User not found.")
    if target.role is not Role.ADMIN:
        raise_app_error("VALIDATION_ERROR", message="User is not an administrator.")
    if count_active_admins(excluding_user_id=target.id) == 0:
        raise_app_error(
            "LAST_ADMIN_PROTECTED",
            message="Cannot demote the last active administrator.",
        )
    updated = set_user_role(target.id, role=Role.USER)
    record_audit_event(
        action="USER_DEMOTED_TO_USER",
        actor_user_id=actor.id,
        entity_type="user",
        entity_id=updated.id,
        metadata={"email": updated.email, "from_role": "ADMIN", "to_role": "USER"},
    )
    return updated


def activate_user(*, actor: UserRecord, target_user_id: str) -> UserRecord:
    if actor.role is not Role.ADMIN:
        raise_app_error("FORBIDDEN", message="Administrator access required.")
    target = get_user_by_id(target_user_id)
    if target is None:
        raise_app_error("NOT_FOUND", message="User not found.")
    if target.approval_status is not ApprovalStatus.APPROVED:
        raise_app_error(
            "VALIDATION_ERROR",
            message="Only approved accounts can be activated.",
        )
    if target.is_active:
        raise_app_error("VALIDATION_ERROR", message="User is already active.")
    set_user_active(target.id, is_active=True)
    updated = get_user_by_id(target.id)
    assert updated is not None
    record_audit_event(
        action="USER_ACTIVATED",
        actor_user_id=actor.id,
        entity_type="user",
        entity_id=updated.id,
        metadata={"email": updated.email, "role": updated.role.value},
    )
    return updated


def deactivate_user(*, actor: UserRecord, target_user_id: str) -> UserRecord:
    if actor.role is not Role.ADMIN:
        raise_app_error("FORBIDDEN", message="Administrator access required.")
    target = get_user_by_id(target_user_id)
    if target is None:
        raise_app_error("NOT_FOUND", message="User not found.")
    if not target.is_active:
        raise_app_error("VALIDATION_ERROR", message="User is already inactive.")
    if target.role is Role.ADMIN and count_active_admins(excluding_user_id=target.id) == 0:
        raise_app_error(
            "LAST_ADMIN_PROTECTED",
            message="Cannot deactivate the last active administrator.",
        )
    set_user_active(target.id, is_active=False)
    updated = get_user_by_id(target.id)
    assert updated is not None
    record_audit_event(
        action="USER_DEACTIVATED",
        actor_user_id=actor.id,
        entity_type="user",
        entity_id=updated.id,
        metadata={"email": updated.email, "role": updated.role.value},
    )
    return updated
