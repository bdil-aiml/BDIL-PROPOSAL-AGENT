"""Phase C1 grouped human TemplateReview packet generator.

Reads Phase C DRAFT destination candidates only. Does not scan or modify
source.docx, does not compile/register packages, and never marks APPROVED.
Physical token names remain locators; groups are proposed decision families.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Iterable, Literal

from .named_token import CERTIFIED_DESCRIPTIVE_BRACKETS
from .named_token_rebaseline import FINAL_TEMPLATE_IDS, ROOT, numbered_series
from .style_authoring import style_template_family


Confidence = Literal["HIGH", "MEDIUM", "LOW"]
Owner = Literal["USER_FACT", "APPLICATION_OWNED", "LLM_WORDING"]
Repeat = Literal["SAME_VALUE_GROUP", "CONTEXT_DISTINCT"]
Unused = Literal["BLANK", "SUPPRESS", "N/A", "NEEDS_INPUT"]

PHASE_C_ROOT = ROOT / "docs" / "stabilization" / "phase_c_rebaseline"
PHASE_C1_ROOT = ROOT / "docs" / "stabilization" / "phase_c1_certification"

OPAQUE_CELL = re.compile(r"^(?P<table>t|table)(?P<n>\d+)_r(?P<row>\d+)_c(?P<col>\d+)$", re.I)
COMPARISON_CELL = re.compile(r"^comparison_r(?P<row>\d+)_c(?P<col>\d+)$", re.I)
MATRIX_CELL = re.compile(
    r"^(?P<matrix>land_civil|utilities)_row(?P<row>\d+)_col(?P<col>\d+)$", re.I
)
TEAM_FIELD = re.compile(
    r"^team_member_(?P<index>\d+)_(?P<field>name|designation|experience_years)$"
)
PHASE_FIELD = re.compile(r"^phase(?P<index>\d+)_(?P<field>duration|investment)$")
# Last writable phaseN_* pair is the Total row, not an extra supplied phase.
INVESTMENT_TOTAL_PHASE_INDEX = {
    "shipping_policy_central": 5,
    "shipping_policy_state": 6,
}
MODULE_NAME = re.compile(r"^module_(?P<index>\d+)_name(?P<short>_short)?$")
NAMED_T_FIELD = re.compile(r"^t(?P<table>\d+)_(?P<field>(?!r\d+_c\d+$).+)$")
NUMBERED = re.compile(r"^(?P<stem>[A-Za-z][A-Za-z0-9_]*?)_(?P<index>\d+)$")

PROJECT_FACTS_FIELDS = frozenset({
    "document_number", "programme", "proposal_title", "proposal_subtitle",
    "collaboration_partner_name", "collaboration_objective",
    "institutional_access_qualifier", "positioned_partner_name",
    "strategic_value_for", "customer_segments", "defence_application_facts",
    "civil_application_facts", "manufacturing_capability_scale_facts",
    "strategic_value_facts", "conclusion_facts", "reference", "prepared_by",
    "recipient", "purpose", "objective", "scope", "survey_summary",
    "survey_objective", "survey_details", "areas_surveyed",
    "key_survey_observations", "target_terrain", "key_observations",
    "airframe_type", "mtow", "endurance", "range_los", "ceiling", "speed",
    "wind_resistance", "ip_rating_target", "autopilot", "navigation",
    "ai_compute", "day_camera", "thermal_camera", "laser_range_finder",
    "encryption", "frequency", "system_voltage", "emi_emc_focus",
    "thermal_focus", "vibration_focus", "fail_safes", "capabilities",
    "modules", "components", "specifications", "interfaces", "payloads",
    "communications", "deliverables", "milestones", "project_milestones",
    "test_criteria", "current_trl", "target_trl", "integration_timeline",
    "standards", "reference_material", "engineering_focus_areas",
    "level_1_completion_criteria", "technology_readiness_level_roadmap",
    "risks_assumptions", "defence_integration_qualifier",
    "civil_integration_qualifier", "power",
})

# Explicit locator → ProjectFacts path. Unlisted names are not inferred.
PRU_FACT_ALIASES = {
    "programme_name": "programme",
    "programme": "programme",
    "t0_programme": "programme",
    "t2_programme": "programme",
    "t0_document_no": "document_number",
    "document_number": "document_number",
    "t0_reference": "reference",
    "reference": "reference",
    "proposal_title": "proposal_title",
    "pru_subtitle": "proposal_subtitle",
    "areas_surveyed": "areas_surveyed",
    "key_survey_observations": "key_survey_observations",
    "modules": "modules",
    "t19_airframe": "airframe_type",
    "t19_endurance": "endurance",
    "endurance": "endurance",
    "integration": "integration_timeline",
    "power_consumption": "power",
    "t6_power_w": "power",
}

IDENTITY_TOKENS = frozenset({
    "programme_name", "programme_name_short", "project_name", "project_name_short",
    "state_name", "COMPANY_NAME", "CIN", "GSTIN", "PAN", "DOCUMENT_ID",
    "VERSION_NUMBER", "document_number", "client_name", "proposal_title",
    "project_title",
})
APPLICATION_OWNED = frozenset({"DOCUMENT_ID", "VERSION_NUMBER", "document_number"})
TRUNCATED_STEMS = frozenset({
    "aligning_with_the_hon_ble_defence_minist",
    "the_project_a_greenfield_smart_anchor_sh",
    "partnership_sought_from_the_government_o",
})
NARRATIVE_STEMS = frozenset({
    "introduction", "scope", "executive_summary", "conclusion", "purpose",
    "project_vision", "why_maharashtra", "a_scope", "strategic_objectives",
    "expected_economic_strategic_impact", "maritime_amrit_kaal_vision_2047",
    "aligning_with_the_hon_ble_defence_minist",
    "the_project_a_greenfield_smart_anchor_sh",
    "partnership_sought_from_the_government_o",
    "ancillary_ecosystem_units_100_acres",
    "site_infrastructure_partnership_ask",
    "execution_team_leadership",
})
STYLE_ROLE = {
    "executive_summary": "executive_summary",
    "introduction": "executive_summary",
    "scope": "scope_body",
    "a_scope": "scope_body",
    "purpose": "purpose_body",
    "strategic_objectives": "strategic_alignment",
    "project_name": "executive_summary",
    "project_title": "executive_summary",
    "state_name": "strategic_alignment",
    "recipient_name_title": "strategic_alignment",
    "recipient_jurisdiction": "strategic_alignment",
    "recipient_channel": "strategic_alignment",
    "integration": "milestones",
    "milestones": "milestones",
    "b_funding_plan": "strategic_alignment",
}


@dataclass
class GroupDraft:
    template_id: str
    authoring_family: str
    group_id: str
    semantic_group: str
    proposed_destination: str
    proposed_semantic_role: str
    value_owner: Owner
    required: str
    fact_path: str | None
    required_facts: tuple[str, ...]
    repeat_behavior: Repeat
    numbered_capacity: int | None
    unused_policy: Unused
    confidence: Confidence
    rationale: str
    physical_tokens: list[str] = field(default_factory=list)
    slot_ids: list[str] = field(default_factory=list)
    binding_ids: list[str] = field(default_factory=list)
    occurrence_count: int = 0
    binding_count: int = 0
    fact_path_ambiguous: bool = False
    repeat_ambiguous: bool = False
    required_optional_material: bool = False
    capacity_needs_decision: bool = False
    opaque_locator: bool = False
    truncated_name: bool = False

    @property
    def exception(self) -> bool:
        """True only when the proposed rule is uncertain — not merely material."""
        return (
            self.confidence != "HIGH"
            or self.fact_path_ambiguous
            or self.repeat_ambiguous
            or self.opaque_locator
            or self.truncated_name
        )


def _load_candidates(template_id: str) -> list[dict[str, Any]]:
    path = PHASE_C_ROOT / template_id / "destination_candidates.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _title(value: str) -> str:
    return value.replace("_", " ").strip().title()


def _style_role(key: str, default: str) -> str:
    return STYLE_ROLE.get(key, default)


def _pru_fact(token_or_stem: str) -> tuple[str | None, bool]:
    folded = token_or_stem.casefold()
    if folded in PRU_FACT_ALIASES:
        return PRU_FACT_ALIASES[folded], False
    if folded in PROJECT_FACTS_FIELDS:
        return folded, False
    return None, True


def _owner_for_token(token_id: str, *, narrative: bool) -> Owner:
    if token_id in APPLICATION_OWNED:
        return "APPLICATION_OWNED"
    if narrative:
        return "LLM_WORDING"
    return "USER_FACT"


def classify_row(template_id: str, row: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return (group_id_suffix, seed metadata) for one DRAFT destination."""
    token = row["physical_token_id"]
    family = style_template_family(template_id)
    context_repeat = "CONTEXT" in str(row.get("grouping", ""))
    identity = token in IDENTITY_TOKENS or "IDENTITY_SHARED" in str(row.get("grouping", ""))

    opaque = OPAQUE_CELL.match(token)
    if opaque:
        table = f"{opaque.group('table').lower()}{opaque.group('n')}"
        return f"opaque_table_{table}", {
            "semantic_group": f"Opaque table {table} cells",
            "proposed_destination": f"{table}_cell",
            "proposed_semantic_role": "table_cell",
            "value_owner": "USER_FACT",
            "required": "optional until cells are named",
            "fact_path": None,
            "required_facts": (),
            "repeat_behavior": "CONTEXT_DISTINCT",
            "numbered_capacity": None,
            "unused_policy": "NEEDS_INPUT",
            "confidence": "LOW",
            "rationale": (
                "Physical locators like t7_r2_c2 / table0_r1_c0 are not semantic names. "
                "Do not infer fact ownership from the token. Human must name destinations "
                "and decide completeness if a cell stays empty."
            ),
            "fact_path_ambiguous": True,
            "repeat_ambiguous": False,
            "required_optional_material": True,
            "capacity_needs_decision": True,
            "opaque_locator": True,
            "truncated_name": False,
        }

    comparison = COMPARISON_CELL.match(token)
    if comparison:
        return "comparison_matrix", {
            "semantic_group": "Shipyard comparison matrix",
            "proposed_destination": "comparison_matrix_cell",
            "proposed_semantic_role": "strategic_alignment",
            "value_owner": "USER_FACT",
            "required": "optional numbered/matrix; unused BLANK",
            "fact_path": "comparison_matrix",
            "required_facts": ("comparison_matrix",),
            "repeat_behavior": "CONTEXT_DISTINCT",
            "numbered_capacity": None,
            "unused_policy": "BLANK",
            "confidence": "MEDIUM",
            "rationale": (
                "Shared shipping_policy_proposal comparison grid. Cells are context-distinct. "
                "Row/column meaning is not in the token name; fact_path is a proposed list/table."
            ),
            "fact_path_ambiguous": True,
            "repeat_ambiguous": False,
            "required_optional_material": True,
            "capacity_needs_decision": True,
            "opaque_locator": False,
            "truncated_name": False,
        }

    matrix = MATRIX_CELL.match(token)
    if matrix:
        name = matrix.group("matrix")
        return f"matrix_{name}", {
            "semantic_group": f"{_title(name)} requirement matrix",
            "proposed_destination": f"{name}_matrix_cell",
            "proposed_semantic_role": "strategic_alignment",
            "value_owner": "USER_FACT",
            "required": "optional matrix; unused BLANK",
            "fact_path": f"{name}_matrix",
            "required_facts": (f"{name}_matrix",),
            "repeat_behavior": "CONTEXT_DISTINCT",
            "numbered_capacity": None,
            "unused_policy": "BLANK",
            "confidence": "MEDIUM",
            "rationale": (
                f"State-template {name} row/col locators. Shared shipping_policy_proposal family, "
                "physical template remains shipping_policy_state. Cell semantics need human labels."
            ),
            "fact_path_ambiguous": True,
            "repeat_ambiguous": False,
            "required_optional_material": True,
            "capacity_needs_decision": True,
            "opaque_locator": False,
            "truncated_name": False,
        }

    team = TEAM_FIELD.match(token)
    if team:
        return "team_roster", {
            "semantic_group": "Execution team roster",
            "proposed_destination": "team_member",
            "proposed_semantic_role": "strategic_alignment",
            "value_owner": "USER_FACT",
            "required": "optional roster; unused members BLANK",
            "fact_path": "team_members",
            "required_facts": ("team_members",),
            "repeat_behavior": "CONTEXT_DISTINCT",
            "numbered_capacity": None,
            "unused_policy": "BLANK",
            "confidence": "HIGH",
            "rationale": (
                "Same decision rule for all team_member_N_{name,designation,experience_years}. "
                "Capacity is the highest N present. Unused rows BLANK; extra facts exceed capacity."
            ),
            "fact_path_ambiguous": False,
            "repeat_ambiguous": False,
            "required_optional_material": True,
            "capacity_needs_decision": True,
            "opaque_locator": False,
            "truncated_name": False,
        }

    phase = PHASE_FIELD.match(token)
    if phase:
        index = int(phase.group("index"))
        total_index = INVESTMENT_TOTAL_PHASE_INDEX.get(template_id)
        if total_index is not None and index == total_index:
            return "investment_totals", {
                "semantic_group": "Investment table Total row",
                "proposed_destination": "investment_total",
                "proposed_semantic_role": "milestones",
                "value_owner": "APPLICATION_OWNED",
                "required": "required; application-owned sum, not an extra phase",
                "fact_path": None,
                "required_facts": (),
                "repeat_behavior": "CONTEXT_DISTINCT",
                "numbered_capacity": None,
                "unused_policy": "NEEDS_INPUT",
                "confidence": "MEDIUM",
                "rationale": (
                    "The last phaseN_duration / phaseN_investment pair sits in the Total row. "
                    "Central has four phases plus Total (phase5_*); State has five plus Total "
                    "(phase6_*). Do not treat this pair as another supplied phase. "
                    "Duration-total meaning still needs a human rule."
                ),
                "fact_path_ambiguous": True,
                "repeat_ambiguous": False,
                "required_optional_material": True,
                "capacity_needs_decision": False,
                "opaque_locator": False,
                "truncated_name": False,
            }
        return "investment_phases", {
            "semantic_group": "Phased duration and investment",
            "proposed_destination": "investment_phase",
            "proposed_semantic_role": "milestones",
            "value_owner": "USER_FACT",
            "required": "present phases typically required; unused extra phases BLANK",
            "fact_path": "investment_phases",
            "required_facts": ("investment_phases",),
            "repeat_behavior": "CONTEXT_DISTINCT",
            "numbered_capacity": None,
            "unused_policy": "BLANK",
            "confidence": "MEDIUM",
            "rationale": (
                "phaseN_duration / phaseN_investment share one list fact. "
                "Central has four supplied phases; State has five. "
                "The Total row is a separate family. Unused phase slots BLANK. "
                "Whether durations overlap is a human decision."
            ),
            "fact_path_ambiguous": False,
            "repeat_ambiguous": False,
            "required_optional_material": True,
            "capacity_needs_decision": True,
            "opaque_locator": False,
            "truncated_name": False,
        }

    if token in CERTIFIED_DESCRIPTIVE_BRACKETS:
        return "certified_descriptive_bracket", {
            "semantic_group": "Certified descriptive bracket placeholders",
            "proposed_destination": token.casefold().replace(" ", "_"),
            "proposed_semantic_role": "document_identity",
            "value_owner": "USER_FACT",
            "required": "required unless a certified optional/N/A rule applies",
            "fact_path": None,
            "required_facts": (),
            "repeat_behavior": "SAME_VALUE_GROUP",
            "numbered_capacity": None,
            "unused_policy": "NEEDS_INPUT",
            "confidence": "LOW",
            "rationale": (
                "Descriptive bracket locators are now in the physical inventory. "
                "Meaning, optionality (e.g. UDYAM if applicable) and allowed values "
                "are human certification decisions. Do not infer from Style-RAG."
            ),
            "fact_path_ambiguous": True,
            "repeat_ambiguous": False,
            "required_optional_material": True,
            "capacity_needs_decision": False,
            "opaque_locator": False,
            "truncated_name": False,
        }

    outline = numbered_series(token)
    if outline and token[:1].isdigit():
        stem, _index = outline
        return f"outline_{stem}", {
            "semantic_group": f"Digit-leading outline: {stem}",
            "proposed_destination": stem,
            "proposed_semantic_role": "technical_approach",
            "value_owner": "LLM_WORDING" if any(
                part in token.casefold() for part in NARRATIVE_STEMS
            ) else "USER_FACT",
            "required": "required until a heading is certified as template-owned label",
            "fact_path": None,
            "required_facts": (),
            "repeat_behavior": "CONTEXT_DISTINCT",
            "numbered_capacity": None,
            "unused_policy": "NEEDS_INPUT",
            "confidence": "LOW",
            "rationale": (
                "Digit-leading mustache locators were missing from the earlier C1 inventory. "
                "Physical heading text is not a ProjectFacts path. Human must name the "
                "destination, owner, and whether the outline label is APPLICATION_OWNED."
            ),
            "fact_path_ambiguous": True,
            "repeat_ambiguous": False,
            "required_optional_material": True,
            "capacity_needs_decision": True,
            "opaque_locator": False,
            "truncated_name": False,
        }

    module = MODULE_NAME.match(token)
    if module:
        return "module_identity", {
            "semantic_group": "Module names (full and short)",
            "proposed_destination": "module_name",
            "proposed_semantic_role": "technical_approach",
            "value_owner": "USER_FACT",
            "required": "required if that module row is in use; else BLANK",
            "fact_path": "modules",
            "required_facts": ("modules",),
            "repeat_behavior": "CONTEXT_DISTINCT",
            "numbered_capacity": None,
            "unused_policy": "BLANK",
            "confidence": "HIGH",
            "rationale": (
                "module_N_name / module_N_name_short locate the same module identity. "
                "Maps to ProjectFacts.modules. Short vs full is not the same visible string."
            ),
            "fact_path_ambiguous": False,
            "repeat_ambiguous": False,
            "required_optional_material": True,
            "capacity_needs_decision": True,
            "opaque_locator": False,
            "truncated_name": False,
        }

    if identity and token in IDENTITY_TOKENS:
        owner = _owner_for_token(token, narrative=False)
        fact, ambiguous = (
            _pru_fact(token) if template_id == "project_pru" else (token.casefold(), True)
        )
        if token in {"DOCUMENT_ID", "VERSION_NUMBER"}:
            fact, ambiguous = token.casefold(), False
        role = _style_role(token.casefold(), "document_identity")
        identity_high = owner == "APPLICATION_OWNED" or (
            template_id == "project_pru" and not ambiguous
        )
        return f"identity_{token.casefold()}", {
            "semantic_group": f"Document identity: {token}",
            "proposed_destination": token.casefold(),
            "proposed_semantic_role": role,
            "value_owner": owner,
            "required": "required",
            "fact_path": fact,
            "required_facts": (fact,) if fact else (),
            "repeat_behavior": "SAME_VALUE_GROUP",
            "numbered_capacity": None,
            "unused_policy": "N/A",
            "confidence": "HIGH" if identity_high else "MEDIUM",
            "rationale": (
                f"Repeated visible identity '{token}' is proposed as one shared value across "
                "headers/body/textboxes. Completeness fails if missing."
            ),
            "fact_path_ambiguous": ambiguous and owner != "APPLICATION_OWNED",
            "repeat_ambiguous": False,
            "required_optional_material": True,
            "capacity_needs_decision": False,
            "opaque_locator": False,
            "truncated_name": False,
        }

    named = NAMED_T_FIELD.match(token)
    if named and template_id == "project_pru":
        table = named.group("table")
        field_name = named.group("field")
        if field_name.endswith("_power_w") or field_name == "power_w" or re.match(r"r\d+_power_w$", field_name):
            return "power_budget_named_cells", {
                "semantic_group": "Named power-budget cells",
                "proposed_destination": "power_budget_cell",
                "proposed_semantic_role": "technical_approach",
                "value_owner": "USER_FACT",
                "required": "required for listed rows; do not invent watts",
                "fact_path": "power",
                "required_facts": ("power",),
                "repeat_behavior": "CONTEXT_DISTINCT",
                "numbered_capacity": None,
                "unused_policy": "NEEDS_INPUT",
                "confidence": "MEDIUM",
                "rationale": (
                    "Named t6_r*_power_w cells relate to ProjectFacts.power. "
                    "APPLICATION_OWNED derivation exists for totals; row labels still need certification."
                ),
                "fact_path_ambiguous": False,
                "repeat_ambiguous": False,
                "required_optional_material": True,
                "capacity_needs_decision": False,
                "opaque_locator": False,
                "truncated_name": False,
            }
        group_key = f"named_table_t{table}_{field_name}"
        fact, ambiguous = _pru_fact(f"t{table}_{field_name}")
        if fact is None:
            fact, ambiguous = _pru_fact(field_name)
        if context_repeat:
            group_key = f"named_table_t{table}_{field_name}_repeat"
        return group_key, {
            "semantic_group": f"Named cell t{table}.{field_name}",
            "proposed_destination": field_name if not field_name.startswith("r") else f"t{table}_{field_name}",
            "proposed_semantic_role": "technical_approach" if table == "19" else "document_identity",
            "value_owner": "USER_FACT",
            "required": "required",
            "fact_path": fact,
            "required_facts": (fact,) if fact else (),
            "repeat_behavior": "CONTEXT_DISTINCT" if context_repeat else "SAME_VALUE_GROUP",
            "numbered_capacity": None,
            "unused_policy": "N/A",
            "confidence": "HIGH" if fact and not context_repeat else "MEDIUM",
            "rationale": (
                f"Locator t{table}_{field_name} has a readable field suffix. "
                + (
                    f"Proposed ProjectFacts path '{fact}'."
                    if fact
                    else "No ProjectFacts field is certified for this suffix."
                )
                + (" Repeated visible token needs SAME_VALUE vs CONTEXT_DISTINCT." if context_repeat else "")
            ),
            "fact_path_ambiguous": ambiguous,
            "repeat_ambiguous": context_repeat,
            "required_optional_material": False,
            "capacity_needs_decision": False,
            "opaque_locator": False,
            "truncated_name": False,
        }

    numbered = NUMBERED.match(token)
    if numbered:
        stem = numbered.group("stem")
        truncated = stem in TRUNCATED_STEMS
        narrative = stem in NARRATIVE_STEMS or row.get("content_type") == "narrative"
        owner = _owner_for_token(token, narrative=narrative)
        fact = None
        ambiguous = True
        if template_id == "project_pru":
            fact, ambiguous = _pru_fact(stem)
        else:
            fact, ambiguous = stem, True
        repeat = "CONTEXT_DISTINCT"
        repeat_ambiguous = context_repeat or stem in {
            "integration", "introduction", "bill_of_materials_bom", "power_consumption",
        }
        if identity:
            repeat = "SAME_VALUE_GROUP"
        confidence: Confidence = "LOW" if truncated or repeat_ambiguous else (
            "HIGH" if (fact and template_id == "project_pru" and not narrative and not ambiguous) else "MEDIUM"
        )
        unused: Unused = "BLANK"
        return f"series_{stem}", {
            "semantic_group": f"Numbered series: {stem}",
            "proposed_destination": stem,
            "proposed_semantic_role": _style_role(stem, "technical_approach" if not narrative else "executive_summary"),
            "value_owner": owner,
            "required": "optional series; unused index BLANK (do not drop template slots)",
            "fact_path": fact,
            "required_facts": (fact,) if fact else (),
            "repeat_behavior": repeat,
            "numbered_capacity": row.get("capacity_items"),
            "unused_policy": unused,
            "confidence": confidence,
            "rationale": (
                f"All '{stem}_N' placeholders share one list/narrative family. "
                "Physical index is not a semantic name. Capacity is the template slot count. "
                "Facts longer than capacity → TEMPLATE_CAPACITY_EXCEEDED / REVIEW_REQUIRED."
                + (" Token stem looks truncated; do not guess the missing words." if truncated else "")
                + (" Same visible token repeats in more than one context." if repeat_ambiguous else "")
            ),
            "fact_path_ambiguous": ambiguous or fact is None,
            "repeat_ambiguous": repeat_ambiguous,
            "required_optional_material": True,
            "capacity_needs_decision": True,
            "opaque_locator": False,
            "truncated_name": truncated,
        }

    heading = token.startswith("heading_") or token.endswith("_heading") or token.startswith("cover_")
    if heading:
        return "generated_or_optional_headings", {
            "semantic_group": "Optional headings / cover labels",
            "proposed_destination": "section_heading",
            "proposed_semantic_role": "executive_summary",
            "value_owner": "USER_FACT",
            "required": "optional",
            "fact_path": None,
            "required_facts": (),
            "repeat_behavior": "CONTEXT_DISTINCT",
            "numbered_capacity": None,
            "unused_policy": "BLANK",
            "confidence": "MEDIUM",
            "rationale": (
                "Heading/cover locators are not automatically LLM_WORDING. "
                "Human must say whether these are user-supplied titles, application-owned labels, "
                "or generated headings."
            ),
            "fact_path_ambiguous": True,
            "repeat_ambiguous": False,
            "required_optional_material": False,
            "capacity_needs_decision": False,
            "opaque_locator": False,
            "truncated_name": False,
        }

    # Singleton readable locator.
    narrative = any(part in token.casefold() for part in NARRATIVE_STEMS) or row.get("content_type") == "narrative"
    owner = _owner_for_token(token, narrative=narrative)
    fact = None
    ambiguous = True
    if template_id == "project_pru":
        fact, ambiguous = _pru_fact(token)
    else:
        fact = token.casefold()
        ambiguous = token.casefold() not in {
            "project_name", "state_name", "project_title", "submission_reference",
            "recipient_name_title", "recipient_jurisdiction", "recipient_channel",
            "security_classification",
        }
        if token in APPLICATION_OWNED:
            ambiguous = False
    dest = token.casefold()
    return f"singleton_{dest}", {
        "semantic_group": f"Singleton locator: {token}",
        "proposed_destination": dest,
        "proposed_semantic_role": _style_role(dest, "document_identity" if not narrative else "executive_summary"),
        "value_owner": owner,
        "required": "required" if row.get("required") else "optional",
        "fact_path": fact,
        "required_facts": (fact,) if fact else (),
        "repeat_behavior": "SAME_VALUE_GROUP" if identity else "CONTEXT_DISTINCT",
        "numbered_capacity": None,
        "unused_policy": "N/A" if row.get("required") else "BLANK",
        "confidence": "HIGH" if fact and not ambiguous else "MEDIUM",
        "rationale": (
            "Single physical locator with a readable name. Still a locator, not proof of meaning. "
            + (f"Proposed fact_path '{fact}'." if fact else "Fact path is not certified.")
        ),
        "fact_path_ambiguous": ambiguous or not fact,
        "repeat_ambiguous": False,
        "required_optional_material": bool(row.get("required")),
        "capacity_needs_decision": False,
        "opaque_locator": False,
        "truncated_name": token in TRUNCATED_STEMS,
        "authoring_family_note": family,
    }


