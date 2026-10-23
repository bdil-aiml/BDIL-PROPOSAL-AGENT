"""Proposed owner-scoped HTTP replay reservation; no automatic retry/recovery."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from uuid import uuid4

from ..persistence.db import ensure_database, get_connection, transaction
from .exceptions import raise_app_error


@dataclass(frozen=True)
class Reservation:
    job_id: str
    state: str
    created: bool


def _digest(key: str) -> str:
    if not key or len(key) > 128 or any(ord(char) < 33 or ord(char) > 126 for char in key):
        raise_app_error('VALIDATION_ERROR', message='Idempotency-Key must contain 1–128 visible ASCII characters.')
    return hashlib.sha256(key.encode('ascii')).hexdigest()


def reserve(user_id: str, key: str, request_hash: str) -> Reservation:
    key_hash = _digest(key)
    ensure_database()
    get_connection().execute('''CREATE TABLE IF NOT EXISTS request_idempotency (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        key_hash TEXT NOT NULL, request_hash TEXT NOT NULL, job_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('PENDING','READY','FAILED')),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY(user_id, key_hash))''')
    now = datetime.now(timezone.utc).isoformat()
    job_id = uuid4().hex
    with transaction() as conn:
        # Write before reading: concurrent identical claims serialize in SQLite.
        inserted = conn.execute('''INSERT INTO request_idempotency
            (user_id,key_hash,request_hash,job_id,state,created_at,updated_at)
            VALUES (?,?,?,?,'PENDING',?,?) ON CONFLICT(user_id,key_hash) DO NOTHING''',
            (user_id, key_hash, request_hash, job_id, now, now)).rowcount == 1
        row = conn.execute('''SELECT job_id,state,request_hash FROM request_idempotency
            WHERE user_id=? AND key_hash=?''', (user_id, key_hash)).fetchone()
        if row['request_hash'] != request_hash:
            raise_app_error('IDEMPOTENCY_CONFLICT', message='This Idempotency-Key belongs to a different request.')
        return Reservation(row['job_id'], row['state'], inserted)


def finish(user_id: str, key: str, job_id: str, state: str) -> None:
    if state not in {'READY', 'FAILED'}:
        raise ValueError('invalid reservation completion')
    with transaction() as conn:
        conn.execute('''UPDATE request_idempotency SET state=?,updated_at=?
            WHERE user_id=? AND key_hash=? AND job_id=? AND state='PENDING' ''',
            (state, datetime.now(timezone.utc).isoformat(), user_id, _digest(key), job_id))
