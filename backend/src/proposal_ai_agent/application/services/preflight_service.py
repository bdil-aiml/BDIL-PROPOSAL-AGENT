"""Gate-2 preflight via existing certification_gates + FactSelector."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from proposal_ai_agent.application.contract_form import accepted_extra_roots
from proposal_ai_agent.project_facts import Phase2DError, ProjectFacts
from proposal_ai_agent.template_architecture.certification_gates import (
    PackageSchemaUnsatisfiableError,
    evaluate_input_completeness,
    require_package_schema_satisfiable,
)
from proposal_ai_agent.template_architecture.fingerprints import canonical_hash
from proposal_ai_agent.template_architecture.runtime import FactSelector

from ..brief_input import process_brief_with_supplement
from ..contracts import (
    DetectedInformation,
    InvalidInformation,
    MissingInformation,
    ProposalAnalysis,
    ProposalAnalyzeRequest,
)
from .exceptions import ApplicationException, raise_app_error
from .template_service import TemplateService

# Friendly categories: (category, label, path prefixes, UI group)
_CATEGORY_RULES: tuple[tuple[str, str, tuple[str, ...], Literal["project", "technical", "other"]], ...] = (
    ("purpose", "Purpose", ("purpose",), "project"),
    ("objective", "Objective", ("objective",), "project"),
    ("scope", "Scope", ("scope",), "project"),
    ("platform", "Platform", ("airframe_type", "mtow", "endurance", "range_los"), "project"),
    ("modules", "Modules", ("module_facts", "modules", "system_modules_introduction"), "technical"),
    ("configuration", "Configuration", ("specifications", "interfaces", "payloads", "communications"), "technical"),
    ("bom", "BOM", ("bom", "bill_of_materials"), "technical"),
    ("testing", "Testing", ("level_1_tests", "test_criteria", "milestone_exit_criteria"), "technical"),
    ("milestones", "Milestones", ("milestone_plan", "project_milestones", "milestones"), "technical"),
    ("compliance", "Compliance", ("standards", "reference_material", "technical_submission"), "technical"),
    ("survey", "Survey", ("survey_facts", "survey_summary", "areas_surveyed", "key_survey_observations"), "project"),
    ("power", "Power", ("power", "module_power", "equipment_power"), "technical"),
    ("team", "Team", ("team_members",), "other"),
    ("handover", "Handover", ("handover",), "technical"),
    ("shipping", "Shipping", ("shipping_facts",), "other"),
)


def _path_present(facts: dict[str, Any], path: str) -> bool:
    cursor: Any = facts
    for part in path.split("."):
        if isinstance(cursor, dict) and part in cursor:
            cursor = cursor[part]
        else:
            return False
    if cursor is None or cursor == "" or cursor == {} or cursor == [] or cursor == ():
        return False
    return True


def _category_available(facts: dict[str, Any], prefixes: tuple[str, ...]) -> bool:
    for key, value in facts.items():
        if any(key == prefix or key.startswith(prefix) for prefix in prefixes):
            if value not in (None, "", {}, [], ()):
                return True
    for prefix in prefixes:
        if "." not in prefix and _path_present(facts, prefix):
            return True
    return False


def _group_missing_paths(missing_by_slot: dict[str, list[str]]) -> list[MissingInformation]:
    paths: set[str] = set()
    for items in missing_by_slot.values():
        for path in items:
            if path == "APPLICATION_AUTHORITY_INVALID":
                continue
            paths.add(path)

    grouped: dict[str, list[str]] = {}
    unmatched: list[str] = []
    for path in sorted(paths):
        matched = False
        for category, _label, prefixes, _group in _CATEGORY_RULES:
            if any(
                path == prefix or path.startswith(prefix + ".") or prefix in path
                for prefix in prefixes
            ):
                grouped.setdefault(category, []).append(path)
                matched = True
                break
        if not matched:
            unmatched.append(path)

    result: list[MissingInformation] = []
    for category, label, _prefixes, _group in _CATEGORY_RULES:
        if category in grouped:
            result.append(
                MissingInformation(
                    category=category,
                    label=label,
                    detail=f"{len(grouped[category])} required path(s) missing",
                    fact_paths=tuple(grouped[category][:12]),
                )
            )
    if unmatched:
        result.append(
            MissingInformation(
                category="other",
                label="Other required information",
                detail=f"{len(unmatched)} required path(s) missing",
                fact_paths=tuple(unmatched[:12]),
            )
        )
    return result


def _detected(facts: dict[str, Any]) -> list[DetectedInformation]:
    found: list[DetectedInformation] = []
    for category, label, prefixes, group in _CATEGORY_RULES:
        if _category_available(facts, prefixes):
            found.append(
                DetectedInformation(category=category, label=label, group=group)
            )
    return found


def _invalid_from_gate(gate_2: dict[str, Any]) -> list[InvalidInformation]:
    invalid: list[InvalidInformation] = []
    for item in gate_2.get("input_shape_errors") or []:
        invalid.append(
            InvalidInformation(
                category="input_shape",
                label="Invalid input shape",
                detail=str(item)[:240],
            )
        )
    leaks = gate_2.get("control_metadata_leaks_by_slot") or {}
    if leaks:
        invalid.append(
            InvalidInformation(
                category="control_metadata",
                label="Control-metadata leak",
                detail=f"{len(leaks)} destination(s) contain control-metadata values.",
            )
        )
    return invalid


class PreflightService:
    def __init__(self, template_service: TemplateService | None = None) -> None:
        self.templates = template_service or TemplateService()

    def analyze(self, request: ProposalAnalyzeRequest) -> ProposalAnalysis:
        # New-proposal creation/selection guard — live catalog only (not browser trust).
        self.templates.assert_selectable_for_new_proposal(
            request.template_id, request.template_version
        )
        detail = self.templates.resolve_approved(
            request.template_id, request.template_version
        )
        package = self.templates.load_package(
            request.template_id, request.template_version
        )

        structured_facts = request.structured_facts
        assembly_facts: dict[str, Any] = {}
        if isinstance(structured_facts, dict):
            model_fields = set(ProjectFacts.model_fields)
            allowed_assembly = accepted_extra_roots(package)
            unknown = sorted(
                key
                for key in structured_facts
                if key not in model_fields and key not in allowed_assembly
            )
            if unknown:
                raise_app_error(
                    "INVALID_PROJECT_FACTS",
                    message="The project input contains fields this template does not accept.",
                    details={"unknown_fields": unknown[:12]},
                )
            assembly_facts = {
                key: value
                for key, value in structured_facts.items()
                if key in allowed_assembly and key not in model_fields
            }
            model_facts = {
                key: value for key, value in structured_facts.items() if key in model_fields
            }
            structured_facts = model_facts or None

        try:
            prepared, input_mode, advisory, combined = process_brief_with_supplement(
                project_brief=request.project_brief,
                supplemental_brief=request.supplemental_brief,
                structured_facts=structured_facts,
            )
            if assembly_facts:
                prepared = {**prepared, **assembly_facts}
            if package.requirements.input_contract is not None and isinstance(request.structured_facts, dict):
                # ProjectFacts emits empty defaults for historical global fields.
                # They are not submitted facts in a new package's closed schema.
                # Keep every explicitly submitted key, even null/empty unknowns,
                # so package validation still rejects undeclared caller inputs.
                declared = package.requirements.input_contract.properties
                supplied = request.structured_facts
                prepared = {
                    key: value for key, value in prepared.items()
                    if key in declared or key in supplied or value not in (None, "", [], {}, ())
                }
        except Phase2DError as error:
            raise_app_error(
                error.code
                if error.code
                in {
                    "INVALID_PROJECT_FACTS",
                    "UNSUPPORTED_PROJECT_FACT",
                }
                else "INVALID_PROJECT_FACTS",
                message=error.message,
                details=dict(error.details),
            )
        except ApplicationException:
            raise
        except Exception as error:
            raise_app_error(
                "INVALID_PROJECT_FACTS",
                details={"reason": str(error)[:240]},
            )

        if request.table_intents:
            from ..table_form import validate_table_intents_for_package

            # Validate presentation intents against package policy only.
            # Never merge table payloads into canonical ProjectFacts.
            validate_table_intents_for_package(
                prepared_facts=prepared,
                intents=request.table_intents,
                package=package,
            )

        try:
            require_package_schema_satisfiable(package)
        except PackageSchemaUnsatisfiableError:
            raise_app_error(
                "PACKAGE_SCHEMA_UNSATISFIABLE",
                details={
                    "template_id": request.template_id,
                    "template_version": request.template_version,
                },
            )

        fact_selector = FactSelector(
            application_metadata={
                "document_id": f"{request.template_id}-{canonical_hash(prepared)[:12]}",
                "document_number": f"{request.template_id}-{canonical_hash(prepared)[:12]}",
                "version_number": request.template_version,
                "issue": "1",
                "revision": "0",
                "date": datetime.now(timezone.utc).date().isoformat(),
            }
        )
        gates = evaluate_input_completeness(
            package, prepared, fact_selector=fact_selector
        )
        gate_2 = gates["gate_2"]
        missing_by_slot = gate_2.get("missing_by_slot") or {}
        missing = _group_missing_paths(missing_by_slot)
        invalid = _invalid_from_gate(gate_2)
        findings: list[str] = []
        if advisory:
            findings.append(advisory)

        # Stamp trusted ingestion routes as USER_SUPPLIED when provenance absent.
        # Caller-supplied provenance maps cannot self-upgrade restricted origins.
        from proposal_ai_agent.template_architecture.evidence_provenance import (
            EvidenceOrigin,
            collect_leaf_paths,
            stamp_facts_provenance,
        )
        from proposal_ai_agent.template_architecture.destination_readiness import (
            DestinationReadinessStatus,
            assess_package_readiness,
        )

        if input_mode in {"STRUCTURED_FACTS", "PROJECT_BRIEF_V1", "LABEL_VALUE_TEXT", "MERGED_INPUT"}:
            stamp_facts_provenance(
                prepared,
                collect_leaf_paths(prepared),
                origin=EvidenceOrigin.USER_SUPPLIED,
                builder_id="application.preflight.trusted_ingestion",
                overwrite=False,
            )

        readiness = assess_package_readiness(
            package,
            prepared,
            generation_mode="PRODUCTION",
            fact_selector=fact_selector,
        )
        structural_complete = gate_2.get("status") == "PASS" and readiness.structural_complete
        evidence_ready = readiness.evidence_ready and structural_complete

        # Surface evidence readiness gaps as actionable missing labels.
        evidence_missing: list[MissingInformation] = []
        if readiness.actionable_missing:
            findings.append(
                "Additional information required: "
                + "; ".join(readiness.actionable_missing[:12])
            )
            for dest in readiness.blocking:
                evidence_missing.append(
                    MissingInformation(
                        category="evidence_readiness",
                        label=dest.human_label or dest.slot_id,
                        detail="; ".join(dest.reasons) if dest.reasons else "Evidence not ready",
                        fact_paths=tuple(dest.missing_paths[:8] or dest.restricted_paths[:8]),
                    )
                )
        missing = list(missing) + evidence_missing

        can_generate = structural_complete and evidence_ready and not invalid
        readiness_status = "PASS" if evidence_ready else "NEEDS_INPUT"
        if any(
            d.status is DestinationReadinessStatus.ARCHITECTURE_TEST_ONLY
            for d in readiness.destinations
        ):
            # Should not appear in production mode assessor output for fixtures
            # that were stamped — those become NEEDS_INPUT instead.
            pass

        return ProposalAnalysis(
            template_id=detail.template_id,
            template_version=detail.version,
            display_name=detail.display_name,
            available=tuple(_detected(prepared)),
            missing=tuple(missing),
            invalid=tuple(invalid),
            validation_findings=tuple(findings),
            can_generate=can_generate,
            gate_2_status=str(gate_2.get("status")),
            input_mode=input_mode,
            prepared_facts=prepared,
            missing_required_count=sum(len(item.fact_paths) for item in missing)
            or len(readiness.actionable_missing),
            combined_brief=combined,
            table_intents=tuple(request.table_intents),
            structural_complete=structural_complete,
            evidence_ready=evidence_ready,
            evidence_readiness_status=readiness_status,
            actionable_missing_labels=tuple(readiness.actionable_missing),
            readiness_policy_version=readiness.policy_version,
        )
