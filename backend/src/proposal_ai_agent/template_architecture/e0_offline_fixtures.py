"""Deterministic complete/synthetic facts for C1-certified 2.0.0 packages."""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
import json
import re
from typing import Any, Mapping

from .models import SlotContract
from .provider_contracts import CompletionStatus, ProviderResponse

GROUNDED_SCALAR = "The platform is proposed."
QUANTITY = {"value": "10", "unit": "W", "modality": "planned"}
INVESTMENT = {"value": "1", "unit": "W", "modality": "planned"}

LIST_KEYS = frozenset({
    "team_members", "areas_surveyed", "key_survey_observations", "project_milestones",
    "investment_phases", "level_1_tests", "system_modules_introduction",
    "conclusion_facts", "defence_application_facts", "civil_application_facts",
    "strategic_value_facts", "approved_locations", "proposed_locations",
    "phase_costs", "fail_safes", "capabilities", "modules", "components",
    "interfaces", "payloads", "communications", "deliverables", "milestones",
    "test_criteria", "integration_timeline", "standards", "reference_material",
    "engineering_focus_areas", "level_1_completion_criteria",
    "technology_readiness_level_roadmap", "risks_assumptions",
    "customer_segments", "user_representatives", "challenge_mapping",
    "milestone_exit_criteria", "auxiliary_components", "comparisons",
    "site_requirements", "references",
})


def _quantity_paths(slots: tuple[SlotContract, ...]) -> set[str]:
    paths: set[str] = set()
    for slot in slots:
        rule = slot.application_value
        if rule is None or rule.strategy != "SUM":
            continue
        paths.update(rule.operand_paths)
        if rule.reconciliation_path:
            paths.add(rule.reconciliation_path)
    return paths


def _list_paths(slots: tuple[SlotContract, ...]) -> set[str]:
    return {slot.collection_path for slot in slots if slot.collection_path}


def _capacity_caps(slots: tuple[SlotContract, ...]) -> dict[str, int]:
    """Strictest certified capacity per fact path (list facts must not overflow any slot)."""
    caps: dict[str, int] = {}
    for slot in slots:
        if slot.capacity_items is None:
            continue
        paths = (slot.collection_path,) if slot.collection_path else slot.required_facts
        for path in paths:
            if not path:
                continue
            previous = caps.get(path)
            caps[path] = slot.capacity_items if previous is None else min(previous, slot.capacity_items)
    return caps


def _cap_lists_to_capacity(facts: dict[str, Any], slots: tuple[SlotContract, ...]) -> None:
    from .runtime import FactSelector

    for path, capacity in _capacity_caps(slots).items():
        found, value = FactSelector._resolve(facts, path)
        if found and isinstance(value, list) and len(value) > capacity:
            del value[capacity:]


def _assign(facts: dict[str, Any], path: str, value: Any, *, list_paths: set[str]) -> None:
    parts = path.split(".")
    cursor: Any = facts
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        nxt = parts[index + 1] if not last else None
        child_path = ".".join(parts[: index + 1])
        child_is_list = child_path in list_paths or part in LIST_KEYS
        if isinstance(cursor, list):
            idx = int(part)
            while len(cursor) <= idx:
                if last:
                    cursor.append(None)
                elif nxt is not None and not nxt.isdecimal():
                    cursor.append({})
                elif child_is_list or (nxt is not None and nxt.isdecimal() and child_is_list):
                    cursor.append([])
                else:
                    cursor.append({})
            if last:
                cursor[idx] = value
                return
            if not isinstance(cursor[idx], (dict, list)):
                cursor[idx] = [] if child_is_list else {}
            cursor = cursor[idx]
            continue
        key = part
        if last:
            existing = cursor.get(key) if isinstance(cursor, dict) else None
            quantity = isinstance(value, dict) and {"value", "unit", "modality"} <= set(value)
            existing_nested = isinstance(existing, dict) and not (
                {"value", "unit", "modality"} <= set(existing)
            )
            if existing_nested and isinstance(value, str):
                return
            if isinstance(existing, list) and isinstance(value, str):
                return
            cursor[key] = value
            return
        if key not in cursor or not isinstance(cursor[key], (dict, list)):
            cursor[key] = [] if child_is_list else {}
        elif child_is_list and not isinstance(cursor[key], list):
            cursor[key] = []
        cursor = cursor[key]


