"""Password hashing helpers (Argon2id via pwdlib). Isolated from web routes."""

from __future__ import annotations

from pwdlib import PasswordHash

_hasher = PasswordHash.recommended()


def hash_password(password: str) -> str:
    if not isinstance(password, str) or not password:
        raise ValueError("password must be a non-empty string")
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    if not password or not password_hash:
        return False
    try:
        return _hasher.verify(password, password_hash)
    except Exception:  # noqa: BLE001 — treat any verify error as failure
        return False
