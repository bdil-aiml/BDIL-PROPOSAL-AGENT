"""Coherent fictional shipping facts for the offline RELEASED download test.

Shared narrative paths carry one supported sentence per destination that binds
them. List-shaped facts stay inside the package capacity by packing two
sentences into each list item when fourteen destinations share a seven-item
list.

Every leaf in this helper and its JSON snapshot is stamped LEGACY_UNKNOWN.
That origin is not customer evidence. Required identity stays LEGACY_UNKNOWN
in the fixture. The HTTP test removes those identity stamps before submission
so only the authenticated ingestion route can mark the submitted values
USER_SUPPLIED. ``proposal_title`` stays under 40 characters so it is not
narrative contamination.
"""
from __future__ import annotations

import json
from pathlib import Path

from proposal_ai_agent.template_architecture.destination_readiness import (
    _IDENTITY_PATH_MARKERS,
)
from proposal_ai_agent.template_architecture.evidence_provenance import (
    EvidenceOrigin,
    collect_leaf_paths,
    stamp_facts_provenance,
)

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "tests/fixtures/qa_architecture/shipping_policy_central_2_0_1.json"
OUT = ROOT / "tests/fixtures/lifecycle/shipping_policy_central_2_0_1_released_e2e.json"

# Four grounded beats, one per executive-summary destination. Must stay under
# 40 characters so the identity field is not narrative contamination.
PROPOSAL_TITLE = "Pay dues. Wait tide. Load hull. Sail."

_LEFT = (
    "north", "south", "east", "west", "inner", "outer", "upper", "lower",
    "old", "new", "far", "near", "high", "low", "red", "blue",
)
_RIGHT = (
    "wharf", "keel", "beacon", "ledger", "berth", "quay", "tide", "hull",
    "rope", "spar", "dock", "pier", "buoy", "crane", "yard", "gate",
    "lock", "mole", "cairn", "shed", "boom", "winch", "chain", "lamp",
)
_WORDS = tuple(f"{left}{right}" for left in _LEFT for right in _RIGHT)
_PHASE_AMOUNTS = ("17", "29", "41", "53")


def _sentence(index: int) -> str:
    base = index * 2
    if base + 1 >= len(_WORDS):
        raise RuntimeError(f"sentence word list exhausted at {index}")
    return f"{_WORDS[base]} keeps {_WORDS[base + 1]}."


def _text(count: int, cursor: list[int]) -> str:
    start = cursor[0]
    cursor[0] += count
    return " ".join(_sentence(start + offset) for offset in range(count))


def _items(count: int, cursor: list[int], *, pair: bool = False) -> list[str]:
    start = cursor[0]
    cursor[0] += count
    sentences = [_sentence(start + offset) for offset in range(count)]
    if not pair:
        return sentences
    return [
        " ".join(sentences[offset:offset + 2]) for offset in range(0, len(sentences), 2)
    ]


def _apply_banks(facts: dict, cursor: list[int]) -> None:
    facts["scope"] = _text(5, cursor)
    facts["objective"] = _text(6, cursor)
    facts["collaboration_objective"] = _text(6, cursor)
    facts["defence_application_facts"] = _items(9, cursor)
    # Fourteen destinations, capacity seven: two sentences per list item.
    facts["strategic_value_facts"] = _items(14, cursor, pair=True)
    facts["conclusion_facts"] = _items(2, cursor)
    facts["proposal_title"] = PROPOSAL_TITLE
    shipping = facts["shipping_facts"]
    shipping["metrics"]["funding_plan"] = _text(8, cursor)
    shipping["site_requirement_values"]["ancillary"] = _text(2, cursor)
    members = list(facts.get("team_members") or [])[:2]
    for member in members:
        for field in ("name", "designation", "experience", "role"):
            member[field] = _text(1, cursor)
    facts["team_members"] = members
    phases = shipping["investment_phases"]
    for index, amount in enumerate(_PHASE_AMOUNTS):
        phases[index]["investment"]["value"] = amount
        phases[index]["investment"]["unit"] = "INR"
        phases[index]["investment"]["modality"] = "estimated"
    total = sum(int(amount) for amount in _PHASE_AMOUNTS)
    shipping["supplied_total_investment"] = {
        "value": str(total),
        "unit": "INR",
        "modality": "estimated",
    }


def _walk(node, path: str, cursor: list[int]):
    if isinstance(node, dict):
        if {"value", "unit", "modality"} <= set(node.keys()):
            return {key: node[key] for key in ("value", "unit", "modality") if key in node}
        return {
            key: _walk(value, f"{path}.{key}" if path else key, cursor)
            for key, value in node.items()
            if key != "provenance"
        }
    if isinstance(node, list):
        return [_walk(item, f"{path}.{index}", cursor) for index, item in enumerate(node)]
    if isinstance(node, str):
        leaf = path.rsplit(".", 1)[-1]
        cursor[0] += 1
        if leaf in _IDENTITY_PATH_MARKERS:
            word = _WORDS[cursor[0] % len(_WORDS)]
            return f"Northwind {word}"
        text = _sentence(cursor[0])
        if any(ch.isdigit() for ch in text):
            raise RuntimeError(f"digit leaked into {path}")
        return text
    return node


def build_released_e2e_facts() -> dict:
    if len(PROPOSAL_TITLE) >= 40:
        raise RuntimeError("proposal title must stay under 40 characters")
    raw = json.loads(SOURCE.read_text(encoding="utf-8"))
    cursor = [0]
    facts = _walk(raw, "", cursor)
    _apply_banks(facts, cursor)
    leaves = collect_leaf_paths(facts)
    stamp_facts_provenance(
        facts,
        leaves,
        origin=EvidenceOrigin.LEGACY_UNKNOWN,
        builder_id="tests.lifecycle.fictional_shipping_evidence",
        overwrite=True,
    )
    if any(value != EvidenceOrigin.LEGACY_UNKNOWN.value for value in facts["provenance"].values()):
        raise RuntimeError("synthetic fixture provenance must stay LEGACY_UNKNOWN")
    return facts


def facts_for_authenticated_submission(facts: dict) -> dict:
    """Return a copy whose identity leaves have no synthetic origin stamp.

    The authenticated structured-facts route may then stamp those leaves
    USER_SUPPLIED. The fixture file itself never carries that origin.
    """
    submitted = json.loads(json.dumps(facts))
    provenance = dict(submitted.get("provenance") or {})
    for path in list(provenance):
        if path.split(".")[-1] in _IDENTITY_PATH_MARKERS:
            del provenance[path]
    submitted["provenance"] = provenance
    if any(value == EvidenceOrigin.USER_SUPPLIED.value for value in provenance.values()):
        raise RuntimeError("submission copy still contains synthetic USER_SUPPLIED")
    return submitted


def main() -> None:
    facts = build_released_e2e_facts()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
