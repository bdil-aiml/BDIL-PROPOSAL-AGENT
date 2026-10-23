"""Sequential package-schema, input-completeness, and grounding gates.

Gate 1 is structural: it inspects type annotations only and never asks for a
runtime value.  Gate 2 is evaluated only after Gate 1 passes.  Gate 3 remains
the existing NarrativeValidator boundary and is never entered by this module.
"""

from __future__ import annotations

from collections.abc import Mapping as MappingABC, Sequence as SequenceABC
from dataclasses import dataclass
from types import UnionType
from typing import Any, Annotated, Literal, Mapping, Sequence, Union, get_args, get_origin

from pydantic import BaseModel

from proposal_ai_agent.project_facts import ProjectFacts

from .models import CoverageProvenance, InputFieldContract, SlotContract, TemplatePackage
from .provenance import ControlMetadataRegistry, fact_value_control_metadata_leak


CERTIFICATION_POLICY_VERSION = "three_gate_certification_v1"
PACKAGE_SCHEMA_UNSATISFIABLE = "PACKAGE_SCHEMA_UNSATISFIABLE"
COVERAGE_CONTRACT_UNSATISFIABLE = "COVERAGE_CONTRACT_UNSATISFIABLE"


@dataclass(frozen=True)
class SelectorSchemaResult:
    selector: str
    representable: bool
    resolved_type: str | None
    failure_code: str | None = None
    failure_at: str | None = None
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "selector": self.selector,
            "representable": self.representable,
            "resolved_type": self.resolved_type,
            "failure_code": self.failure_code,
            "failure_at": self.failure_at,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class SelectorPathContract:
    """Package-local selector vocabulary for legacy approved packages.

    Numeric path components are deliberately not interpreted as array indices:
    the runtime supports both JSON arrays and mappings with numeric string keys.
    New packages may opt into strict types through ``InputFieldContract``.
    """

    selectors: tuple[str, ...]


@dataclass(frozen=True)
class PackageSchemaReport:
    template_id: str
    template_version: str
    policy_version: str
    status: str
    required_selectors: tuple[str, ...]
    selector_results: tuple[SelectorSchemaResult, ...]

    @property
    def invalid_selectors(self) -> tuple[str, ...]:
        return tuple(item.selector for item in self.selector_results if not item.representable)

    @property
    def schema_satisfiable(self) -> bool:
        return not self.invalid_selectors

    def as_dict(self) -> dict[str, Any]:
        return {
            "template_id": self.template_id,
            "template_version": self.template_version,
            "certification_policy_version": self.policy_version,
            "gate": "PACKAGE_SCHEMA_SATISFIABILITY",
            "status": self.status,
            "required_selector_count": len(self.required_selectors),
            "representable_selector_count": sum(item.representable for item in self.selector_results),
            "invalid_selector_count": len(self.invalid_selectors),
            "invalid_selectors": list(self.invalid_selectors),
            "selector_results": [item.as_dict() for item in self.selector_results],
        }


class PackageSchemaUnsatisfiableError(ValueError):
    code = PACKAGE_SCHEMA_UNSATISFIABLE

    def __init__(self, report: PackageSchemaReport):
        self.report = report
        joined = ", ".join(report.invalid_selectors)
        super().__init__(f"{self.code}: {report.template_id}/{report.template_version}: {joined}")


@dataclass(frozen=True)
class CoverageContractResult:
    slot_id: str
    requirement: str
    provenance: str | None
    evidence_paths: tuple[str, ...]
    satisfiable: bool
    failure_code: str | None = None


