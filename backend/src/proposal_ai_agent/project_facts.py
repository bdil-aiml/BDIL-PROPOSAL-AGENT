"""CLI / application fact boundary used by the production generate path.

This module is a REQUIRED UTILITY extracted from the legacy Phase 2D runtime so
``python -m proposal_ai_agent`` can load ``ProjectFacts`` without importing
``ProposalGenerationOrchestrator`` or ``FixedTemplateGenerationService``.

The error class name ``Phase2DError`` is historical; do not treat this module as
a second orchestrator.
"""

from __future__ import annotations

from enum import Enum
from hashlib import sha256
import json
from pathlib import Path
from typing import Any, Mapping, Literal, get_args, get_origin
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .user_input import NormalizedHumanProjectInput, normalize_human_project_brief


class Phase2DError(RuntimeError):
    def __init__(self, code: str, message: str, *, details: Mapping[str, Any] | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = dict(details or {})


class PowerInterpretation(str, Enum):
    PER_MOTOR = "PER_MOTOR"
    COMBINED_SYSTEM = "COMBINED_SYSTEM"


class PowerComponent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str = Field(min_length=1)
    peak_w: int = Field(ge=0)
    average_w: int = Field(ge=0)


class PowerFacts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    motor_count: int = Field(gt=0)
    interpretation: PowerInterpretation
    propulsion_peak_w: int = Field(gt=0)
    propulsion_cruise_w: int = Field(gt=0)
    auxiliary_components: tuple[PowerComponent, ...]
    supplied_total_peak_w: int | None = Field(default=None, gt=0)
    supplied_total_average_w: int | None = Field(default=None, gt=0)
    unit: str = "W"

    @model_validator(mode="after")
    def watts_only(self) -> "PowerFacts":
        if self.unit != "W":
            raise ValueError("power-budget unit must be W")
        if not self.auxiliary_components:
            raise ValueError("power budget requires auxiliary components")
        return self


class StandardReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str = Field(min_length=1)
    role: str = Field(min_length=1)
    evidence_status: str = "REFERENCE_ONLY"

    @model_validator(mode="after")
    def no_unproven_compliance(self) -> "StandardReference":
        if self.evidence_status != "REFERENCE_ONLY":
            raise ValueError("standards require separately approved evidence for compliance")
        return self


class EvidenceRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    source_id: str | None = None


class ComparableQuantity(EvidenceRecord):
    value: Decimal = Field(ge=0, allow_inf_nan=False)
    unit: Literal["W", "INR", "INR_crore"]
    modality: Literal["planned", "estimated", "measured", "peak", "average"]


class ModuleRecord(EvidenceRecord):
    name: str | None = None
    short_name: str | None = None
    introduction: tuple[str, ...] = ()
    integration: tuple[str, ...] = ()
    bill_of_materials_bom: tuple[str, ...] = ()
    power_consumption: tuple[str, ...] = ()
    platform_specifications: Mapping[str, str] = Field(default_factory=dict)


class SurveyFacts(EvidenceRecord):
    date: str | None = None
    location: str | None = None
    platform: str | None = None
    survey_type: str | None = None
    conducted_by: str | None = None
    user_representatives: tuple[str, ...] = ()


class MilestoneRecord(EvidenceRecord):
    timeline: str | None = None
    activity: str | None = None
    bdil_responsibility: str | None = None
    partner_responsibility: str | None = None
    deliverable: str | None = None


class CriterionRecord(EvidenceRecord):
    criterion: str
    stage: str
    status: Literal["PLANNED", "ACHIEVED", "NOT_APPLICABLE"] = "PLANNED"


class TrlRecord(EvidenceRecord):
    deliverable_objective: str
    status: Literal["PLANNED", "ACHIEVED", "NOT_APPLICABLE"]


class BomRecord(EvidenceRecord):
    item: str | None = None
    suggested_specification: str | None = None
    quantity: str | None = None
    parameter: str | None = None
    suggested_sensor: str | None = None
    actuated_function: str | None = None
    suggested_actuator: str | None = None


class TestRecord(EvidenceRecord):
    test_id: str | None = None
    subsystem: str | None = None
    test_objective: str | None = None
    acceptance_criteria: str | None = None


class HandoverRecord(EvidenceRecord):
    requirement: str | None = None
    details_acceptance_criteria: str | None = None


class EquipmentPowerRecord(EvidenceRecord):
    equipment_subsystem: str | None = None
    quantity: str | None = None
    voltage_rating: str | None = None
    remarks: str | None = None


class TeamMember(EvidenceRecord):
    name: str | None = None
    designation: str | None = None
    experience: str | None = None
    role: str | None = None


class InvestmentPhase(EvidenceRecord):
    phase: str
    duration: str | None = None
    investment: ComparableQuantity | None = None


class ShippingFacts(EvidenceRecord):
    investment_phases: tuple[InvestmentPhase, ...] = ()
    supplied_total_investment: ComparableQuantity | None = None
    total_elapsed_duration: str | None = None
    comparisons: tuple[HandoverRecord, ...] = ()
    site_requirements: tuple[str, ...] = ()
    metrics: Mapping[str, str] = Field(default_factory=dict)
    jurisdiction: str | None = None
    proposed_locations: tuple[str, ...] = ()
    approved_locations: tuple[str, ...] = ()
    comparison_matrix: Mapping[str, Mapping[str, str] | str] = Field(default_factory=dict)
    site_requirement_values: Mapping[str, str] = Field(default_factory=dict)
    metric_values: Mapping[str, str] = Field(default_factory=dict)
    facilities: Mapping[str, str] = Field(default_factory=dict)


class TechnicalReference(EvidenceRecord):
    title: str
    reference: str
    status: Literal["REFERENCE_ONLY", "DESTINATION_APPROVED"]


class ComplianceRecord(EvidenceRecord):
    required_capability: str | None = None
    proposal_section: str | None = None
    compliance_status: Literal["NOT_ASSESSED", "PLANNED", "EVIDENCED", "NOT_APPLICABLE"]
    evidence_id: str | None = None

    @model_validator(mode="after")
    def evidenced_source(self):
        if self.compliance_status == "EVIDENCED" and not self.evidence_id:
            raise ValueError("evidenced compliance requires a source")
        return self


class TechnicalSubmission(EvidenceRecord):
    challenge: str | None = None
    submission_constraint: str | None = None
    security_classification: str | None = None
    udyam_applicable: bool | None = None
    udyam_registration_number: str | None = None
    outline_evidence: Mapping[str, str] = Field(default_factory=dict)
    section_headings: Mapping[str, str] = Field(default_factory=dict)
    references: tuple[TechnicalReference, ...] = ()
    challenge_mapping: tuple[ComplianceRecord, ...] = ()
    # Required by technical_proposal slot contracts (e.g. ip_clause_reference).
    ip_clause: str | None = None


class PhaseCost(EvidenceRecord):
    phase: str
    duration: str | None = None
    personnel: ComparableQuantity | None = None
    capital_equipment: ComparableQuantity | None = None
    testing_facility_travel: ComparableQuantity | None = None
    supplied_total: ComparableQuantity | None = None


class ProjectFacts(BaseModel):
    """Template-independent, user/application fact boundary."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    module_facts: Mapping[str, ModuleRecord] = Field(default_factory=dict)
    survey_facts: SurveyFacts | None = None
    bom: Mapping[str, Any] = Field(default_factory=dict)
    milestone_plan: Mapping[str, Any] = Field(default_factory=dict)
    milestone_exit_criteria: tuple[CriterionRecord, ...] = ()
    trl_roadmap: Mapping[str, TrlRecord] = Field(default_factory=dict)
    module_power: Mapping[str, ComparableQuantity] = Field(default_factory=dict)
    level_1_tests: tuple[TestRecord, ...] = ()
    handover: Mapping[str, tuple[HandoverRecord, ...]] = Field(default_factory=dict)
    equipment_power: Mapping[str, tuple[EquipmentPowerRecord, ...]] = Field(default_factory=dict)
    team_members: tuple[TeamMember, ...] = ()
    shipping_facts: ShippingFacts | None = None
    technical_submission: TechnicalSubmission | None = None
    phase_costs: tuple[PhaseCost, ...] = ()
    project_title: str | None = None
    company_name: str | None = None
    cin: str | None = None
    pan: str | None = None
    gstin: str | None = None
    submission_reference: str | None = None
    project_name: str | None = None
    project_name_short: str | None = None
    recipient_channel: str | None = None
    recipient_name_title: str | None = None
    recipient_jurisdiction: str | None = None
    document_number: str | None = None
    programme_code_line: str | None = None
    programme: str | None = None
    certified_tables: Mapping[str, Any] = Field(default_factory=dict)
    system_modules_introduction: tuple[str, ...] = ()
    security_classification: str | None = None
    proposal_title: str | None = None
    proposal_subtitle: str | None = None
    collaboration_partner_name: str | None = None
    collaboration_objective: str | None = None
    institutional_access_qualifier: str | None = None
    positioned_partner_name: str | None = None
    strategic_value_for: str | None = None
    customer_segments: tuple[str, ...] = ()
    defence_application_facts: tuple[str, ...] = ()
    civil_application_facts: tuple[str, ...] = ()
    manufacturing_capability_scale_facts: tuple[str, ...] = ()
    strategic_value_facts: tuple[str, ...] = ()
    conclusion_facts: tuple[str, ...] = ()
    reference: str | None = None
    prepared_by: str | None = None
    recipient: str | None = None
    purpose: str | None = None
    objective: str | None = None
    scope: str | None = None
    survey_summary: str | None = None
    survey_objective: str | None = None
    survey_details: str | None = None
    areas_surveyed: tuple[str, ...] = ()
    key_survey_observations: tuple[str, ...] = ()
    target_terrain: str | None = None
    key_observations: str | None = None
    airframe_type: str | None = None
    mtow: str | None = None
    endurance: str | None = None
    range_los: str | None = None
    ceiling: str | None = None
    speed: str | None = None
    wind_resistance: str | None = None
    ip_rating_target: str | None = None
    autopilot: str | None = None
    navigation: str | None = None
    ai_compute: str | None = None
    day_camera: str | None = None
    thermal_camera: str | None = None
    laser_range_finder: str | None = None
    encryption: str | None = None
    frequency: str | None = None
    system_voltage: str | None = None
    emi_emc_focus: str | None = None
    thermal_focus: str | None = None
    vibration_focus: str | None = None
    fail_safes: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    modules: tuple[str, ...] = ()
    components: tuple[str, ...] = ()
    specifications: Mapping[str, str] = Field(default_factory=dict)
    interfaces: tuple[str, ...] = ()
    payloads: tuple[str, ...] = ()
    communications: tuple[str, ...] = ()
    deliverables: tuple[str, ...] = ()
    milestones: tuple[str, ...] = ()
    project_milestones: tuple[str, ...] = ()
    test_criteria: tuple[str, ...] = ()
    current_trl: str | None = None
    target_trl: str | None = None
    integration_timeline: tuple[str, ...] = ()
    standards: tuple[StandardReference, ...] = ()
    reference_material: tuple[StandardReference, ...] = ()
    engineering_focus_areas: tuple[str, ...] = ()
    level_1_completion_criteria: tuple[str, ...] = ()
    technology_readiness_level_roadmap: tuple[str, ...] = ()
    risks_assumptions: tuple[str, ...] = ()
    defence_integration_qualifier: str | None = None
    civil_integration_qualifier: str | None = None
    power: PowerFacts | None = None
    provenance: Mapping[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def normalized_strings(self) -> "ProjectFacts":
        if any(k not in {f"module_{n}" for n in range(1, 7)} for k in self.module_facts):
            raise ValueError("module_facts must use certified module identities")
        if any(k not in {f"trl_{n}" for n in range(1, 10)} for k in self.trl_roadmap):
            raise ValueError("TRL roadmap must use levels 1 through 9")
        for name, value in self.__dict__.items():
            if isinstance(value, str) and (not value.strip() or value != value.strip()):
                raise ValueError(f"{name} must be non-empty normalized text")
        forbidden = {"binding_id", "ooxml_locator", "run_index", "paragraph_index", "template_hash"}
        if forbidden & set(self.provenance):
            raise ValueError("user facts cannot provide binding or OOXML authority")
        return self


_PLAIN_LABELS = {
    "document no.": "document_number", "document no": "document_number",
    "programme": "programme", "proposal title": "proposal_title", "reference": "reference",
    "prepared by": "prepared_by", "recipient": "recipient", "purpose": "purpose",
    "objective": "objective", "scope": "scope", "target terrain": "target_terrain",
    "key observations": "key_observations", "defence integration qualifier": "defence_integration_qualifier",
    "civil integration qualifier": "civil_integration_qualifier",
    "survey summary": "survey_summary", "survey objective": "survey_objective",
    "survey details": "survey_details", "areas surveyed": "areas_surveyed",
    "key survey observations": "key_survey_observations",
    "project milestones": "project_milestones", "modules": "modules",
    "components": "components", "engineering focus areas": "engineering_focus_areas",
    "level 1 completion criteria": "level_1_completion_criteria",
    "trl roadmap": "technology_readiness_level_roadmap",
    "integration timeline": "integration_timeline", "risks assumptions": "risks_assumptions",
}

_PLAIN_TUPLE_FIELDS = {
    "areas_surveyed", "key_survey_observations", "project_milestones", "modules",
    "components", "engineering_focus_areas", "level_1_completion_criteria",
    "technology_readiness_level_roadmap", "integration_timeline", "risks_assumptions",
}


def _plain_fact_key(label: str) -> str | None:
    """Map a plain-text label to a ProjectFacts field.

    Human aliases stay explicit. A label that is already a scalar or text-list
    field name is also accepted, so label/value input can carry the same facts
    as structured JSON. Nested objects stay unsupported in this format.
    """

    folded = label.strip().casefold()
    aliased = _PLAIN_LABELS.get(folded)
    if aliased is not None:
        return aliased
    field = ProjectFacts.model_fields.get(folded)
    if field is None:
        return None
    origin = get_origin(field.annotation)
    arguments = [item for item in get_args(field.annotation) if item is not type(None)]
    if field.annotation is str or arguments == [str]:
        return folded
    if origin is tuple and arguments and arguments[0] is str:
        return folded
    return None


def _plain_fact_value(key: str, value: str):
    field = ProjectFacts.model_fields.get(key)
    origin = get_origin(field.annotation) if field is not None else None
    if key in _PLAIN_TUPLE_FIELDS or origin is tuple:
        return tuple(item.strip() for item in value.split(";") if item.strip())
    return value


def load_project_input(
    path: Path,
) -> tuple[ProjectFacts, str, NormalizedHumanProjectInput | None]:
    source = path.resolve()
    if not source.is_file():
        raise Phase2DError("INVALID_PROJECT_FACTS", "input file does not exist")
    payload = source.read_bytes()
    if len(payload) > 1_000_000:
        raise Phase2DError("INVALID_PROJECT_FACTS", "input exceeds 1 MB")
    try:
        if source.suffix.lower() == ".json":
            raw = json.loads(payload.decode("utf-8"))
            adapted = (
                normalize_human_project_brief(raw)
                if isinstance(raw, Mapping) and raw.get("input_format") == "BDIL_PROJECT_BRIEF_V1"
                else None
            )
            if adapted is not None:
                raw = adapted.project_facts
        elif source.suffix.lower() in {".txt", ".text"}:
            adapted = None
            raw = {}
            for line in payload.decode("utf-8").splitlines():
                if not line.strip():
                    continue
                if ":" not in line:
                    raise Phase2DError("INVALID_PROJECT_FACTS", "plain-text facts require Label: value lines")
                label, value = line.split(":", 1)
                key = _plain_fact_key(label)
                if key is None:
                    raise Phase2DError("UNSUPPORTED_PROJECT_FACT", label.strip())
                raw[key] = _plain_fact_value(key, value.strip())
        else:
            raise Phase2DError("INVALID_PROJECT_FACTS", "input must be JSON or TXT")
        facts = ProjectFacts.model_validate(raw)
    except Phase2DError:
        raise
    except ValidationError as error:
        diagnostics = []
        for item in error.errors(include_input=False, include_url=False, include_context=False)[:25]:
            location = item.get("loc", ())
            path_text = ".".join(str(part) for part in location) or "$"
            diagnostics.append({
                "field_path": path_text,
                "category": str(item.get("type", "validation_error")),
                "reason": str(item.get("msg", "invalid value"))[:240],
            })
        raise Phase2DError(
            "INVALID_PROJECT_FACTS",
            "project facts validation failed",
            details={"error_count": error.error_count(), "errors": diagnostics},
        ) from error
    except json.JSONDecodeError as error:
        raise Phase2DError(
            "INVALID_PROJECT_FACTS",
            "project facts JSON is invalid",
            details={"error_count": 1, "errors": [{
                "field_path": "$",
                "category": "json_invalid",
                "reason": f"invalid JSON at line {error.lineno}, column {error.colno}",
            }]},
        ) from error
    except UnicodeError as error:
        raise Phase2DError(
            "INVALID_PROJECT_FACTS", "project facts must be UTF-8",
            details={"error_count": 1, "errors": [{
                "field_path": "$", "category": "encoding_error", "reason": "input is not valid UTF-8",
            }]},
        ) from error
    except (ValueError, TypeError) as error:
        raise Phase2DError(
            "INVALID_PROJECT_FACTS", "project facts validation failed",
            details={"error_count": 1, "errors": [{
                "field_path": "$", "category": "invalid_input", "reason": str(error)[:240],
            }]},
        ) from error
    return facts, sha256(payload).hexdigest().upper(), adapted


def load_project_facts(path: Path) -> tuple[ProjectFacts, str]:
    facts, input_hash, _ = load_project_input(path)
    return facts, input_hash


__all__ = [
    "Phase2DError",
    "PowerComponent",
    "PowerFacts",
    "PowerInterpretation",
    "ProjectFacts",
    "StandardReference",
    "load_project_facts",
    "load_project_input",
]
