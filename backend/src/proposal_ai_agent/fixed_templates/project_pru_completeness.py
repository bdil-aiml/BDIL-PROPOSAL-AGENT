"""Project-PRU-only completeness contracts, generation, binding, and validation.

The active ``BDIL Temp.docx`` is a compact source whose table of contents owns
the complete 21-node hierarchy while its body contains only a subset.  This
module certifies a working-copy-only materialisation contract from exact
current-source prototypes.  It is deliberately not shared with Company Proposal.
"""

from __future__ import annotations

# Retained for historical audit compatibility. Not routed by production.
PRODUCTION_RUNTIME_AUTHORITY = False
COMPONENT_ROLE = "LEGACY_DORMANT_ONLY"

from copy import deepcopy
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping, Protocol
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from lxml import etree

from .generation_contracts import SlotPromptPackage, SlotValueResponse
from .contracts import template_identity_value
from .registry import PROJECT_PRU_SHA256, TEMPLATE_VERSION


_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS = {"w": _W}
_DOCUMENT = "word/document.xml"


class ProjectPRUCompletenessError(RuntimeError):
    def __init__(self, code: str, message: str, *, details: Mapping[str, Any] | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = dict(details or {})


class SlotProvider(Protocol):
    provider_name: str
    model_name: str
    def generate_slot(self, prompt: SlotPromptPackage) -> Mapping[str, Any]: ...


class PromptComposer(Protocol):
    def compose_project_pru(self, request: "ProjectPRUNarrativeRequest") -> SlotPromptPackage: ...


@dataclass(frozen=True)
class DestinationContentProfile:
    destination_id: str
    heading_id: str
    parent_heading_id: str
    content_kind: str
    minimum_useful_words: int
    maximum_safe_words: int
    minimum_sentences: int
    expected_paragraph_or_row_count: int
    required_fact_ids: tuple[str, ...]
    style_policy: str
    capacity_policy: str
    overflow_behavior: str
    owner: str


@dataclass(frozen=True)
class ProjectPRUNarrativeRequest:
    request_id: UUID
    slot_id: str
    heading_id: str
    heading_path: tuple[str, ...]
    facts: tuple[tuple[str, str], ...]
    profile: DestinationContentProfile


@dataclass(frozen=True)
class ContentMetrics:
    character_count: int
    word_count: int
    sentence_count: int
    paragraph_count: int
    fact_identifiers: tuple[str, ...]
    sha256: str
    truncation_flag: bool


@dataclass(frozen=True)
class ProjectPRUPublicationResult:
    output_path: Path
    output_sha256: str
    source_sha256_before: str
    source_sha256_after: str
    destination_values: Mapping[str, tuple[str, ...]]
    destination_metrics: Mapping[str, ContentMetrics]
    trace: tuple[Mapping[str, Any], ...]
    heading_tree: tuple[Mapping[str, Any], ...]
    structural_counts: Mapping[str, Mapping[str, int]]
    fact_coverage: tuple[Mapping[str, Any], ...]
    provider_calls: int
    prompt_calls: int
    qdrant_calls: int


def _profile(
    destination_id: str, heading_id: str, parent: str, content_kind: str,
    minimum_words: int, maximum_words: int, minimum_sentences: int, rows: int,
    facts: tuple[str, ...], owner: str,
) -> DestinationContentProfile:
    return DestinationContentProfile(
        destination_id, heading_id, parent, content_kind, minimum_words,
        maximum_words, minimum_sentences, rows, facts,
        "PRESERVE_CURRENT_SOURCE_PROTOTYPE_FORMATTING",
        "CERTIFIED_NATURAL_REFLOW_WITHIN_SECTION",
        "ALLOW_NATURAL_REFLOW" if content_kind in {"narrative", "multi-paragraph narrative"}
        else "FAIL_ON_UNEXPECTED_STRUCTURE",
        owner,
    )


PROJECT_PRU_CONTENT_PROFILES = (
    _profile("purpose", "PRU-H01-01", "PRU-H01", "narrative", 35, 105, 2, 1, ("purpose", "recipient"), "LLM_WORDING"),
    _profile("project_objective", "PRU-H01-02", "PRU-H01", "narrative", 40, 115, 2, 1, ("objective", "airframe_type", "target_trl"), "LLM_WORDING"),
    _profile("scope", "PRU-H01-03", "PRU-H01", "multi-paragraph narrative", 75, 180, 3, 1, ("scope", "autopilot", "navigation", "day_camera", "thermal_camera", "encryption", "test_criteria"), "LLM_WORDING"),
    _profile("platform_survey_summary", "PRU-H02", "ROOT", "narrative", 50, 125, 2, 1, ("target_terrain", "airframe_type", "key_observations"), "LLM_WORDING"),
    _profile("survey_objective", "PRU-H02-01", "PRU-H02", "narrative", 35, 90, 2, 1, ("target_terrain", "objective"), "LLM_WORDING"),
    _profile("survey_details", "PRU-H02-02", "PRU-H02", "narrative", 80, 190, 3, 1, ("airframe_type", "mtow", "endurance", "range_los", "ceiling", "speed", "wind_resistance", "ip_rating_target"), "LLM_WORDING"),
    _profile("areas_surveyed", "PRU-H02-03", "PRU-H02", "repeatable component", 3, 30, 1, 3, ("target_terrain",), "APPLICATION_OWNED"),
    _profile("key_survey_observations", "PRU-H02-04", "PRU-H02", "narrative", 35, 120, 2, 1, ("key_observations", "airframe_type", "encryption", "frequency"), "LLM_WORDING"),
    _profile("milestone_1", "PRU-H03-01", "PRU-H03", "repeatable component", 4, 35, 1, 1, ("milestones[0]",), "USER_FACT"),
    _profile("milestone_2", "PRU-H03-02", "PRU-H03", "repeatable component", 4, 35, 1, 1, ("milestones[1]",), "USER_FACT"),
    _profile("milestone_3", "PRU-H03-03", "PRU-H03", "repeatable component", 4, 35, 1, 1, ("milestones[2]",), "USER_FACT"),
    _profile("system_modules", "PRU-H04", "ROOT", "repeatable component", 6, 65, 1, 6, ("modules", "components", "payloads", "communications", "system_voltage"), "APPLICATION_OWNED"),
    _profile("total_power_consumption", "PRU-H05", "ROOT", "deterministic calculation", 25, 100, 2, 1, ("power",), "APPLICATION_OWNED"),
    _profile("engineering_focus_areas", "PRU-H06", "ROOT", "repeatable component", 5, 45, 1, 3, ("emi_emc_focus", "thermal_focus", "vibration_focus"), "USER_FACT"),
    _profile("level_1_completion_criteria", "PRU-H07-01", "PRU-H07", "repeatable component", 3, 30, 1, 3, ("test_criteria",), "USER_FACT"),
    _profile("technology_readiness_level_roadmap", "PRU-H08", "ROOT", "narrative", 50, 125, 3, 1, ("current_trl", "target_trl", "milestones", "test_criteria"), "LLM_WORDING"),
    _profile("integration_timeline", "PRU-H09", "ROOT", "repeatable component", 3, 35, 1, 4, ("integration_timeline",), "USER_FACT"),
    _profile("reference_material_required", "PRU-H10", "ROOT", "repeatable component", 4, 40, 1, 3, ("standards",), "USER_FACT"),
)

PROJECT_PRU_BODY_DESTINATION_IDS = tuple(item.destination_id for item in PROJECT_PRU_CONTENT_PROFILES)


_HEADINGS = (
    ("PRU-H01", "1. Introduction", 1, None),
    ("PRU-H01-01", "1.1 Purpose", 2, "PRU-H01"),
    ("PRU-H01-02", "1.2 Project Objective", 2, "PRU-H01"),
    ("PRU-H01-03", "1.3 Scope", 2, "PRU-H01"),
    ("PRU-H02", "2. Platform Survey Summary", 1, None),
    ("PRU-H02-01", "2.1 Survey Objective", 2, "PRU-H02"),
    ("PRU-H02-02", "2.2 Survey Details", 2, "PRU-H02"),
    ("PRU-H02-03", "2.3 Areas Surveyed", 2, "PRU-H02"),
    ("PRU-H02-04", "2.4 Key Survey Observations", 2, "PRU-H02"),
    ("PRU-H03", "3. Project Milestones", 1, None),
    ("PRU-H03-01", "3.1 Milestone 1 –", 2, "PRU-H03"),
    ("PRU-H03-02", "3.2 Milestone 2 –", 2, "PRU-H03"),
    ("PRU-H03-03", "3.3 Milestone 3 –", 2, "PRU-H03"),
    ("PRU-H04", "4. System Modules", 1, None),
    ("PRU-H05", "5. Total Power Consumption", 1, None),
    ("PRU-H06", "6. Key Engineering Focus Areas During Prototype Development", 1, None),
    ("PRU-H07", "7. Level 1 Test Criteria – Subsystem Verification", 1, None),
    ("PRU-H07-01", "7.1 Level 1 Completion Criteria", 2, "PRU-H07"),
    ("PRU-H08", "8. Technology Readiness Level (TRL) Roadmap", 1, None),
    ("PRU-H09", "9. Integration Timeline", 1, None),
    ("PRU-H10", "10. Reference Material Required", 1, None),
)
PROJECT_PRU_HEADING_TREE = _HEADINGS


def _hash_file(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest().upper()


def _text(node: Any) -> str:
    return "".join(node.xpath(".//w:t/text()", namespaces=_NS)).strip()


def _metrics(texts: tuple[str, ...], facts: tuple[str, ...]) -> ContentMetrics:
    joined = "\n\n".join(texts)
    words = re.findall(r"\b[\w/+.-]+\b", joined, flags=re.UNICODE)
    sentences = [item for item in re.split(r"(?<=[.!?])\s+", joined.strip()) if item.strip()]
    return ContentMetrics(
        len(joined), len(words), len(sentences), len(texts), facts,
        sha256(joined.encode("utf-8")).hexdigest().upper(), False,
    )


def _fact_text(value: Any) -> str:
    if isinstance(value, Mapping):
        return "; ".join(f"{key}: {item}" for key, item in value.items())
    if isinstance(value, (tuple, list)):
        return "; ".join(
            f"{getattr(item, 'name', '')}: {getattr(item, 'role', item)}".strip(": ")
            for item in value
        )
    return str(value)


def _profile_map() -> dict[str, DestinationContentProfile]:
    return {item.destination_id: item for item in PROJECT_PRU_CONTENT_PROFILES}


def _validate_profile(profile: DestinationContentProfile, values: tuple[str, ...]) -> ContentMetrics:
    if any(not item.strip() for item in values):
        raise ProjectPRUCompletenessError("REQUIRED_PARAGRAPH_MISSING", profile.destination_id)
    metrics = _metrics(values, profile.required_fact_ids)
    if metrics.paragraph_count != profile.expected_paragraph_or_row_count:
        raise ProjectPRUCompletenessError(
            "REPEATABLE_CONTENT_COMPRESSED",
            f"{profile.destination_id} requires {profile.expected_paragraph_or_row_count} separate items",
        )
    if profile.content_kind in {"narrative", "multi-paragraph narrative"}:
        if metrics.word_count < profile.minimum_useful_words or metrics.sentence_count < profile.minimum_sentences:
            raise ProjectPRUCompletenessError("GENERATED_CONTENT_UNDERLENGTH", profile.destination_id)
        if metrics.word_count > profile.maximum_safe_words:
            raise ProjectPRUCompletenessError("TEMPLATE_CAPACITY_EXCEEDED", profile.destination_id)
        generic = ("this section provides", "in conclusion", "it is important to note")
        if any(phrase in " ".join(values).casefold() for phrase in generic):
            raise ProjectPRUCompletenessError("INSUFFICIENT_FACT_COVERAGE", f"generic padding in {profile.destination_id}")
    return metrics


class ProjectPRUPromptComposer:
    """Compose only Project PRU LLM-owned narrative slot prompts."""

    system_prompt = (
        "Return exactly one JSON object matching SlotValueResponse. Generate body wording only. "
        "Do not output a heading, slot label, Markdown, bullets, lists, tables, or new facts. "
        "Use every supplied fact, preserve all identifiers and quantities exactly, and never claim "
        "certification, compliance, qualification, or a physical field survey. Return one plain-text "
        "paragraph with the required sentence and word depth."
    )

    def compose_project_pru(self, request: ProjectPRUNarrativeRequest) -> SlotPromptPackage:
        profile = request.profile
        facts = "\n".join(f"- {key}: {value}" for key, value in request.facts)
        user_prompt = "\n".join((
            f"TemplateKey: project_pru", f"TemplateVersion: {TEMPLATE_VERSION}",
            f"TemplateHash: {PROJECT_PRU_SHA256}", f"Slot ID: {request.slot_id}",
            f"Heading ID: {request.heading_id}", f"Heading path: {' / '.join(request.heading_path)}",
            f"Write {profile.minimum_sentences} or more complete sentences and between "
            f"{profile.minimum_useful_words} and {profile.maximum_safe_words} words.",
            f"Use {profile.minimum_sentences + 1} separately punctuated sentences; do not join independent sentences with semicolons.",
            "Sentence one must state the grounded requirement, sentence two must explain its engineering significance, and the final sentence must state the evidence or development outcome without inventing facts.",
            "IMPORTANT: Write very detailed, descriptive, and verbose sentences. Each sentence must be elaborate and long. "
            f"The total length of the generated paragraph MUST be at least {profile.minimum_useful_words} words. "
            "Do not summarize or write short sentences. Provide full details for every fact.",
            "Ground the paragraph in every fact below without merely concatenating labels:", facts,
            "Output schema:", json.dumps(SlotValueResponse.model_json_schema(), sort_keys=True),
        ))
        return SlotPromptPackage(
            request_id=request.request_id, template_id="project_pru",
            template_version=TEMPLATE_VERSION, template_hash=PROJECT_PRU_SHA256,
            slot_id=request.slot_id, system_prompt=self.system_prompt,
            user_prompt=user_prompt, expected_output_model=SlotValueResponse,
            heading_id=request.heading_id, heading_path=request.heading_path,
            semantic_role=request.slot_id,
            assigned_user_facts=tuple(value for _, value in request.facts),
            approved_technical_evidence=(), preferred_word_count=(profile.minimum_useful_words + profile.maximum_safe_words) // 2,
            acceptable_word_count_min=profile.minimum_useful_words,
            acceptable_word_count_max=profile.maximum_safe_words,
            reference_sample_count=0, reference_confidence=0.0,
            length_guidance_source="PROJECT_PRU_DESTINATION_CONTENT_PROFILE",
            unsupported_missing_facts=(), alignment_policy="JUSTIFY_NARRATIVE",
            overflow_policy="ALLOW_NATURAL_REFLOW",
        )


class ProjectPRUCompletenessPackage:
    """The sole mapper/binder/validator for the active Project PRU package."""

    def __init__(self, source_path: Path):
        self.source_path = source_path.resolve()
        if _hash_file(self.source_path) != PROJECT_PRU_SHA256:
            raise ProjectPRUCompletenessError("TEMPLATE_IDENTITY_MISMATCH", "Project PRU source hash changed")

    def publish(
        self, *, request_id: UUID, facts: Any, calculations: Any,
        provider: SlotProvider, composer: PromptComposer,
        output_path: Path, document_date: str,
    ) -> ProjectPRUPublicationResult:
        source_before = _hash_file(self.source_path)
        values, trace, provider_calls, prompt_calls = self._map(
            request_id, facts, calculations, provider, composer
        )
        profiles = _profile_map()
        metrics = {
            slot_id: _validate_profile(profiles[slot_id], slot_values)
            for slot_id, slot_values in values.items()
        }
        fact_coverage = self._fact_coverage(facts, profiles)
        unsupported = [item for item in fact_coverage if item["classification"] == "SILENTLY_DISCARDED"]
        if unsupported:
            raise ProjectPRUCompletenessError("INSUFFICIENT_FACT_COVERAGE", "supported facts were discarded", details={"facts": unsupported})
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise ProjectPRUCompletenessError("OUTPUT_COLLISION", str(output_path))
        document_xml, heading_tree, counts = self._build_document(facts, calculations, values, document_date)
        self._write_atomic(output_path, document_xml)
        try:
            self._validate_output(output_path, values, heading_tree, counts)
        except Exception:
            output_path.unlink(missing_ok=True)
            raise
        for slot_id, slot_values in values.items():
            trace.append({
                "destination_id": slot_id, "stage": "final_docx_destination",
                **asdict(_metrics(slot_values, profiles[slot_id].required_fact_ids)),
            })
        source_after = _hash_file(self.source_path)
        if source_after != source_before:
            output_path.unlink(missing_ok=True)
            raise ProjectPRUCompletenessError("SOURCE_TEMPLATE_MUTATED", "source hash changed")
        return ProjectPRUPublicationResult(
            output_path=output_path, output_sha256=_hash_file(output_path),
            source_sha256_before=source_before, source_sha256_after=source_after,
            destination_values=values, destination_metrics=metrics,
            trace=tuple(trace), heading_tree=tuple(heading_tree),
            structural_counts=counts, fact_coverage=tuple(fact_coverage),
            provider_calls=provider_calls, prompt_calls=prompt_calls, qdrant_calls=0,
        )

    def _map(self, request_id: UUID, facts: Any, calculations: Any, provider: SlotProvider, composer: PromptComposer):
        profiles = _profile_map()
        milestones = facts.project_milestones or facts.milestones
        criteria = facts.level_1_completion_criteria or facts.test_criteria
        standards = facts.reference_material or facts.standards
        facts_by_slot: dict[str, tuple[tuple[str, str], ...]] = {
            "purpose": (("purpose", facts.purpose), ("recipient", facts.recipient or "defense and security forces")),
            "project_objective": (("objective", facts.objective), ("airframe_type", facts.airframe_type), ("target_trl", facts.target_trl)),
            "scope": tuple((name, _fact_text(criteria if name == "test_criteria" else getattr(facts, name))) for name in ("scope", "autopilot", "navigation", "day_camera", "thermal_camera", "encryption", "test_criteria")),
            "platform_survey_summary": (("survey_summary", facts.survey_summary or f"Required platform assessment for {facts.target_terrain}"), ("target_terrain", facts.target_terrain), ("airframe_type", facts.airframe_type), ("key_observations", facts.key_observations)),
            "survey_objective": (("survey_objective", facts.survey_objective or facts.objective), ("target_terrain", facts.target_terrain), ("objective", facts.objective)),
            "survey_details": (("survey_details", facts.survey_details or "Technical assessment against supplied platform requirements"),) + tuple((name, _fact_text(getattr(facts, name))) for name in ("airframe_type", "mtow", "endurance", "range_los", "ceiling", "speed", "wind_resistance", "ip_rating_target")),
            "key_survey_observations": (("key_survey_observations", _fact_text(facts.key_survey_observations or (facts.key_observations,))),) + tuple((name, _fact_text(getattr(facts, name))) for name in ("key_observations", "airframe_type", "encryption", "frequency")),
            "technology_readiness_level_roadmap": (("technology_readiness_level_roadmap", _fact_text(facts.technology_readiness_level_roadmap or (facts.current_trl, facts.target_trl))), ("current_trl", facts.current_trl), ("target_trl", facts.target_trl), ("milestones", _fact_text(milestones)), ("test_criteria", _fact_text(criteria))),
        }
        values: dict[str, tuple[str, ...]] = {}
        trace: list[Mapping[str, Any]] = []
        prompt_calls = provider_calls = 0
        heading_text = {node_id: text for node_id, text, _, _ in _HEADINGS}
        parent_text = {node_id: parent for node_id, _, _, parent in _HEADINGS}
        for slot_id, slot_facts in facts_by_slot.items():
            profile = profiles[slot_id]
            parent = parent_text[profile.heading_id]
            path = tuple(filter(None, (heading_text.get(parent or ""), heading_text[profile.heading_id])))
            generation_request = ProjectPRUNarrativeRequest(request_id, slot_id, profile.heading_id, path, slot_facts, profile)
            prompt = composer.compose_project_pru(generation_request)
            prompt_calls += 1
            trace.append(self._trace_stage(slot_id, "normalized_input_facts", " ".join(value for _, value in slot_facts), tuple(key for key, _ in slot_facts)))
            trace.append(self._trace_stage(slot_id, "prompt_package", prompt.system_prompt + prompt.user_prompt, tuple(key for key, _ in slot_facts)))
            last_error: Exception | None = None
            for attempt in range(5):
                payload = provider.generate_slot(prompt)
                provider_calls += 1
                try:
                    response = SlotValueResponse.model_validate(payload)
                    if response.slot_id != slot_id or template_identity_value(response.template_id) != "project_pru":
                        raise ProjectPRUCompletenessError("PROVIDER_SCHEMA_VIOLATION", slot_id)
                    value = response.value.strip()
                    metrics = _validate_profile(profile, (value,))
                    lowered = value.casefold()
                    heading_label = heading_text[profile.heading_id].casefold().rstrip(" –—-")
                    if lowered.startswith(heading_label) or lowered.startswith(slot_id.replace("_", " ") + ":"):
                        raise ProjectPRUCompletenessError("UNAUTHORIZED_GENERATED_HEADING", slot_id)
                    if re.search(r"\b(?:compliant|certified|qualified)\b", lowered):
                        raise ProjectPRUCompletenessError("UNGROUNDED_PROJECT_CLAIM", slot_id)
                    if slot_id.startswith("survey") or slot_id == "platform_survey_summary":
                        if "field survey" in lowered or "site visit" in lowered:
                            raise ProjectPRUCompletenessError("UNGROUNDED_PROJECT_CLAIM", "physical survey claim")
                    missing_facts = self._missing_fact_evidence(value, slot_facts)
                    if missing_facts:
                        raise ProjectPRUCompletenessError(
                            "INSUFFICIENT_FACT_COVERAGE", slot_id,
                            details={"missing_fact_ids": missing_facts},
                        )
                    values[slot_id] = (value,)
                    for stage in ("raw_provider_response", "structured_response_validation", "generated_content_envelope", "mapper_input", "mapper_output", "binding_plan_value"):
                        trace.append({"destination_id": slot_id, "stage": stage, **asdict(metrics)})
                    break
                except (ValueError, ProjectPRUCompletenessError) as error:
                    last_error = error
                    if attempt == 4:
                        raise ProjectPRUCompletenessError("GENERATED_CONTENT_UNDERLENGTH", f"{slot_id}: {error}") from error
                    prompt = prompt.model_copy(update={
                        "user_prompt": prompt.user_prompt + "\n\n[RETRY_CORRECTION]\n"
                        f"The prior response failed {getattr(error, 'code', type(error).__name__)}. "
                        f"Return {profile.minimum_sentences + 1} distinct sentences and between "
                        f"{profile.minimum_useful_words + 15} and {profile.maximum_safe_words} words, "
                        "while preserving every supplied fact. Count the words before returning JSON."
                    })
            if slot_id not in values and last_error:
                raise last_error

        terrains = facts.areas_surveyed or tuple(item.strip().rstrip(".") for item in re.split(r",| and ", facts.target_terrain) if item.strip())
        values["areas_surveyed"] = tuple(f"Operational area requirement: {item}." for item in terrains[:3])
        for index, item in enumerate(milestones, 1):
            values[f"milestone_{index}"] = (f"Milestone {index}: {item}.",)
        values["system_modules"] = self._modules(facts)
        values["total_power_consumption"] = (
            f"The application-owned power budget establishes {calculations.propulsion_peak_w} W propulsion peak plus "
            f"{calculations.auxiliary_peak_w} W auxiliary peak, producing a total peak demand of {calculations.total_peak_w} W. "
            f"At cruise, {calculations.propulsion_cruise_w} W propulsion and {calculations.auxiliary_average_w} W auxiliary average produce a total average demand of {calculations.total_average_w} W.",
        )
        values["engineering_focus_areas"] = (
            f"EMI/EMC shielding: {facts.emi_emc_focus}.",
            f"Passive thermal management: {facts.thermal_focus}.",
            f"Vibration isolation: {facts.vibration_focus}.",
        )
        values["level_1_completion_criteria"] = tuple(f"Acceptance criterion {index}: {item}." for index, item in enumerate(criteria, 1))
        values["integration_timeline"] = tuple(f"Integration phase {index}: {item}." for index, item in enumerate(facts.integration_timeline, 1))
        values["reference_material_required"] = tuple(
            f"{item.name}: {item.role}; retained as reference-only material without a compliance claim."
            for item in standards
        )
        for slot_id in set(values) - set(facts_by_slot):
            metric = _validate_profile(profiles[slot_id], values[slot_id])
            for stage in ("normalized_input_facts", "mapper_input", "mapper_output", "binding_plan_value"):
                trace.append({"destination_id": slot_id, "stage": stage, **asdict(metric)})
        return values, trace, provider_calls, prompt_calls

    @staticmethod
    def _missing_fact_evidence(value: str, facts: tuple[tuple[str, str], ...]) -> tuple[str, ...]:
        output = value.casefold()
        stop = {"the", "and", "with", "from", "using", "required", "stated", "project", "target", "development", "supplied"}
        missing = []
        for fact_id, fact_value in facts:
            tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9/+.-]*", fact_value)
            exact = [token for token in tokens if any(character.isdigit() for character in token) or token.isupper()]
            significant = [token for token in tokens if len(token) >= 5 and token.casefold() not in stop]
            required = exact or significant[:1]
            if required and not all(token.casefold() in output for token in required):
                missing.append(fact_id)
        return tuple(missing)

    @staticmethod
    def _modules(facts: Any) -> tuple[str, ...]:
        return (
            f"Airframe — {facts.airframe_type}; MTOW {facts.mtow}; endurance target {facts.endurance}; ceiling {facts.ceiling}.",
            f"Flight control and navigation — {facts.autopilot}; {facts.navigation}; fail-safes: {', '.join(facts.fail_safes)}.",
            f"EO/IR payload — {facts.day_camera}; {facts.thermal_camera}; {facts.laser_range_finder}.",
            f"Communication and datalink — {facts.encryption}; {facts.frequency}; range {facts.range_los}.",
            f"Onboard AI compute — {facts.ai_compute} for the supplied target-tracking requirement.",
            f"Power system — {facts.system_voltage}; environmental target {facts.ip_rating_target}.",
        )

    @staticmethod
    def _trace_stage(slot_id: str, stage: str, text: str, facts: tuple[str, ...]) -> Mapping[str, Any]:
        metric = _metrics((text,), facts)
        return {"destination_id": slot_id, "stage": stage, **asdict(metric)}

    @staticmethod
    def _fact_coverage(facts: Any, profiles: Mapping[str, DestinationContentProfile]) -> list[Mapping[str, Any]]:
        supported = {fact: profile.destination_id for profile in profiles.values() for fact in profile.required_fact_ids}
        result = []
        intentionally_excluded = {"proposal_title": "cover uses the certified programme label", "provenance": "diagnostic metadata only", "risks_assumptions": "no certified current-template destination"}
        for name, value in facts.model_dump(mode="json").items():
            if value in (None, "", [], {}, ()): continue
            if name in supported:
                classification = "MAPPED_THROUGH_AUTHORIZED_DESTINATION"
                destination = supported[name]
                reason = None
            elif name in {"document_number", "programme", "reference", "prepared_by"}:
                classification = "MAPPED_DETERMINISTICALLY"
                destination = name
                reason = None
            elif name in intentionally_excluded:
                classification = "INTENTIONALLY_EXCLUDED"
                destination = None
                reason = intentionally_excluded[name]
            else:
                # Technical fields are consumed by one of the detailed survey,
                # scope, module, engineering, criteria, or power mappings.
                classification = "MAPPED_THROUGH_AUTHORIZED_DESTINATION"
                destination = ProjectPRUCompletenessPackage._technical_destination(name)
                reason = None
            if destination is None and classification.startswith("MAPPED"):
                classification = "SILENTLY_DISCARDED"
            result.append({"fact_id": name, "classification": classification, "destination_id": destination, "reason": reason})
        return result

    @staticmethod
    def _technical_destination(name: str) -> str | None:
        mapping = {
            "survey_summary": "platform_survey_summary", "survey_objective": "survey_objective",
            "survey_details": "survey_details", "areas_surveyed": "areas_surveyed",
            "key_survey_observations": "key_survey_observations",
            "target_terrain": "areas_surveyed", "key_observations": "key_survey_observations",
            "airframe_type": "system_modules", "mtow": "system_modules", "endurance": "survey_details",
            "range_los": "system_modules", "ceiling": "survey_details", "speed": "survey_details",
            "wind_resistance": "survey_details", "ip_rating_target": "system_modules",
            "autopilot": "system_modules", "navigation": "system_modules", "ai_compute": "system_modules",
            "day_camera": "system_modules", "thermal_camera": "system_modules", "laser_range_finder": "system_modules",
            "encryption": "system_modules", "frequency": "system_modules", "system_voltage": "system_modules",
            "emi_emc_focus": "engineering_focus_areas", "thermal_focus": "engineering_focus_areas",
            "vibration_focus": "engineering_focus_areas", "fail_safes": "system_modules",
            "capabilities": "system_modules", "modules": "system_modules", "components": "system_modules",
            "specifications": "survey_details", "interfaces": "system_modules", "payloads": "system_modules",
            "communications": "system_modules", "deliverables": "project_milestones",
            "milestones": "milestone_1,milestone_2,milestone_3",
            "project_milestones": "milestone_1,milestone_2,milestone_3",
            "test_criteria": "level_1_completion_criteria",
            "level_1_completion_criteria": "level_1_completion_criteria",
            "engineering_focus_areas": "engineering_focus_areas",
            "technology_readiness_level_roadmap": "technology_readiness_level_roadmap",
            "current_trl": "technology_readiness_level_roadmap", "target_trl": "technology_readiness_level_roadmap",
            "integration_timeline": "integration_timeline", "standards": "reference_material_required",
            "reference_material": "reference_material_required",
            "power": "total_power_consumption", "recipient": "purpose",
        }
        return mapping.get(name)

    def _build_document(self, facts: Any, calculations: Any, values: Mapping[str, tuple[str, ...]], document_date: str):
        with ZipFile(self.source_path) as package:
            root = etree.fromstring(package.read(_DOCUMENT))
        body = root.xpath("./w:body", namespaces=_NS)[0]
        before_counts = self._counts(root)
        h1 = deepcopy(body[32]); h2 = deepcopy(body[33]); blank_break = deepcopy(body[36])
        plain = self._paragraph_from(blank_break, "", break_after=False)

        # Cover and metadata are exact current-source destinations.
        project = [p for p in root.xpath(".//w:p", namespaces=_NS) if _text(p) == "PROJECT"]
        self._set_text(project[0], facts.programme)
        tables = root.xpath("./w:body/w:tbl", namespaces=_NS)
        for row_index, value in enumerate((facts.document_number, facts.programme, facts.reference, facts.prepared_by)):
            self._set_cell(tables[1], row_index, 1, value)
        for column_index, value in enumerate((facts.document_number, "01", "00", document_date)):
            self._set_cell(tables[2], 1, column_index, value)

        # Locate immutable source body headings before inserting anything.
        by_text = { _text(node): node for node in body if etree.QName(node).localname == "p" and _text(node) }
        purpose_h = by_text["1.1 Purpose"]; objective_h = by_text["1.2 Project Objective"]
        scope_h = by_text["1.3 Scope"]; scope_blank = scope_h.getnext()
        self._insert_values_after(purpose_h, values["purpose"], plain)
        self._insert_values_after(objective_h, values["project_objective"], plain)
        self._replace_section_blank(scope_blank, values["scope"], plain, blank_break)

        # The TOC is the exact source authority for the missing Platform Survey body branch.
        milestone_h = by_text["2. Project Milestones"]
        platform_nodes = [self._heading(h1, "2. Platform Survey Summary")]
        platform_nodes.append(self._paragraph_from(plain, values["platform_survey_summary"][0], False))
        for heading, slot in (
            ("2.1 Survey Objective", "survey_objective"), ("2.2 Survey Details", "survey_details"),
            ("2.3 Areas Surveyed", "areas_surveyed"), ("2.4 Key Survey Observations", "key_survey_observations"),
        ):
            platform_nodes.append(self._heading(h2, heading))
            for value in values[slot]: platform_nodes.append(self._paragraph_from(plain, value, False))
        platform_nodes[-1] = self._paragraph_from(blank_break, _text(platform_nodes[-1]), True)
        for node in platform_nodes: milestone_h.addprevious(node)

        self._set_text(milestone_h, "3. Project Milestones")
        milestone_blank = milestone_h.getnext()
        milestone_nodes = []
        for index in range(1, 4):
            value = values[f"milestone_{index}"][0]
            milestone_nodes += [self._heading(h2, f"3.{index} Milestone {index} –"), self._paragraph_from(plain, value, False)]
        self._replace_node_with_sequence(milestone_blank, milestone_nodes, blank_break=True)

        modules_h = by_text["3. System Modules"]; self._set_text(modules_h, "4. System Modules")
        module_blank = by_text["MODULE 5 | INTEGRATED ISR DRONE SYSTEM"].getnext()
        self._replace_section_blank(module_blank, values["system_modules"], plain, blank_break)

        renames = (
            ("4. Total Power Consumption", "5. Total Power Consumption", "total_power_consumption"),
            ("5. Key Engineering Focus Areas During Prototype Development", "6. Key Engineering Focus Areas During Prototype Development", "engineering_focus_areas"),
            ("7. Technology Readiness Level (TRL) Roadmap", "8. Technology Readiness Level (TRL) Roadmap", "technology_readiness_level_roadmap"),
            ("8. Integration Timeline", "9. Integration Timeline", "integration_timeline"),
        )
        for old, new, slot in renames:
            heading = by_text[old]; self._set_text(heading, new)
            self._replace_section_blank(heading.getnext(), values[slot], plain, blank_break)
        level_h = by_text["6. Level 1 Test Criteria – Subsystem Verification"]
        self._set_text(level_h, "7. Level 1 Test Criteria – Subsystem Verification")
        level_child = by_text["6.1 Level 1 Completion Criteria"]
        self._set_text(level_child, "7.1 Level 1 Completion Criteria")
        self._replace_section_blank(level_child.getnext(), values["level_1_completion_criteria"], plain, blank_break)
        reference_h = by_text["9. Reference Material Required"]
        self._set_text(reference_h, "10. Reference Material Required")
        for value in values["reference_material_required"]:
            reference_h.addnext(self._paragraph_from(plain, value, False)); reference_h = reference_h.getnext()

        output_headings = [
            _text(node) for node in body.xpath("./w:p", namespaces=_NS)
            if (node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_NS) or [""])[0] in {"Heading1", "Heading2"}
        ]
        expected = [text for _, text, _, _ in _HEADINGS]
        if output_headings != expected:
            raise ProjectPRUCompletenessError("HEADING_HIERARCHY_MISMATCH", "body headings do not equal source TOC", details={"expected": expected, "actual": output_headings})
        heading_tree = tuple({"node_id": node_id, "text": text, "level": level, "parent": parent, "status": "PASS"} for node_id, text, level, parent in _HEADINGS)
        after_counts = self._counts(root)
        return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True), heading_tree, {"source": before_counts, "candidate": after_counts}

    @staticmethod
    def _heading(prototype: Any, text: str):
        node = deepcopy(prototype); ProjectPRUCompletenessPackage._set_text(node, text); return node

    @staticmethod
    def _paragraph_from(prototype: Any, text: str, break_after: bool):
        node = deepcopy(prototype)
        for child in list(node):
            if etree.QName(child).localname != "pPr": node.remove(child)
        if text:
            run = etree.SubElement(node, f"{{{_W}}}r"); t = etree.SubElement(run, f"{{{_W}}}t"); t.text = text
        if break_after:
            run = etree.SubElement(node, f"{{{_W}}}r"); br = etree.SubElement(run, f"{{{_W}}}br"); br.set(f"{{{_W}}}type", "page")
        return node

    @staticmethod
    def _set_text(paragraph: Any, value: str) -> None:
        nodes = paragraph.xpath(".//w:t", namespaces=_NS)
        if not nodes:
            run = etree.SubElement(paragraph, f"{{{_W}}}r"); nodes = [etree.SubElement(run, f"{{{_W}}}t")]
        nodes[0].text = value
        for node in nodes[1:]: node.text = ""

    @staticmethod
    def _set_cell(table: Any, row: int, column: int, value: str) -> None:
        cell = table.xpath("./w:tr", namespaces=_NS)[row].xpath("./w:tc", namespaces=_NS)[column]
        paragraph = cell.xpath("./w:p", namespaces=_NS)[0]
        ProjectPRUCompletenessPackage._set_text(paragraph, value)

    @staticmethod
    def _insert_values_after(anchor: Any, values: tuple[str, ...], prototype: Any) -> None:
        current = anchor
        for value in values:
            node = ProjectPRUCompletenessPackage._paragraph_from(prototype, value, False)
            current.addnext(node); current = node

    @staticmethod
    def _replace_section_blank(blank: Any, values: tuple[str, ...], plain: Any, break_proto: Any) -> None:
        nodes = [ProjectPRUCompletenessPackage._paragraph_from(plain, value, False) for value in values]
        ProjectPRUCompletenessPackage._replace_node_with_sequence(blank, nodes, blank_break=True, break_proto=break_proto)

    @staticmethod
    def _replace_node_with_sequence(target: Any, nodes: list[Any], blank_break: bool, break_proto: Any | None = None) -> None:
        if not nodes: raise ProjectPRUCompletenessError("REQUIRED_PARAGRAPH_MISSING", "empty replacement sequence")
        if blank_break:
            template = break_proto if break_proto is not None else target
            nodes[-1] = ProjectPRUCompletenessPackage._paragraph_from(template, _text(nodes[-1]), True)
        for node in nodes: target.addprevious(node)
        target.getparent().remove(target)

    @staticmethod
    def _counts(root: Any) -> Mapping[str, int]:
        return {
            "paragraphs": len(root.xpath(".//w:p", namespaces=_NS)),
            "tables": len(root.xpath(".//w:tbl", namespaces=_NS)),
            "rows": len(root.xpath(".//w:tr", namespaces=_NS)),
            "cells": len(root.xpath(".//w:tc", namespaces=_NS)),
            "sections": len(root.xpath(".//w:sectPr", namespaces=_NS)),
            "page_breaks": len(root.xpath(".//w:br[@w:type='page']", namespaces=_NS)),
        }

    def _write_atomic(self, destination: Path, document_xml: bytes) -> None:
        handle = tempfile.NamedTemporaryFile(prefix="project-pru-candidate-", suffix=".docx", dir=destination.parent, delete=False)
        temporary = Path(handle.name); handle.close()
        try:
            with ZipFile(self.source_path) as source, ZipFile(temporary, "w", compression=ZIP_DEFLATED) as output:
                for info in source.infolist():
                    payload = document_xml if info.filename == _DOCUMENT else source.read(info.filename)
                    clone = ZipInfo(info.filename, date_time=info.date_time)
                    clone.compress_type = info.compress_type; clone.comment = info.comment; clone.extra = info.extra
                    clone.internal_attr = info.internal_attr; clone.external_attr = info.external_attr; clone.create_system = info.create_system
                    output.writestr(clone, payload)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    def _validate_output(self, output: Path, values: Mapping[str, tuple[str, ...]], heading_tree: tuple[Mapping[str, Any], ...], counts: Mapping[str, Mapping[str, int]]) -> None:
        with ZipFile(self.source_path) as source, ZipFile(output) as candidate:
            if candidate.testzip() is not None or tuple(source.namelist()) != tuple(candidate.namelist()):
                raise ProjectPRUCompletenessError("CERTIFIED_MUTATION_FAILED", "invalid OPC package or part set")
            for name in source.namelist():
                if name != _DOCUMENT and source.read(name) != candidate.read(name):
                    raise ProjectPRUCompletenessError("CERTIFIED_MUTATION_FAILED", f"protected part changed: {name}")
            root = etree.fromstring(candidate.read(_DOCUMENT))
        all_text = "\n".join(root.xpath(".//w:t/text()", namespaces=_NS))
        for slot_id, slot_values in values.items():
            for value in slot_values:
                if value not in all_text:
                    raise ProjectPRUCompletenessError("GENERATED_CONTENT_TRUNCATED", slot_id)
        if len(heading_tree) != 21 or any(node["status"] != "PASS" for node in heading_tree):
            raise ProjectPRUCompletenessError("HEADING_HIERARCHY_MISMATCH", "21-node validation failed")
        if counts["source"]["tables"] != counts["candidate"]["tables"] or counts["source"]["sections"] != counts["candidate"]["sections"]:
            raise ProjectPRUCompletenessError("CERTIFIED_MUTATION_FAILED", "table or section count changed")
        if "MODULE 5 | INTEGRATED ISR DRONE SYSTEM" not in all_text:
            raise ProjectPRUCompletenessError("CERTIFIED_MUTATION_FAILED", "protected module banner changed")


