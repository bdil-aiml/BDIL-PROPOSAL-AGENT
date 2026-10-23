"""Application authentication package."""

from .csrf import ensure_csrf_in_session, extract_csrf_from_request, validate_csrf
from .passwords import hash_password, verify_password
from .service import (
    AuthError,
    authenticate_user,
    get_current_user,
    public_user_dict,
    require_admin,
    require_authenticated_user,
)
from .session import clear_session, read_session, write_session
from .users import (
    ApprovalStatus,
    Role,
    UserRecord,
    create_user,
    get_user_by_email,
    get_user_by_id,
)

__all__ = [
    "ApprovalStatus",
    "AuthError",
    "Role",
    "UserRecord",
    "authenticate_user",
    "clear_session",
    "create_user",
    "ensure_csrf_in_session",
    "extract_csrf_from_request",
    "get_current_user",
    "get_user_by_email",
    "get_user_by_id",
    "hash_password",
    "public_user_dict",
    "read_session",
    "require_admin",
    "require_authenticated_user",
    "validate_csrf",
    "verify_password",
    "write_session",
]