def group_template(template_id: str) -> list[GroupDraft]:
    rows = _load_candidates(template_id)
    family = style_template_family(template_id)
    buckets: dict[str, GroupDraft] = {}
    for row in rows:
        suffix, meta = classify_row(template_id, row)
        group_id = f"{template_id}__{suffix}"
        token = row["physical_token_id"]
        bindings = list(row.get("binding_ids") or ())
        if group_id not in buckets:
            capacity = meta.get("numbered_capacity")
            buckets[group_id] = GroupDraft(
                template_id=template_id,
                authoring_family=family,
                group_id=group_id,
                semantic_group=meta["semantic_group"],
                proposed_destination=meta["proposed_destination"],
                proposed_semantic_role=meta["proposed_semantic_role"],
                value_owner=meta["value_owner"],
                required=meta["required"],
                fact_path=meta["fact_path"],
                required_facts=tuple(meta["required_facts"] or ()),
                repeat_behavior=meta["repeat_behavior"],
                numbered_capacity=capacity if isinstance(capacity, int) else None,
                unused_policy=meta["unused_policy"],
                confidence=meta["confidence"],
                rationale=meta["rationale"],
                fact_path_ambiguous=bool(meta["fact_path_ambiguous"]),
                repeat_ambiguous=bool(meta["repeat_ambiguous"]),
                required_optional_material=bool(meta["required_optional_material"]),
                capacity_needs_decision=bool(meta["capacity_needs_decision"]),
                opaque_locator=bool(meta["opaque_locator"]),
                truncated_name=bool(meta["truncated_name"]),
            )
        group = buckets[group_id]
        if token not in group.physical_tokens:
            group.physical_tokens.append(token)
        group.slot_ids.append(row["slot_id"])
        group.binding_ids.extend(bindings)
        group.occurrence_count += 1
        group.binding_count += len(bindings) or 1
        cap = row.get("capacity_items")
        if isinstance(cap, int):
            group.numbered_capacity = max(group.numbered_capacity or 0, cap) or cap
        if "CONTEXT" in str(row.get("grouping", "")):
            group.repeat_ambiguous = True
            if group.confidence == "HIGH":
                group.confidence = "MEDIUM"
        if token in IDENTITY_TOKENS and "IDENTITY_SHARED" not in str(row.get("grouping", "")):
            if group.occurrence_count > 1:
                group.repeat_ambiguous = True
                if group.confidence == "HIGH":
                    group.confidence = "MEDIUM"
        named_merge = NAMED_T_FIELD.match(token)
        if named_merge and template_id == "project_pru":
            mapped, amb = _pru_fact(token)
            if mapped is None:
                mapped, amb = _pru_fact(named_merge.group("field"))
            if mapped is None or amb:
                group.fact_path_ambiguous = True
                if group.confidence == "HIGH":
                    group.confidence = "MEDIUM"
        indexes = []
        numbered = NUMBERED.match(token)
        if numbered:
            indexes.append(int(numbered.group("index")))
        team = TEAM_FIELD.match(token)
        if team:
            indexes.append(int(team.group("index")))
        phase = PHASE_FIELD.match(token)
        if phase:
            indexes.append(int(phase.group("index")))
        module = MODULE_NAME.match(token)
        if module:
            indexes.append(int(module.group("index")))
        if indexes:
            group.numbered_capacity = max(group.numbered_capacity or 0, max(indexes))
        opaque = OPAQUE_CELL.match(token)
        if opaque:
            group.numbered_capacity = max(
                group.numbered_capacity or 0, int(opaque.group("row")) + 1
            )
    ordered = sorted(
        buckets.values(),
        key=lambda item: (not item.exception, item.group_id),
    )
    return ordered