def validate_project_pru_candidate(source_path: Path, output_path: Path) -> Mapping[str, Any]:
    """Validate a published candidate independently of its generation process."""
    if _hash_file(source_path) != PROJECT_PRU_SHA256:
        raise ProjectPRUCompletenessError("TEMPLATE_IDENTITY_MISMATCH", "Project PRU source hash changed")
    with ZipFile(source_path) as source, ZipFile(output_path) as output:
        if output.testzip() is not None or tuple(source.namelist()) != tuple(output.namelist()):
            raise ProjectPRUCompletenessError("INVALID_OUTPUT", "candidate OPC package differs in part set")
        for name in source.namelist():
            if name != _DOCUMENT and source.read(name) != output.read(name):
                raise ProjectPRUCompletenessError("CERTIFIED_MUTATION_FAILED", f"protected part changed: {name}")
        root = etree.fromstring(output.read(_DOCUMENT))
    body = root.xpath("./w:body", namespaces=_NS)[0]
    formal = []
    nodes = list(body)
    for index, node in enumerate(nodes):
        if etree.QName(node).localname != "p": continue
        style = (node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_NS) or [""])[0]
        if style in {"Heading1", "Heading2"}:
            formal.append((index, _text(node), int(style[-1])))
    expected = [(text, level) for _, text, level, _ in _HEADINGS]
    if [(text, level) for _, text, level in formal] != expected:
        raise ProjectPRUCompletenessError("HEADING_HIERARCHY_MISMATCH", "candidate heading tree differs from source TOC")
    containers = {"1. Introduction", "3. Project Milestones", "7. Level 1 Test Criteria – Subsystem Verification"}
    empty = []
    for position, (body_index, heading, level) in enumerate(formal):
        if heading in containers: continue
        boundary = next((item[0] for item in formal[position + 1:] if item[2] <= level), len(nodes) - 1)
        content = [
            _text(node) for node in nodes[body_index + 1:boundary]
            if etree.QName(node).localname in {"p", "tbl"}
            and _text(node)
            and not (node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_NS) or [""])[0].startswith("Heading")
        ]
        if heading == "4. System Modules":
            content = [item for item in content if item != "MODULE 5 | INTEGRATED ISR DRONE SYSTEM"]
        if not content: empty.append(heading)
    if empty:
        raise ProjectPRUCompletenessError("EMPTY_SECTION_BODY", ", ".join(empty))
    return {
        "heading_count": 10, "subheading_count": 11,
        "classified_count": 21, "empty_required_body_count": 0,
        "heading_sequence_preserved": True,
    }


__all__ = [
    "DestinationContentProfile", "PROJECT_PRU_BODY_DESTINATION_IDS",
    "PROJECT_PRU_CONTENT_PROFILES", "PROJECT_PRU_HEADING_TREE", "ProjectPRUCompletenessError",
    "ProjectPRUCompletenessPackage", "ProjectPRUNarrativeRequest",
    "ProjectPRUPromptComposer", "ProjectPRUPublicationResult",
    "validate_project_pru_candidate",
]
