"""Durable provider-attempt evidence and deterministic offline replay.

Attempt events are append-only.  A transport event is written by the provider
adapter as soon as an HTTP attempt completes; later events enrich the same
logical call after provider parsing and destination validation.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

from .benchmark import NarrativeValidator
from .generation_blocks import parse_block_response
from .models import ContentType, TemplatePackage
from .provider_contracts import CompletionStatus
from .severity_policy import evaluate_findings, severity_fields


REPLAYABLE = "REPLAYABLE"
LEGACY_UNREPLAYABLE = "LEGACY_UNREPLAYABLE"


def trace_replay_status(path: Path) -> str:
    """Classify a run trace without reconstructing missing historical evidence."""

    trace = Path(path)
    return REPLAYABLE if trace.is_file() and trace.stat().st_size > 0 else LEGACY_UNREPLAYABLE


def replay_attempt_events(
    events: Iterable[Mapping[str, Any]],
    *,
    package: TemplatePackage,
    validator: NarrativeValidator | None = None,
) -> dict[str, dict[str, Any]]:
    """Replay parsing and narrative validation without invoking a provider."""

    validator = validator or NarrativeValidator()
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for event in events:
        call_id = event.get("logical_call_id")
        if isinstance(call_id, str) and call_id:
            grouped[call_id].append(event)

    replayed: dict[str, dict[str, Any]] = {}
    for call_id, rows in grouped.items():
        received = next(
            (row for row in reversed(rows) if row.get("stage") == "PROVIDER_RESPONSE"),
            None,
        )
        if received is None:
            continue
        recorded_hash = received.get("package_hash")
        if recorded_hash != package.manifest.package_hash:
            raise ValueError("attempt trace package hash does not match replay package")
        raw = received.get("raw_provider_response")
        raw = raw if isinstance(raw, str) else ""
        destinations = tuple(str(item) for item in received.get("destination_ids") or ())
        evidence = received.get("selected_evidence") or {}
        request = received.get("request") or {}
        outputs: dict[str, str] = {}
        parse_error: str | None = None
        if request.get("response_schema") is not None:
            refs = received.get("destination_refs") or {}
            try:
                parsed = parse_block_response(raw, set(str(value) for value in refs.values()))
                outputs = {
                    slot_id: parsed[ref]
                    for slot_id, ref in refs.items()
                    if ref in parsed
                }
            except (TypeError, ValueError) as error:
                parse_error = type(error).__name__
        elif destinations:
            outputs[destinations[0]] = raw

        findings: dict[str, list[str]] = {}
        severity: dict[str, dict[str, Any]] = {}
        completion = (received.get("parsed_provider_response") or {}).get(
            "completion_status", CompletionStatus.COMPLETE.value
        )
        for slot_id, output in outputs.items():
            slot = package.slot(slot_id)
            if slot.content_type is not ContentType.NARRATIVE:
                continue
            result = validator.validate(
                slot=slot,
                selected_facts=dict(evidence.get(slot_id) or {}),
                raw_output=output,
                completion_status=completion,
                style_reference_texts=tuple(
                    (received.get("style_reference_texts") or {}).get(slot_id) or ()
                ),
            )
            slot_findings = list(result.failures)
            if any(
                re.search(r"(?<!\w)" + re.escape(str(ref)) + r"(?!\w)", output, re.I)
                for ref in received.get("forbidden_refs") or ()
                if ref
            ):
                slot_findings.append("BLOCK_ROUTING_METADATA_LEAK")
            findings[slot_id] = list(dict.fromkeys(slot_findings))
            severity[slot_id] = severity_fields(evaluate_findings(findings[slot_id]))
        # Prefer recorded VALIDATION severity when present so resume/replay match
        # the durable attempt evidence exactly.
        recorded = received.get("severity_by_destination")
        if isinstance(recorded, Mapping):
            for slot_id, payload in recorded.items():
                if slot_id in findings and isinstance(payload, Mapping):
                    severity[str(slot_id)] = {
                        **severity.get(str(slot_id), {}),
                        **dict(payload),
                    }
        # Validation is emitted once per destination for a GenerationBlock.
        # Merge every durable row, including provider-failure calls that have
        # no narrative output to revalidate. This makes transport-only hard
        # failures replayable without inventing provider text.
        for row in rows:
            if row.get("stage") != "VALIDATION":
                continue
            recorded_findings = row.get("validation_findings")
            if isinstance(recorded_findings, Mapping):
                for slot_id, codes in recorded_findings.items():
                    if isinstance(codes, (list, tuple)):
                        findings[str(slot_id)] = [str(code) for code in codes]
            recorded = row.get("severity_by_destination")
            if not isinstance(recorded, Mapping):
                continue
            for slot_id, payload in recorded.items():
                if isinstance(payload, Mapping):
                    severity[str(slot_id)] = dict(payload)
        replayed[call_id] = {
            "parsed_response": outputs if parse_error is None else None,
            "destination_outputs": outputs,
            "validation_findings": findings,
            "severity_by_destination": severity,
            "parse_error": parse_error,
        }
    return replayed


def load_attempt_events(path: Path) -> tuple[dict[str, Any], ...]:
    """Load an append-only attempt trace, ignoring no records."""

    import json

    return tuple(
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    )


__all__ = [
    "LEGACY_UNREPLAYABLE",
    "REPLAYABLE",
    "load_attempt_events",
    "replay_attempt_events",
    "trace_replay_status",
]
