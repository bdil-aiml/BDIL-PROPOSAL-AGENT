"""Phase 2D end-to-end runtime for catalog-certified DOCX templates."""

from __future__ import annotations

# Deprecated compatibility surface for direct legacy callers. The supported CLI
# runtime is proposal_ai_agent.template_architecture.TemplateRuntime.
LEGACY_COMPATIBILITY_ONLY = True

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable, Mapping, Protocol
from uuid import UUID, uuid4
from zipfile import BadZipFile, ZipFile

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .fixed_templates import (
    ApplicationSlotValue,
    FixedTemplateGenerationRequest,
    FixedTemplateGenerationService,
    FixedTemplatePublishingService,
    GenerationStatus,
    ReferenceUsageMode,
    StructuredUserFact,
    TemplateCapability,
    TemplateKey,
    TemplateSelection,
    default_template_catalog,
)
from .fixed_templates.catalog import CertifiedTemplatePackage, TemplateCatalog
from .fixed_templates.fixed_binding import file_sha256
from .fixed_templates.heading_hierarchy import (
    audit_project_pru_heading_hierarchy,
    project_pru_preflight_failures,
)
from .fixed_templates.registry import PROJECT_PRU_SLOT_REGISTRY
from .fixed_templates.resolver import ResolvedTemplate
from .project_facts import (
    Phase2DError,
    PowerFacts,
    PowerInterpretation,
    ProjectFacts,
    StandardReference,
    load_project_facts,
    load_project_input,
)
from .proposal_generation.prompt_composer import PromptComposer
from .proposal_generation.providers import (
    ProposalGeminiAdapter,
    ProposalLLMProvider,
    ProposalOllamaAdapter,
)


class RetrievalMode(str, Enum):
    USER_FACTS_ONLY = "user-facts-only"
    REFERENCE_GUIDANCE = "reference-guidance"


class CalculationEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    calculation_id: str
    formula: str
    operands: Mapping[str, int]
    unit: str
    result: int
    rounding_rule: str
    validation_status: str


class ValidatedCalculations(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    propulsion_peak_w: int
    auxiliary_peak_w: int
    total_peak_w: int
    propulsion_cruise_w: int
    auxiliary_average_w: int
    total_average_w: int
    evidence: tuple[CalculationEvidence, ...]


class PowerBudgetCalculator:
    calculation_id = "POWER_BUDGET_W_V1"

    def calculate(self, facts: PowerFacts | None) -> ValidatedCalculations | None:
        if facts is None:
            return None
        multiplier = facts.motor_count if facts.interpretation is PowerInterpretation.PER_MOTOR else 1
        propulsion_peak = facts.propulsion_peak_w * multiplier
        propulsion_cruise = facts.propulsion_cruise_w * multiplier
        auxiliary_peak = sum(item.peak_w for item in facts.auxiliary_components)
        auxiliary_average = sum(item.average_w for item in facts.auxiliary_components)
        total_peak = propulsion_peak + auxiliary_peak
        total_average = propulsion_cruise + auxiliary_average
        conflicts: dict[str, Any] = {}
        if facts.supplied_total_peak_w is not None and facts.supplied_total_peak_w != total_peak:
            conflicts["power.supplied_total_peak_w"] = {
                "supplied": facts.supplied_total_peak_w, "calculated": total_peak,
                "operands": [facts.motor_count, facts.propulsion_peak_w, auxiliary_peak],
            }
        if facts.supplied_total_average_w is not None and facts.supplied_total_average_w != total_average:
            conflicts["power.supplied_total_average_w"] = {
                "supplied": facts.supplied_total_average_w, "calculated": total_average,
                "operands": [facts.motor_count, facts.propulsion_cruise_w, auxiliary_average],
            }
        if conflicts:
            explanation = (
                "Per-motor multiplication conflicts with supplied totals; supplied totals match only if "
                "motor power is combined-system power. No interpretation was changed."
                if facts.interpretation is PowerInterpretation.PER_MOTOR
                else "Combined-system calculation conflicts with supplied totals."
            )
            raise Phase2DError("CONFLICTING_PROJECT_FACT", explanation, details=conflicts)
        operands = {
            "motor_count": facts.motor_count,
            "propulsion_peak_input_w": facts.propulsion_peak_w,
            "propulsion_cruise_input_w": facts.propulsion_cruise_w,
            **{f"{item.name}_peak_w": item.peak_w for item in facts.auxiliary_components},
            **{f"{item.name}_average_w": item.average_w for item in facts.auxiliary_components},
        }
        evidence = tuple(
            CalculationEvidence(
                calculation_id=f"{self.calculation_id}:{name}", formula=formula,
                operands=operands, unit="W", result=result,
                rounding_rule="integer watts; no rounding applied", validation_status="VALIDATED",
            )
            for name, formula, result in (
                ("propulsion_peak", "propulsion_peak_input_w * interpretation_multiplier", propulsion_peak),
                ("auxiliary_peak", "sum(auxiliary_component_peak_w)", auxiliary_peak),
                ("total_peak", "propulsion_peak_w + auxiliary_peak_w", total_peak),
                ("propulsion_cruise", "propulsion_cruise_input_w * interpretation_multiplier", propulsion_cruise),
                ("auxiliary_average", "sum(auxiliary_component_average_w)", auxiliary_average),
                ("total_average", "propulsion_cruise_w + auxiliary_average_w", total_average),
            )
        )
        return ValidatedCalculations(
            propulsion_peak_w=propulsion_peak, auxiliary_peak_w=auxiliary_peak,
            total_peak_w=total_peak, propulsion_cruise_w=propulsion_cruise,
            auxiliary_average_w=auxiliary_average, total_average_w=total_average,
            evidence=evidence,
        )


class GenerationRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)
    request_id: UUID = Field(default_factory=uuid4)
    run_id: UUID = Field(default_factory=uuid4)
    proposal_id: UUID = Field(default_factory=uuid4)
    template_key: TemplateKey
    input_path: Path
    output_path: Path
    manifest_path: Path | None = None
    retrieval_mode: RetrievalMode = RetrievalMode.USER_FACTS_ONLY
    provider: str = "ollama"
    model: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("template_key", mode="before")
    @classmethod
    def parse_template_key(cls, value: object) -> TemplateKey:
        return value if isinstance(value, TemplateKey) else TemplateKey(str(value))


