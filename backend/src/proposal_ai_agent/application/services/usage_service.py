"""Provider-neutral usage ledger harvest and aggregation (application layer).

CANONICAL ACCOUNTING SOURCE
---------------------------
Per-call ``ProviderCallDiagnostics`` rows persisted on checkpoint slots
(``CheckpointStore`` / slot ``provider_diagnostics``).

Do NOT also harvest job-level ``engine_result.provider_usage`` aggregates —
those are sums of the same per-call diagnostics and would double-count.

Idempotency key: ``usage_events.attempt_ref`` (UNIQUE).
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from ..auth.users import UserRecord
from ..persistence.db import ensure_database, get_connection, transaction
from types import SimpleNamespace
from ..provider_accounting import diagnostic_usage
from .ownership_service import get_generation_job

logger = logging.getLogger(__name__)

# Providers that must never appear as paid / token-ledger usage.
NON_BILLABLE_PROVIDERS = frozenset(
    {
        "offline",
        "deterministic",
        "deterministic_offline",
        "e0",
        "e0_offline",
    }
)

USAGE_COLUMN_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("cache_creation_input_tokens", "INTEGER"),
    ("cache_read_input_tokens", "INTEGER"),
    ("provider_request_id", "TEXT"),
    ("metadata_json", "TEXT"),
)

USAGE_INDEX_SQL = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_events_attempt_ref
    ON usage_events(attempt_ref)
    WHERE attempt_ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_usage_events_job_id ON usage_events(job_id);
CREATE INDEX IF NOT EXISTS idx_usage_events_created_at ON usage_events(created_at);
CREATE INDEX IF NOT EXISTS idx_usage_events_user_created ON usage_events(user_id, created_at);
"""


def ensure_usage_schema() -> None:
    ensure_database()
    conn = get_connection()
    existing = {
        row[1] for row in conn.execute("PRAGMA table_info(usage_events)").fetchall()
    }
    for column, col_type in USAGE_COLUMN_MIGRATIONS:
        if column not in existing:
            conn.execute(f"ALTER TABLE usage_events ADD COLUMN {column} {col_type}")
    conn.executescript(USAGE_INDEX_SQL)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def is_billable_provider(provider: str | None) -> bool:
    if not provider:
        return False
    return provider.strip().casefold() not in NON_BILLABLE_PROVIDERS


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _metric_int(metrics: Mapping[str, Any], *keys: str) -> int | None:
    for key in keys:
        if key in metrics:
            return _optional_int(metrics.get(key))
    return None


