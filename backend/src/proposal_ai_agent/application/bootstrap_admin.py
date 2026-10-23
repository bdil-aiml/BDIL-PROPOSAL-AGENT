"""Bootstrap the first ADMIN user (no public signup, no hardcoded password).

Usage:
  set PROPOSAL_APP_BOOTSTRAP_ADMIN_EMAIL
  set PROPOSAL_APP_BOOTSTRAP_ADMIN_PASSWORD
  set PROPOSAL_APP_BOOTSTRAP_ADMIN_NAME   (optional)
  python -m proposal_ai_agent.application.bootstrap_admin

Password is read from the environment only and is never logged.
"""

from __future__ import annotations

import argparse
import os
import sys

from proposal_ai_agent.application.auth.users import (
    ApprovalStatus,
    Role,
    count_users,
    create_user,
    get_user_by_email,
)
from proposal_ai_agent.application.config import get_settings, reset_settings_cache
from proposal_ai_agent.application.persistence.db import ensure_database, reset_db_state
from proposal_ai_agent.application.services.audit_service import record_audit_event


class BootstrapError(RuntimeError):
    pass


def bootstrap_admin_from_env() -> dict[str, str]:
    email = os.environ.get("PROPOSAL_APP_BOOTSTRAP_ADMIN_EMAIL", "").strip()
    password = os.environ.get("PROPOSAL_APP_BOOTSTRAP_ADMIN_PASSWORD", "")
    name = os.environ.get("PROPOSAL_APP_BOOTSTRAP_ADMIN_NAME", "").strip() or "Administrator"
    if not email or not password:
        raise BootstrapError(
            "Set PROPOSAL_APP_BOOTSTRAP_ADMIN_EMAIL and "
            "PROPOSAL_APP_BOOTSTRAP_ADMIN_PASSWORD (password is never logged)."
        )
    return bootstrap_admin(email=email, password=password, name=name)


def bootstrap_admin(*, email: str, password: str, name: str = "Administrator") -> dict[str, str]:
    ensure_database()
    existing = get_user_by_email(email)
    if existing is not None:
        if existing.role is Role.ADMIN:
            return {
                "status": "exists",
                "user_id": existing.id,
                "email": existing.email,
                "role": existing.role.value,
            }
        raise BootstrapError(f"user already exists with non-ADMIN role: {existing.role.value}")

    admin_count = count_users(role=Role.ADMIN)
    user = create_user(
        name=name,
        email=email,
        password=password,
        role=Role.ADMIN,
        approval_status=ApprovalStatus.APPROVED,
        is_active=True,
    )
    record_audit_event(
        action="ADMIN_BOOTSTRAP" if admin_count == 0 else "USER_CREATE",
        actor_user_id=user.id,
        entity_type="user",
        entity_id=user.id,
        metadata={"email": user.email, "role": user.role.value},
    )
    return {
        "status": "created",
        "user_id": user.id,
        "email": user.email,
        "role": user.role.value,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bootstrap an initial ADMIN user.")
    parser.add_argument(
        "--db-path",
        default=None,
        help="Optional override for PROPOSAL_APP_DB_PATH",
    )
    args = parser.parse_args(argv)
    if args.db_path:
        os.environ["PROPOSAL_APP_DB_PATH"] = args.db_path
        reset_settings_cache()
        reset_db_state()
    try:
        result = bootstrap_admin_from_env()
    except BootstrapError as error:
        print(f"bootstrap failed: {error}", file=sys.stderr)
        return 1
    # Never print password. Email/status only.
    print(f"bootstrap {result['status']}: email={result['email']} role={result['role']}")
    print(f"database: {get_settings().db_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
