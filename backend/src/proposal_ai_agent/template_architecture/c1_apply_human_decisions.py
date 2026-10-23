"""Apply explicit C1 human decisions onto the regenerated packet.

Writes hash-bound decisions and materializes candidate contracts.
Does not register packages or modify source.docx.
"""
from __future__ import annotations

from collections import defaultdict
import json
import re
from pathlib import Path
from typing import Any

from .certification_materializer import candidate_artifacts, materialize_decisions, snapshot_identity
from .models import TemplateReview
from .named_token import scan_docx_tokens
from .named_token_certification import (
    COMPARISON_CELL,
    INVESTMENT_TOTAL_PHASE_INDEX,
    MATRIX_CELL,
    MODULE_NAME,
    NAMED_T_FIELD,
    NUMBERED,
    OPAQUE_CELL,
    PHASE_C_ROOT,
    PHASE_C1_ROOT,
    PHASE_FIELD,
    TEAM_FIELD,
    REVIEW_FAMILIES_PATH,
)
from .named_token_rebaseline import FINAL_TEMPLATE_IDS, final_source_path, numbered_series
from .registry import canonical_json
from .style_authoring import style_template_family as family_of


REVIEW_VERSION = "c1_human_certification_v1"

SAFE_TO_BATCH_APPROVE = {
    "project_pru__identity_programme_name",
    "project_pru__named_table_t0_programme",
    "project_pru__named_table_t2_programme",
    "project_pru__named_table_t0_reference",
    "technical_proposal__identity_company_name",
    "technical_proposal__identity_cin",
    "technical_proposal__identity_gstin",
    "technical_proposal__identity_pan",
    "technical_proposal__singleton_submission_reference",
    "shipping_policy_central__identity_project_name_short",
    "shipping_policy_state__identity_project_name_short",
    "shipping_policy_central__singleton_recipient_channel",
    "shipping_policy_state__singleton_recipient_channel",
    "shipping_policy_central__singleton_recipient_name_title",
    "shipping_policy_state__singleton_recipient_name_title",
    "shipping_policy_central__singleton_recipient_jurisdiction",
}

IDENTITY_FACTS = {
    "identity_programme_name": "programme",
    "named_table_t0_programme": "programme",
    "named_table_t2_programme": "programme",
    "named_table_t0_reference": "reference",
    "identity_company_name": "company_name",
    "identity_cin": "cin",
    "identity_gstin": "gstin",
    "identity_pan": "pan",
    "singleton_submission_reference": "submission_reference",
    "identity_project_name_short": "project_name_short",
    "identity_project_name": "project_name",
    "identity_project_title": "project_title",
    "singleton_recipient_channel": "recipient_channel",
    "singleton_recipient_name_title": "recipient_name_title",
    "singleton_recipient_jurisdiction": "recipient_jurisdiction",
    "singleton_pru_subtitle": "proposal_subtitle",
}

T20_POWER = {
    1: "main_control_and_communication",
    2: "engine_start_and_auxiliary_control",
    3: "drive_by_wire_actuators",
    4: "nsvt_aamg",
    5: "camera_and_network_cards",
}
T6_POWER = {
    0: "main_control_and_communication",
    1: "engine_start_and_auxiliary_control",
    2: "drive_by_wire_actuators",
}
SURVEY_FIELDS = {
    "conducted_by": "survey_facts.conducted_by",
    "date": "survey_facts.date",
    "location": "survey_facts.location",
    "platform": "survey_facts.platform",
    "survey_type": "survey_facts.survey_type",
    "user_representatives": "survey_facts.user_representatives",
    "programme": "programme",
}
BOM_COLUMNS = {1: "item", 2: "suggested_specification", 3: "quantity"}
OPAQUE = re.compile(r"^(?P<table>t|table)(?P<n>\d+)_r(?P<row>\d+)_c(?P<col>\d+)$", re.I)


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _suffix(group_id: str) -> str:
    return group_id.split("__", 1)[-1]


def _fields(
    *,
    slot_id: str,
    semantic_role: str,
    authoring_family: str,
    required: bool,
    omission_policy: str,
    required_facts: list[str],
    value_owner: str,
    application_value: dict | None = None,
    content_type: str | None = None,
    collection_path: str | None = None,
    row_index: int | None = None,
    allow_na: bool = False,
    capacity_items: int | None = None,
    scalar_separator: str | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "slot_id": slot_id,
        "semantic_role": semantic_role,
        "authoring_family": authoring_family,
        "required": required,
        "omission_policy": omission_policy,
        "required_facts": required_facts,
        "value_owner": value_owner,
        "allow_na": allow_na,
    }
    if application_value is not None:
        data["application_value"] = application_value
    if content_type is not None:
        data["content_type"] = content_type
    if content_type == "scalar":
        data["paragraphs"] = {"min": 1, "preferred": 1, "max": 1}
        data["length"] = {"min_words": 0, "preferred_words": 8, "max_words": 40}
    elif content_type == "narrative":
        data["paragraphs"] = {"min": 1, "preferred": 2, "max": 4}
        data["length"] = {"min_words": 0, "preferred_words": 80, "max_words": 250}
    if collection_path is not None:
        data["collection_path"] = collection_path
    if row_index is not None:
        data["row_index"] = row_index
    if capacity_items is not None:
        data["capacity_items"] = capacity_items
    if scalar_separator is not None:
        data["scalar_separator"] = scalar_separator
    return data


