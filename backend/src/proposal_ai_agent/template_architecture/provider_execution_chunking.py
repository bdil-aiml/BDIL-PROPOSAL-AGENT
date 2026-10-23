"""Runtime provider-call partitioning for oversized logical GenerationBlocks.

Logical GenerationBlock / DocumentDraft semantics stay unchanged. When the
estimated structured JSON response for a block would exceed the safe visible
output budget of one provider call, destinations are partitioned into ordered
ProviderExecutionChunks. Chunking is template-agnostic runtime behavior — never
keyed on template_id.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from .models import SlotContract

# ---------------------------------------------------------------------------
# Centralized visible-output / JSON-envelope policy (single source of truth)
# ---------------------------------------------------------------------------

# Soft ceiling for one structured multi-destination provider call. Certified
# plan max_output_tokens remains the hard cap (≤7200). Partitioning keeps each
# execution chunk's estimated payload under this limit so requests do not need
# blind escalation to the plan ceiling.
SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT = 4800

# Structured BLOCK_RESPONSE_SCHEMA envelope headroom.
BLOCK_JSON_FIXED_OVERHEAD_TOKENS = 96
BLOCK_JSON_PER_DESTINATION_OVERHEAD_TOKENS = 48
JSON_SERIALIZATION_VARIANCE_TOKENS = 128

# Destination-count cap is unused; partitioning is token-budget driven.
MAX_DESTINATIONS_PER_CHUNK: int | None = None

SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED = "SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED"

JSON_HEADROOM_POLICY = {
    "fixed_overhead_tokens": BLOCK_JSON_FIXED_OVERHEAD_TOKENS,
    "per_destination_overhead_tokens": BLOCK_JSON_PER_DESTINATION_OVERHEAD_TOKENS,
    "serialization_variance_tokens": JSON_SERIALIZATION_VARIANCE_TOKENS,
    "safe_provider_visible_output_limit": SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT,
    "max_destinations_per_chunk": MAX_DESTINATIONS_PER_CHUNK,
}


@dataclass(frozen=True)
class ProviderExecutionChunk:
    """One provider call unit derived from a logical GenerationBlock."""

    logical_block_id: str
    execution_chunk_id: str
    destination_ids: tuple[str, ...]
    estimated_output_tokens: int


class SingleDestinationOutputBudgetExceeded(ValueError):
    """One destination's contracted output alone exceeds the safe provider budget."""

    code = SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED

    def __init__(self, destination_id: str, estimated: int, limit: int) -> None:
        self.destination_id = destination_id
        self.estimated = estimated
        self.limit = limit
        super().__init__(
            f"{SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED}: destination "
            f"{destination_id!r} estimates {estimated} tokens against limit {limit}"
        )


def estimate_destination_packing_tokens(slot: SlotContract) -> int:
    """Content packing unit used by certified plans and runtime budgets."""

    from .generation import derive_output_token_budget

    return derive_output_token_budget(slot) + 32


def estimate_structured_chunk_output_tokens(slots: Sequence[SlotContract]) -> int:
    """Estimated visible output for a structured multi-destination JSON call."""

    ordered = tuple(slots)
    if not ordered:
        raise ValueError("chunk estimate requires at least one slot")
    content = sum(estimate_destination_packing_tokens(slot) for slot in ordered)
    envelope = (
        BLOCK_JSON_FIXED_OVERHEAD_TOKENS
        + BLOCK_JSON_PER_DESTINATION_OVERHEAD_TOKENS * len(ordered)
        + JSON_SERIALIZATION_VARIANCE_TOKENS
    )
    return content + envelope


