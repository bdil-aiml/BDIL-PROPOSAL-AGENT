"""User roles, approval status, and records for application authentication."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from ..persistence.db import ensure_database, get_connection, transaction
from .passwords import hash_password, verify_password

MIN_PASSWORD_LENGTH = 8


class Role(str, Enum):
    USER = "USER"
    ADMIN = "ADMIN"


class ApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


AuthFailureReason = Literal["invalid", "pending", "denied"]


@dataclass(frozen=True)
class AuthOutcome:
    """Password-verified login result without leaking account details."""

    user: UserRecord | None = None
    failure: AuthFailureReason | None = None

    @property
    def ok(self) -> bool:
        return self.user is not None and self.failure is None


@dataclass(frozen=True)
class UserRecord:
    id: str
    name: str
    email: str
    role: Role
    approval_status: ApprovalStatus
    is_active: bool
    created_at: str
    updated_at: str
    last_login_at: str | None
    password_hash: str

    @property
    def initials(self) -> str:
        parts = [p for p in self.name.replace("_", " ").split() if p]
        if not parts:
            return "U"
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[-1][0]).upper()

    @property
    def may_access_application(self) -> bool:
        return (
            self.is_active
            and self.approval_status is ApprovalStatus.APPROVED
        )


def normalize_email(email: str) -> str:
    return (email or "").strip().casefold()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_user(row: Any) -> UserRecord:
    raw_approval = row["approval_status"] if "approval_status" in row.keys() else "APPROVED"
    try:
        approval = ApprovalStatus(raw_approval or "APPROVED")
    except ValueError:
        approval = ApprovalStatus.APPROVED
    return UserRecord(
        id=row["id"],
        name=row["name"],
        email=row["email"],
        role=Role(row["role"]),
        approval_status=approval,
        is_active=bool(row["is_active"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_login_at=row["last_login_at"],
        password_hash=row["password_hash"],
    )


def create_user(
    *,
    name: str,
    email: str,
    password: str,
    role: Role,
    user_id: str | None = None,
    approval_status: ApprovalStatus = ApprovalStatus.APPROVED,
    is_active: bool = True,
) -> UserRecord:
    """Create a user. Bootstrap/tests default to APPROVED + active."""
    ensure_database()
    cleaned_name = (name or "").strip()
    cleaned_email = (email or "").strip()
    if not cleaned_name:
        raise ValueError("name is required")
    if not cleaned_email or "@" not in cleaned_email:
        raise ValueError("valid email is required")
    if role not in {Role.USER, Role.ADMIN}:
        raise ValueError("role must be USER or ADMIN")
    if approval_status not in {
        ApprovalStatus.PENDING,
        ApprovalStatus.APPROVED,
        ApprovalStatus.REJECTED,
    }:
        raise ValueError("invalid approval_status")
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    uid = user_id or uuid4().hex
    now = _utc_now()
    password_hash = hash_password(password)
    with transaction() as conn:
        conn.execute(
            """
            INSERT INTO users (
                id, name, email, email_normalized, password_hash,
                role, approval_status, is_active, created_at, updated_at, last_login_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                uid,
                cleaned_name,
                cleaned_email,
                normalize_email(cleaned_email),
                password_hash,
                role.value,
                approval_status.value,
                1 if is_active else 0,
                now,
                now,
            ),
        )
    user = get_user_by_id(uid)
    assert user is not None
    return user


def register_public_signup(
    *,
    name: str,
    email: str,
    password: str,
    password_confirm: str,
) -> UserRecord:
    """Public signup: always USER + PENDING + inactive. Role is never client-controlled."""
    if (password or "") != (password_confirm or ""):
        raise ValueError("passwords do not match")
    if get_user_by_email(email) is not None:
        raise ValueError("email already registered")
    try:
        return create_user(
            name=name,
            email=email,
            password=password,
            role=Role.USER,
            approval_status=ApprovalStatus.PENDING,
            is_active=False,
        )
    except Exception as error:  # noqa: BLE001 — unique constraint race
        if "UNIQUE" in str(error).upper() or "unique" in str(error).lower():
            raise ValueError("email already registered") from error
        raise


def get_user_by_id(user_id: str) -> UserRecord | None:
    ensure_database()
    conn = get_connection()
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _row_to_user(row) if row else None


