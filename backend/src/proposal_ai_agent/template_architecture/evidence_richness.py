"""Deterministic selected-evidence richness for sparse-evidence authoring.

Used by NarrativeValidator and PromptEngine. Not a second validator.
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

SPARSE_EVIDENCE_WORD_THRESHOLD = 40
SPARSE_LENGTH_POLICY = "sparse_length_v2"
_WORD = re.compile(r"[a-z0-9]+")


def flatten_fact_text(selected_facts: Mapping[str, Any]) -> str:
    return json.dumps(selected_facts, ensure_ascii=False, sort_keys=True)


def evidence_word_count(selected_facts: Mapping[str, Any]) -> int:
    return len(_WORD.findall(flatten_fact_text(selected_facts).casefold()))


def evidence_is_sparse(selected_facts: Mapping[str, Any]) -> bool:
    return evidence_word_count(selected_facts) < SPARSE_EVIDENCE_WORD_THRESHOLD


def effective_length_slot(slot, *, selected_facts=None, sparse: bool | None = None):
    """One effective minimum for authoring, validation and frozen publication.

    Preferred is guidance; structural maxima never change. Publication consumes
    the sparse classification persisted by the job from the selected evidence.
    """
    is_sparse = evidence_is_sparse(selected_facts) if sparse is None else sparse
    if not is_sparse:
        return slot
    return slot.model_copy(update={
        "length": slot.length.model_copy(update={"min_words": min(1, slot.length.min_words)}),
        "paragraphs": slot.paragraphs.model_copy(update={"min": 1}),
    })


__all__ = [
    "SPARSE_EVIDENCE_WORD_THRESHOLD",
    "evidence_is_sparse",
    "evidence_word_count",
    "flatten_fact_text",
]