@dataclass(frozen=True)
class CoverageContractReport:
    template_id: str
    template_version: str
    policy_version: str
    results: tuple[CoverageContractResult, ...]

    @property
    def invalid_requirements(self) -> tuple[CoverageContractResult, ...]:
        return tuple(item for item in self.results if not item.satisfiable)

    @property
    def coverage_satisfiable(self) -> bool:
        return not self.invalid_requirements

    @property
    def status(self) -> str:
        return "PASS" if self.coverage_satisfiable else COVERAGE_CONTRACT_UNSATISFIABLE

    def as_dict(self) -> dict[str, Any]:
        return {
            "template_id": self.template_id,
            "template_version": self.template_version,
            "certification_policy_version": self.policy_version,
            "gate": "COVERAGE_CONTRACT_SATISFIABILITY",
            "status": self.status,
            "mandatory_coverage_count": len(self.results),
            "invalid_coverage_count": len(self.invalid_requirements),
            "results": [
                {
                    "slot_id": item.slot_id,
                    "requirement": item.requirement,
                    "provenance": item.provenance,
                    "evidence_paths": list(item.evidence_paths),
                    "satisfiable": item.satisfiable,
                    "failure_code": item.failure_code,
                }
                for item in self.results
            ],
        }


class CoverageContractUnsatisfiableError(ValueError):
    code = COVERAGE_CONTRACT_UNSATISFIABLE

    def __init__(self, report: CoverageContractReport):
        self.report = report
        joined = ", ".join(
            f"{item.slot_id}:{item.requirement}:{item.failure_code}"
            for item in report.invalid_requirements
        )
        super().__init__(
            f"{self.code}: {report.template_id}/{report.template_version}: {joined}"
        )


def _unwrap(annotation: Any) -> Any:
    while get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    return annotation


def describe_type(annotation: Any) -> str:
    annotation = _unwrap(annotation)
    if annotation is Any:
        return "Any"
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (Union, UnionType):
        return " | ".join(describe_type(item) for item in args)
    if origin is Literal:
        return "Literal[" + ", ".join(repr(item) for item in args) + "]"
    if origin is not None:
        name = getattr(origin, "__name__", str(origin).replace("collections.abc.", ""))
        return f"{name}[{', '.join(describe_type(item) for item in args)}]"
    return getattr(annotation, "__name__", str(annotation))


def _mapping_origin(origin: Any) -> bool:
    return origin in (dict, Mapping, MappingABC) or (
        isinstance(origin, type) and issubclass(origin, MappingABC)
    )


def _sequence_origin(origin: Any) -> bool:
    return origin in (list, tuple, Sequence, SequenceABC) or (
        isinstance(origin, type) and issubclass(origin, SequenceABC) and not issubclass(origin, (str, bytes))
    )


def _key_allowed(component: str, annotation: Any) -> bool:
    annotation = _unwrap(annotation)
    origin = get_origin(annotation)
    if annotation in (Any, str):
        return True
    if annotation is int:
        return component.isdigit()
    if origin is Literal:
        return component in {str(value) for value in get_args(annotation)}
    if origin in (Union, UnionType):
        return any(_key_allowed(component, branch) for branch in get_args(annotation))
    return True


def _walk(annotation: Any, components: tuple[str, ...], traversed: tuple[str, ...]) -> tuple[bool, Any, str | None, str | None, str | None]:
    annotation = _unwrap(annotation)
    if not components or annotation is Any:
        return True, annotation, None, None, None
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (Union, UnionType):
        failures = []
        for branch in args:
            if branch is type(None):
                continue
            result = _walk(branch, components, traversed)
            if result[0]:
                return result
            failures.append(result)
        if failures:
            return failures[0]
    component, remainder = components[0], components[1:]
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        field = annotation.model_fields.get(component)
        if field is None:
            return False, None, "UNKNOWN_MODEL_FIELD", ".".join(traversed + (component,)), f"{annotation.__name__} has no field {component!r}"
        return _walk(field.annotation, remainder, traversed + (component,))
    if _mapping_origin(origin):
        key_type, value_type = args if len(args) == 2 else (Any, Any)
        if not _key_allowed(component, key_type):
            return False, None, "INVALID_MAPPING_KEY", ".".join(traversed + (component,)), f"{component!r} is not allowed by {describe_type(key_type)}"
        return _walk(value_type, remainder, traversed + (component,))
    if _sequence_origin(origin):
        if not component.isdigit():
            return False, None, "NON_NUMERIC_SEQUENCE_INDEX", ".".join(traversed + (component,)), "sequence selectors require a non-negative integer index"
        index = int(component)
        if origin is tuple and args and args[-1] is not Ellipsis:
            if index >= len(args):
                return False, None, "TUPLE_INDEX_OUT_OF_RANGE", ".".join(traversed + (component,)), "fixed tuple index is outside the schema"
            item_type = args[index]
        else:
            item_type = args[0] if args else Any
        return _walk(item_type, remainder, traversed + (component,))
    return False, None, "SCALAR_HAS_NO_CHILD", ".".join(traversed + (component,)), f"{describe_type(annotation)} cannot contain {component!r}"