def _group_payload(group: GroupDraft) -> dict[str, Any]:
    payload = asdict(group)
    payload["representative_physical_tokens"] = group.physical_tokens[:8]
    payload["physical_token_count"] = len(group.physical_tokens)
    payload["human_decision"] = None
    payload["change_notes"] = None
    payload["allowed_decisions"] = ["APPROVE", "CHANGE", "REJECT"]
    payload["exception"] = group.exception
    payload["auto_approved"] = False
    return payload


def _md_group(group: GroupDraft) -> str:
    tokens = ", ".join(f"`{item}`" for item in group.physical_tokens[:8])
    if len(group.physical_tokens) > 8:
        tokens += f" … (+{len(group.physical_tokens) - 8})"
    flags = []
    if group.fact_path_ambiguous:
        flags.append("ambiguous fact_path")
    if group.repeat_ambiguous:
        flags.append("ambiguous repeat")
    if group.required_optional_material:
        flags.append("required/optional material")
    if group.capacity_needs_decision:
        flags.append("capacity")
    if group.opaque_locator:
        flags.append("opaque locator")
    if group.truncated_name:
        flags.append("truncated name")
    flag_text = ", ".join(flags) if flags else "none (still not auto-approved)"
    return "\n".join(
        [
            f"### `{group.group_id}` — {group.semantic_group}",
            "",
            f"1. **TEMPLATE:** `{group.template_id}` (authoring family `{group.authoring_family}`)",
            f"2. **SEMANTIC GROUP:** {group.semantic_group}",
            f"3. **Representative physical tokens:** {tokens}",
            f"4. **Counts:** occurrences {group.occurrence_count} / bindings {group.binding_count} / unique locators {len(group.physical_tokens)}",
            f"5. **Proposed semantic destination:** `{group.proposed_destination}`",
            f"6. **Proposed value owner:** `{group.value_owner}`",
            f"7. **Proposed semantic_role:** `{group.proposed_semantic_role}`",
            f"8. **Required vs optional:** {group.required}",
            f"9. **Proposed fact_path / required_facts:** `{group.fact_path or 'UNMAPPED'}` / {list(group.required_facts) or '—'}",
            f"10. **Repeated-token behavior:** `{group.repeat_behavior}`",
            f"11. **Numbered-series capacity:** {group.numbered_capacity if group.numbered_capacity is not None else 'N/A'}",
            f"12. **Unused-item policy:** `{group.unused_policy}`",
            f"13. **Rationale:** {group.rationale}",
            f"14. **Confidence:** **{group.confidence}**",
            "15. **HUMAN DECISION:** APPROVE / CHANGE / REJECT  *(leave blank until certified)*",
            f"- Flags: {flag_text}",
            "",
        ]
    )


