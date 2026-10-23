"""Anthropic prompt-cache helpers (adapter layer, semantics-preserving)."""

from __future__ import annotations

from typing import Any, Mapping, Sequence


def longest_common_prefix(strings: Sequence[str]) -> str:
    if not strings:
        return ""
    prefix = strings[0]
    for item in strings[1:]:
        limit = min(len(prefix), len(item))
        index = 0
        while index < limit and prefix[index] == item[index]:
            index += 1
        prefix = prefix[:index]
        if not prefix:
            break
    return prefix


def extract_prompt_text_from_system_field(system_field: Any) -> str:
    if isinstance(system_field, str):
        return system_field
    if isinstance(system_field, list):
        parts: list[str] = []
        for block in system_field:
            if isinstance(block, Mapping) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
        return "".join(parts)
    return str(system_field or "")


def build_anthropic_system_field(system_prompt: str, *, cache_enabled: bool) -> Any:
    if not cache_enabled:
        return system_prompt
    return [
        {
            "type": "text",
            "text": system_prompt,
            "cache_control": {"type": "ephemeral"},
        }
    ]


def apply_prompt_cache_to_messages_body(
    body: Mapping[str, Any],
    *,
    cache_enabled: bool,
) -> dict[str, Any]:
    """Return a copy of ``body`` with optional Anthropic cache markers on system."""

    updated = dict(body)
    system = updated.get("system")
    if isinstance(system, str):
        updated["system"] = build_anthropic_system_field(system, cache_enabled=cache_enabled)
    return updated


def approximate_tokens(text: str) -> int:
    """Conservative offline token estimate (4 chars ≈ 1 token)."""

    if not text:
        return 0
    return max(1, len(text) // 4)


def measure_execution_chunk_prefix_metrics(
    *,
    system_prompts: Sequence[str],
    user_prompts: Sequence[str],
) -> dict[str, Any]:
    """Offline prefix overlap across provider execution chunks (same job)."""

    if not system_prompts or not user_prompts:
        return {
            "chunk_count": 0,
            "shared_system_bytes": 0,
            "user_common_prefix_bytes": 0,
            "estimated_cacheable_input_tokens": 0,
            "estimated_total_input_tokens": 0,
            "estimated_cacheable_percent": 0.0,
        }
    shared_system = system_prompts[0] if all(s == system_prompts[0] for s in system_prompts) else ""
    user_lcp = longest_common_prefix(tuple(user_prompts))
    system_tokens = approximate_tokens(shared_system) * len(user_prompts)
    user_lcp_tokens = approximate_tokens(user_lcp) * max(0, len(user_prompts) - 1)
    user_unique_tokens = sum(
        approximate_tokens(text[len(user_lcp) :]) for text in user_prompts
    )
    cacheable = system_tokens + user_lcp_tokens
    total = cacheable + user_unique_tokens
    percent = (100.0 * cacheable / total) if total else 0.0
    return {
        "chunk_count": len(user_prompts),
        "shared_system_bytes": len(shared_system),
        "user_common_prefix_bytes": len(user_lcp),
        "estimated_cacheable_input_tokens": cacheable,
        "estimated_total_input_tokens": total,
        "estimated_cacheable_percent": round(percent, 4),
    }


def project_sonnet5_cached_cost_reduction(
    *,
    chunk_count: int,
    cacheable_input_tokens_per_chunk: int,
    variable_input_tokens_per_chunk: int,
    output_tokens_per_chunk: int = 0,
) -> dict[str, float]:
    """Project input savings for identical cacheable prefixes across chunks."""

    if chunk_count <= 0:
        return {
            "baseline_input_cost_usd": 0.0,
            "cached_input_cost_usd": 0.0,
            "estimated_cost_reduction_percent": 0.0,
        }
    input_rate = 2.0 / 1_000_000.0
    write_rate = 2.50 / 1_000_000.0
    read_rate = 0.20 / 1_000_000.0
    output_rate = 10.0 / 1_000_000.0

    cacheable = cacheable_input_tokens_per_chunk
    variable = variable_input_tokens_per_chunk
    baseline_input_cost = chunk_count * (cacheable + variable) * input_rate
    cached_input_cost = (
        cacheable * write_rate
        + max(0, chunk_count - 1) * cacheable * read_rate
        + chunk_count * variable * input_rate
    )
    output_cost = chunk_count * output_tokens_per_chunk * output_rate
    baseline_total = baseline_input_cost + output_cost
    cached_total = cached_input_cost + output_cost
    reduction = (
        100.0 * (baseline_total - cached_total) / baseline_total if baseline_total else 0.0
    )
    return {
        "baseline_input_cost_usd": round(baseline_input_cost, 8),
        "cached_input_cost_usd": round(cached_input_cost, 8),
        "estimated_cost_reduction_percent": round(reduction, 4),
    }


__all__ = [
    "apply_prompt_cache_to_messages_body",
    "approximate_tokens",
    "build_anthropic_system_field",
    "extract_prompt_text_from_system_field",
    "longest_common_prefix",
    "measure_execution_chunk_prefix_metrics",
    "project_sonnet5_cached_cost_reduction",
]