def partition_destinations_for_provider_execution(
    *,
    logical_block_id: str,
    destination_ids: Sequence[str],
    slot_contracts_by_id: Mapping[str, SlotContract],
    safe_limit: int | None = None,
    max_destinations_per_chunk: int | None = MAX_DESTINATIONS_PER_CHUNK,
) -> tuple[ProviderExecutionChunk, ...]:
    """Deterministic ordered greedy partition of destinations into execution chunks.

    Preserves destination order. Never splits a single destination's prose.
    Raises SingleDestinationOutputBudgetExceeded when one destination alone
    cannot fit the safe provider ceiling.
    """

    if not destination_ids:
        raise ValueError("provider execution partition requires destinations")
    if len(set(destination_ids)) != len(destination_ids):
        raise ValueError("duplicate destination in provider execution partition")

    limit = SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT if safe_limit is None else int(safe_limit)
    if limit <= 0:
        raise ValueError("safe_limit must be positive")

    chunks: list[ProviderExecutionChunk] = []
    current_ids: list[str] = []
    current_slots: list[SlotContract] = []

    def _flush() -> None:
        nonlocal current_ids, current_slots
        if not current_ids:
            return
        index = len(chunks)
        estimated = estimate_structured_chunk_output_tokens(current_slots)
        chunks.append(
            ProviderExecutionChunk(
                logical_block_id=logical_block_id,
                execution_chunk_id=f"{logical_block_id}__c{index:02d}",
                destination_ids=tuple(current_ids),
                estimated_output_tokens=estimated,
            )
        )
        current_ids = []
        current_slots = []

    for destination_id in destination_ids:
        slot = slot_contracts_by_id[destination_id]
        solo = estimate_structured_chunk_output_tokens((slot,))
        if solo > limit:
            raise SingleDestinationOutputBudgetExceeded(destination_id, solo, limit)
        would_exceed_count = (
            max_destinations_per_chunk is not None
            and len(current_ids) >= max_destinations_per_chunk
        )
        candidate_slots = (*current_slots, slot)
        would_exceed_budget = (
            bool(current_ids)
            and estimate_structured_chunk_output_tokens(candidate_slots) > limit
        )
        if would_exceed_count or would_exceed_budget:
            _flush()
        current_ids.append(destination_id)
        current_slots.append(slot)

    _flush()
    return tuple(chunks)


def destination_needs_block_provider_redrive(
    *,
    status_name: str,
    block_initial_received: bool,
    pending_block_output: str | None,
    block_repair_started: bool,
    hard_fail_findings: Sequence[str],
    failure_codes: Sequence[str],
    content_repair_count: int = 0,
) -> bool:
    """Whether a non-validated destination should re-enter generate_block.

    Successful siblings (VALIDATED) are never redriven. Truncated / provider /
    empty / malformed first-pass failures are independently retryable even when
    legacy ``block_initial_received`` is set. Pending content repair still owns
    the next step until that repair is reserved.
    """

    if status_name == "VALIDATED":
        return False
    # A durable reservation without a completed response is an ambiguous send.
    # Do not create another billable block call until explicitly reconciled.
    if block_repair_started and content_repair_count == 0:
        return False
    if pending_block_output is not None and not block_repair_started:
        return False
    if not block_initial_received:
        return True
    hard = {str(code).split(":", 1)[0] for code in (*hard_fail_findings, *failure_codes)}
    retryable = {
        "TRUNCATED_OUTPUT",
        "EMPTY_OUTPUT",
        "MALFORMED_PROVIDER_RESPONSE",
        "MALFORMED_BLOCK_RESPONSE",
        "PROVIDER_FAILURE",
        "NON_RETRYABLE_PROVIDER_ERROR",
        SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED,
        "REQUEST_BUDGET_EXCEEDED",
    }
    if hard & retryable:
        return True
    if block_repair_started and status_name in {"FAILED_CONTENT", "FAILED_PROVIDER"}:
        return True
    return False


__all__ = [
    "BLOCK_JSON_FIXED_OVERHEAD_TOKENS",
    "BLOCK_JSON_PER_DESTINATION_OVERHEAD_TOKENS",
    "JSON_HEADROOM_POLICY",
    "JSON_SERIALIZATION_VARIANCE_TOKENS",
    "MAX_DESTINATIONS_PER_CHUNK",
    "ProviderExecutionChunk",
    "SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT",
    "SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED",
    "SingleDestinationOutputBudgetExceeded",
    "destination_needs_block_provider_redrive",
    "estimate_destination_packing_tokens",
    "estimate_structured_chunk_output_tokens",
    "partition_destinations_for_provider_execution",
]