def inspect_selector(selector: str, schema_model: type[BaseModel] = ProjectFacts) -> SelectorSchemaResult:
    if not selector or any(not part for part in selector.split(".")):
        return SelectorSchemaResult(selector, False, None, "INVALID_SELECTOR_SYNTAX", selector, "selector components must be non-empty")
    ok, resolved, code, failure_at, detail = _walk(schema_model, tuple(selector.split(".")), ())
    return SelectorSchemaResult(
        selector=selector,
        representable=ok,
        resolved_type=describe_type(resolved) if ok else None,
        failure_code=code,
        failure_at=failure_at,
        detail=detail,
    )


def selector_contract(paths: Sequence[str]) -> SelectorPathContract:
    """Project certified selector declarations without inventing JSON types."""
    normalized: set[str] = set()
    for path in paths:
        parts = path.split(".")
        if any(not part or part.strip() != part for part in parts):
            raise ValueError("invalid fact selector syntax")
        normalized.add(path)
    return SelectorPathContract(tuple(sorted(normalized)))


def resolve_input_contract(
    package: TemplatePackage,
) -> type[BaseModel] | InputFieldContract | SelectorPathContract:
    if package.requirements.input_contract is not None:
        if package.requirements.input_contract.kind != "object":
            raise ValueError("template input contract root must be object")
        return package.requirements.input_contract
    # Compatibility adapter for the already-certified PRU input API only.
    if package.manifest.identity.template_id == "project_pru":
        return ProjectFacts
    # Semantic IR is the independent package declaration against which slot
    # contracts are checked. Collection selectors may select a declared parent.
    paths = [p for section in package.semantic_ir.sections for p in section.required_facts]
    return selector_contract(paths)


def inspect_contract_selector(selector: str, contract: InputFieldContract) -> SelectorSchemaResult:
    node = contract
    for part in selector.split("."):
        if not part or part.strip() != part:
            break
        if node.kind == "object" and part in node.properties:
            node = node.properties[part]
        elif node.kind == "array" and part.isdigit():
            node = node.items
        else:
            break
    else:
        return SelectorSchemaResult(selector, True, node.kind)
    return SelectorSchemaResult(selector, False, None, "UNDECLARED_INPUT_SELECTOR", selector,
                                "selector is not represented by the selected input contract")


def inspect_path_contract_selector(
    selector: str, contract: SelectorPathContract,
) -> SelectorSchemaResult:
    valid_syntax = bool(selector) and all(
        part and part.strip() == part for part in selector.split(".")
    )
    represented = valid_syntax and (
        selector in contract.selectors
        or any(path.startswith(selector + ".") for path in contract.selectors)
    )
    return SelectorSchemaResult(
        selector=selector,
        representable=represented,
        resolved_type="declared-selector" if represented else None,
        failure_code=None if represented else "UNDECLARED_INPUT_SELECTOR",
        failure_at=None if represented else selector,
        detail=None if represented else "selector is not declared by the selected package semantic IR",
    )


