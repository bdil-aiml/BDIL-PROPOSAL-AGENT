"""Single generic final-success authority for every template and runner.

READY_FOR_INTERNAL_DEMO / FULL_E2E_PROVEN may be true only when every
production gate and destination outcome is green. Runners must not invent
weaker success logic.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .checkpoint import SlotCheckpointStatus
from .models import ContentType, TemplatePackage

GROUNDING_FAILURE_PREFIXES = (
    "GROUNDING_FAILURE:",
    "UNSUPPORTED_QUANTITY",
    "UNSUPPORTED_ASSURANCE",
    "STYLE_LEAK",
)


def _gate_status(three_gate: Mapping[str, Any] | None, gate_key: str) -> str:
    if not isinstance(three_gate, Mapping):
        return "MISSING"
    gate = three_gate.get(gate_key)
    if not isinstance(gate, Mapping):
        return "MISSING"
    status = gate.get("status")
    return str(status) if status is not None else "MISSING"


def _iter_slot_rows(
    slot_states: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None,
) -> list[Mapping[str, Any]]:
    if slot_states is None:
        return []
    if isinstance(slot_states, Mapping):
        rows: list[Mapping[str, Any]] = []
        for slot_id, row in slot_states.items():
            if isinstance(row, Mapping):
                payload = dict(row)
                payload.setdefault("slot_id", slot_id)
                rows.append(payload)
        return rows
    return [row for row in slot_states if isinstance(row, Mapping)]


def _failure_codes(row: Mapping[str, Any]) -> tuple[str, ...]:
    raw = row.get("failure_codes") or row.get("final_failures") or ()
    if isinstance(raw, str):
        return (raw,)
    return tuple(str(item) for item in raw)


def _is_grounding_failure(code: str) -> bool:
    return any(code == prefix or code.startswith(prefix) for prefix in GROUNDING_FAILURE_PREFIXES)


def evaluate_production_acceptance(
    *,
    package: TemplatePackage,
    three_gate_certification: Mapping[str, Any] | None,
    slot_states: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None,
    published: bool,
    document_path_exists: bool,
    document_acceptance_pass: bool,
    unresolved_destinations: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Fail-closed production success predicate used by all runners."""

    reasons: list[str] = []
    gate_1 = _gate_status(three_gate_certification, "gate_1")
    gate_2 = _gate_status(three_gate_certification, "gate_2")
    gate_3 = _gate_status(three_gate_certification, "gate_3")
    if gate_1 != "PASS":
        reasons.append(f"GATE_1_NOT_PASS:{gate_1}")
    if gate_2 != "PASS":
        reasons.append(f"GATE_2_NOT_PASS:{gate_2}")
    if gate_3 != "PASS":
        reasons.append(f"GATE_3_NOT_PASS:{gate_3}")

    if not published:
        reasons.append("DOCUMENT_NOT_PUBLISHED")
    if not document_path_exists:
        reasons.append("DOCUMENT_PATH_MISSING")
    if not document_acceptance_pass:
        reasons.append("DOCUMENT_ACCEPTANCE_FAIL")

    rows = _iter_slot_rows(slot_states)
    by_id = {
        str(row.get("slot_id")): row
        for row in rows
        if row.get("slot_id") is not None
    }

    required_not_terminal: list[str] = []
    narrative_not_validated: list[str] = []
    unresolved_failures: list[str] = []
    grounding_failures: list[str] = []

    for slot in package.slot_contracts:
        if not slot.required and not slot.collection_path and not slot.application_value:
            # Optional decorative destinations are not acceptance blockers unless present
            # in the job with an unresolved failure (checked below via rows).
            pass
        row = by_id.get(slot.slot_id)
        status = str((row or {}).get("status") or "")
        binding = package.binding(slot.binding_id)
        must_be_terminal = bool(
            slot.required or slot.collection_path or slot.application_value
        )
        if must_be_terminal:
            if row is None or status != SlotCheckpointStatus.VALIDATED.value:
                required_not_terminal.append(slot.slot_id)
        if (
            binding.value_owner == "LLM_WORDING"
            and slot.content_type is ContentType.NARRATIVE
            and status != SlotCheckpointStatus.VALIDATED.value
        ):
            narrative_not_validated.append(slot.slot_id)
        if status in {
            SlotCheckpointStatus.FAILED_CONTENT.value,
            SlotCheckpointStatus.FAILED_PROVIDER.value,
            "FAILED",
        }:
            unresolved_failures.append(slot.slot_id)
        for code in _failure_codes(row or {}):
            if _is_grounding_failure(code):
                grounding_failures.append(f"{slot.slot_id}:{code}")

    if unresolved_destinations:
        for slot_id in unresolved_destinations:
            if slot_id not in unresolved_failures:
                unresolved_failures.append(str(slot_id))

    if required_not_terminal:
        reasons.append("REQUIRED_DESTINATION_NOT_TERMINAL_VALID")
    if narrative_not_validated:
        reasons.append("LLM_NARRATIVE_NOT_VALIDATED")
    if unresolved_failures:
        reasons.append("UNRESOLVED_PROVIDER_OR_CONTENT_FAILURES")
    if grounding_failures:
        reasons.append("GROUNDING_FAILURES_PRESENT")

    ready = len(reasons) == 0
    return {
        "READY_FOR_INTERNAL_DEMO": ready,
        "FULL_E2E_PROVEN": ready,
        "acceptance_reasons": tuple(reasons),
        "gate_1": gate_1,
        "gate_2": gate_2,
        "gate_3": gate_3,
        "required_not_terminal_valid": tuple(required_not_terminal),
        "llm_narratives_not_validated": tuple(narrative_not_validated),
        "unresolved_failure_slot_ids": tuple(unresolved_failures),
        "grounding_failure_count": len(grounding_failures),
        "grounding_failures": tuple(grounding_failures[:50]),
        "published": bool(published),
        "document_path_exists": bool(document_path_exists),
        "document_acceptance_pass": bool(document_acceptance_pass),
    }


__all__ = [
    "evaluate_production_acceptance",
]