def _meta(key: str) -> dict[str, str]:
    return {"strategy": "METADATA", "metadata_key": key}


def _sum(paths: tuple[str, ...], reconcile: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {"strategy": "SUM", "operand_paths": list(paths)}
    if reconcile:
        data["reconciliation_path"] = reconcile
    return data


def _replacement(ids: list[str], fields: dict[str, Any], *, repeat: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"source_slot_ids": ids, "fields": fields}
    if len(ids) > 1:
        item["repeat_behavior"] = repeat or "SAME_VALUE_GROUP"
    elif repeat:
        item["repeat_behavior"] = repeat
    return item


class ApplyContext:
    def __init__(self, template_id: str):
        self.template_id = template_id
        self.family = family_of(template_id)
        self.review = TemplateReview.model_validate(
            _load_json(PHASE_C_ROOT / template_id / "template_review_DRAFT.json")
        )
        self.candidates = _load_json(PHASE_C_ROOT / template_id / "destination_candidates.json")
        self.candidate_by_slot = {row["slot_id"]: row for row in self.candidates}
        packet = _load_json(PHASE_C1_ROOT / template_id / "decisions_template.json")
        self.groups = packet["groups"]
        ledger = _load_json(PHASE_C1_ROOT / "CORRECTION_LEDGER.json")
        self.ledger = {row["group_id"]: row for row in ledger["families"]}
        review_families = _load_json(REVIEW_FAMILIES_PATH)
        self.review_families = {row["group_id"]: row for row in review_families["families"]}
        self.matches = scan_docx_tokens(final_source_path(template_id))
        by_token: dict[str, list] = defaultdict(list)
        current_module = None
        self.module_by_match: dict[tuple[str, int], str | None] = {}
        for item in self.matches:
            by_token[item.token_id].append(item)
            named = MODULE_NAME.match(item.token_id)
            if named:
                current_module = f"module_{named.group('index')}"
            self.module_by_match[(item.token_id, item.occurrence_index)] = current_module
        self.by_token = by_token
        self.blocked: list[dict[str, str]] = []
        self.used_slot_ids: set[str] = set()

    def match_for_slot(self, slot_id: str):
        row = self.candidate_by_slot[slot_id]
        token = row["physical_token_id"]
        occ = 0
        found = re.search(r"_occ(\d+)$", slot_id)
        if found:
            occ = int(found.group(1)) - 1
        series = self.by_token.get(token) or ()
        if occ < len(series):
            return series[occ]
        return series[0] if series else None

    def module_for_slot(self, slot_id: str) -> str | None:
        match = self.match_for_slot(slot_id)
        if match is None:
            return None
        return self.module_by_match.get((match.token_id, match.occurrence_index))

    def preceding(self, slot_id: str) -> str:
        match = self.match_for_slot(slot_id)
        return (match.preceding_visible_text or "") if match else ""

    def unique_slot(self, preferred: str) -> str:
        text = re.sub(r"[^a-z0-9]+", "_", preferred.casefold()).strip("_")
        if not text or not text[0].isalpha():
            text = f"slot_{text}" if text else "slot"
        candidate = text
        index = 2
        while candidate in self.used_slot_ids:
            candidate = f"{text}_{index}"
            index += 1
        self.used_slot_ids.add(candidate)
        return candidate

    def block(self, group_id: str, reason: str) -> None:
        self.blocked.append({"group_id": group_id, "reason": reason})


def _identity_replacements(ctx: ApplyContext, group: dict[str, Any], fact: str) -> list[dict[str, Any]]:
    ids = list(group["slot_ids"])
    slot_id = ctx.unique_slot(fact if len(ids) > 1 else ids[0])
    return [_replacement(
        ids,
        _fields(
            slot_id=slot_id,
            semantic_role="document_identity",
            authoring_family=ctx.family,
            required=True,
            omission_policy="NEEDS_INPUT",
            required_facts=[fact],
            value_owner="USER_FACT",
            content_type="scalar",
        ),
        repeat="SAME_VALUE_GROUP" if len(ids) > 1 else None,
    )]


def _application_replacements(ctx: ApplyContext, group: dict[str, Any], key: str, slot_hint: str) -> list[dict[str, Any]]:
    ids = list(group["slot_ids"])
    slot_id = ctx.unique_slot(slot_hint if len(ids) == 1 else f"{slot_hint}_shared")
    return [_replacement(
        ids,
        _fields(
            slot_id=slot_id,
            semantic_role="document_identity",
            authoring_family=ctx.family,
            required=True,
            omission_policy="NEEDS_INPUT",
            required_facts=[],
            value_owner="APPLICATION_OWNED",
            application_value=_meta(key),
            content_type="scalar",
        ),
        repeat="SAME_VALUE_GROUP" if len(ids) > 1 else None,
    )]


def _per_slot(ctx: ApplyContext, group: dict[str, Any], builder) -> list[dict[str, Any]]:
    replacements = []
    for slot_id in group["slot_ids"]:
        replacements.append(builder(slot_id))
    return replacements


def _list_item(ctx: ApplyContext, slot_id: str, collection: str, field: str | None, index: int, capacity: int, *, required: bool, owner: str, role: str, content_type: str) -> dict[str, Any]:
    path = f"{collection}.{index}" + (f".{field}" if field else "")
    omission = "NEEDS_INPUT" if required else "BLANK_UNUSED_ROW"
    new_id = ctx.unique_slot(slot_id)
    return _replacement(
        [slot_id],
        _fields(
            slot_id=new_id,
            semantic_role=role,
            authoring_family=ctx.family,
            required=required,
            omission_policy=omission,
            required_facts=[path],
            value_owner=owner,
            content_type=content_type,
            collection_path=collection,
            row_index=index,
            capacity_items=capacity,
        ),
    )


def _narrative(ctx: ApplyContext, slot_id: str, path: str, role: str, *, required: bool = True) -> dict[str, Any]:
    return _replacement(
        [slot_id],
        _fields(
            slot_id=ctx.unique_slot(slot_id),
            semantic_role=role,
            authoring_family=ctx.family,
            required=required,
            omission_policy="NEEDS_INPUT" if required else "BLANK_IF_MISSING",
            required_facts=[path],
            value_owner="LLM_WORDING",
            content_type="narrative",
        ),
    )


def _user_scalar(ctx: ApplyContext, slot_id: str, path: str, role: str, *, required: bool = True, allow_na: bool = False) -> dict[str, Any]:
    return _replacement(
        [slot_id],
        _fields(
            slot_id=ctx.unique_slot(slot_id),
            semantic_role=role,
            authoring_family=ctx.family,
            required=required,
            omission_policy="NEEDS_INPUT" if required else "BLANK_IF_MISSING",
            required_facts=[path],
            value_owner="USER_FACT",
            content_type="scalar",
            allow_na=allow_na,
        ),
    )


def _token_index(token: str) -> int | None:
    numbered = NUMBERED.match(token) or PHASE_FIELD.match(token) or TEAM_FIELD.match(token) or MODULE_NAME.match(token)
    if numbered and "index" in numbered.groupdict() and numbered.group("index"):
        return int(numbered.group("index"))
    series = numbered_series(token)
    return series[1] if series else None


def _apply_group(ctx: ApplyContext, group: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    gid = group["group_id"]
    suffix = _suffix(gid)
    ids = list(group["slot_ids"])
    ledger = ctx.ledger.get(gid) or {}
    corrected = dict(ledger.get("proposed_corrected_fields") or {})
    classification = ledger.get("classification") or "NEW_INVENTORY_AFTER_SCANNER_REPAIR"

    if gid in SAFE_TO_BATCH_APPROVE:
        fact = IDENTITY_FACTS[suffix]
        return "CHANGE", _identity_replacements(ctx, group, fact)

    if suffix in {"identity_document_id", "identity_version_number"} or suffix.startswith("identity_document"):
        key = "document_id" if "document_id" in suffix else "version_number"
        return "CHANGE", _application_replacements(ctx, group, key, ids[0])

    if suffix == "named_table_t0_document_no":
        return "CHANGE", _application_replacements(ctx, group, "document_number", "t0_document_no")

    if suffix == "singleton_programme_code_line":
        return "CHANGE", _identity_replacements(ctx, group, "programme_code_line")

    if suffix == "opaque_table_t1":
        mapping = {0: "document_number", 1: "issue", 2: "revision", 3: "date"}
        replacements = []
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            parsed = OPAQUE.match(token)
            key = mapping[int(parsed.group("col"))]
            replacements.append(_replacement(
                [slot_id],
                _fields(
                    slot_id=ctx.unique_slot(f"t1_{key}"),
                    semantic_role="document_identity",
                    authoring_family=ctx.family,
                    required=True,
                    omission_policy="NEEDS_INPUT",
                    required_facts=[],
                    value_owner="APPLICATION_OWNED",
                    application_value=_meta(key if key != "date" else "date"),
                    content_type="scalar",
                ),
            ))
        return "CHANGE", replacements

    if suffix.startswith("named_table_t19") or suffix == "named_table_t19_endurance_repeat":
        field = suffix.replace("named_table_t19_", "").replace("_repeat", "")
        path = f"module_facts.module_6.platform_specifications.{field}"
        if suffix.endswith("_repeat") or len(ids) > 1:
            # Same visible Endurance label on both occurrences.
            slot_id = ctx.unique_slot("t19_endurance")
            return "CHANGE", [_replacement(
                ids,
                _fields(
                    slot_id=slot_id,
                    semantic_role="technical_approach",
                    authoring_family=ctx.family,
                    required=True,
                    omission_policy="NEEDS_INPUT",
                    required_facts=[path if field == "endurance" else path],
                    value_owner="USER_FACT",
                    content_type="scalar",
                ),
                repeat="SAME_VALUE_GROUP",
            )]
        return "CHANGE", [_user_scalar(ctx, ids[0], path, "technical_approach")]

    if suffix == "module_identity":
        replacements = []
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            named = MODULE_NAME.match(token)
            module = f"module_{named.group('index')}"
            field = "short_name" if named.group("short") else "name"
            replacements.append(_user_scalar(
                ctx, slot_id, f"module_facts.{module}.{field}", "technical_approach",
            ))
        return "CHANGE", replacements

    if suffix in {"series_introduction", "series_integration", "series_power_consumption", "series_bill_of_materials_bom"}:
        attr = {
            "series_introduction": "introduction",
            "series_integration": "integration",
            "series_power_consumption": "power_consumption",
            "series_bill_of_materials_bom": "bill_of_materials_bom",
        }[suffix]
        owner = "LLM_WORDING" if attr in {"introduction", "integration"} else "USER_FACT"
        content = "narrative" if owner == "LLM_WORDING" else "scalar"
        role = "executive_summary" if attr == "introduction" else "technical_approach"
        replacements = []
        for slot_id in ids:
            module = ctx.module_for_slot(slot_id)
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            index = (_token_index(token) or 1) - 1
            if module:
                collection = f"module_facts.{module}.{attr}"
                path = f"{collection}.{index}"
            else:
                collection = f"system_modules_introduction" if attr == "introduction" else f"certified_tables.unscoped.{attr}"
                path = f"{collection}.{index}"
            if owner == "LLM_WORDING":
                replacements.append(_narrative(ctx, slot_id, path, role, required=index == 0 or module is not None))
            else:
                replacements.append(_user_scalar(ctx, slot_id, path, role, required=True))
        return "CHANGE", replacements

    if suffix.startswith("named_table_t2_"):
        field = suffix.replace("named_table_t2_", "")
        path = SURVEY_FIELDS.get(field)
        if path == "programme":
            return "CHANGE", _identity_replacements(ctx, group, "programme")
        if field == "user_representatives":
            return "CHANGE", [_user_scalar(ctx, ids[0], path, "technical_approach", required=True)]
        if path:
            return "CHANGE", [_user_scalar(ctx, ids[0], path, "technical_approach")]
        ctx.block(gid, f"survey field {field} has no certified path")
        return "CHANGE", [_user_scalar(ctx, ids[0], f"survey_facts.{field}", "technical_approach")]

    if suffix == "power_budget_named_cells":
        replacements = []
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            row = int(re.search(r"r(\d+)_power_w", token).group(1))
            key = T6_POWER[row]
            replacements.append(_user_scalar(
                ctx, slot_id, f"module_power.{key}", "technical_approach",
            ))
        return "CHANGE", replacements

    if suffix == "opaque_table_t20":
        replacements = []
        operands = tuple(f"module_power.{name}" for name in T20_POWER.values())
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            row = int(OPAQUE.match(token).group("row"))
            if row == 6:
                replacements.append(_replacement(
                    [slot_id],
                    _fields(
                        slot_id=ctx.unique_slot("t20_total_power"),
                        semantic_role="technical_approach",
                        authoring_family=ctx.family,
                        required=True,
                        omission_policy="NEEDS_INPUT",
                        required_facts=[],
                        value_owner="APPLICATION_OWNED",
                        application_value=_sum(operands),
                        content_type="scalar",
                    ),
                ))
            else:
                key = T20_POWER[row]
                replacements.append(_user_scalar(ctx, slot_id, f"module_power.{key}", "technical_approach"))
        return "CHANGE", replacements

    if suffix == "investment_phases":
        replacements = []
        n_phases = 4 if ctx.template_id.endswith("central") else 5
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            parsed = PHASE_FIELD.match(token)
            index = int(parsed.group("index")) - 1
            field = parsed.group("field")
            required = index < n_phases
            replacements.append(_list_item(
                ctx, slot_id, "shipping_facts.investment_phases", field, index, n_phases,
                required=required, owner="USER_FACT", role="milestones", content_type="scalar",
            ))
        return "CHANGE", replacements

    if suffix == "investment_totals":
        n_phases = 4 if ctx.template_id.endswith("central") else 5
        operands = tuple(f"shipping_facts.investment_phases.{i}.investment" for i in range(n_phases))
        replacements = []
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            if token.endswith("_investment"):
                replacements.append(_replacement(
                    [slot_id],
                    _fields(
                        slot_id=ctx.unique_slot("investment_total"),
                        semantic_role="milestones",
                        authoring_family=ctx.family,
                        required=True,
                        omission_policy="NEEDS_INPUT",
                        required_facts=[],
                        value_owner="APPLICATION_OWNED",
                        application_value=_sum(operands, "shipping_facts.supplied_total_investment"),
                        content_type="scalar",
                    ),
                ))
            else:
                replacements.append(_user_scalar(
                    ctx, slot_id, "shipping_facts.total_elapsed_duration", "milestones",
                ))
        return "CHANGE", replacements

    if suffix == "comparison_matrix":
        replacements = []
        capacity = 12 if ctx.template_id.endswith("central") else 11
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            parsed = COMPARISON_CELL.match(token)
            row, col = parsed.group("row"), parsed.group("col")
            replacements.append(_user_scalar(
                ctx, slot_id, f"shipping_facts.comparison_matrix.{row}.{col}", "strategic_alignment",
            ))
        return "CHANGE", replacements

    if suffix.startswith("matrix_"):
        name = suffix.replace("matrix_", "")
        replacements = []
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            parsed = MATRIX_CELL.match(token)
            replacements.append(_user_scalar(
                ctx, slot_id,
                f"shipping_facts.comparison_matrix.{name}_{parsed.group('row')}_{parsed.group('col')}",
                "strategic_alignment",
            ))
        return "CHANGE", replacements

    if suffix == "team_roster":
        replacements = []
        capacity = max(_token_index(ctx.candidate_by_slot[s]["physical_token_id"]) or 1 for s in ids)
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            parsed = TEAM_FIELD.match(token)
            index = int(parsed.group("index")) - 1
            field = {"name": "name", "designation": "designation", "experience_years": "experience"}[parsed.group("field")]
            replacements.append(_list_item(
                ctx, slot_id, "team_members", field, index, capacity,
                required=False, owner="USER_FACT", role="strategic_alignment", content_type="scalar",
            ))
        return "CHANGE", replacements

    if suffix == "series_preferred_locations":
        replacements = []
        for slot_id in ids:
            pre = ctx.preceding(slot_id).casefold()
            collection = "shipping_facts.approved_locations" if "approv" in pre else "shipping_facts.proposed_locations"
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            index = (_token_index(token) or 1) - 1
            replacements.append(_list_item(
                ctx, slot_id, collection, None, index, group.get("numbered_capacity") or index + 1,
                required=False, owner="USER_FACT", role="strategic_alignment", content_type="scalar",
            ))
        return "CHANGE", replacements

    if suffix == "series_shipyard_facilities_equipment":
        replacements = []
        for slot_id in ids:
            pre = ctx.preceding(slot_id).casefold()
            status = "approved" if "approv" in pre else "proposed"
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            index = (_token_index(token) or 1) - 1
            replacements.append(_user_scalar(
                ctx, slot_id, f"shipping_facts.facilities.{status}_{index}", "strategic_alignment",
            ))
        return "CHANGE", replacements

    if suffix in {"series_site_requirement", "series_metric_value", "series_stat_value"}:
        root = {
            "series_site_requirement": "shipping_facts.site_requirement_values",
            "series_metric_value": "shipping_facts.metrics",
            "series_stat_value": "shipping_facts.metrics",
        }[suffix]
        replacements = []
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            index = _token_index(token) or 1
            replacements.append(_user_scalar(ctx, slot_id, f"{root}.{index}", "strategic_alignment"))
        return "CHANGE", replacements

    if suffix.startswith("series_duration_month"):
        replacements = []
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            replacements.append(_narrative(
                ctx, slot_id, f"milestone_plan.{token}", "milestones", required=True,
            ))
        return "CHANGE", replacements

    if suffix.startswith("series_handover_"):
        table = suffix.replace("series_handover_", "").replace("_detail", "")
        replacements = []
        capacity = group.get("numbered_capacity") or len(ids)
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            index = (_token_index(token) or 1) - 1
            replacements.append(_list_item(
                ctx, slot_id, f"handover.{table}", "details_acceptance_criteria", index, capacity,
                required=True, owner="USER_FACT", role="milestones", content_type="scalar",
            ))
        return "CHANGE", replacements

    if suffix == "series_milestone_exit_criteria":
        replacements = []
        for i, slot_id in enumerate(ids):
            replacements.append(_user_scalar(
                ctx, slot_id, f"milestone_exit_criteria.{i}.criterion", "milestones",
            ))
        return "CHANGE", replacements

    if suffix == "series_oem_selection":
        replacements = []
        for slot_id in ids:
            replacements.append(_narrative(
                ctx, slot_id, "certified_tables.oem_selection.planned", "technical_approach", required=True,
            ))
        return "CHANGE", replacements

    if suffix == "series_trl_deliverable":
        replacements = []
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            index = _token_index(token) or 1
            replacements.append(_user_scalar(
                ctx, slot_id, f"trl_roadmap.trl_{index}.deliverable_objective", "milestones",
            ))
        return "CHANGE", replacements

    if suffix in {"series_areas_surveyed", "series_key_survey_observations", "series_project_milestones"}:
        collection = {
            "series_areas_surveyed": "areas_surveyed",
            "series_key_survey_observations": "key_survey_observations",
            "series_project_milestones": "project_milestones",
        }[suffix]
        capacity = max((_token_index(ctx.candidate_by_slot[s]["physical_token_id"]) or 1) for s in ids)
        replacements = []
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            index = (_token_index(token) or 1) - 1
            replacements.append(_list_item(
                ctx, slot_id, collection, None, index, capacity,
                required=False, owner="USER_FACT", role="technical_approach", content_type="scalar",
            ))
        return "CHANGE", replacements

    if suffix in {"series_project_objective", "series_purpose", "series_scope", "series_survey_objective"}:
        fact = {
            "series_project_objective": "objective",
            "series_purpose": "purpose",
            "series_scope": "scope",
            "series_survey_objective": "survey_objective",
        }[suffix]
        replacements = []
        for i, slot_id in enumerate(ids):
            required = i == 0
            replacements.append(_narrative(ctx, slot_id, fact, "executive_summary" if "objective" in suffix or suffix.endswith("purpose") else "scope_body", required=required))
        return "CHANGE", replacements

    if suffix.startswith("outline_"):
        stem = suffix[len("outline_"):]
        replacements = []
        for i, slot_id in enumerate(ids):
            replacements.append(_narrative(
                ctx, slot_id, f"technical_submission.outline_evidence.{stem}",
                "technical_approach", required=i == 0,
            ))
        return "CHANGE", replacements

    if suffix == "certified_descriptive_bracket":
        replacements = []
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            if token.startswith("UDYAM"):
                replacements.append(_user_scalar(
                    ctx, slot_id, "technical_submission.udyam_registration_number",
                    "document_identity", required=True,
                ))
            else:
                replacements.append(_user_scalar(
                    ctx, slot_id, "technical_submission.security_classification",
                    "document_identity", required=True,
                ))
        return "CHANGE", replacements

    if suffix == "singleton_security_classification":
        return "CHANGE", [_user_scalar(ctx, ids[0], "technical_submission.security_classification", "document_identity")]

    if suffix in {"singleton_consolidated_references_list", "singleton_ip_clause_reference"}:
        key = "references" if "references" in suffix else "ip_clause"
        return "CHANGE", [_user_scalar(ctx, ids[0], f"technical_submission.{key}", "technical_approach")]

    if suffix == "singleton_estimate":
        return "CHANGE", [_user_scalar(ctx, ids[0], "phase_costs.0.supplied_total", "milestones")]

    if suffix.startswith("series_heading") or suffix == "generated_or_optional_headings" or suffix == "series_cover":
        replacements = []
        for slot_id in ids:
            token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
            replacements.append(_user_scalar(
                ctx, slot_id, f"technical_submission.section_headings.{token.casefold()}",
                "document_identity", required=True,
            ))
        return "CHANGE", replacements

    if suffix.startswith("opaque_table_"):
        return "CHANGE", _opaque_table(ctx, group, corrected)

    if suffix == "state_name" or suffix == "identity_state_name":
        return "CHANGE", _identity_replacements(ctx, group, "shipping_facts.jurisdiction")

    shipping_narrative = {
        "series_a_scope": ("scope", "scope_body"),
        "series_b_funding_plan": ("shipping_facts.metrics.funding_plan", "strategic_alignment"),
        "series_executive_summary": ("proposal_title", "executive_summary"),
        "series_conclusion": ("conclusion_facts", "executive_summary"),
        "series_project_vision": ("purpose", "executive_summary"),
        "series_strategic_objectives": ("objective", "strategic_alignment"),
        "series_why_maharashtra": ("shipping_facts.jurisdiction", "strategic_alignment"),
        "series_expected_economic_strategic_impact": ("strategic_value_facts", "strategic_alignment"),
        "series_maritime_amrit_kaal_vision_2047": ("strategic_value_facts", "strategic_alignment"),
        "series_execution_team_leadership": ("team_members", "strategic_alignment"),
        "series_site_infrastructure_partnership_ask": ("shipping_facts.site_requirement_values.partnership", "strategic_alignment"),
        "series_the_project_a_greenfield_smart_anchor_sh": ("scope", "executive_summary"),
        "series_ancillary_ecosystem_units_100_acres": ("shipping_facts.site_requirement_values.ancillary", "strategic_alignment"),
        "series_partnership_sought_from_the_government_o": ("collaboration_objective", "strategic_alignment"),
        "series_aligning_with_the_hon_ble_defence_minist": ("defence_application_facts", "strategic_alignment"),
    }
    if suffix in shipping_narrative:
        path, role = shipping_narrative[suffix]
        replacements = []
        for i, slot_id in enumerate(ids):
            replacements.append(_narrative(ctx, slot_id, path, role, required=i == 0))
        return "CHANGE", replacements

    # Fallback: ledger concrete fact_path without placeholders, else destination-scoped USER_FACT.
    path = corrected.get("fact_path")
    if isinstance(path, str) and "{" not in path and path:
        owner = "LLM_WORDING" if group.get("value_owner") == "LLM_WORDING" or group.get("content_type") == "narrative" else "USER_FACT"
        replacements = []
        for i, slot_id in enumerate(ids):
            if owner == "LLM_WORDING":
                replacements.append(_narrative(ctx, slot_id, path, group.get("proposed_semantic_role") or "technical_approach", required=i == 0))
            else:
                replacements.append(_user_scalar(ctx, slot_id, path, group.get("proposed_semantic_role") or "technical_approach"))
        return "CHANGE", replacements

    draft_type = ctx.review.reviewed_slots[0].content_type.value
    replacements = []
    for slot_id in ids:
        row = ctx.candidate_by_slot[slot_id]
        content = row.get("content_type") or "scalar"
        path = f"certified_tables.{ctx.template_id}.{slot_id}"
        if content == "narrative" or group.get("value_owner") == "LLM_WORDING":
            replacements.append(_narrative(ctx, slot_id, path, group.get("proposed_semantic_role") or "executive_summary"))
        else:
            replacements.append(_user_scalar(ctx, slot_id, path, group.get("proposed_semantic_role") or "document_identity"))
    if classification == "NEW_INVENTORY_AFTER_SCANNER_REPAIR" and suffix.startswith("outline_"):
        pass
    return "CHANGE", replacements


def _opaque_table(ctx: ApplyContext, group: dict[str, Any], corrected: dict[str, Any]) -> list[dict[str, Any]]:
    columns: list[str] = list(corrected.get("column_fields") or [])
    fact_path = str(corrected.get("fact_path") or "")
    collection = fact_path.split(".item_")[0] if ".item_" in fact_path else f"certified_tables.{_suffix(group['group_id'])}"
    split = dict(corrected.get("split_capacities") or {})
    replacements = []
    for slot_id in group["slot_ids"]:
        token = ctx.candidate_by_slot[slot_id]["physical_token_id"]
        parsed = OPAQUE.match(token)
        row = int(parsed.group("row"))
        col = int(parsed.group("col"))
        pre = ctx.preceding(slot_id)
        field = None
        if columns:
            # Prefer 1-based data columns when c0 is a static serial.
            if col == 0 and "row_heading" in columns:
                field = "row_heading"
            elif 1 <= col <= len(columns) and columns[0] != "row_heading":
                field = columns[col - 1] if col - 1 < len(columns) else columns[-1]
            elif 0 <= col < len(columns):
                field = columns[col]
        if not field:
            field = BOM_COLUMNS.get(col) or f"c{col}"
        local_collection = collection
        if split:
            folded = re.sub(r"[^a-z0-9]+", "", pre.casefold())
            if "electricalpower" in folded:
                local_collection = "bom.electrical_power"
            elif "operatorcontrol" in folded:
                local_collection = "bom.operator_control_station"
            elif "mechanicalfabrication" in folded:
                local_collection = "bom.mechanical_fabrication"
            elif "wiring" in folded or "harness" in folded:
                local_collection = "bom.wiring_harness"
            elif "actuator" in folded:
                local_collection = "bom.actuators"
            elif "motor" in folded:
                local_collection = "bom.motor_drive"
        logical = max(row - 1, 0)
        path = f"{local_collection}.{logical}.{field}"
        header_row = row == 0 and "APPLICATION_OWNED" in str(corrected.get("value_owner") or "")
        if header_row and not (pre.strip()):
            replacements.append(_user_scalar(
                ctx, slot_id, f"{collection}.headers.{col}", "technical_approach", required=True,
            ))
            continue
        if "Total" in pre[-24:] and field in {"power_w", "investment"}:
            ctx.block(group["group_id"], "opaque total cell uses application-owned sum where labelled Total")
        replacements.append(_user_scalar(ctx, slot_id, path, "technical_approach", required=True))
    return replacements


def apply_template(template_id: str) -> dict[str, Any]:
    ctx = ApplyContext(template_id)
    decided = []
    for group in ctx.groups:
        decision, replacements = _apply_group(ctx, group)
        payload = dict(group)
        payload["source_slot_ids"] = list(group["slot_ids"])
        payload["proposed_slots"] = []
        payload["human_decision"] = {
            "decision": decision,
            "replacements": replacements,
            "notes": "Explicit 2026-09-07 human certification decisions applied to the regenerated C1 packet.",
        }
        payload["auto_approved"] = False
        decided.append(payload)
    snapshot = snapshot_identity(ctx.review, decided, REVIEW_VERSION)
    ledger = {
        "template_id": ctx.review.template_id,
        "template_version": ctx.review.template_version,
        "source_template_hash": ctx.review.source_template_hash,
        "review_version": REVIEW_VERSION,
        "snapshot_hash": snapshot,
        "status": "DECISIONS_RECORDED_NOT_REGISTERED",
        "auto_approved": False,
        "packages_compiled": False,
        "groups": decided,
    }
    artifacts = materialize_decisions(
        ctx.review, ledger, expected_snapshot=snapshot, review_version=REVIEW_VERSION,
    )
    owned = [slot.slot_id for slot in artifacts["template_review"].reviewed_slots]
    binding_ids = [b.binding_id for b in artifacts["bindings"]]
    source_slots = [s.slot_id for s in ctx.review.reviewed_slots]
    if sorted(binding_ids) != sorted({b.binding_id for b in artifacts["bindings"]}) or len(binding_ids) != len(set(binding_ids)):
        raise ValueError("binding ownership is not unique")
    # Every original reviewed slot is consumed by replacements; bindings preserved 1:1 plus merges.
    original_bindings = []
    for item in ctx.review.reviewed_slots:
        original_bindings.append(item.binding.binding_id)
        original_bindings.extend(b.binding_id for b in item.additional_bindings)
    if sorted(original_bindings) != sorted(binding_ids):
        raise ValueError("physical bindings omitted or multiplied")
    return {
        "ledger": ledger,
        "artifacts": artifacts,
        "blocked": ctx.blocked,
        "slot_count": len(owned),
        "binding_count": len(binding_ids),
        "source_slot_count": len(source_slots),
    }


def write_applied_decisions(*, output_root: Path | None = None) -> dict[str, Any]:
    output_root = output_root or PHASE_C1_ROOT
    summary = {
        "status": "DECISIONS_RECORDED_NOT_REGISTERED",
        "auto_approved": False,
        "packages_compiled": False,
        "phase_e_started": False,
        "review_version": REVIEW_VERSION,
        "templates": {},
        "blocked": [],
    }
    for template_id in FINAL_TEMPLATE_IDS:
        result = apply_template(template_id)
        folder = output_root / template_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "decisions_template.json").write_text(
            json.dumps(result["ledger"], indent=2), encoding="utf-8"
        )
        candidate_dir = folder / "candidate"
        candidate_dir.mkdir(parents=True, exist_ok=True)
        review = result["artifacts"]["template_review"]
        (candidate_dir / "template_review.json").write_text(
            review.model_dump_json(indent=2), encoding="utf-8"
        )
        (candidate_dir / "slots.json").write_bytes(
            canonical_json([s.model_dump(mode="json") for s in result["artifacts"]["slots"]])
        )
        (candidate_dir / "bindings.json").write_bytes(
            canonical_json([b.model_dump(mode="json") for b in result["artifacts"]["bindings"]])
        )
        (candidate_dir / "requirements.json").write_text(
            result["artifacts"]["requirements"].model_dump_json(indent=2), encoding="utf-8"
        )
        summary["templates"][template_id] = {
            "snapshot_hash": result["ledger"]["snapshot_hash"],
            "slot_count": result["slot_count"],
            "binding_count": result["binding_count"],
            "source_slot_count": result["source_slot_count"],
            "blocked_count": len(result["blocked"]),
            "candidate_dir": str(candidate_dir),
        }
        summary["blocked"].extend(result["blocked"])
    (output_root / "HUMAN_DECISIONS_APPLIED.json").write_text(
        json.dumps({k: v for k, v in summary.items() if k != "blocked"} | {"blocked": summary["blocked"]}, indent=2),
        encoding="utf-8",
    )
    blocked_md = ["# Remaining BLOCKED decisions", ""]
    if not summary["blocked"]:
        blocked_md.append("_None._")
    else:
        for item in summary["blocked"]:
            blocked_md.append(f"- `{item['group_id']}`: {item['reason']}")
    (output_root / "REMAINING_BLOCKED.md").write_text("\n".join(blocked_md) + "\n", encoding="utf-8")
    return summary


__all__ = [
    "REVIEW_VERSION",
    "SAFE_TO_BATCH_APPROVE",
    "apply_template",
    "write_applied_decisions",
]
