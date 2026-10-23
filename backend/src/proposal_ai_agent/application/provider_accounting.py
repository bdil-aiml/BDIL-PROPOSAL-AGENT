"""Claude-first review accounting. Historical ledger rows are never recalculated.

Non-Claude providers remain visible for usage honesty but are never priced with
Claude rates. Other providers' adapters and rate cards are intentionally out of
scope for this correction.
"""
from __future__ import annotations

from typing import Any, Mapping

from .anthropic_pricing import _count, compute_anthropic_call_cost

VERSION = "provider_usage_v2"
CLAUDE_RATE_CARD_MODEL = "claude-sonnet-5"


def strict_sum(values):
    values = list(values)
    return sum(values) if values and all(v is not None for v in values) else None


def diagnostic_usage(diag) -> dict[str, Any]:
    """Return independent usage_state and pricing_status for one diagnostic."""
    metrics = dict(diag.provider_metrics or {})
    provider = (diag.provider or "").casefold()
    inp = _count(diag.prompt_token_count)
    out = _count(diag.candidate_token_count)
    read = _count(metrics.get("cache_read_input_tokens", metrics.get("cached_token_count")))
    write = _count(metrics.get("cache_creation_input_tokens"))
    total = _count(diag.total_token_count)
    cost = subtotal = None
    usage_state = "UNKNOWN"
    pricing_status = "UNKNOWN"
    priced: dict[str, Any] = {
        "pricing_calculation_version": VERSION,
        "pricing_status": pricing_status,
    }

    snapshot = metrics.get("pricing_snapshot")
    valid_snapshot = isinstance(snapshot, Mapping) and snapshot.get("model") == diag.model and str(snapshot.get("source", "")).startswith("https://")
    snapshot_rates = snapshot.get("rates_usd_per_m") if valid_snapshot else None
    if provider in {"anthropic", "claude"}:
        if snapshot is not None and valid_snapshot:
            try:
                compute_anthropic_call_cost(rates_usd_per_m=snapshot_rates)
                valid_snapshot = isinstance(snapshot_rates, Mapping)
            except (TypeError, ValueError):
                valid_snapshot = False
        call = compute_anthropic_call_cost(
            input_tokens=inp,
            output_tokens=out,
            cache_creation_input_tokens=write,
            cache_read_input_tokens=read,
            usage=metrics,
            rates_usd_per_m=snapshot_rates if valid_snapshot else None,
        )
        inp = call.standard_input_tokens
        out = call.output_tokens
        read = call.cache_read_input_tokens
        write = call.cache_creation_input_tokens
        total = strict_sum([inp, out, read, write])
        usage_state = call.usage_state
        if valid_snapshot or (snapshot is None and diag.model == CLAUDE_RATE_CARD_MODEL):
            cost = call.total_cost_usd
            subtotal = call.known_cost_subtotal_usd
            if cost is not None:
                pricing_status = "COMPLETE"
            elif subtotal is not None:
                pricing_status = "PARTIAL"
            else:
                pricing_status = "UNKNOWN"
            priced = call.as_dict()
            priced["pricing_status"] = pricing_status
            priced["pricing_calculation_version"] = call.pricing_calculation_version
            if valid_snapshot:
                priced["pricing_snapshot"] = dict(snapshot)
        else:
            # Measured Claude usage may exist, but this repository has no applicable rate card.
            pricing_status = "MODEL_RATE_UNAVAILABLE" if snapshot is not None else "UNKNOWN"
            priced = {
                "pricing_calculation_version": VERSION,
                "pricing_status": "MODEL_RATE_UNAVAILABLE",
                "usage_state": usage_state,
                "known_cost_subtotal_usd": None,
            }
    else:
        # Preserve unrelated provider adapters: never apply Claude rates.
        if any(value is not None for value in (inp, out, total, read, write)):
            usage_state = "PARTIAL"
        pricing_status = "NON_CLAUDE_UNPRICED"
        priced = {
            "pricing_calculation_version": VERSION,
            "pricing_status": pricing_status,
            "usage_state": usage_state,
        }

    inr = None
    fx = metrics.get("fx_snapshot")
    if isinstance(fx, Mapping):
        from decimal import Decimal, InvalidOperation
        from datetime import date
        try:
            rate = Decimal(str(fx.get("inr_per_usd")))
            date.fromisoformat(str(fx.get("date")))
            if rate.is_finite() and rate > 0 and str(fx.get("source", "")).startswith("https://"):
                priced["fx_snapshot"] = dict(fx)
                priced["fx_date"] = fx["date"]
                priced["fx_source"] = fx["source"]
                if cost is not None:
                    inr = float(Decimal(str(cost)) * rate)
        except (InvalidOperation, ValueError, TypeError):
            pass
    priced["estimated_total_cost_inr"] = inr
    return {
        **priced,
        "provider": diag.provider,
        "model": diag.model,
        "input_tokens": inp,
        "output_tokens": out,
        "cache_read_tokens": read,
        "cache_write_tokens": write,
        "total_processed_tokens": total,
        "estimated_total_cost_usd": cost,
        "known_cost_subtotal_usd": subtotal,
        "usage_state": usage_state,
        "pricing_status": pricing_status,
        "accounting_version": VERSION,
    }


def summarize_diagnostics(diagnostics):
    rows = [diagnostic_usage(item) for item in diagnostics]
    result = {
        key: strict_sum(row[key] for row in rows)
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "total_processed_tokens",
            "estimated_total_cost_usd",
        )
    }
    for key in (
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "total_processed_tokens",
    ):
        known = [row[key] for row in rows if row[key] is not None]
        result[f"known_{key}_subtotal"] = sum(known) if known else None
    known_cost = [
        row["known_cost_subtotal_usd"]
        for row in rows
        if row["known_cost_subtotal_usd"] is not None
    ]
    result["known_cost_subtotal_usd"] = round(sum(known_cost), 10) if known_cost else None
    if rows and all(row["usage_state"] == "MEASURED" for row in rows):
        result["usage_state"] = "MEASURED"
    elif any(row["usage_state"] != "UNKNOWN" for row in rows):
        result["usage_state"] = "PARTIAL"
    else:
        result["usage_state"] = "UNKNOWN"
    if rows and all(row.get("pricing_status") == "COMPLETE" for row in rows):
        result["pricing_status"] = "COMPLETE"
    elif any(row.get("pricing_status") in {"COMPLETE", "PARTIAL"} for row in rows):
        result["pricing_status"] = "PARTIAL"
    else:
        result["pricing_status"] = "UNKNOWN"
    result.update(
        provider_calls=len(rows),
        provider=rows[0]["provider"] if rows else None,
        model=rows[0]["model"] if rows else None,
        accounting_version=VERSION,
    )
    return result