def input_shape_errors(package: TemplatePackage, facts: Mapping[str, Any]) -> list[str]:
    """Validate present values only. Missing required values belong to Gate 2."""
    import math
    contract = resolve_input_contract(package)
    if contract is ProjectFacts:
        # PRU normalization/domain validation remains in load_project_facts.
        return []
    errors: list[str] = []
    if isinstance(contract, SelectorPathContract):
        if not isinstance(facts, MappingABC):
            return ["$: expected object"]

        def check_json(value: Any, path: str) -> None:
            if value is None or isinstance(value, (str, bool, int)):
                return
            if isinstance(value, float):
                if not math.isfinite(value):
                    errors.append(f"{path}: non-finite number")
                return
            if isinstance(value, MappingABC):
                for key, item in value.items():
                    if not isinstance(key, str):
                        errors.append(f"{path}: object key is not a string")
                    else:
                        check_json(item, f"{path}.{key}")
                return
            if isinstance(value, (list, tuple)):
                for index, item in enumerate(value):
                    check_json(item, f"{path}.{index}")
                return
            errors.append(f"{path}: value is not JSON-compatible")

        check_json(facts, "$")
        return errors

    def check(node, value, path):
        if value is None:
            return
        kinds = {"object": isinstance(value, MappingABC), "array": isinstance(value, (list, tuple)),
                 "string": isinstance(value, str), "boolean": type(value) is bool,
                 "integer": type(value) is int,
                 "number": type(value) in (int, float), "json": True}
        if not kinds[node.kind]:
            errors.append(f"{path}: expected {node.kind}")
            return
        if isinstance(value, float) and not math.isfinite(value):
            errors.append(f"{path}: non-finite number")
        if node.allowed_values is not None and not any(
            type(value) is type(v) and value == v for v in node.allowed_values
        ):
            errors.append(f"{path}: outside allowed domain")
        if node.kind == "object":
            for key, item in value.items():
                if key in node.properties:
                    check(node.properties[key], item, f"{path}.{key}")
                elif not node.additional_properties:
                    errors.append(f"{path}.{key}: undeclared field")
        elif node.kind == "array":
            for index, item in enumerate(value):
                check(node.items, item, f"{path}.{index}")
    check(contract, facts, "$")
    return errors


def assess_package_schema(
    package_or_slots: TemplatePackage | Sequence[SlotContract],
    *,
    template_id: str | None = None,
    template_version: str | None = None,
    schema_model: type[BaseModel] | InputFieldContract | SelectorPathContract | None = None,
) -> PackageSchemaReport:
    if isinstance(package_or_slots, TemplatePackage):
        slots = package_or_slots.slot_contracts
        template_id = package_or_slots.manifest.identity.template_id
        template_version = package_or_slots.manifest.identity.template_version
        if schema_model is None:
            schema_model = resolve_input_contract(package_or_slots)
    else:
        slots = tuple(package_or_slots)
    selectors_set: set[str] = set()
    for slot in slots:
        if slot.application_value is None:
            selectors_set.update(slot.required_facts)
        else:
            # METADATA and CONSTANT values are not user facts. SUM reads only
            # its declared operands; an optional reconciliation value is not a
            # required selector and is checked only when supplied.
            selectors_set.update(slot.application_value.operand_paths)
        if slot.collection_path:
            selectors_set.add(slot.collection_path)
    selectors = tuple(sorted(selectors_set))
    if schema_model is None:
        schema_model = ProjectFacts if template_id == "project_pru" else selector_contract(selectors)
    if isinstance(schema_model, InputFieldContract):
        inspect = lambda path: inspect_contract_selector(path, schema_model)
    elif isinstance(schema_model, SelectorPathContract):
        inspect = lambda path: inspect_path_contract_selector(path, schema_model)
    else:
        inspect = lambda path: inspect_selector(path, schema_model)
    results = tuple(inspect(path) for path in selectors)
    valid = all(item.representable for item in results)
    return PackageSchemaReport(
        template_id=template_id or "unregistered_template",
        template_version=template_version or "0.0.0",
        policy_version=CERTIFICATION_POLICY_VERSION,
        status="PASS" if valid else PACKAGE_SCHEMA_UNSATISFIABLE,
        required_selectors=selectors,
        selector_results=results,
    )


def require_package_schema_satisfiable(
    package_or_slots: TemplatePackage | Sequence[SlotContract], **kwargs: Any
) -> PackageSchemaReport:
    report = assess_package_schema(package_or_slots, **kwargs)
    if not report.schema_satisfiable:
        raise PackageSchemaUnsatisfiableError(report)
    return report