def _leaf_for(path: str, slot: SlotContract, quantity_paths: set[str]) -> Any:
    if path in quantity_paths or path.endswith(".investment") or "module_power." in path:
        if "investment" in path or path.endswith("supplied_total_investment"):
            return dict(INVESTMENT)
        return dict(QUANTITY)
    if slot.content_type.value == "narrative" or (slot.content_type.name == "NARRATIVE"):
        words = []
        for requirement in slot.coverage_requirements:
            for word in re.findall(r"[A-Za-z]+", requirement):
                if len(word) >= 4:
                    words.append(word.lower())
        phrase = " ".join(dict.fromkeys(words)) or "platform"
        return (
            f"The {phrase} is proposed for the planned programme role. "
            "Work remains a planned activity pending destination-approved evidence."
        )
    if path.endswith(".phase"):
        return "Phase 1"
    if path.endswith(".name"):
        return "Ada Lovelace"
    if path.endswith(".designation") or path.endswith(".role"):
        return "Lead engineer"
    if path.endswith(".experience"):
        return "twelve years planned"
    return GROUNDED_SCALAR


def build_complete_facts(slots: tuple[SlotContract, ...]) -> dict[str, Any]:
    list_paths = _list_paths(slots)
    quantity_paths = _quantity_paths(slots)
    facts: dict[str, Any] = {}
    stamped_paths: list[str] = []
    for slot in slots:
        if slot.application_value is not None:
            continue
        for path in slot.required_facts:
            _assign(facts, path, _leaf_for(path, slot, quantity_paths), list_paths=list_paths)
            stamped_paths.append(path)
    for slot in slots:
        rule = slot.application_value
        if rule is None or rule.strategy != "SUM":
            continue
        for path in rule.operand_paths:
            kind = dict(INVESTMENT) if "investment" in path else dict(QUANTITY)
            _assign(facts, path, kind, list_paths=list_paths)
            stamped_paths.append(path)
    _fill_required_phase_labels(facts)
    _reconcile_sums(slots, facts)
    _cap_lists_to_capacity(facts, slots)
    # Known fixture builders must stamp fixture provenance. Never appear as USER_INPUT.
    from .evidence_provenance import EvidenceOrigin, collect_leaf_paths, stamp_facts_provenance

    paths = list(dict.fromkeys([*stamped_paths, *collect_leaf_paths(facts)]))
    stamp_facts_provenance(
        facts,
        paths,
        origin=EvidenceOrigin.CERTIFICATION_FIXTURE,
        builder_id="e0_offline_fixtures.build_complete_facts",
        overwrite=True,
    )
    return facts


def _fill_required_phase_labels(facts: dict[str, Any]) -> None:
    shipping = facts.get("shipping_facts")
    if not isinstance(shipping, dict):
        return
    phases = shipping.get("investment_phases")
    if isinstance(phases, list):
        for index, item in enumerate(phases):
            if isinstance(item, dict) and "phase" not in item:
                item["phase"] = f"Phase {index + 1}"
    costs = facts.get("phase_costs")
    if isinstance(costs, list):
        for index, item in enumerate(costs):
            if isinstance(item, dict) and "phase" not in item:
                item["phase"] = f"Phase {index + 1}"


def _path_total(facts: Mapping[str, Any], paths: tuple[str, ...]) -> dict[str, str]:
    from .runtime import FactSelector

    amounts = []
    unit = modality = None
    for path in paths:
        found, value = FactSelector._resolve(facts, path)
        if not found or not isinstance(value, Mapping):
            continue
        amounts.append(Decimal(str(value["value"])))
        unit, modality = value["unit"], value["modality"]
    total = sum(amounts, Decimal(0))
    return {"value": format(total, "f"), "unit": unit or "W", "modality": modality or "planned"}


def _reconcile_sums(slots: tuple[SlotContract, ...], facts: dict[str, Any]) -> None:
    list_paths = _list_paths(slots)
    for slot in slots:
        rule = slot.application_value
        if rule is None or rule.strategy != "SUM" or not rule.reconciliation_path:
            continue
        total = _path_total(facts, rule.operand_paths)
        _assign(facts, rule.reconciliation_path, total, list_paths=list_paths)