def render_packet(template_id: str, groups: list[GroupDraft]) -> str:
    high = [item for item in groups if item.confidence == "HIGH" and not item.exception]
    exceptions = [item for item in groups if item.exception]
    lines = [
        f"# Phase C1 review packet — `{template_id}`",
        "",
        "Status: **AWAITING_HUMAN_DECISIONS**. Not APPROVED. Physical tokens are locators.",
        "Do not treat this packet as a compiled template package.",
        "",
        f"- Authoring family: `{style_template_family(template_id)}`",
        f"- Groups: {len(groups)} (covers {sum(item.occurrence_count for item in groups)} DRAFT destinations)",
        f"- High-confidence batch-propose: {len(high)}",
        f"- Exception / judgment groups: {len(exceptions)}",
        "",
        "Fill `human_decision` in the sibling `decisions_template.json`.",
        "",
        "## High-confidence families (batch APPROVE is still a human action)",
        "",
    ]
    if not high:
        lines.append("_None. Every family on this template needs explicit judgment._")
        lines.append("")
    for item in high:
        lines.append(_md_group(item))
    lines.extend(["## Exception families (human judgment required)", ""])
    if not exceptions:
        lines.append("_None._")
        lines.append("")
    for item in exceptions:
        lines.append(_md_group(item))
    return "\n".join(lines)