def assess_coverage_contract(
    package_or_slots: TemplatePackage | Sequence[SlotContract],
    *,
    template_id: str | None = None,
    template_version: str | None = None,
) -> CoverageContractReport:
    """Prove every factual coverage obligation is owned by local evidence.

    The proof is contract-level and intentionally does not inspect prose
    values. A mandatory concept must name at least one supporting selector,
    and every supporting selector must already belong to that destination's
    own authorized ``required_facts``. Structural labels with no evidence
    declaration therefore cannot silently become factual obligations, while
    sibling evidence can never satisfy the invariant.
    """

    if isinstance(package_or_slots, TemplatePackage):
        slots = package_or_slots.slot_contracts
        template_id = package_or_slots.manifest.identity.template_id
        template_version = package_or_slots.manifest.identity.template_version
    else:
        slots = tuple(package_or_slots)
    results: list[CoverageContractResult] = []
    for slot in slots:
        if slot.content_type.value != "narrative":
            continue
        owned = set(slot.required_facts)
        for requirement in slot.coverage_requirements:
            evidence_paths = tuple(slot.coverage_evidence_paths.get(requirement, ()))
            raw_provenance = slot.coverage_provenance.get(requirement)
            try:
                provenance = (
                    None
                    if raw_provenance is None
                    else CoverageProvenance(raw_provenance)
                )
            except ValueError:
                provenance = None
            if provenance is None:
                failure = "COVERAGE_PROVENANCE_UNDECLARED"
            elif provenance == CoverageProvenance.STRUCTURAL_OR_ROUTING:
                failure = "STRUCTURAL_COVERAGE_CANNOT_BE_FACTUAL"
            elif not evidence_paths:
                failure = "SEMANTIC_COVERAGE_EVIDENCE_UNDECLARED"
            elif not set(evidence_paths) <= owned:
                failure = "COVERAGE_USES_NONLOCAL_EVIDENCE"
            else:
                failure = None
            results.append(CoverageContractResult(
                slot_id=slot.slot_id,
                requirement=requirement,
                provenance=None if provenance is None else provenance.value,
                evidence_paths=evidence_paths,
                satisfiable=failure is None,
                failure_code=failure,
            ))
    return CoverageContractReport(
        template_id=template_id or "unregistered_template",
        template_version=template_version or "0.0.0",
        policy_version=CERTIFICATION_POLICY_VERSION,
        results=tuple(results),
    )


def require_coverage_contract_satisfiable(
    package_or_slots: TemplatePackage | Sequence[SlotContract], **kwargs: Any
) -> CoverageContractReport:
    report = assess_coverage_contract(package_or_slots, **kwargs)
    if not report.coverage_satisfiable:
        raise CoverageContractUnsatisfiableError(report)
    return report


def control_metadata_registry_for_package(package: TemplatePackage) -> ControlMetadataRegistry:
    """Build the control-metadata token set from the current package only.

    Never references a specific template: every identifier comes from the
    package handed in, so a brand-new template gets the same coverage.
    """
    slot_ids: list[str] = []
    fact_paths: list[str] = []
    binding_ids: list[str] = []
    for slot in package.slot_contracts:
        slot_ids.append(slot.slot_id)
        fact_paths.extend(slot.required_facts)
        if slot.binding_id:
            binding_ids.append(slot.binding_id)
        if slot.collection_path:
            fact_paths.append(slot.collection_path)
    return ControlMetadataRegistry.build(
        slot_ids=slot_ids, fact_paths=fact_paths, binding_ids=binding_ids,
    )