class ResolvedTemplateContext(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)
    template_key: str
    template_version: str
    template_family: str
    document_type: str
    source_template_path: Path
    source_template_sha256: str
    manifest_path: str
    manifest_sha256: str
    package_policy_key: str
    mapper_capability_key: str
    binder_capability: str
    supported_destinations: tuple[str, ...]
    input_requirements_provider: str


class RetrievedGuidance(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    reference_ids: tuple[str, ...] = ()
    references: tuple[Any, ...] = ()


class ReferenceRetriever(Protocol):
    def retrieve(self, context: ResolvedTemplateContext, facts: ProjectFacts) -> RetrievedGuidance: ...


@dataclass(frozen=True)
class TemplateRuntimeRegistration:
    template_key: str
    template_family: str
    package_policy_key: str
    mapper_capability_key: str
    required_inputs: tuple[str, ...]
    optional_inputs: tuple[str, ...]
    immutable_sections: tuple[str, ...]
    mapper: Callable[[GenerationRequest, ProjectFacts, ValidatedCalculations | None, RetrievedGuidance], FixedTemplateGenerationRequest]
    preflight_validator: Callable[[ProjectFacts], None] | None = None
    output_heading_validator: Callable[[Path, Path], None] | None = None
    supported_destinations: tuple[str, ...] | None = None
    binder_capability: str = "CERTIFIED_REPLACEMENT_ONLY"


class _StaticResolver:
    def __init__(self, resolved: ResolvedTemplate):
        self.resolved = resolved

    def resolve(self, identity: object) -> ResolvedTemplate:
        actual = getattr(identity, "value", str(identity))
        expected = getattr(self.resolved.descriptor.template_id, "value", str(self.resolved.descriptor.template_id))
        if actual != expected:
            raise Phase2DError("TEMPLATE_IDENTITY_MISMATCH", "resolver identity changed")
        return self.resolved


class _CountingPromptComposer:
    def __init__(self) -> None:
        self.delegate = PromptComposer()
        self.calls = 0
        self.template_identities: list[str] = []

    def compose(self, request: object) -> object:
        self.calls += 1
        self.template_identities.append(str(getattr(request, "template_id", "")))
        return self.delegate.compose(request)


class _CountingProvider:
    def __init__(self, delegate: Any) -> None:
        if not isinstance(delegate, ProposalLLMProvider):
            raise TypeError("provider must implement ProposalLLMProvider")
        if not hasattr(delegate, "generate_slot"):
            raise TypeError("provider lacks the certified slot-generation bridge")
        self.delegate = delegate
        self.calls = 0
        self.slot_calls: dict[str, int] = {}

    @property
    def provider_name(self) -> str:
        return self.delegate.provider_name

    @property
    def model_name(self) -> str:
        return self.delegate.model_name

    @property
    def provider_metadata(self) -> Mapping[str, Any]:
        return self.delegate.provider_metadata

    @property
    def generation_metrics(self) -> tuple[Mapping[str, Any], ...]:
        return tuple(getattr(self.delegate, "generation_metrics", ()))

    def generate(self, prompt: object) -> object:
        self.calls += 1
        return self.delegate.generate(prompt)

    def generate_slot(self, prompt: object) -> object:
        self.calls += 1
        slot_id = str(getattr(prompt, "slot_id", "UNKNOWN"))
        self.slot_calls[slot_id] = self.slot_calls.get(slot_id, 0) + 1
        return self.delegate.generate_slot(prompt)


def _fact(fact_id: str, slot_id: str, value: str, *, exact: bool = False) -> StructuredUserFact:
    return StructuredUserFact(fact_id=fact_id, target_slot_id=slot_id, value=value, preserve_exact=exact)


def _joined(label: str, values: list[tuple[str, Any]]) -> str:
    parts = []
    for name, value in values:
        if value in (None, (), [], {}):
            continue
        if isinstance(value, Mapping):
            rendered = "; ".join(f"{key}: {item}" for key, item in value.items())
        elif isinstance(value, (tuple, list)):
            rendered = "; ".join(str(item) for item in value)
        else:
            rendered = str(value)
        parts.append(f"{name}: {rendered}")
    if not parts:
        raise Phase2DError("MISSING_REQUIRED_PROJECT_FACT", f"{label} has no supporting facts")
    return ". ".join(parts) + "."


def _map_company(
    request: GenerationRequest, facts: ProjectFacts, calculations: ValidatedCalculations | None,
    retrieval: RetrievedGuidance,
) -> FixedTemplateGenerationRequest:
    del calculations, retrieval
    required_scalars = {
        "cover_title": facts.proposal_title,
        "cover_subtitle": facts.proposal_subtitle,
        "collaboration_partner_name": facts.collaboration_partner_name,
        "collaboration_objective": facts.collaboration_objective,
        "positioned_partner_name": facts.positioned_partner_name,
        "defence_application_integration_type": facts.defence_integration_qualifier,
        "civil_application_integration_type": facts.civil_integration_qualifier,
    }
    required_narratives = {
        "customer_segments_narrative": facts.customer_segments,
        "defence_applications_narrative": facts.defence_application_facts,
        "civil_applications_narrative": facts.civil_application_facts,
        "manufacturing_capability_scale_narrative": facts.manufacturing_capability_scale_facts,
        "strategic_value_narrative": facts.strategic_value_facts,
        "conclusion_narrative": facts.conclusion_facts,
    }
    missing = [name for name, value in {**required_scalars, **required_narratives}.items() if not value]
    if missing:
        raise Phase2DError("MISSING_REQUIRED_PROJECT_FACT", ", ".join(missing))
    explicit_optional = {
        "institutional_access_qualifier": facts.institutional_access_qualifier,
        "strategic_value_for": facts.strategic_value_for,
    }
    deterministic = {
        **required_scalars,
        **{name: value for name, value in explicit_optional.items() if value},
    }
    narrative = {
        slot_id: _joined(
            slot_id.replace("_", " "),
            [("approved fact", value) for value in values],
        )
        for slot_id, values in required_narratives.items()
    }
    mapped = {**deterministic, **narrative}
    return FixedTemplateGenerationRequest(
        request_id=request.request_id, template_id="company_proposal",
        raw_user_input="\n".join(f"{name}: {value}" for name, value in mapped.items()),
        structured_user_facts=tuple(
            _fact(f"company_{name}", name, str(value), exact=True)
            for name, value in deterministic.items()
        ) + tuple(
            _fact(f"company_{name}", name, value, exact=False)
            for name, value in narrative.items()
        ),
        reference_usage_mode=ReferenceUsageMode.USER_ONLY,
        created_at=request.created_at,
    )


def _map_pru(
    request: GenerationRequest, facts: ProjectFacts, calculations: ValidatedCalculations | None,
    retrieval: RetrievedGuidance,
) -> FixedTemplateGenerationRequest:
    del retrieval
    required = ("document_number", "programme", "reference", "prepared_by", "purpose", "objective", "scope")
    missing = [name for name in required if not getattr(facts, name)]
    if missing:
        raise Phase2DError("MISSING_REQUIRED_PROJECT_FACT", ", ".join(missing))
    if calculations is None:
        raise Phase2DError("MISSING_REQUIRED_PROJECT_FACT", "power")
    milestones = facts.project_milestones or facts.milestones
    if len(milestones) != 3:
        raise Phase2DError(
            "MISSING_REQUIRED_PROJECT_FACT",
            "project_pru requires exactly three authoritative milestone facts",
        )
    standard_text = "; ".join(
        f"{item.name} is a {item.role}; compliance is subject to verification"
        for item in facts.standards
    )
    slot_values = {
        "programme": facts.programme,
        "reference": facts.reference,
        "prepared_by": facts.prepared_by,
        "project_label": facts.programme,
        "scope": _joined("scope", [
            ("Purpose", facts.purpose), ("Objective", facts.objective), ("Scope", facts.scope),
            ("Target terrain", facts.target_terrain), ("Observations", facts.key_observations),
            ("Airframe", facts.airframe_type), ("MTOW", facts.mtow), ("Endurance target", facts.endurance),
            ("Range", facts.range_los), ("Ceiling", facts.ceiling), ("Speed", facts.speed),
            ("Payloads", (facts.day_camera, facts.thermal_camera, facts.laser_range_finder)),
            ("Communication", (facts.encryption, facts.frequency)),
            ("Navigation", (facts.autopilot, facts.navigation)), ("AI compute", facts.ai_compute),
        ]),
        "milestone_1_body": _joined("milestone 1", [
            ("Approved milestone", milestones[0]),
            ("Project objective", facts.objective),
            ("Airframe", facts.airframe_type),
            ("Power-budget evidence", (
                f"validated peak demand {calculations.total_peak_w} W",
                f"validated average demand {calculations.total_average_w} W",
            )),
        ]),
        "milestone_2_body": _joined("milestone 2", [
            ("Approved milestone", milestones[1]),
            ("System modules", facts.modules),
            ("Engineering focus", (
                facts.emi_emc_focus, facts.thermal_focus, facts.vibration_focus,
            )),
        ]),
        "milestone_3_body": _joined("milestone 3", [
            ("Approved milestone", milestones[2]),
            ("Payloads", facts.payloads),
            ("Level-1 criteria", (
                facts.level_1_completion_criteria or facts.test_criteria
            )),
        ]),
        "engineering_focus_areas": _joined("engineering focus", [
            ("EMI/EMC", facts.emi_emc_focus), ("Thermal", facts.thermal_focus),
            ("Vibration", facts.vibration_focus), ("Fail-safes", facts.fail_safes),
            ("IP target", facts.ip_rating_target), ("Wind target", facts.wind_resistance),
            ("System voltage", facts.system_voltage), ("References", standard_text),
        ]),
        "level_1_completion_criteria": _joined("test criteria", [("Level-1 criteria", facts.test_criteria)]),
        "technology_readiness_level_roadmap": _joined("TRL", [
            ("Current TRL stated by user", facts.current_trl), ("Target TRL stated by user", facts.target_trl),
        ]),
        "integration_timeline": _joined("integration timeline", [("Schedule", facts.integration_timeline)]),
    }
    application = (
        ApplicationSlotValue(slot_id="document_number", value=facts.document_number),
        ApplicationSlotValue(slot_id="revision_document_number", value=facts.document_number),
        ApplicationSlotValue(slot_id="issue", value="01"),
        ApplicationSlotValue(slot_id="revision", value="00"),
        ApplicationSlotValue(slot_id="date", value=request.created_at.date().isoformat()),
        ApplicationSlotValue(
            slot_id="total_power_consumption",
            value=(
                f"The validated power budget comprises {calculations.propulsion_peak_w} W combined "
                f"propulsion peak and {calculations.auxiliary_peak_w} W auxiliary peak, producing "
                f"{calculations.total_peak_w} W total peak demand. Combined propulsion cruise is "
                f"{calculations.propulsion_cruise_w} W and auxiliary average is "
                f"{calculations.auxiliary_average_w} W, producing {calculations.total_average_w} W "
                "total average demand."
            ),
        ),
    )
    structured = tuple(
        _fact(f"pru_{slot_id}", slot_id, str(value))
        for slot_id, value in slot_values.items() if value
    )
    return FixedTemplateGenerationRequest(
        request_id=request.request_id, template_id="project_pru",
        raw_user_input="Project facts supplied through validated JSON/plain-text normalization.",
        structured_user_facts=structured, application_values=application,
        reference_usage_mode=ReferenceUsageMode.USER_ONLY, created_at=request.created_at,
    )


def _validate_project_pru_completeness_contract(facts: ProjectFacts) -> None:
    required = (
        "document_number", "programme", "reference", "prepared_by", "purpose",
        "objective", "scope", "target_terrain", "key_observations",
        "airframe_type", "mtow", "endurance", "range_los", "ceiling", "speed",
        "wind_resistance", "ip_rating_target", "autopilot", "navigation",
        "ai_compute", "day_camera", "thermal_camera", "laser_range_finder",
        "encryption", "frequency", "system_voltage", "emi_emc_focus",
        "thermal_focus", "vibration_focus", "current_trl", "target_trl", "power",
    )
    missing = [name for name in required if getattr(facts, name, None) in (None, "", (), [], {})]
    cardinalities = {
        "milestones": (facts.project_milestones or facts.milestones, 3),
        "modules": (facts.modules, 6),
        "test_criteria": (facts.level_1_completion_criteria or facts.test_criteria, 3),
        "integration_timeline": (facts.integration_timeline, 4),
        "standards": (facts.reference_material or facts.standards, 3),
    }
    wrong = {name: {"expected": count, "actual": len(values)} for name, (values, count) in cardinalities.items() if len(values) != count}
    if missing or wrong:
        raise Phase2DError(
            "MISSING_REQUIRED_PROJECT_FACT", "Project PRU completeness input contract failed",
            details={"missing": missing, "cardinality_failures": wrong},
        )


def _validate_project_pru_output_heading_contract(source: Path, output: Path) -> None:
    raise RuntimeError("legacy Project PRU completeness route is isolated from production")


def _generate_project_pru_complete(
    runtime: "ProposalGenerationOrchestrator", request: GenerationRequest,
    package: CertifiedTemplatePackage, context: ResolvedTemplateContext,
    registration: TemplateRuntimeRegistration, facts: ProjectFacts,
    calculations: ValidatedCalculations | None, input_hash: str,
    requested_output: Path, manifest_path: Path, started: datetime,
) -> dict[str, Any]:
    """Historical entry point retained only to make accidental calls fail closed."""

    raise RuntimeError("legacy Project PRU completeness generator is not a production route")
    # The unreachable historical implementation below is retained temporarily
    # for audit comparison and will not be called by TemplateRuntimeRegistration.
    if request.retrieval_mode is not RetrievalMode.USER_FACTS_ONLY:
        raise Phase2DError("RETRIEVAL_SCOPE_VIOLATION", "Project PRU remediation acceptance requires user-facts-only")
    if calculations is None:
        raise Phase2DError("MISSING_REQUIRED_PROJECT_FACT", "power")
    provider = runtime._provider_for(package, request)
    if provider is None:
        raise Phase2DError("PROVIDER_UNAVAILABLE", "Project PRU narrative generation requires Ollama")
    counted_provider = _CountingProvider(provider)
    composer = _CountingProjectPRUPromptComposer()
    try:
        publishing = ProjectPRUCompletenessPackage(context.source_template_path).publish(
            request_id=request.request_id, facts=facts, calculations=calculations,
            provider=counted_provider, composer=composer, output_path=requested_output,
            document_date=request.created_at.date().isoformat(),
        )
    except ProjectPRUCompletenessError as error:
        raise Phase2DError(error.code, error.message, details=error.details) from error
    metadata_slots = (
        "document_number", "programme", "reference", "prepared_by",
        "revision_document_number", "issue", "revision", "date", "project_label",
    )
    manifest = {
        "schema_version": "2.0", "status": "SUCCESS",
        "request_id": str(request.request_id), "run_id": str(request.run_id),
        "proposal_id": str(request.proposal_id), "safe_trace_id": str(request.run_id)[:12],
        "input_sha256": input_hash, "template_key": context.template_key,
        "template_version": context.template_version,
        "source_template_sha256": context.source_template_sha256,
        "identity_propagation": {
            "request": str(request.template_key), "resolved": context.template_key,
            "prompt": composer.template_identities, "generated_envelope": context.template_key,
            "mapping": context.template_key, "binding_plan": context.template_key,
            "validator": context.template_key, "manifest": context.template_key,
        },
        "provider": counted_provider.provider_name, "model": counted_provider.model_name,
        "provider_calls": counted_provider.calls, "prompt_composer_calls": composer.calls,
        "provider_metadata": counted_provider.provider_metadata,
        "retrieval_mode": request.retrieval_mode.value,
        "qdrant_calls": publishing.qdrant_calls, "retrieved_reference_ids": [],
        "populated_destinations": list(metadata_slots + PROJECT_PRU_BODY_DESTINATION_IDS),
        "destination_count": len(metadata_slots) + len(PROJECT_PRU_BODY_DESTINATION_IDS),
        "body_destination_count": len(PROJECT_PRU_BODY_DESTINATION_IDS),
        "destination_content_profiles": [asdict(item) for item in PROJECT_PRU_CONTENT_PROFILES],
        "destination_metrics": {key: asdict(value) for key, value in publishing.destination_metrics.items()},
        "length_truncation_trace": list(publishing.trace),
        "fact_coverage": list(publishing.fact_coverage),
        "heading_tree": list(publishing.heading_tree),
        "structural_counts": publishing.structural_counts,
        "deterministic_calculations": [item.model_dump(mode="json") for item in calculations.evidence],
        "validation": {
            "template_identity": "PASS", "destination_completeness": "PASS",
            "heading_coverage": "PASS", "subheading_coverage": "PASS",
            "section_hierarchy": "PASS", "section_body_completeness": "PASS",
            "underline_completeness": "PASS", "repeatable_structure_mapping": "PASS",
            "content_depth_profiles": "PASS", "fact_coverage": "PASS",
            "no_truncation": "PASS", "capacity_validation": "PASS",
            "grounding_validation": "PASS", "certified_mutation": "PASS",
            "atomic_publication": "PASS", "source_immutable": "PASS",
            "company_isolation": "PASS", "visual_status": "NOT_VERIFIED",
        },
        "routing": {
            "mapper": registration.mapper_capability_key,
            "binder": registration.binder_capability,
            "legacy_generic_publisher_used": False,
            "historical_t72_package_used": False,
        },
        "output_path": str(publishing.output_path), "output_sha256": publishing.output_sha256,
        "started_at": started.isoformat(), "completed_at": datetime.now(timezone.utc).isoformat(),
        "duration_ms": int((datetime.now(timezone.utc) - started).total_seconds() * 1000),
        "sensitive_payloads_recorded": False,
    }
    try:
        _atomic_json(manifest_path, manifest)
    except Exception as error:
        publishing.output_path.unlink(missing_ok=True)
        raise Phase2DError("MANIFEST_WRITE_FAILED", "manifest write failed; DOCX removed") from error
    return {"manifest_path": str(manifest_path), **manifest}


REGISTRATIONS: Mapping[str, TemplateRuntimeRegistration] = {
    "company_proposal": TemplateRuntimeRegistration(
        template_key="company_proposal", template_family="company_proposal",
        package_policy_key="company_destination_policy_v1", mapper_capability_key="company_fixed_mapper_v1",
        required_inputs=(
            "proposal_title", "proposal_subtitle", "collaboration_partner_name",
            "collaboration_objective", "positioned_partner_name",
            "defence_integration_qualifier", "civil_integration_qualifier",
            "customer_segments", "defence_application_facts", "civil_application_facts",
            "manufacturing_capability_scale_facts", "strategic_value_facts",
            "conclusion_facts",
        ),
        optional_inputs=("institutional_access_qualifier", "strategic_value_for"),
        immutable_sections=(
            "all destinations outside the fifteen company SlotRegistry slots",
            "normal-flow PROPOSAL cover text", "Submitted to label", "TOC",
        ),
        mapper=_map_company,
    ),
    "project_pru": TemplateRuntimeRegistration(
        template_key="project_pru", template_family="project_pru",
        package_policy_key="project_pru_certified_package_v1", mapper_capability_key="project_pru_fixed_mapper_v1",
        required_inputs=("document_number", "programme", "reference", "prepared_by", "purpose", "objective", "scope", "power"),
        optional_inputs=("recipient", "capabilities", "modules", "components", "specifications", "risks_assumptions"),
        immutable_sections=("module_banner", "static media", "relationships", "headers", "footers", "manual diagrams"), mapper=_map_pru,
        preflight_validator=_validate_project_pru_completeness_contract,
        binder_capability="FixedTemplateBinding(certified replacement-only)",
    ),
}


class ProposalGenerationOrchestrator:
    def __init__(
        self, *, repository_root: Path, catalog: TemplateCatalog | None = None,
        provider: ProposalLLMProvider | None = None, retriever: ReferenceRetriever | None = None,
    ) -> None:
        self.root = repository_root.resolve()
        self.catalog = catalog or default_template_catalog()
        self.provider = provider
        self.retriever = retriever
        self.calculator = PowerBudgetCalculator()

    def list_templates(self) -> list[dict[str, Any]]:
        rows = []
        for (key, version), package in sorted(self.catalog.packages.items(), key=lambda item: str(item[0])):
            rows.append({
                "key": str(key), "version": str(version), "display_name": str(key).replace("_", " ").title(),
                "document_type": package.manifest.document_type,
                "certification_status": package.manifest.certification_status.value,
                "supported_output": "DOCX",
            })
        return rows

    def describe_template(self, key: str) -> dict[str, Any]:
        package, context, registration, _ = self._resolve_once(key)
        capabilities = sorted(item.value for item in package.manifest.capabilities)
        return {
            **context.model_dump(mode="json"),
            "required_inputs": registration.required_inputs,
            "optional_inputs": registration.optional_inputs,
            "dynamic_capabilities": capabilities,
            "retrieval_compatibility": [mode.value for mode in RetrievalMode],
            "constrained_fields": context.supported_destinations,
            "repeatable_structures": [item for item in capabilities if item.startswith("CLONE_")],
            "manual_only_elements": [item for item in capabilities if item == "MANUAL_DIAGRAM_ONLY"],
            "immutable_sections": registration.immutable_sections,
        }

    def validate_input(self, key: str, input_path: Path) -> dict[str, Any]:
        _, context, registration, _ = self._resolve_once(key)
        facts, input_hash = load_project_facts(input_path)
        calculations = self.calculator.calculate(facts.power)
        missing = [name for name in registration.required_inputs if getattr(facts, name, None) in (None, (), {})]
        if missing:
            raise Phase2DError("MISSING_REQUIRED_PROJECT_FACT", ", ".join(missing))
        if registration.preflight_validator is not None:
            registration.preflight_validator(facts)
        return {
            "status": "VALID", "template_key": context.template_key,
            "template_version": context.template_version, "input_sha256": input_hash,
            "calculation_count": len(calculations.evidence) if calculations else 0,
        }

    def generate(self, request: GenerationRequest) -> dict[str, Any]:
        started = datetime.now(timezone.utc)
        package, context, registration, resolved = self._resolve_once(str(request.template_key))
        if str(request.template_key) != context.template_key:
            raise Phase2DError("TEMPLATE_IDENTITY_MISMATCH", "request/catalog template key mismatch")
        requested_output, output_root = self._approved_document_path(request.output_path)
        manifest_path = self._approved_manifest_path(request.manifest_path, request.run_id)
        if requested_output.exists() or manifest_path.exists():
            raise Phase2DError("OUTPUT_COLLISION", "output or manifest already exists")
        facts, input_hash = load_project_facts(request.input_path)
        calculations = self.calculator.calculate(facts.power)
        if registration.preflight_validator is not None:
            registration.preflight_validator(facts)
        retrieval = self._retrieve(request.retrieval_mode, context, facts)
        fixed_request = registration.mapper(request, facts, calculations, retrieval)
        provider = self._provider_for(package, request)
        counted_provider = _CountingProvider(provider) if provider is not None else None
        composer = _CountingPromptComposer()
        resolver = _StaticResolver(resolved)
        generation = FixedTemplateGenerationService(
            resolver=resolver, provider=counted_provider, composer=composer,
        ).generate(fixed_request)
        if generation.status is not GenerationStatus.VALIDATED_SLOT_VALUES:
            reasons = [f"{item.slot_id}: {item.message}" for item in generation.validation_failures]
            message = "; ".join(reasons) or generation.status.value
            if "below acceptable minimum" in message or "below slot minimum" in message:
                raise Phase2DError("GENERATED_CONTENT_UNDERLENGTH", message)
            raise Phase2DError("UNGROUNDED_PROJECT_CLAIM", message)
        self._validate_grounding(
            generation.mapped_deterministic_fields + generation.mapped_llm_slots,
            calculations,
        )
        publishing = FixedTemplatePublishingService(output_root=output_root, resolver=resolver).publish(
            generation, output_path=requested_output,
        )
        if publishing.status.value != "SUCCESS" or not publishing.output_created:
            reason = "; ".join(item.reason for item in publishing.failures) or publishing.status.value
            raise Phase2DError("CERTIFIED_PUBLICATION_FAILED", reason)
        assert publishing.output_path is not None and publishing.output_sha256 is not None
        manifest = {
            "schema_version": "1.0", "status": "SUCCESS",
            "request_id": str(request.request_id), "run_id": str(request.run_id),
            "proposal_id": str(request.proposal_id), "safe_trace_id": str(request.run_id)[:12],
            "input_sha256": input_hash,
            "template_key": context.template_key, "template_version": context.template_version,
            "source_template_sha256": context.source_template_sha256,
            "identity_propagation": {
                "request": str(request.template_key), "resolved": context.template_key,
                "prompt": composer.template_identities, "generated_envelope": str(generation.template_id),
                "mapping": str(generation.template_id), "binding_plan": str(publishing.template_id),
                "validator": str(publishing.template_id), "manifest": context.template_key,
            },
            "provider": counted_provider.provider_name if counted_provider else "NOT_REQUIRED",
            "model": counted_provider.model_name if counted_provider else None,
            "provider_calls": counted_provider.calls if counted_provider else 0,
            "provider_attempts_by_slot": counted_provider.slot_calls if counted_provider else {},
            "provider_metrics": (
                _safe_provider_metrics(counted_provider.generation_metrics)
                if counted_provider else []
            ),
            "prompt_composer_calls": composer.calls,
            "retrieval_mode": request.retrieval_mode.value,
            "retrieved_reference_ids": retrieval.reference_ids,
            "populated_destinations": publishing.populated_slot_ids,
            "skipped_optional_destinations": generation.excluded_slots,
            "deterministic_calculations": (
                [item.model_dump(mode="json") for item in calculations.evidence] if calculations else []
            ),
            "validation": {
                "structural_passed": bool(publishing.structural_validation and publishing.structural_validation.passed),
                "final_completeness": "PASS",
                "source_immutable": publishing.source_immutable,
                "visual_status": publishing.visual_validation_status.value,
            },
            "routing": {
                "mapper": registration.mapper_capability_key,
                "binder": "FixedTemplateBinding(certified replacement-only)",
                "legacy_generic_publisher_used": False,
            },
            "output_path": str(publishing.output_path), "output_sha256": publishing.output_sha256,
            "started_at": started.isoformat(), "completed_at": datetime.now(timezone.utc).isoformat(),
            "duration_ms": int((datetime.now(timezone.utc) - started).total_seconds() * 1000),
            "warnings": list(publishing.unresolved_capacity_warnings),
            "sensitive_payloads_recorded": False,
        }
        try:
            _atomic_json(manifest_path, manifest)
        except Exception as error:
            publishing.output_path.unlink(missing_ok=True)
            raise Phase2DError("MANIFEST_WRITE_FAILED", "manifest write failed; DOCX removed") from error
        return {"manifest_path": str(manifest_path), **manifest}

    def _approved_document_path(self, requested: Path) -> tuple[Path, Path]:
        destination = requested.resolve() if requested.is_absolute() else (self.root / requested).resolve()
        roots = (
            (self.root / "output" / "deliverables").resolve(),
            (self.root / "output" / "phase2d").resolve(),
            (self.root / "output" / "demo").resolve(),
        )
        root = next((candidate for candidate in roots if destination.is_relative_to(candidate)), None)
        if root is None or destination.suffix.lower() != ".docx":
            raise Phase2DError("INVALID_OUTPUT_PATH", "DOCX path escapes approved Phase 2D output roots")
        return destination, root

    def _approved_manifest_path(self, requested: Path | None, run_id: UUID) -> Path:
        audit_root = (self.root / "output" / "audit" / "phase2d").resolve()
        acceptance_root = (self.root / "output" / "phase2d").resolve()
        demo_root = (self.root / "output" / "demo").resolve()
        if requested is None:
            destination = audit_root / f"phase2d_{run_id}_manifest.json"
        elif requested.is_absolute():
            destination = requested.resolve()
        elif len(requested.parts) == 1:
            destination = (audit_root / requested).resolve()
        else:
            destination = (self.root / requested).resolve()
        if (
            not any(destination.is_relative_to(root) for root in (audit_root, acceptance_root, demo_root))
            or destination.suffix.lower() != ".json"
        ):
            raise Phase2DError("INVALID_OUTPUT_PATH", "manifest path escapes approved Phase 2D audit roots")
        return destination

    def validate_output(self, key: str, document: Path, manifest_path: Path) -> dict[str, Any]:
        _, context, registration, _ = self._resolve_once(key)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("template_key") != context.template_key:
            raise Phase2DError("TEMPLATE_IDENTITY_MISMATCH", "manifest template mismatch")
        if manifest.get("source_template_sha256") != context.source_template_sha256:
            raise Phase2DError("TEMPLATE_IDENTITY_MISMATCH", "manifest source hash mismatch")
        if file_sha256(document) != manifest.get("output_sha256"):
            raise Phase2DError("INVALID_OUTPUT", "output hash mismatch")
        try:
            with ZipFile(document) as package:
                if package.testzip() is not None or "word/document.xml" not in package.namelist():
                    raise Phase2DError("INVALID_OUTPUT", "DOCX package validation failed")
        except BadZipFile as error:
            raise Phase2DError("INVALID_OUTPUT", "invalid DOCX package") from error
        if registration.output_heading_validator is not None:
            registration.output_heading_validator(context.source_template_path, document)
        return {"status": "VALID", "template_key": context.template_key, "output_sha256": file_sha256(document)}

    def _resolve_once(self, key: str) -> tuple[CertifiedTemplatePackage, ResolvedTemplateContext, TemplateRuntimeRegistration, ResolvedTemplate]:
        registration = REGISTRATIONS.get(str(TemplateKey(key)))
        if registration is None:
            raise Phase2DError("UNSUPPORTED_TEMPLATE", "no Phase 2D runtime registration")
        package = self.catalog.resolve(TemplateSelection.create(key), repository_root=self.root)
        manifest_payload = json.dumps({
            "key": str(package.manifest.template_key), "version": str(package.manifest.template_version),
            "source": package.manifest.source_sha256,
            "artifacts": sorted((item.artifact_id, item.sha256) for item in package.manifest.artifacts),
        }, sort_keys=True).encode()
        source_path = (self.root / Path(*package.manifest.source_path.parts)).resolve()
        context = ResolvedTemplateContext(
            template_key=str(package.manifest.template_key),
            template_version=str(package.manifest.template_version),
            template_family=registration.template_family,
            document_type=package.manifest.document_type,
            source_template_path=source_path,
            source_template_sha256=package.manifest.source_sha256,
            manifest_path=f"catalog://{package.manifest.template_key}/{package.manifest.template_version}",
            manifest_sha256=sha256(manifest_payload).hexdigest().upper(),
            package_policy_key=registration.package_policy_key,
            mapper_capability_key=registration.mapper_capability_key,
            binder_capability=registration.binder_capability,
            supported_destinations=(
                registration.supported_destinations
                if registration.supported_destinations is not None
                else tuple(slot.slot_id for slot in package.slot_registry.slots)
            ),
            input_requirements_provider=f"registration:{registration.template_key}",
        )
        resolved = ResolvedTemplate(
            descriptor=package.descriptor, slot_registry=package.slot_registry,
            source_path=source_path, capabilities=package.manifest.capabilities,
        )
        return package, context, registration, resolved

    def _retrieve(self, mode: RetrievalMode, context: ResolvedTemplateContext, facts: ProjectFacts) -> RetrievedGuidance:
        if mode is RetrievalMode.USER_FACTS_ONLY:
            return RetrievedGuidance()
        if self.retriever is None:
            raise Phase2DError("RETRIEVAL_UNAVAILABLE", "REFERENCE_GUIDANCE requires configured filtered Qdrant retrieval")
        guidance = self.retriever.retrieve(context, facts)
        if not isinstance(guidance, RetrievedGuidance):
            raise Phase2DError("RETRIEVAL_SCOPE_VIOLATION", "retriever returned an invalid contract")
        return guidance

    def _provider_for(self, package: CertifiedTemplatePackage, request: GenerationRequest) -> ProposalLLMProvider | None:
        llm_required = any(slot.value_owner.value == "LLM_WORDING" for slot in package.slot_registry.slots)
        if not llm_required:
            return None
        if self.provider is not None:
            return self.provider
        if request.provider == "gemini":
            try:
                return ProposalGeminiAdapter(model=request.model)
            except Exception as error:
                raise Phase2DError("PROVIDER_UNAVAILABLE", str(error)) from error
        if request.provider != "ollama":
            raise Phase2DError("PROVIDER_UNAVAILABLE", "configured provider is unsupported")
        if not request.model:
            raise Phase2DError("PROVIDER_MODEL_NOT_ALLOWED", "an explicit allowed model is required")
        allowlist = {
            item.strip() for item in os.getenv(
                "BDIL_ALLOWED_OLLAMA_MODELS", "qwen2.5:3b,qwen3:8b,gemma3:4b"
            ).split(",")
            if item.strip()
        }
        if request.model not in allowlist:
            raise Phase2DError("PROVIDER_MODEL_NOT_ALLOWED", "model is not in the trusted allowlist")
        return ProposalOllamaAdapter(model=request.model)

    @staticmethod
    def _validate_grounding(values: tuple[Any, ...], calculations: ValidatedCalculations | None) -> None:
        forbidden_claims = re.compile(r"\b(?:compliant|certified|qualified)\b", re.IGNORECASE)
        for item in values:
            if forbidden_claims.search(item.value):
                raise Phase2DError("UNGROUNDED_PROJECT_CLAIM", "unproven compliance language")
        if calculations is not None:
            power = next((item.value for item in values if item.slot_id == "total_power_consumption"), None)
            required = (f"{calculations.total_peak_w} W", f"{calculations.total_average_w} W")
            if power is None or any(value not in power for value in required):
                raise Phase2DError("UNGROUNDED_PROJECT_CLAIM", "provider altered or omitted application-owned totals")


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(prefix=f".{path.stem}-", suffix=".json", dir=path.parent, delete=False)
    temporary = Path(handle.name)
    handle.close()
    try:
        temporary.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _safe_provider_metrics(
    metrics: tuple[Mapping[str, Any], ...],
) -> list[dict[str, Any]]:
    """Keep timing/count evidence while excluding generated or prompt payloads."""

    allowed = {
        "slot_id", "provider", "model", "request_duration_seconds",
        "prompt_token_count", "candidate_token_count", "total_token_count",
        "finish_reason", "word_count", "paragraph_count",
        "prompt_eval_count", "eval_count", "total_duration", "done_reason",
        "load_duration", "prompt_eval_duration", "eval_duration",
    }
    return [
        {key: value for key, value in item.items() if key in allowed}
        for item in metrics
    ]


__all__ = [
    "CalculationEvidence", "GenerationRequest", "Phase2DError", "PowerBudgetCalculator",
    "PowerFacts", "PowerInterpretation", "ProjectFacts", "ProposalGenerationOrchestrator",
    "ResolvedTemplateContext", "RetrievalMode", "StandardReference", "ValidatedCalculations",
    "load_project_facts", "load_project_input",
]