def _attempt_ref(
    *,
    job_id: str,
    slot_id: str,
    ordinal: int,
    provider: str,
    model: str,
    prompt: int | None,
    candidate: int | None,
    thoughts: int | None,
    duration: float | None,
    request_id: str | None,
) -> str:
    """Build ledger identity for one diagnostic.

    Prefer Claude ``provider_request_id`` (message id). That identity is global for
    the provider+model+response triple so copied diagnostics / repeated harvests
    do not double-bill the same Anthropic response. Job attribution remains on
    the inserted row's ``job_id`` (first successful harvest wins billing).

    Without a response id, fall back to the checkpoint slot ordinal only. Token
    and duration mutations from streaming refinement must not mint a second row
    for the same diagnostic index. FORCE_SLOT appends diagnostics, so new calls
    receive new ordinals. Local UUID minting is intentionally not used here —
    missing Anthropic ids are not an exactly-once guarantee across restarts.
    """
    if request_id:
        return "v2:" + hashlib.sha256(
            json.dumps(
                [provider.casefold(), model, request_id],
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
    # Intentionally ignore prompt/candidate/thoughts/duration — mutable under stream refine.
    _ = (prompt, candidate, thoughts, duration)
    return f"v1:{job_id}:{slot_id}:{ordinal}"


def _is_duplicate_attempt_ref_error(error: BaseException) -> bool:
    """True only for UNIQUE failures on attempt_ref (column or unique index)."""
    import sqlite3

    if not isinstance(error, sqlite3.IntegrityError):
        return False
    message = str(error).casefold()
    # Accept "UNIQUE constraint failed: usage_events.attempt_ref" and index names
    # that include attempt_ref. Do not swallow other UNIQUE / CHECK / NOT NULL / FK.
    return "attempt_ref" in message


def _request_id_from_metrics(metrics: Mapping[str, Any] | None) -> str | None:
    if not metrics:
        return None
    for key in ("provider_request_id", "request_id", "response_id", "id"):
        raw = metrics.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None


def owned_billable_request_ids(job_id: str) -> set[str]:
    """Anthropic response ids whose primary billable ledger row belongs to this job."""
    ensure_usage_schema()
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT provider_request_id FROM usage_events
        WHERE job_id = ? AND provider_request_id IS NOT NULL
        """,
        (job_id,),
    ).fetchall()
    return {
        str(row["provider_request_id"])
        for row in rows
        if row["provider_request_id"]
    }


def _token_fields(call: Mapping[str, Any]) -> dict[str, int | None]:
    return {
        "input_tokens": call.get("input_tokens"),
        "output_tokens": call.get("output_tokens"),
        "total_tokens": call.get("total_tokens"),
        "cache_creation_input_tokens": call.get("cache_creation_input_tokens"),
        "cache_read_input_tokens": call.get("cache_read_input_tokens"),
    }


def _row_token_fields(row: Any) -> dict[str, int | None]:
    return {
        "input_tokens": row["input_tokens"],
        "output_tokens": row["output_tokens"],
        "total_tokens": row["total_tokens"],
        "cache_creation_input_tokens": row["cache_creation_input_tokens"]
        if "cache_creation_input_tokens" in row.keys()
        else None,
        "cache_read_input_tokens": row["cache_read_input_tokens"]
        if "cache_read_input_tokens" in row.keys()
        else None,
    }


def _usage_needs_finalization(existing: Any, call: Mapping[str, Any]) -> bool:
    """True when checkpoint carries finalized/more-complete usage than the ledger row."""
    metrics = call.get("provider_metrics") or {}
    stored = _row_token_fields(existing)
    incoming = _token_fields(call)
    try:
        prior_meta = json.loads(existing["metadata_json"] or "{}")
    except (TypeError, ValueError):
        prior_meta = {}
    if prior_meta.get("pricing_snapshot") != metrics.get("pricing_snapshot") or prior_meta.get("fx_snapshot") != metrics.get("fx_snapshot"):
        return False  # Never migrate a historical row to another price/FX snapshot.
    # Only refine records created by this pricing implementation. Legacy
    # measurements and estimates require an explicit migration decision.
    prior_version = prior_meta.get("pricing_calculation_version", "")
    if prior_version != "anthropic_uncached_v2_repository_rates" and not str(prior_version).startswith("anthropic_snapshot_v1:"):
        return False
    nested = metrics.get("cache_creation") or {}
    if not isinstance(nested, Mapping):
        nested = {}
    for flat, nested_key in (("cache_creation_5m_input_tokens", "ephemeral_5m_input_tokens"),
                             ("cache_creation_1h_input_tokens", "ephemeral_1h_input_tokens")):
        current = nested.get(nested_key, metrics.get(flat))
        if prior_meta.get(flat) is None and type(current) is int and current >= 0:
            return True
    if incoming == stored:
        return False
    if metrics.get("usage_finalized") is True:
        return True
    # More fields known than before, or stream counts moved toward a final total.
    for key, new_value in incoming.items():
        old_value = stored.get(key)
        if old_value is None and new_value is not None:
            return True
        if (
            isinstance(old_value, int)
            and isinstance(new_value, int)
            and new_value > old_value
        ):
            return True
    return False


def _apply_finalized_usage(
    conn: Any,
    *,
    existing: Any,
    call: Mapping[str, Any],
    priced: Mapping[str, Any],
    metadata: Mapping[str, Any],
) -> None:
    """Update token columns toward finalized Anthropic usage; preserve frozen costs."""
    try:
        prior_meta = json.loads(existing["metadata_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        prior_meta = {}
    if prior_meta.get("pricing_calculation_version") != priced.get("pricing_calculation_version"):
        return
    prior_state = str(prior_meta.get("usage_state") or "")
    tokens_changed = _row_token_fields(existing) != _token_fields(call)

    new_meta = dict(prior_meta)
    new_meta.update(metadata)
    new_meta["usage_finalized"] = bool(
        (call.get("provider_metrics") or {}).get("usage_finalized")
    )
    new_meta["finalized_from_checkpoint"] = True

    # Historical cost freeze: only rewrite estimated_cost when refining incomplete
    # usage, or when same pricing version finalizes token counts for this row.
    update_cost = False
    estimated_cost = existing["estimated_cost"]
    currency = existing["currency"]
    same_version = prior_meta.get("pricing_calculation_version") == priced.get(
        "pricing_calculation_version"
    ) or not prior_meta.get("pricing_calculation_version")
    if estimated_cost is None or prior_state in {"PARTIAL", "UNKNOWN", ""}:
        update_cost = True
    elif (
        same_version
        and priced.get("usage_state") == "MEASURED"
        and priced.get("estimated_total_cost_usd") is not None
    ):
        update_cost = True

    if update_cost:
        estimated_cost = priced.get("estimated_total_cost_usd")
        currency = "USD" if estimated_cost is not None else None

    conn.execute(
        """
        UPDATE usage_events SET
            input_tokens = ?,
            output_tokens = ?,
            total_tokens = ?,
            cache_creation_input_tokens = ?,
            cache_read_input_tokens = ?,
            estimated_cost = ?,
            currency = ?,
            metadata_json = ?
        WHERE id = ?
        """,
        (
            call.get("input_tokens"),
            call.get("output_tokens"),
            call.get("total_tokens"),
            call.get("cache_creation_input_tokens"),
            call.get("cache_read_input_tokens"),
            estimated_cost,
            currency,
            json.dumps(new_meta, separators=(",", ":")),
            existing["id"],
        ),
    )


def _extract_calls_from_checkpoint(job_dir: Path, job_id: str) -> list[dict[str, Any]]:
    checkpoint_dir = job_dir / "checkpoints"
    if not checkpoint_dir.is_dir():
        return []
    try:
        from proposal_ai_agent.template_architecture.checkpoint import CheckpointStore

        store = CheckpointStore(checkpoint_dir)
        checkpoint = store.load(job_id)
    except Exception:  # noqa: BLE001 — harvest must not break pages
        logger.exception("checkpoint load failed for usage harvest job=%s", job_id)
        return []

    calls: list[dict[str, Any]] = []
    for slot_id, slot in checkpoint.slots.items():
        for ordinal, diagnostic in enumerate(slot.provider_diagnostics):
            metrics = dict(diagnostic.provider_metrics or {})
            request_id = None
            for key in ("provider_request_id", "request_id", "response_id", "id"):
                raw = metrics.get(key)
                if isinstance(raw, str) and raw.strip():
                    request_id = raw.strip()
                    break
            calls.append(
                {
                    "slot_id": slot_id,
                    "ordinal": ordinal,
                    "provider": diagnostic.provider,
                    "model": diagnostic.model,
                    "input_tokens": diagnostic.prompt_token_count,
                    "output_tokens": diagnostic.candidate_token_count,
                    "total_tokens": diagnostic.total_token_count,
                    "thinking_tokens": diagnostic.thoughts_token_count,
                    "cache_creation_input_tokens": _metric_int(
                        metrics,
                        "cache_creation_input_tokens",
                        "cache_creation_input_token_count",
                    ),
                    "cache_creation_5m_input_tokens": _metric_int(
                        metrics,
                        "cache_creation_5m_input_tokens",
                    ),
                    "cache_creation_1h_input_tokens": _metric_int(
                        metrics,
                        "cache_creation_1h_input_tokens",
                    ),
                    "cache_read_input_tokens": _metric_int(
                        metrics,
                        "cache_read_input_tokens",
                        "cache_read_input_token_count",
                        "cached_token_count",
                    ),
                    "provider_request_id": request_id,
                    "duration": diagnostic.request_duration_seconds,
                    "provider_attempt_count": diagnostic.provider_attempt_count,
                    "completion_status": (
                        diagnostic.completion_status.value
                        if hasattr(diagnostic.completion_status, "value")
                        else str(diagnostic.completion_status)
                    ),
                    "stop_reason": metrics.get("stop_reason") or diagnostic.raw_finish_reason,
                    "provider_metrics": metrics,
                }
            )
    return calls


def harvest_job_usage(*, job_id: str, jobs_root: Path) -> int:
    """Harvest per-call diagnostics into usage_events. Returns rows inserted.

    Idempotent: duplicate ``attempt_ref`` inserts are ignored. Same Claude
    ``provider_request_id`` is billed once globally (first harvest owns the
    row). Re-harvest on the owning job updates token columns toward finalized
    Anthropic usage; cross-job copies are not charged. Offline/deterministic
    providers are skipped (never paid usage).
    """
    ensure_usage_schema()
    job = get_generation_job(job_id)
    if job is None:
        return 0

    job_dir = (jobs_root / job_id).resolve()
    if not job_dir.is_dir() or job_dir.parent.resolve() != jobs_root.resolve():
        return 0

    calls = _extract_calls_from_checkpoint(job_dir, job_id)
    if not calls:
        return 0

    inserted = 0
    now = _iso(_utc_now())
    with transaction() as conn:
        for call in calls:
            provider = str(call["provider"])
            if not is_billable_provider(provider):
                continue
            attempt_ref = _attempt_ref(
                job_id=job_id,
                slot_id=str(call["slot_id"]),
                ordinal=int(call["ordinal"]),
                provider=provider,
                model=str(call["model"]),
                prompt=call.get("input_tokens"),
                candidate=call.get("output_tokens"),
                thoughts=call.get("thinking_tokens"),
                duration=call.get("duration"),
                request_id=call.get("provider_request_id"),
            )
            existing = conn.execute(
                "SELECT * FROM usage_events WHERE attempt_ref = ?",
                (attempt_ref,),
            ).fetchone()
            if existing is None and call.get("provider_request_id"):
                # Preserve already harvested v1 estimates: never reinsert them.
                existing = conn.execute(
                    """
                    SELECT * FROM usage_events
                    WHERE provider_request_id = ? AND lower(provider) = ? AND model = ?
                    """,
                    (
                        call["provider_request_id"],
                        provider.casefold(),
                        str(call["model"]),
                    ),
                ).fetchone()

            metadata = {
                "slot_id": call["slot_id"],
                "ordinal": call["ordinal"],
                "thinking_tokens": call.get("thinking_tokens"),
                "provider_attempt_count": call.get("provider_attempt_count"),
                "completion_status": call.get("completion_status"),
                "stop_reason": call.get("stop_reason"),
                "cache_creation_5m_input_tokens": call.get(
                    "cache_creation_5m_input_tokens"
                ),
                "cache_creation_1h_input_tokens": call.get(
                    "cache_creation_1h_input_tokens"
                ),
                "canonical_source": "checkpoint.provider_diagnostics",
                "usage_finalized": bool(
                    (call.get("provider_metrics") or {}).get("usage_finalized")
                ),
            }
            priced = diagnostic_usage(
                SimpleNamespace(
                    provider=provider,
                    model=str(call["model"]),
                    prompt_token_count=call.get("input_tokens"),
                    candidate_token_count=call.get("output_tokens"),
                    total_token_count=call.get("total_tokens"),
                    provider_metrics=call.get("provider_metrics") or {},
                )
            )
            metadata.update(priced)

            if existing is not None:
                owner_job = existing["job_id"]
                if owner_job != job_id:
                    # Copied diagnostic into an independent job: do not charge.
                    continue
                if _usage_needs_finalization(existing, call):
                    _apply_finalized_usage(
                        conn,
                        existing=existing,
                        call=call,
                        priced=priced,
                        metadata=metadata,
                    )
                continue

            estimated_cost = priced["estimated_total_cost_usd"]
            currency = "USD" if estimated_cost is not None else None

            event_id = uuid4().hex
            try:
                conn.execute(
                    """
                    INSERT INTO usage_events (
                        id, user_id, proposal_id, job_id, provider, model,
                        input_tokens, output_tokens, total_tokens,
                        estimated_cost, currency, attempt_ref, created_at,
                        cache_creation_input_tokens, cache_read_input_tokens,
                        provider_request_id, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event_id,
                        job.user_id,
                        job.proposal_id,
                        job_id,
                        provider,
                        str(call["model"]),
                        call.get("input_tokens"),
                        call.get("output_tokens"),
                        call.get("total_tokens"),
                        estimated_cost,
                        currency,
                        attempt_ref,
                        now,
                        call.get("cache_creation_input_tokens"),
                        call.get("cache_read_input_tokens"),
                        call.get("provider_request_id"),
                        json.dumps(metadata, separators=(",", ":")),
                    ),
                )
            except Exception as error:  # noqa: BLE001 — narrow attempt_ref only
                if _is_duplicate_attempt_ref_error(error):
                    continue
                raise
            inserted += 1
    return inserted


def harvest_owned_jobs_for_user(user: UserRecord, *, jobs_root: Path, limit: int = 200) -> int:
    """Catch-up harvest for the caller's owned jobs only (SQLite list, then FS read)."""
    ensure_usage_schema()
    conn = get_connection()
    rows = conn.execute(
        "SELECT id FROM generation_jobs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
        (user.id, limit),
    ).fetchall()
    total = 0
    for row in rows:
        total += harvest_job_usage(job_id=row["id"], jobs_root=jobs_root)
    return total


@dataclass(frozen=True)
class UsageTotals:
    documents: int
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    estimated_cost: float | None
    currency: str | None
    usage_state: str = "UNKNOWN"
    known_cost_subtotal: float | None = None
    known_input_tokens_subtotal: int | None = None
    known_output_tokens_subtotal: int | None = None
    known_total_tokens_subtotal: int | None = None


@dataclass(frozen=True)
class DocumentUsageRow:
    proposal_id: str
    proposal_title: str | None
    template_id: str
    template_version: str
    job_id: str
    provider: str | None
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    estimated_cost: float | None
    created_at: str


def _week_start(now: datetime) -> datetime:
    local = now.astimezone(timezone.utc)
    monday = local - timedelta(days=local.weekday())
    return monday.replace(hour=0, minute=0, second=0, microsecond=0)


def _month_start(now: datetime) -> datetime:
    local = now.astimezone(timezone.utc)
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _sum_nullable(values: list[int | None]) -> int | None:
    """Sum only when every value is known. Any NULL → unknown (None), never 0."""
    if not values:
        return None
    if any(v is None for v in values):
        return None
    return sum(values)


def _sum_cost_when_known(values: list[float | None]) -> tuple[float | None, str | None]:
    """Sum estimated_cost only when every row has a known cost; else (None, None)."""
    if not values:
        return None, None
    if any(v is None for v in values):
        return None, None
    return float(sum(values)), None


def _aggregate_events(rows: list[Any]) -> UsageTotals:
    docs = {row["job_id"] for row in rows if row["job_id"]}
    cost, currency = _sum_cost_when_known(
        [row["estimated_cost"] if "estimated_cost" in row.keys() else None for row in rows]
    )
    # Currency only when a single known currency is shared across all rows.
    currencies = {
        row["currency"]
        for row in rows
        if "currency" in row.keys() and row["currency"]
    }
    if cost is not None and len(currencies) == 1:
        currency = next(iter(currencies))
    elif cost is not None:
        currency = None
    def known_subtotal(key):
        values = [row[key] for row in rows if key in row.keys() and row[key] is not None]
        return sum(values) if values else None
    state = "UNKNOWN"
    if rows:
        fields = ("input_tokens", "output_tokens", "total_tokens", "estimated_cost")
        if all(all(row[key] is not None for key in fields) for row in rows):
            state = "MEASURED"
        elif any(any(row[key] is not None for key in fields) for row in rows):
            state = "PARTIAL"
    return UsageTotals(
        documents=len(docs),
        input_tokens=_sum_nullable([row["input_tokens"] for row in rows]),
        output_tokens=_sum_nullable([row["output_tokens"] for row in rows]),
        total_tokens=_sum_nullable([row["total_tokens"] for row in rows]),
        estimated_cost=cost,
        currency=currency,
        usage_state=state,
        known_cost_subtotal=known_subtotal("estimated_cost"),
        known_input_tokens_subtotal=known_subtotal("input_tokens"),
        known_output_tokens_subtotal=known_subtotal("output_tokens"),
        known_total_tokens_subtotal=known_subtotal("total_tokens"),
    )


def _fetch_user_events(user_id: str, *, since: str | None = None) -> list[Any]:
    ensure_usage_schema()
    conn = get_connection()
    if since is None:
        return list(
            conn.execute(
                "SELECT * FROM usage_events WHERE user_id = ?",
                (user_id,),
            ).fetchall()
        )
    return list(
        conn.execute(
            "SELECT * FROM usage_events WHERE user_id = ? AND created_at >= ?",
            (user_id, since),
        ).fetchall()
    )


def usage_summary_for_user(user: UserRecord) -> dict[str, UsageTotals]:
    """Personal usage summary — always scoped to ``user.id`` (ADMIN included)."""
    now = _utc_now()
    week_from = _iso(_week_start(now))
    month_from = _iso(_month_start(now))
    return {
        "week": _aggregate_events(_fetch_user_events(user.id, since=week_from)),
        "month": _aggregate_events(_fetch_user_events(user.id, since=month_from)),
        "all_time": _aggregate_events(_fetch_user_events(user.id)),
    }


def usage_summary_for_user_id(user_id: str) -> dict[str, UsageTotals]:
    """Admin detail — usage for an arbitrary user_id from UsageEvent ledger."""
    now = _utc_now()
    week_from = _iso(_week_start(now))
    month_from = _iso(_month_start(now))
    return {
        "week": _aggregate_events(_fetch_user_events(user_id, since=week_from)),
        "month": _aggregate_events(_fetch_user_events(user_id, since=month_from)),
        "all_time": _aggregate_events(_fetch_user_events(user_id)),
    }


def document_usage_rows(user: UserRecord, *, limit: int = 100) -> list[DocumentUsageRow]:
    ensure_usage_schema()
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT
            ue.job_id AS job_id,
            ue.proposal_id AS proposal_id,
            p.title AS proposal_title,
            p.template_id AS template_id,
            p.template_version AS template_version,
            MAX(ue.provider) AS provider,
            MAX(ue.model) AS model,
            SUM(ue.input_tokens) AS input_tokens_sum,
            SUM(CASE WHEN ue.input_tokens IS NULL THEN 1 ELSE 0 END) AS input_nulls,
            SUM(ue.output_tokens) AS output_tokens_sum,
            SUM(CASE WHEN ue.output_tokens IS NULL THEN 1 ELSE 0 END) AS output_nulls,
            SUM(ue.total_tokens) AS total_tokens_sum,
            SUM(CASE WHEN ue.total_tokens IS NULL THEN 1 ELSE 0 END) AS total_nulls,
            SUM(ue.estimated_cost) AS cost_sum,
            SUM(CASE WHEN ue.estimated_cost IS NULL THEN 1 ELSE 0 END) AS cost_nulls,
            COUNT(*) AS event_count,
            MAX(ue.created_at) AS created_at
        FROM usage_events ue
        LEFT JOIN proposals p ON p.id = ue.proposal_id
        WHERE ue.user_id = ?
        GROUP BY ue.job_id, ue.proposal_id, p.title, p.template_id, p.template_version
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (user.id, limit),
    ).fetchall()

    result: list[DocumentUsageRow] = []
    for row in rows:
        # If any constituent token is NULL, SQLite SUM skips NULLs — that would
        # convert unknown→partial sum. Require all events known for a field.
        event_count = int(row["event_count"] or 0)
        input_tokens = (
            int(row["input_tokens_sum"])
            if event_count and int(row["input_nulls"] or 0) == 0 and row["input_tokens_sum"] is not None
            else None
        )
        output_tokens = (
            int(row["output_tokens_sum"])
            if event_count and int(row["output_nulls"] or 0) == 0 and row["output_tokens_sum"] is not None
            else None
        )
        total_tokens = (
            int(row["total_tokens_sum"])
            if event_count and int(row["total_nulls"] or 0) == 0 and row["total_tokens_sum"] is not None
            else None
        )
        estimated_cost = (
            float(row["cost_sum"])
            if event_count and int(row["cost_nulls"] or 0) == 0 and row["cost_sum"] is not None
            else None
        )
        result.append(
            DocumentUsageRow(
                proposal_id=row["proposal_id"] or "",
                proposal_title=row["proposal_title"],
                template_id=row["template_id"] or "—",
                template_version=row["template_version"] or "—",
                job_id=row["job_id"] or "",
                provider=row["provider"],
                model=row["model"],
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
                estimated_cost=estimated_cost,
                created_at=row["created_at"] or "",
            )
        )
    return result