def evaluate_input_completeness(
    package: TemplatePackage,
    facts: Mapping[str, Any],
    *,
    active_slot_ids: set[str] | None = None,
    fact_selector: Any = None,
) -> dict[str, Any]:
    """Evaluate Gate 2 only; a Gate-1 failure raises before reading facts.

    Gate 2 checks two independent things per required fact: is a value
    present (``MISSING_REQUIRED_FACTS``), and — generically, for every
    template — does the present value carry real semantic content rather
    than merely repeating internal control metadata (its own selector path,
    slot/destination ID, or a placeholder wrapper phrase around one)
    (``FACT_VALUE_CONTROL_METADATA_LEAK``). Both are evaluated so a caller
    sees every problem in one pass; either failing keeps Gate 2 from PASS.
    """

    gate_1 = require_package_schema_satisfiable(package)
    from .runtime import FactSelector
    fact_selector = fact_selector or FactSelector()
    shape_errors = input_shape_errors(package, facts)
    active = active_slot_ids or {slot.slot_id for slot in package.slot_contracts}
    registry = control_metadata_registry_for_package(package)
    missing_by_slot: dict[str, list[str]] = {}
    control_metadata_leaks_by_slot: dict[str, list[dict[str, str]]] = {}
    for slot in package.slot_contracts:
        if slot.slot_id not in active:
            continue
        missing: list[str] = []
        leaks: list[dict[str, str]] = []
        selection = fact_selector.select(slot, facts)
        missing.extend(selection.missing)
        for path, value in selection.selected.items():
            is_leak, reason = fact_value_control_metadata_leak(
                value,
                registry,
                requires_semantic_prose=slot.content_type.value == "narrative",
            )
            if is_leak:
                leaks.append({"fact_path": path, "reason": reason or "UNKNOWN"})
        if missing and (slot.required or slot.collection_path or slot.application_value):
            missing_by_slot[slot.slot_id] = missing
        if leaks:
            control_metadata_leaks_by_slot[slot.slot_id] = leaks
    for binding in package.bindings:
        if binding.operation == 'REPEAT_TABLE_ROW_V1':
            from .repeat_rows import project_rows, AssemblyError
            try:
                project_rows(binding, facts)
            except AssemblyError as error:
                missing_by_slot[binding.slot_id] = [str(error)]
        elif binding.operation == 'REPEAT_SECTION_GROUP_V1':
            from .section_groups import project_section_instances
            from .repeat_rows import AssemblyError
            try:
                project_section_instances(binding, facts)
            except AssemblyError as error:
                missing_by_slot[binding.slot_id] = [str(error)]
        elif binding.operation == 'STRUCTURED_TABLE_V1':
            from .structured_tables import project_structured_table
            from .repeat_rows import AssemblyError
            try:
                project_structured_table(binding, facts)
            except AssemblyError as error:
                missing_by_slot[binding.slot_id] = [str(error)]
    gate_2_pass = not missing_by_slot and not control_metadata_leaks_by_slot and not shape_errors
    if shape_errors:
        gate_2_status = "INVALID_INPUT_CONTRACT"
    elif gate_2_pass:
        gate_2_status = "PASS"
    elif missing_by_slot and control_metadata_leaks_by_slot:
        gate_2_status = "MISSING_REQUIRED_FACTS_AND_CONTROL_METADATA_LEAK"
    elif missing_by_slot:
        gate_2_status = "MISSING_REQUIRED_FACTS"
    else:
        gate_2_status = "FACT_VALUE_CONTROL_METADATA_LEAK"
    return {
        "certification_policy_version": CERTIFICATION_POLICY_VERSION,
        "gate_1": gate_1.as_dict(),
        "gate_2": {
            "gate": "INPUT_FACT_COMPLETENESS",
            "status": gate_2_status,
            "missing_by_slot": missing_by_slot,
            "control_metadata_leaks_by_slot": control_metadata_leaks_by_slot,
            "input_shape_errors": shape_errors,
        },
        "gate_3": {
            "gate": "GENERATION_GROUNDING",
            "status": "NOT_EVALUATED",
        },
        "highest_priority_unresolved_gate": None if gate_2_pass else "INPUT_FACT_COMPLETENESS",
    }


__all__ = [
    "CERTIFICATION_POLICY_VERSION", "COVERAGE_CONTRACT_UNSATISFIABLE",
    "PACKAGE_SCHEMA_UNSATISFIABLE", "CoverageContractReport",
    "CoverageContractResult", "CoverageContractUnsatisfiableError",
    "PackageSchemaReport", "PackageSchemaUnsatisfiableError", "SelectorPathContract",
    "SelectorSchemaResult",
    "assess_coverage_contract", "assess_package_schema",
    "control_metadata_registry_for_package", "describe_type",
    "evaluate_input_completeness", "input_shape_errors", "inspect_selector",
    "require_coverage_contract_satisfiable", "require_package_schema_satisfiable",
    "resolve_input_contract", "selector_contract",
]