def render_master(all_groups: dict[str, list[GroupDraft]]) -> str:
    lines = [
        "# Phase C1 — grouped human template certification",
        "",
        "Status: **AWAITING_HUMAN_DECISIONS**. No group is APPROVED.",
        "Phase E is not started. Source templates were not modified. Packages were not compiled.",
        "",
        "Central and State remain separate physical templates. Shared decision rules use",
        "authoring family `shipping_policy_proposal` where the locator families match.",
        "",
        "## Group counts",
        "",
        "| template | groups | destinations covered | HIGH (no flags) | exceptions | authoring family |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for template_id in FINAL_TEMPLATE_IDS:
        groups = all_groups[template_id]
        high = sum(1 for item in groups if item.confidence == "HIGH" and not item.exception)
        exceptions = sum(1 for item in groups if item.exception)
        lines.append(
            f"| `{template_id}` | {len(groups)} | {sum(item.occurrence_count for item in groups)} | "
            f"{high} | {exceptions} | `{style_template_family(template_id)}` |"
        )
    lines.extend(
        [
            "",
            "## Shared shipping_policy_proposal families",
            "",
            "Review once conceptually, certify twice (central vs state physical templates):",
            "team roster, investment phases, comparison matrix, executive_summary series,",
            "a_scope, b_funding_plan, strategic_objectives, recipient identity.",
            "State-only: `state_name`, land_civil matrix, utilities matrix, phase6, why_maharashtra.",
            "Central-only: truncated defence-minister series, shipyard_facilities_equipment,",
            "ancillary_ecosystem, recipient_jurisdiction, extra comparison rows.",
            "",
            "## How to decide",
            "",
            "1. High-confidence families may be batch-APPROVE'd if the rule is accepted.",
            "2. Exception families must be decided individually (still one decision per family, not per token).",
            "3. Opaque `tN_rR_cC` / `tableN_rR_cC` must be named before production compile.",
            "4. CHANGE may rename destination, owner, fact_path, required/optional, or repeat rule.",
            "5. REJECT drops the proposed family rule; do not leave those locators unowned.",
            "",
        ]
    )
    return "\n".join(lines) + "\n"


def render_exceptions(all_groups: dict[str, list[GroupDraft]]) -> str:
    lines = [
        "# Phase C1 — EXCEPTIONS_ONLY",
        "",
        "Only families that genuinely need human judgment. High-confidence unflagged",
        "families are omitted here; they still require a human APPROVE in the JSON template.",
        "",
    ]
    for template_id in FINAL_TEMPLATE_IDS:
        exceptions = [item for item in all_groups[template_id] if item.exception]
        lines.append(f"## `{template_id}` ({len(exceptions)} families)")
        lines.append("")
        if not exceptions:
            lines.append("_None._")
            lines.append("")
            continue
        for item in exceptions:
            lines.append(_md_group(item))
    return "\n".join(lines)


def write_certification_packets(*, output_root: Path | None = None) -> dict[str, Any]:
    output_root = output_root or PHASE_C1_ROOT
    output_root.mkdir(parents=True, exist_ok=True)
    all_groups = {template_id: group_template(template_id) for template_id in FINAL_TEMPLATE_IDS}
    index: dict[str, Any] = {
        "status": "AWAITING_HUMAN_DECISIONS",
        "auto_approved": False,
        "phase_e_started": False,
        "source_docx_modified": False,
        "packages_compiled": False,
        "templates": {},
    }
    for template_id, groups in all_groups.items():
        _assert_full_coverage(template_id, groups)
        folder = output_root / template_id
        folder.mkdir(parents=True, exist_ok=True)
        packet = render_packet(template_id, groups)
        (folder / "REVIEW_PACKET.md").write_text(packet, encoding="utf-8")
        decisions = {
            "template_id": template_id,
            "authoring_family": style_template_family(template_id),
            "status": "AWAITING_HUMAN_DECISIONS",
            "auto_approved": False,
            "human_decision_values": ["APPROVE", "CHANGE", "REJECT"],
            "groups": [_group_payload(item) for item in groups],
        }
        (folder / "decisions_template.json").write_text(
            json.dumps(decisions, indent=2), encoding="utf-8"
        )
        high = [item for item in groups if item.confidence == "HIGH" and not item.exception]
        exceptions = [item for item in groups if item.exception]
        index["templates"][template_id] = {
            "group_count": len(groups),
            "destination_count": sum(item.occurrence_count for item in groups),
            "binding_count": sum(item.binding_count for item in groups),
            "high_confidence_unflagged": len(high),
            "exception_groups": len(exceptions),
            "authoring_family": style_template_family(template_id),
            "ambiguous_fact_paths": sum(1 for item in groups if item.fact_path_ambiguous),
            "ambiguous_repeat_groups": sum(1 for item in groups if item.repeat_ambiguous),
            "required_optional_decisions": sum(
                1 for item in groups if item.required_optional_material
            ),
            "capacity_decisions": sum(1 for item in groups if item.capacity_needs_decision),
        }
    (output_root / "MASTER_SUMMARY.md").write_text(render_master(all_groups), encoding="utf-8")
    (output_root / "EXCEPTIONS_ONLY.md").write_text(render_exceptions(all_groups), encoding="utf-8")
    (output_root / "index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")
    readme = "\n".join(
        [
            "# Phase C1 certification packet",
            "",
            "Start at `MASTER_SUMMARY.md` and `HUMAN_DECISION_BUNDLES.md`,",
            "decide exceptions in `EXCEPTIONS_ONLY.md` / `CORRECTION_LEDGER.md`,",
            "record APPROVE / CHANGE / REJECT in each `*/decisions_template.json`.",
            "",
            "This folder is a human-review aid. It is not a TemplateReview approval",
            "and not a registered package.",
            "",
        ]
    )
    (output_root / "README.md").write_text(readme, encoding="utf-8")
    write_correction_ledger_and_bundles(output_root, all_groups)
    return index


REVIEW_FAMILIES_PATH = (
    ROOT / "docs" / "stabilization" / "IMPLEMENTATION_REVIEW_20260907_FAMILIES.json"
)

DECISION_BUNDLES = (
    {
        "bundle_id": 1,
        "title": "Document control",
        "proposed_default": (
            "Cover/control/header repetition is one exact document-control rule. "
            "Application-issued identifiers use APPLICATION_OWNED metadata; "
            "external programme-code lines remain USER_FACT if supplied."
        ),
        "question": (
            "Is PRU document_number external or application-issued? "
            "What controlled issue/revision/date/version rule applies? "
            "Supply the authoritative programme-code line."
        ),
    },
    {
        "bundle_id": 2,
        "title": "Module / fixed PRU scope",
        "proposed_default": (
            "Six module identities, each with full and short names. "
            "Module 6 owns the t19 platform-specification table. "
            "The printed three-stage schedule remains fixed skeleton text."
        ),
        "question": (
            "Confirm the six module identities, module 6 platform-specification source, "
            "the meaning of repeated endurance, and that the fixed three-stage schedule applies."
        ),
    },
    {
        "bundle_id": 3,
        "title": "Section / table completeness",
        "proposed_default": (
            "Active content is NEEDS_INPUT / binder FAIL. "
            "BLANK only for certified unused whole rows. "
            "Literal N/A requires an explicit approved exception."
        ),
        "question": (
            "Which whole modules, rows and continuation fragments may be absent? "
            "Confirm t22/t28 inheritance and t24 header meanings. "
            "Choose a standard approved N/A policy."
        ),
    },
    {
        "bundle_id": 4,
        "title": "PRU source status",
        "proposed_default": (
            "Criterion/TRL rows are planned requirements unless completion is evidenced. "
            "OEM selection is not silently blank and is not Style-RAG."
        ),
        "question": (
            "Is OEM selection planned or completed, and what approved evidence supplies it? "
            "Certify criterion/TRL inputs as planned requirements unless completion is evidenced."
        ),
    },
    {
        "bundle_id": 5,
        "title": "Technical submission authority",
        "proposed_default": (
            "Fixed challenge/scope and submission-timing notes stay skeleton text. "
            "Digit-leading outline locators and descriptive brackets are inventory, not inferred facts."
        ),
        "question": (
            "Confirm the fixed challenge/scope and submission-timing note; provide approved "
            "research/reference/contract-clause records and permitted compliance statuses. "
            "Supply security classification and UDYAM applicability."
        ),
    },
    {
        "bundle_id": 6,
        "title": "Shipping comparisons / options",
        "proposed_default": (
            "One comparison schema per physical template; Central has one extra row. "
            "Identify approved versus proposed locations/facilities. No per-cell approval "
            "once row records and source rules are explicit."
        ),
        "question": (
            "Certify the shared comparison schema/evidence and Central-only extra row; "
            "identify approved versus proposed locations/facilities."
        ),
    },
    {
        "bundle_id": 7,
        "title": "Aggregates and units",
        "proposed_default": (
            "Monetary/power totals are APPLICATION_OWNED SUM of certified operands. "
            "Elapsed total duration is a separate human rule, not a fifth/sixth phase."
        ),
        "question": (
            "Confirm comparable power operands/interpretation, money units, and whether "
            "phase durations overlap. Define elapsed total duration separately."
        ),
    },
    {
        "bundle_id": 8,
        "title": "Jurisdiction and final skeleton",
        "proposed_default": (
            "Central and State are separate physical certifications. "
            "The present State source is Maharashtra-only while those headings remain."
        ),
        "question": (
            "Certify Central and State separately; default the present State source to "
            "Maharashtra-only. Confirm fixed source text and the corrected heading/"
            "estimate-label dictionary."
        ),
    },
)


def _bundle_ids_for_group(group: GroupDraft) -> tuple[int, ...]:
    tokens = " ".join(group.physical_tokens)
    suffix = group.group_id.split("__", 1)[-1]
    hits: list[int] = []
    if any(
        key in suffix or key in tokens
        for key in (
            "opaque_table_t1", "named_table_t0_document", "document_no",
            "document_id", "version_number", "programme_code", "DOCUMENT_ID",
            "VERSION_NUMBER",
        )
    ):
        hits.append(1)
    if group.template_id == "project_pru" and any(
        key in suffix
        for key in (
            "module_identity", "named_table_t19", "series_bill_of_materials",
            "series_integration", "series_introduction", "series_power_consumption",
            "series_duration", "opaque_table_t3", "opaque_table_t4", "opaque_table_t5",
        )
    ):
        hits.append(2)
    if group.template_id == "project_pru" and any(
        key in suffix
        for key in (
            "opaque_table_t22", "opaque_table_t24", "opaque_table_t28",
            "series_handover", "opaque_table_t21",
        )
    ):
        hits.append(3)
    if any(
        key in suffix
        for key in ("oem_selection", "series_trl", "milestone_exit", "series_handover")
    ):
        hits.append(4)
    if group.template_id == "technical_proposal" or suffix.startswith("outline_") or (
        "certified_descriptive_bracket" in suffix
    ) or any(key in tokens for key in CERTIFIED_DESCRIPTIVE_BRACKETS):
        hits.append(5)
    if any(
        key in suffix
        for key in (
            "comparison_matrix", "matrix_land", "matrix_utilities",
            "shipyard_facilities", "location",
        )
    ):
        hits.append(6)
    if any(
        key in suffix
        for key in (
            "investment_totals", "investment_phases", "power_budget", "opaque_table_t20",
        )
    ):
        hits.append(7)
    if group.template_id.startswith("shipping_policy") and any(
        key in suffix or key in tokens.casefold()
        for key in (
            "state_name", "why_maharashtra", "generated_or_optional_headings",
            "heading", "recipient",
        )
    ):
        hits.append(8)
    if group.template_id == "shipping_policy_state" and 8 not in hits:
        hits.append(8)
    return tuple(hits or (5 if group.template_id == "technical_proposal" else ()))


def write_correction_ledger_and_bundles(
    output_root: Path,
    all_groups: dict[str, list[GroupDraft]],
) -> dict[str, Any]:
    review = json.loads(REVIEW_FAMILIES_PATH.read_text(encoding="utf-8"))
    by_old = {row["group_id"]: row for row in review.get("families", [])}
    rows = []
    for template_id in FINAL_TEMPLATE_IDS:
        for group in all_groups[template_id]:
            old = by_old.get(group.group_id)
            classification = (
                old["classification"] if old else "NEW_INVENTORY_AFTER_SCANNER_REPAIR"
            )
            rows.append(
                {
                    "group_id": group.group_id,
                    "template_id": template_id,
                    "classification": classification,
                    "semantic_group": group.semantic_group,
                    "confidence": group.confidence,
                    "exception": group.exception,
                    "physical_tokens": list(group.physical_tokens),
                    "occurrence_count": group.occurrence_count,
                    "current_fields": {
                        "proposed_destination": group.proposed_destination,
                        "value_owner": group.value_owner,
                        "proposed_semantic_role": group.proposed_semantic_role,
                        "required": group.required,
                        "fact_path": group.fact_path,
                        "required_facts": list(group.required_facts),
                        "repeat_behavior": group.repeat_behavior,
                        "numbered_capacity": group.numbered_capacity,
                        "unused_policy": group.unused_policy,
                        "authoring_family": group.authoring_family,
                    },
                    "proposed_corrected_fields": (
                        old.get("proposed_corrected_fields") if old else {}
                    ),
                    "minimum_human_decision": (
                        old.get("minimum_human_decision")
                        if old
                        else "Name owner, requiredness, fact path and omission for this newly inventoried family."
                    ),
                    "decision_bundles": list(_bundle_ids_for_group(group)),
                    "approval_recorded": False,
                    "human_decision": None,
                }
            )
    ledger = {
        "status": "RECOMMENDATIONS_ONLY_NOT_APPROVAL",
        "auto_approved": False,
        "phase_e_started": False,
        "family_count": len(rows),
        "new_inventory_families": sum(
            1 for row in rows if row["classification"] == "NEW_INVENTORY_AFTER_SCANNER_REPAIR"
        ),
        "families": rows,
    }
    (output_root / "CORRECTION_LEDGER.json").write_text(
        json.dumps(ledger, indent=2), encoding="utf-8"
    )
    md = [
        "# Phase C1 — CORRECTION_LEDGER",
        "",
        "Recommendations only. No TemplateReview approval. `human_decision` is unset.",
        "",
        f"- Families in this regenerated packet: **{ledger['family_count']}**",
        f"- New after scanner repair: **{ledger['new_inventory_families']}**",
        "",
        "| group_id | class | exception | bundles | tokens |",
        "|---|---|---|---|---|",
    ]
    for row in rows:
        md.append(
            f"| `{row['group_id']}` | {row['classification']} | "
            f"{'yes' if row['exception'] else 'no'} | "
            f"{', '.join(str(n) for n in row['decision_bundles']) or '—'} | "
            f"{row['occurrence_count']} |"
        )
    (output_root / "CORRECTION_LEDGER.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    bundle_lines = [
        "# Phase C1 — eight human decision bundles",
        "",
        "Ask only these unresolved semantic/source decisions. Do not auto-approve.",
        "Proposed defaults are recommendations. Record answers in `*/decisions_template.json`.",
        "",
        "Eligible batch identity rules (16 families from the 2026-09-07 review) remain",
        "conditionally APPROVE-able after inventory/adapter gates; they still need a human",
        "APPROVE mark. They are listed in the review SAFE_TO_BATCH_APPROVE table.",
        "",
    ]
    for spec in DECISION_BUNDLES:
        members = [row for row in rows if spec["bundle_id"] in row["decision_bundles"]]
        bundle_lines.extend(
            [
                f"## Bundle {spec['bundle_id']}: {spec['title']}",
                "",
                f"**Question:** {spec['question']}",
                "",
                f"**Proposed default:** {spec['proposed_default']}",
                "",
                f"**Families in this regenerated packet:** {len(members)}",
                "",
            ]
        )
        for row in members[:40]:
            labels = ", ".join(f"`{token}`" for token in row["physical_tokens"][:8])
            extra = "" if len(row["physical_tokens"]) <= 8 else " …"
            bundle_lines.append(f"- `{row['group_id']}` — {labels}{extra}")
        if len(members) > 40:
            bundle_lines.append(f"- … {len(members) - 40} additional families in the ledger")
        bundle_lines.append("")
        (output_root / f"HUMAN_DECISION_BUNDLE_{spec['bundle_id']:02d}.md").write_text(
            "\n".join(
                [
                    f"# Human decision bundle {spec['bundle_id']}: {spec['title']}",
                    "",
                    f"**Question:** {spec['question']}",
                    "",
                    f"**Proposed default:** {spec['proposed_default']}",
                    "",
                    "Approval recorded: **NO**. Phase E: **NO**.",
                    "",
                    *[
                        f"- `{row['group_id']}` ({row['occurrence_count']} destinations)"
                        for row in members
                    ],
                    "",
                ]
            ),
            encoding="utf-8",
        )
    (output_root / "HUMAN_DECISION_BUNDLES.md").write_text(
        "\n".join(bundle_lines), encoding="utf-8"
    )
    return ledger



def _assert_full_coverage(template_id: str, groups: Iterable[GroupDraft]) -> None:
    expected = {row["slot_id"] for row in _load_candidates(template_id)}
    seen = {slot_id for group in groups for slot_id in group.slot_ids}
    missing = expected - seen
    extra = seen - expected
    if missing or extra:
        raise RuntimeError(
            f"{template_id} grouping coverage failed missing={len(missing)} extra={len(extra)}"
        )


__all__ = [
    "PHASE_C1_ROOT",
    "group_template",
    "write_certification_packets",
    "write_correction_ledger_and_bundles",
]
