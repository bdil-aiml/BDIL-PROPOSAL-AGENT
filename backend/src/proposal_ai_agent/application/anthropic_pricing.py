"""Centralized Anthropic Claude Sonnet pricing and per-call cost accounting.

Prices are USD per 1M tokens for ``claude-sonnet-5`` (mission baseline).
Cache write subcomponents (5m / 1h) must not be double-counted against
``cache_creation_input_tokens``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


# USD per 1M tokens — claude-sonnet-5 (mission-specified).
STANDARD_INPUT_USD_PER_M = 2.0
OUTPUT_USD_PER_M = 10.0
CACHE_WRITE_5M_USD_PER_M = 2.50
CACHE_WRITE_1H_USD_PER_M = 4.0
CACHE_READ_USD_PER_M = 0.20

# Fallback when API does not split 5m/1h: treat undifferentiated cache write as 5m rate.
CACHE_WRITE_DEFAULT_USD_PER_M = CACHE_WRITE_5M_USD_PER_M


def _nonneg_int(value: Any) -> int:
    if value is None:
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def _usd(tokens: int, rate_per_m: float) -> float:
    return round((tokens / 1_000_000.0) * rate_per_m, 10)


@dataclass(frozen=True)
class AnthropicCallCost:
    standard_input_tokens: int | None
    cache_creation_input_tokens: int | None
    cache_creation_5m_input_tokens: int | None
    cache_creation_1h_input_tokens: int | None
    cache_read_input_tokens: int | None
    output_tokens: int | None
    standard_input_cost_usd: float | None
    cache_write_cost_usd: float | None
    cache_read_cost_usd: float | None
    output_cost_usd: float | None
    total_cost_usd: float | None

    usage_state: str = "UNKNOWN"
    known_cost_subtotal_usd: float | None = None
    pricing_calculation_version: str = "anthropic_uncached_v2_repository_rates"

    def as_dict(self) -> dict[str, Any]:
        return {
            "usage_state": self.usage_state,
            "known_cost_subtotal_usd": self.known_cost_subtotal_usd,
            "pricing_calculation_version": self.pricing_calculation_version,
            "standard_input_tokens": self.standard_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_creation_5m_input_tokens": self.cache_creation_5m_input_tokens,
            "cache_creation_1h_input_tokens": self.cache_creation_1h_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "output_tokens": self.output_tokens,
            "STANDARD_INPUT_COST_USD": self.standard_input_cost_usd,
            "CACHE_WRITE_COST_USD": self.cache_write_cost_usd,
            "CACHE_READ_COST_USD": self.cache_read_cost_usd,
            "OUTPUT_COST_USD": self.output_cost_usd,
            "TOTAL_COST_USD": self.total_cost_usd,
        }


def extract_cache_creation_breakdown(usage: Mapping[str, Any]) -> tuple[int, int, int]:
    """Return (total_creation, 5m, 1h) without double-counting.

    Anthropic may return:
    - ``cache_creation_input_tokens`` as the aggregate, and/or
    - ``cache_creation.ephemeral_5m_input_tokens`` / ``ephemeral_1h_input_tokens``.
    """
    creation_total = _nonneg_int(usage.get("cache_creation_input_tokens"))
    nested = usage.get("cache_creation")
    five = 0
    one_h = 0
    if isinstance(nested, Mapping):
        five = _nonneg_int(
            nested.get("ephemeral_5m_input_tokens")
            or nested.get("ephemeral_5m_tokens")
        )
        one_h = _nonneg_int(
            nested.get("ephemeral_1h_input_tokens")
            or nested.get("ephemeral_1h_tokens")
        )
    # Top-level aliases if present.
    if not five:
        five = _nonneg_int(usage.get("cache_creation_5m_input_tokens"))
    if not one_h:
        one_h = _nonneg_int(usage.get("cache_creation_1h_input_tokens"))

    split_sum = five + one_h
    if creation_total <= 0 and split_sum > 0:
        creation_total = split_sum
    if split_sum > 0 and creation_total > 0 and split_sum != creation_total:
        # Prefer explicit split; keep total as max for diagnostics but cost from split.
        creation_total = split_sum
    return creation_total, five, one_h


def standard_input_tokens(
    *,
    input_tokens: int,
    cache_creation_input_tokens: int,
    cache_read_input_tokens: int,
) -> int:
    """Anthropic input_tokens is already uncached; cache categories are additive."""
    return max(0, input_tokens)


def _count(value: Any) -> int | None:
    # Provider counts are JSON integers; bool, fractions, negatives and missing are unknown.
    return value if type(value) is int and value >= 0 else None


def compute_anthropic_call_cost(
    *, input_tokens: int | None = None, output_tokens: int | None = None,
    cache_creation_input_tokens: int | None = None,
    cache_creation_5m_input_tokens: int | None = None,
    cache_creation_1h_input_tokens: int | None = None,
    cache_read_input_tokens: int | None = None,
    usage: Mapping[str, Any] | None = None,
    rates_usd_per_m: Mapping[str, Any] | None = None,
) -> AnthropicCallCost:
    """Estimate with repository rates, preserving missing measurements and split conflicts.

    An unsplit positive cache write has unknown TTL and therefore unknown cost.
    Never assume a five-minute TTL or combine an aggregate with its subdivisions.
    """
    rates = {"input": STANDARD_INPUT_USD_PER_M, "output": OUTPUT_USD_PER_M,
             "cache_write_5m": CACHE_WRITE_5M_USD_PER_M, "cache_write_1h": CACHE_WRITE_1H_USD_PER_M,
             "cache_read": CACHE_READ_USD_PER_M}
    version = "anthropic_uncached_v2_repository_rates"
    if rates_usd_per_m is not None:
        import math, hashlib, json
        if set(rates_usd_per_m) != set(rates):
            raise ValueError("complete model rate snapshot required")
        for key, value in rates_usd_per_m.items():
            if isinstance(value, bool):
                raise ValueError("invalid model rate snapshot")
            try:
                rate = float(value)
            except (TypeError, ValueError):
                raise ValueError("invalid model rate snapshot") from None
            if not math.isfinite(rate) or rate < 0:
                raise ValueError("invalid model rate snapshot")
            rates[key] = rate
        version = "anthropic_snapshot_v1:" + hashlib.sha256(json.dumps(rates, sort_keys=True).encode()).hexdigest()
    payload = dict(usage or {})
    for key, value in locals().copy().items():
        if key in {"input_tokens", "output_tokens", "cache_creation_input_tokens",
                   "cache_creation_5m_input_tokens", "cache_creation_1h_input_tokens",
                   "cache_read_input_tokens"} and value is not None:
            payload.setdefault(key, value)
    inp, out = _count(payload.get("input_tokens")), _count(payload.get("output_tokens"))
    read = _count(payload.get("cache_read_input_tokens"))
    creation = _count(payload.get("cache_creation_input_tokens"))
    nested = payload.get("cache_creation")
    nested = nested if isinstance(nested, Mapping) else {}
    five = _count(nested.get("ephemeral_5m_input_tokens", payload.get("cache_creation_5m_input_tokens")))
    hour = _count(nested.get("ephemeral_1h_input_tokens", payload.get("cache_creation_1h_input_tokens")))
    consistent = True
    if five is not None and hour is not None:
        if creation is None:
            creation = five + hour
        consistent = creation == five + hour
    if creation == 0 and five in (None, 0) and hour in (None, 0):
        five = hour = 0
    input_cost = None if inp is None else _usd(inp, rates["input"])
    output_cost = None if out is None else _usd(out, rates["output"])
    read_cost = None if read is None else _usd(read, rates["cache_read"])
    write_cost = (_usd(five, rates["cache_write_5m"]) + _usd(hour, rates["cache_write_1h"])
                  if consistent and five is not None and hour is not None else None)
    components = [input_cost, output_cost, read_cost, write_cost]
    known = [x for x in components if x is not None]
    total = round(sum(known), 10) if len(known) == 4 else None
    measured = [inp, out, read, creation, five, hour]
    state = "MEASURED" if consistent and all(x is not None for x in (inp, out, read, creation)) else "PARTIAL" if any(x is not None for x in measured) else "UNKNOWN"
    return AnthropicCallCost(inp, creation, five, hour, read, out, input_cost,
                            write_cost, read_cost, output_cost, total, state,
                            round(sum(known), 10) if known else None, pricing_calculation_version=version)


__all__ = [
    "AnthropicCallCost",
    "CACHE_READ_USD_PER_M",
    "CACHE_WRITE_1H_USD_PER_M",
    "CACHE_WRITE_5M_USD_PER_M",
    "CACHE_WRITE_DEFAULT_USD_PER_M",
    "OUTPUT_USD_PER_M",
    "STANDARD_INPUT_USD_PER_M",
    "compute_anthropic_call_cost",
    "extract_cache_creation_breakdown",
    "standard_input_tokens",
]