def with_collection_len(facts: Mapping[str, Any], collection_path: str, count: int) -> dict[str, Any]:
    from .runtime import FactSelector

    clone = deepcopy(dict(facts))
    found, rows = FactSelector._resolve(clone, collection_path)
    if found and isinstance(rows, list):
        items = rows
    elif found:
        items = [rows]
        _assign(clone, collection_path, items, list_paths={collection_path})
        found, items = FactSelector._resolve(clone, collection_path)
    else:
        items = []
        _assign(clone, collection_path, items, list_paths={collection_path})
        found, items = FactSelector._resolve(clone, collection_path)
    if not isinstance(items, list):
        raise ValueError(f"collection is not a list: {collection_path}")
    if count < len(items):
        del items[count:]
        return clone
    prototype = deepcopy(items[-1]) if items else GROUNDED_SCALAR
    while len(items) < count:
        extra = deepcopy(prototype)
        if isinstance(extra, dict) and "name" in extra:
            extra["name"] = f"Overflow extra"
        elif isinstance(extra, str):
            extra = "Overflow extra item"
        items.append(extra)
    return clone


def drop_required_path(facts: Mapping[str, Any], path: str) -> dict[str, Any]:
    clone = deepcopy(dict(facts))
    parts = path.split(".")
    cursor: Any = clone
    for part in parts[:-1]:
        cursor = cursor[int(part)] if isinstance(cursor, list) else cursor[part]
    last = parts[-1]
    if isinstance(cursor, list):
        cursor[int(last)] = ""
    else:
        cursor.pop(last, None)
    return clone


def application_metadata() -> dict[str, str]:
    return {
        "document_id": "OFFLINE-DOCUMENT",
        "document_number": "OFFLINE-DOCUMENT",
        "version_number": "two",
        "issue": "one",
        "revision": "zero",
        "date": "2026-09-07",
    }


class DeterministicStructuredOfflineProvider:
    """Network-free provider for current single and GenerationBlock contracts.

    Each response copies only values already rendered inside the destination's
    VERIFIED FACTS envelope. Destination references are used only as JSON
    routing keys and never enter generated prose.
    """

    provider_id = "deterministic_offline"
    model = "structured-grounded-v1"

    def __init__(self) -> None:
        self.requests: list[Any] = []

    @staticmethod
    def _fact_surfaces(value: Any) -> tuple[str, ...]:
        """Render only scalar surfaces already present in one fact value."""
        if isinstance(value, Mapping):
            if {"value", "unit"} <= set(value):
                parts = (
                    value.get("value"),
                    value.get("unit"),
                    value.get("modality"),
                )
                text = " ".join(str(part) for part in parts if part not in (None, ""))
                return (text,) if text else ()
            return tuple(
                surface
                for child in value.values()
                for surface in DeterministicStructuredOfflineProvider._fact_surfaces(child)
            )
        if isinstance(value, (list, tuple)):
            return tuple(
                surface
                for child in value
                for surface in DeterministicStructuredOfflineProvider._fact_surfaces(child)
            )
        if value in (None, "") or isinstance(value, bool):
            return ()
        return (str(value).strip(),)

    @staticmethod
    def _grounded_content(contract: str) -> str:
        facts: list[str] = []
        capture = False
        for line in contract.splitlines():
            if line.startswith("VERIFIED FACTS ONLY:"):
                capture = True
                continue
            if capture and line.startswith("AUTHORING CRAFT:"):
                break
            if capture and line.startswith("- ") and ": " in line:
                value = line[2:].split(": ", 1)[1].strip()
                if value and value != "None supplied":
                    try:
                        decoded = json.loads(value)
                    except json.JSONDecodeError:
                        decoded = value
                    facts.extend(
                        DeterministicStructuredOfflineProvider._fact_surfaces(decoded)
                    )
        surfaces = (fact.rstrip(" .!?") for fact in facts if fact)
        content = ". ".join(dict.fromkeys(fact for fact in surfaces if fact)).strip()
        if content and content[-1] not in ".!?":
            content += "."
        return content or "The supplied evidence contains no narrative proposition."

    def generate(self, request: Any) -> ProviderResponse:
        self.requests.append(request)
        if getattr(request, "response_schema", None) is not None:
            envelope = json.loads(request.user_prompt)
            text = json.dumps(
                {
                    "results": [
                        {
                            "destination_ref": item["destination_ref"],
                            "content": self._grounded_content(
                                item["narrative_contract"]
                            ),
                        }
                        for item in envelope["destinations"]
                    ]
                },
                ensure_ascii=False,
            )
        else:
            text = self._grounded_content(request.user_prompt or "")
        return ProviderResponse(
            text=text,
            completion_status=CompletionStatus.COMPLETE,
            stop_reason=CompletionStatus.COMPLETE,
            provider_attempts=1,
            provider=self.provider_id,
            model=self.model,
        )


__all__ = [
    "application_metadata",
    "build_complete_facts",
    "DeterministicStructuredOfflineProvider",
    "drop_required_path",
    "with_collection_len",
]
