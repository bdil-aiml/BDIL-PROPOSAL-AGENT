"""Immutable, canonical hash anchors for selector-resolution decisions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .registry import canonical_json, digest_bytes


DECISION_HASH_FIELD = "canonical_decision_hash"


def decision_payload_hash(payload: Mapping[str, Any]) -> str:
    unsigned = dict(payload)
    unsigned.pop(DECISION_HASH_FIELD, None)
    return digest_bytes(canonical_json(unsigned))


def load_and_verify_decision(path: Path, expected_hash: str | None = None) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("certification-resolution decision must be a JSON object")
    supplied = payload.get(DECISION_HASH_FIELD)
    actual = decision_payload_hash(payload)
    if supplied != actual:
        raise ValueError("certification-resolution decision canonical hash is invalid")
    if expected_hash is not None and expected_hash != actual:
        raise ValueError("certification-resolution decision differs from package hash anchor")
    return payload


def resolve_decision_path(repository_root: Path, relative_path: str) -> Path:
    target = (repository_root.resolve() / relative_path).resolve()
    if repository_root.resolve() not in target.parents:
        raise ValueError("certification-resolution decision escaped repository root")
    return target


__all__ = [
    "DECISION_HASH_FIELD", "decision_payload_hash", "load_and_verify_decision",
    "resolve_decision_path",
]
