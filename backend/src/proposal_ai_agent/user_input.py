"""Minimal human-facing project brief adapter for the existing ProjectFacts boundary.

The adapter owns only input vocabulary and deterministic field mapping. It does
not know about slots, evidence IDs, prompts, bindings, OOXML, or template hashes.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FixtureIdentity(_StrictModel):
    classification: Literal["REALISTIC_USER_INPUT_TEST_FIXTURE"]
    source: str = Field(min_length=1)


class DocumentMetadata(_StrictModel):
    document_number: str | None = None
    reference: str | None = None
    prepared_by: str | None = None
    issue: str | None = None
    revision: str | None = None
    document_date: date | None = None


class ProjectOverview(_StrictModel):
    project_name: str = Field(min_length=1)
    programme: str = Field(min_length=1)
    customer_or_recipient: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    scope: str | None = None
    intended_capabilities: tuple[str, ...] = ()


class SurveyContext(_StrictModel):
    summary: str | None = None
    objective: str | None = None
    details: str | None = None
    areas: tuple[str, ...] = ()
    observations: tuple[str, ...] = ()


class PerformanceRequirements(_StrictModel):
    target_terrain: str | None = None
    airframe: str | None = None
    maximum_takeoff_weight: str | None = None
    endurance_target: str | None = None
    line_of_sight_range: str | None = None
    service_ceiling: str | None = None
    speed: str | None = None
    wind_resistance_target: str | None = None
    ingress_protection_target: str | None = None


class PayloadDetails(_StrictModel):
    day_camera: str | None = None
    thermal_camera: str | None = None
    laser_range_finder: str | None = None


class NavigationDetails(_StrictModel):
    autopilot: str | None = None
    navigation: str | None = None
    onboard_compute: str | None = None


class CommunicationDetails(_StrictModel):
    encryption: str | None = None
    frequency_bands: str | None = None


class TechnicalConfiguration(_StrictModel):
    modules: tuple[str, ...] = ()
    components: tuple[str, ...] = ()
    payloads: tuple[str, ...] = ()
    communications: tuple[str, ...] = ()
    system_voltage: str | None = None
    payload_details: PayloadDetails = Field(default_factory=PayloadDetails)
    navigation_details: NavigationDetails = Field(default_factory=NavigationDetails)
    communication_details: CommunicationDetails = Field(default_factory=CommunicationDetails)
    specifications: Mapping[str, str] = Field(default_factory=dict)


class EngineeringConcerns(_StrictModel):
    emi_emc: str | None = None
    thermal: str | None = None
    vibration: str | None = None
    fail_safes: tuple[str, ...] = ()


class WorkPlan(_StrictModel):
    milestones: tuple[str, ...] = ()
    timeline: tuple[str, ...] = ()
    deliverables: tuple[str, ...] = ()
    interfaces: tuple[str, ...] = ()


class AcceptancePlan(_StrictModel):
    test_criteria: tuple[str, ...] = ()
    level_1_completion_criteria: tuple[str, ...] = ()


class ReadinessPlan(_StrictModel):
    current_level: str | None = None
    target_level: str | None = None
    transition_activities: str | None = None


class ReferenceStandard(_StrictModel):
    name: str = Field(min_length=1)
    intended_use: str = Field(min_length=1)
    status: str = "reference only"

    @field_validator("status")
    @classmethod
    def normalize_status(cls, value: str) -> str:
        normalized = value.strip().replace("_", " ").casefold()
        if normalized != "reference only":
            raise ValueError("standard status must be 'reference only'")
        return "reference only"


class WattQuantity(_StrictModel):
    value: int = Field(ge=0)
    unit: Literal["W"]


class AuxiliaryLoad(_StrictModel):
    name: str = Field(min_length=1)
    peak: WattQuantity
    average: WattQuantity


class PowerInput(_StrictModel):
    motor_count: int = Field(gt=0)
    propulsion_power_scope: Literal["combined system", "per motor"]
    propulsion_peak: WattQuantity
    propulsion_cruise: WattQuantity
    auxiliary_loads: tuple[AuxiliaryLoad, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_loads(self) -> "PowerInput":
        if self.propulsion_peak.value < self.propulsion_cruise.value:
            raise ValueError("propulsion peak must be at least propulsion cruise")
        names = tuple(item.name.strip().casefold() for item in self.auxiliary_loads)
        if len(names) != len(set(names)):
            raise ValueError("auxiliary load names must be unique")
        if any(item.peak.value < item.average.value for item in self.auxiliary_loads):
            raise ValueError("each auxiliary peak must be at least its average")
        return self


class HumanProjectBriefV1(_StrictModel):
    input_format: Literal["BDIL_PROJECT_BRIEF_V1"]
    fixture_identity: FixtureIdentity
    document_metadata: DocumentMetadata = Field(default_factory=DocumentMetadata)
    project: ProjectOverview
    survey: SurveyContext = Field(default_factory=SurveyContext)
    performance_requirements: PerformanceRequirements = Field(default_factory=PerformanceRequirements)
    technical_configuration: TechnicalConfiguration = Field(default_factory=TechnicalConfiguration)
    engineering_concerns: EngineeringConcerns = Field(default_factory=EngineeringConcerns)
    work_plan: WorkPlan = Field(default_factory=WorkPlan)
    acceptance: AcceptancePlan = Field(default_factory=AcceptancePlan)
    readiness: ReadinessPlan = Field(default_factory=ReadinessPlan)
    reference_standards: tuple[ReferenceStandard, ...] = ()
    power_inputs: PowerInput | None = None
    risks_and_assumptions: tuple[str, ...] = ()

    @model_validator(mode="after")
    def reject_duplicate_lists(self) -> "HumanProjectBriefV1":
        lists = {
            "modules": self.technical_configuration.modules,
            "components": self.technical_configuration.components,
            "payloads": self.technical_configuration.payloads,
            "milestones": self.work_plan.milestones,
            "test_criteria": self.acceptance.test_criteria,
            "reference_standards": tuple(item.name for item in self.reference_standards),
        }
        for name, values in lists.items():
            folded = tuple(item.strip().casefold() for item in values)
            if len(folded) != len(set(folded)):
                raise ValueError(f"{name} contains duplicate values")
        return self


class FieldMapping(_StrictModel):
    user_field: str
    normalized_path: str
    transformation: str


class NormalizedHumanProjectInput(_StrictModel):
    source_format: str
    project_facts: dict[str, Any]
    application_values: dict[str, str]
    field_mappings: tuple[FieldMapping, ...]


def normalize_human_project_brief(raw: Any) -> NormalizedHumanProjectInput:
    brief = HumanProjectBriefV1.model_validate(raw)
    facts: dict[str, Any] = {}
    application: dict[str, str] = {}
    mappings: list[FieldMapping] = []

    def assign(user_path: str, normalized_path: str, value: Any, transformation: str = "EXACT") -> None:
        if value is None or value == "" or value == () or value == [] or value == {}:
            return
        target = application if normalized_path.startswith("application.") else facts
        key = normalized_path.removeprefix("application.")
        target[key] = value
        mappings.append(FieldMapping(
            user_field=user_path,
            normalized_path=normalized_path,
            transformation=transformation,
        ))

    metadata = brief.document_metadata
    assign("document_metadata.document_number", "document_number", metadata.document_number)
    assign("document_metadata.reference", "reference", metadata.reference)
    assign("document_metadata.prepared_by", "prepared_by", metadata.prepared_by)
    assign("document_metadata.issue", "application.issue", metadata.issue)
    assign("document_metadata.revision", "application.revision", metadata.revision)
    assign(
        "document_metadata.document_date", "application.date",
        metadata.document_date.isoformat() if metadata.document_date else None,
        "ISO_DATE",
    )

    project = brief.project
    assign("project.project_name", "proposal_title", project.project_name)
    assign("project.programme", "programme", project.programme)
    assign("project.customer_or_recipient", "recipient", project.customer_or_recipient)
    assign("project.purpose", "purpose", project.purpose)
    assign("project.objective", "objective", project.objective)
    assign("project.scope", "scope", project.scope)
    assign("project.intended_capabilities", "capabilities", project.intended_capabilities, "ORDERED_LIST_TO_TUPLE")

    survey = brief.survey
    assign("survey.summary", "survey_summary", survey.summary)
    assign("survey.objective", "survey_objective", survey.objective)
    assign("survey.details", "survey_details", survey.details)
    assign("survey.areas", "areas_surveyed", survey.areas, "ORDERED_LIST_TO_TUPLE")
    assign("survey.observations", "key_survey_observations", survey.observations, "ORDERED_LIST_TO_TUPLE")
    if survey.observations:
        assign("survey.observations", "key_observations", "; ".join(survey.observations), "JOIN_SEMICOLON")

    performance = brief.performance_requirements
    for user_name, normalized_name in (
        ("target_terrain", "target_terrain"), ("airframe", "airframe_type"),
        ("maximum_takeoff_weight", "mtow"), ("endurance_target", "endurance"),
        ("line_of_sight_range", "range_los"), ("service_ceiling", "ceiling"),
        ("speed", "speed"), ("wind_resistance_target", "wind_resistance"),
        ("ingress_protection_target", "ip_rating_target"),
    ):
        assign(f"performance_requirements.{user_name}", normalized_name, getattr(performance, user_name))

    technical = brief.technical_configuration
    assign("technical_configuration.modules", "modules", technical.modules, "ORDERED_LIST_TO_TUPLE")
    assign("technical_configuration.components", "components", technical.components, "ORDERED_LIST_TO_TUPLE")
    assign("technical_configuration.payloads", "payloads", technical.payloads, "ORDERED_LIST_TO_TUPLE")
    assign("technical_configuration.communications", "communications", technical.communications, "ORDERED_LIST_TO_TUPLE")
    assign("technical_configuration.system_voltage", "system_voltage", technical.system_voltage)
    assign("technical_configuration.specifications", "specifications", dict(technical.specifications), "COPY_MAPPING")
    for user_name, normalized_name in (
        ("day_camera", "day_camera"), ("thermal_camera", "thermal_camera"),
        ("laser_range_finder", "laser_range_finder"),
    ):
        assign(
            f"technical_configuration.payload_details.{user_name}", normalized_name,
            getattr(technical.payload_details, user_name),
        )
    for user_name, normalized_name in (
        ("autopilot", "autopilot"), ("navigation", "navigation"),
        ("onboard_compute", "ai_compute"),
    ):
        assign(
            f"technical_configuration.navigation_details.{user_name}", normalized_name,
            getattr(technical.navigation_details, user_name),
        )
    assign("technical_configuration.communication_details.encryption", "encryption", technical.communication_details.encryption)
    assign("technical_configuration.communication_details.frequency_bands", "frequency", technical.communication_details.frequency_bands)

    engineering = brief.engineering_concerns
    assign("engineering_concerns.emi_emc", "emi_emc_focus", engineering.emi_emc)
    assign("engineering_concerns.thermal", "thermal_focus", engineering.thermal)
    assign("engineering_concerns.vibration", "vibration_focus", engineering.vibration)
    concerns = tuple(value for value in (engineering.emi_emc, engineering.thermal, engineering.vibration) if value)
    assign("engineering_concerns", "engineering_focus_areas", concerns, "COLLECT_NAMED_CONCERNS")
    assign("engineering_concerns.fail_safes", "fail_safes", engineering.fail_safes, "ORDERED_LIST_TO_TUPLE")

    work = brief.work_plan
    assign("work_plan.milestones", "milestones", work.milestones, "ORDERED_LIST_ALIAS_COPY")
    assign("work_plan.milestones", "project_milestones", work.milestones, "ORDERED_LIST_TO_TUPLE")
    assign("work_plan.timeline", "integration_timeline", work.timeline, "ORDERED_LIST_TO_TUPLE")
    assign("work_plan.deliverables", "deliverables", work.deliverables, "ORDERED_LIST_TO_TUPLE")
    assign("work_plan.interfaces", "interfaces", work.interfaces, "ORDERED_LIST_TO_TUPLE")
    assign("acceptance.test_criteria", "test_criteria", brief.acceptance.test_criteria, "ORDERED_LIST_TO_TUPLE")
    assign(
        "acceptance.level_1_completion_criteria", "level_1_completion_criteria",
        brief.acceptance.level_1_completion_criteria, "ORDERED_LIST_TO_TUPLE",
    )

    readiness = brief.readiness
    assign("readiness.current_level", "current_trl", readiness.current_level, "PRESERVE_USER_STATED_MODALITY")
    assign("readiness.target_level", "target_trl", readiness.target_level, "PRESERVE_TARGET_MODALITY")
    if readiness.current_level or readiness.target_level or readiness.transition_activities:
        roadmap = tuple(value for value in (
            readiness.current_level, readiness.target_level, readiness.transition_activities
        ) if value)
        assign("readiness", "technology_readiness_level_roadmap", roadmap, "ORDERED_CURRENT_TARGET_TRANSITION")

    if brief.reference_standards:
        references = tuple({
            "name": item.name,
            "role": item.intended_use,
            "evidence_status": "REFERENCE_ONLY",
        } for item in brief.reference_standards)
        assign("reference_standards", "standards", references, "NORMALIZE_REFERENCE_ONLY")
        assign("reference_standards", "reference_material", references, "NORMALIZE_REFERENCE_ONLY")

    if brief.power_inputs is not None:
        power = brief.power_inputs
        normalized_power = {
            "motor_count": power.motor_count,
            "interpretation": (
                "COMBINED_SYSTEM" if power.propulsion_power_scope == "combined system" else "PER_MOTOR"
            ),
            "propulsion_peak_w": power.propulsion_peak.value,
            "propulsion_cruise_w": power.propulsion_cruise.value,
            "auxiliary_components": tuple({
                "name": item.name,
                "peak_w": item.peak.value,
                "average_w": item.average.value,
            } for item in power.auxiliary_loads),
            "unit": "W",
        }
        assign("power_inputs", "power", normalized_power, "VALIDATE_WATTS_AND_INTERPRETATION")

    assign("risks_and_assumptions", "risks_assumptions", brief.risks_and_assumptions, "ORDERED_LIST_TO_TUPLE")
    facts["provenance"] = {
        "source": brief.fixture_identity.source,
        "classification": brief.fixture_identity.classification,
    }
    mappings.append(FieldMapping(
        user_field="fixture_identity",
        normalized_path="provenance",
        transformation="PRESERVE_TEST_FIXTURE_CLASSIFICATION",
    ))
    return NormalizedHumanProjectInput(
        source_format=brief.input_format,
        project_facts=facts,
        application_values=application,
        field_mappings=tuple(mappings),
    )


__all__ = [
    "FieldMapping", "HumanProjectBriefV1", "NormalizedHumanProjectInput",
    "normalize_human_project_brief",
]