def get_user_by_email(email: str) -> UserRecord | None:
    ensure_database()
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM users WHERE email_normalized = ?",
        (normalize_email(email),),
    ).fetchone()
    return _row_to_user(row) if row else None


def count_users(*, role: Role | None = None) -> int:
    ensure_database()
    conn = get_connection()
    if role is None:
        row = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM users WHERE role = ?",
            (role.value,),
        ).fetchone()
    return int(row["c"])


def count_active_admins(*, excluding_user_id: str | None = None) -> int:
    """Count APPROVED + active ADMIN accounts (last-admin protection)."""
    ensure_database()
    conn = get_connection()
    if excluding_user_id:
        row = conn.execute(
            """
            SELECT COUNT(*) AS c FROM users
            WHERE role = 'ADMIN'
              AND is_active = 1
              AND approval_status = 'APPROVED'
              AND id != ?
            """,
            (excluding_user_id,),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT COUNT(*) AS c FROM users
            WHERE role = 'ADMIN'
              AND is_active = 1
              AND approval_status = 'APPROVED'
            """
        ).fetchone()
    return int(row["c"])


def list_users(*, limit: int = 500) -> list[UserRecord]:
    """Return users ordered by name (admin directory)."""
    ensure_database()
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT * FROM users
        ORDER BY name COLLATE NOCASE ASC, email COLLATE NOCASE ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [_row_to_user(row) for row in rows]


# Precomputed Argon2id hash used only to keep unknown-email verify work similar.
_DUMMY_PASSWORD_HASH = hash_password("bdil-auth-timing-pad-not-a-real-password")


def authenticate_with_status(email: str, password: str) -> AuthOutcome:
    """Verify credentials then enforce approval/active gates with safe reasons."""
    user = get_user_by_email(email)
    if user is None:
        verify_password(password or " ", _DUMMY_PASSWORD_HASH)
        return AuthOutcome(failure="invalid")
    if not verify_password(password, user.password_hash):
        return AuthOutcome(failure="invalid")
    if user.approval_status is ApprovalStatus.PENDING:
        return AuthOutcome(failure="pending")
    if (
        user.approval_status is ApprovalStatus.REJECTED
        or not user.is_active
        or user.approval_status is not ApprovalStatus.APPROVED
    ):
        return AuthOutcome(failure="denied")
    return AuthOutcome(user=user)


def authenticate_user(email: str, password: str) -> UserRecord | None:
    """Return the approved active user on success; otherwise None."""
    outcome = authenticate_with_status(email, password)
    return outcome.user


def touch_last_login(user_id: str) -> None:
    ensure_database()
    now = _utc_now()
    with transaction() as conn:
        conn.execute(
            "UPDATE users SET last_login_at = ?, updated_at = ? WHERE id = ?",
            (now, now, user_id),
        )


def set_user_active(user_id: str, *, is_active: bool) -> None:
    ensure_database()
    now = _utc_now()
    with transaction() as conn:
        conn.execute(
            "UPDATE users SET is_active = ?, updated_at = ? WHERE id = ?",
            (1 if is_active else 0, now, user_id),
        )


def set_approval_status(
    user_id: str,
    *,
    approval_status: ApprovalStatus,
    is_active: bool,
) -> UserRecord:
    ensure_database()
    now = _utc_now()
    with transaction() as conn:
        conn.execute(
            """
            UPDATE users
            SET approval_status = ?, is_active = ?, updated_at = ?
            WHERE id = ?
            """,
            (approval_status.value, 1 if is_active else 0, now, user_id),
        )
    user = get_user_by_id(user_id)
    assert user is not None
    return user


def set_user_role(user_id: str, *, role: Role) -> UserRecord:
    ensure_database()
    now = _utc_now()
    with transaction() as conn:
        conn.execute(
            "UPDATE users SET role = ?, updated_at = ? WHERE id = ?",
            (role.value, now, user_id),
        )
    user = get_user_by_id(user_id)
    assert user is not None
    return user


def public_user_dict(user: UserRecord) -> dict[str, Any]:
    """Safe user projection for templates (never includes password_hash)."""
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role.value,
        "approval_status": user.approval_status.value,
        "is_active": user.is_active,
        "initials": user.initials,
        "is_admin": user.role is Role.ADMIN,
    }