@dataclass(frozen=True)
class ProviderModelBreakdownRow:
    provider: str | None
    model: str | None
    event_count: int
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    cache_creation_input_tokens: int | None
    cache_read_input_tokens: int | None
    estimated_cost: float | None


@dataclass(frozen=True)
class AdminUserUsageRow:
    user_id: str
    name: str
    email: str
    role: str
    approval_status: str
    is_active: bool
    last_login_at: str | None
    created_at: str
    document_count: int
    week_tokens: int | None
    month_tokens: int | None
    estimated_cost: float | None
    currency: str | None


def provider_model_breakdown_for_user_id(user_id: str) -> list[ProviderModelBreakdownRow]:
    """All-time provider/model rollup from UsageEvent (strict NULL token semantics)."""
    ensure_usage_schema()
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT
            provider,
            model,
            COUNT(*) AS event_count,
            SUM(input_tokens) AS input_sum,
            SUM(CASE WHEN input_tokens IS NULL THEN 1 ELSE 0 END) AS input_nulls,
            SUM(output_tokens) AS output_sum,
            SUM(CASE WHEN output_tokens IS NULL THEN 1 ELSE 0 END) AS output_nulls,
            SUM(total_tokens) AS total_sum,
            SUM(CASE WHEN total_tokens IS NULL THEN 1 ELSE 0 END) AS total_nulls,
            SUM(cache_creation_input_tokens) AS cache_create_sum,
            SUM(CASE WHEN cache_creation_input_tokens IS NULL THEN 1 ELSE 0 END) AS cache_create_nulls,
            SUM(cache_read_input_tokens) AS cache_read_sum,
            SUM(CASE WHEN cache_read_input_tokens IS NULL THEN 1 ELSE 0 END) AS cache_read_nulls,
            SUM(estimated_cost) AS cost_sum,
            SUM(CASE WHEN estimated_cost IS NULL THEN 1 ELSE 0 END) AS cost_nulls
        FROM usage_events
        WHERE user_id = ?
        GROUP BY provider, model
        ORDER BY provider ASC, model ASC
        """,
        (user_id,),
    ).fetchall()

    result: list[ProviderModelBreakdownRow] = []
    for row in rows:
        count = int(row["event_count"] or 0)

        def _field(sum_key: str, null_key: str) -> int | None:
            if count == 0 or int(row[null_key] or 0) != 0 or row[sum_key] is None:
                return None
            return int(row[sum_key])

        cost = None
        if count and int(row["cost_nulls"] or 0) == 0 and row["cost_sum"] is not None:
            cost = float(row["cost_sum"])
        result.append(
            ProviderModelBreakdownRow(
                provider=row["provider"],
                model=row["model"],
                event_count=count,
                input_tokens=_field("input_sum", "input_nulls"),
                output_tokens=_field("output_sum", "output_nulls"),
                total_tokens=_field("total_sum", "total_nulls"),
                cache_creation_input_tokens=_field("cache_create_sum", "cache_create_nulls"),
                cache_read_input_tokens=_field("cache_read_sum", "cache_read_nulls"),
                estimated_cost=cost,
            )
        )
    return result


def admin_users_usage_rows(*, limit: int = 500) -> list[AdminUserUsageRow]:
    """SQLite directory of all users with doc counts and week/month token totals."""
    from ..auth.users import list_users

    ensure_usage_schema()
    users = list_users(limit=limit)
    now = _utc_now()
    week_from = _iso(_week_start(now))
    month_from = _iso(_month_start(now))
    conn = get_connection()

    rows: list[AdminUserUsageRow] = []
    for user in users:
        doc_count = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM proposals WHERE user_id = ?",
                (user.id,),
            ).fetchone()["c"]
        )
        week = _aggregate_events(_fetch_user_events(user.id, since=week_from))
        month = _aggregate_events(_fetch_user_events(user.id, since=month_from))
        # Prefer month cost when fully known; otherwise week; else None.
        cost = month.estimated_cost if month.estimated_cost is not None else week.estimated_cost
        currency = month.currency if month.estimated_cost is not None else week.currency
        rows.append(
            AdminUserUsageRow(
                user_id=user.id,
                name=user.name,
                email=user.email,
                role=user.role.value,
                approval_status=user.approval_status.value,
                is_active=user.is_active,
                last_login_at=user.last_login_at,
                created_at=user.created_at,
                document_count=doc_count,
                week_tokens=week.total_tokens,
                month_tokens=month.total_tokens,
                estimated_cost=cost,
                currency=currency,
            )
        )
    return rows


def insert_usage_event_for_tests(**fields: Any) -> str:
    """Test helper — does not bypass billable checks; caller supplies fields."""
    ensure_usage_schema()
    event_id = fields.get("id") or uuid4().hex
    with transaction() as conn:
        conn.execute(
            """
            INSERT INTO usage_events (
                id, user_id, proposal_id, job_id, provider, model,
                input_tokens, output_tokens, total_tokens,
                estimated_cost, currency, attempt_ref, created_at,
                cache_creation_input_tokens, cache_read_input_tokens,
                provider_request_id, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                fields["user_id"],
                fields.get("proposal_id"),
                fields.get("job_id"),
                fields.get("provider"),
                fields.get("model"),
                fields.get("input_tokens"),
                fields.get("output_tokens"),
                fields.get("total_tokens"),
                fields.get("estimated_cost"),
                fields.get("currency"),
                fields.get("attempt_ref"),
                fields.get("created_at") or _iso(_utc_now()),
                fields.get("cache_creation_input_tokens"),
                fields.get("cache_read_input_tokens"),
                fields.get("provider_request_id"),
                fields.get("metadata_json"),
            ),
        )
    return event_id
