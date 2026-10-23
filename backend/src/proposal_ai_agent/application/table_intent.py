"""Wire explicit user table intent into existing STRUCTURED_TABLE_V1 assembly.

Not a second table engine. Resolves application TableIntent against package-
approved anchors, builds assembly_facts, and delegates rendering to
``structured_tables`` / TemplatePublisher / OOXML binder.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping, Sequence

from proposal_ai_agent.template_architecture.assembly_contracts import (
    KEY_VALUE_DEFAULT_COLUMNS,
    StructuredTableColumnV1,
    StructuredTableV1,
)
from proposal_ai_agent.template_architecture.models import BindingIR
from proposal_ai_agent.template_architecture.repeat_rows import AssemblyError
from proposal_ai_agent.template_architecture.structured_tables import (
    project_structured_table,
)

from .contracts import (
    ActivatedStructuredTable,
    CellProvenanceRecord,
    PackageStructuredTablePolicy,
    ResolvedStructuredTablePlan,
    SkippedStructuredTable,
    StructuredTableRequest,
    TableIntent,
)
from .services.exceptions import raise_app_error

__all__ = [
    "TableIntent",
    "resolve_table_intents",
    "binding_from_policy",
    "validate_against_structured_table_v1",
]


def binding_from_policy(policy: PackageStructuredTablePolicy) -> BindingIR:
    """Build BindingIR from a package policy without mutating package files."""

    rule = StructuredTableV1.model_validate(policy.locator)
    return BindingIR(
        binding_id=policy.binding_id,
        slot_id=policy.slot_id,
        package_part=rule.package_part,
        locator_type="STRUCTURED_TABLE_V1",
        locator=rule.model_dump(mode="json"),
        operation="STRUCTURED_TABLE_V1",
        expected_current_state="CERTIFIED_TABLE_ANCHOR",
        value_owner="USER_FACT",
        visual_overflow_policy="ALLOW_NATURAL_REFLOW",
        alignment_policy="PRESERVE_EXISTING",
    )


def _policies_by_section(
    policies: Sequence[PackageStructuredTablePolicy],
) -> dict[str, list[PackageStructuredTablePolicy]]:
    indexed: dict[str, list[PackageStructuredTablePolicy]] = {}
    for policy in policies:
        indexed.setdefault(policy.semantic_section, []).append(policy)
    return indexed


def _match_policy(
    request: StructuredTableRequest,
    candidates: Sequence[PackageStructuredTablePolicy],
) -> PackageStructuredTablePolicy:
    if not candidates:
        raise_app_error(
            "TABLE_ANCHOR_UNRESOLVED",
            message=(
                "No package-approved table insertion anchor exists for "
                f"semantic section '{request.target_semantic_section}'."
            ),
            details={"semantic_section": request.target_semantic_section},
        )
    if request.table_type is not None:
        typed = [
            p
            for p in candidates
            if StructuredTableV1.model_validate(p.locator).table_type == request.table_type
        ]
        if not typed:
            raise_app_error(
                "TABLE_TYPE_UNSUPPORTED",
                message=(
                    f"Table type {request.table_type} is not approved for "
                    f"section '{request.target_semantic_section}'."
                ),
                details={
                    "semantic_section": request.target_semantic_section,
                    "requested_type": request.table_type,
                    "allowed_types": [
                        StructuredTableV1.model_validate(p.locator).table_type
                        for p in candidates
                    ],
                },
            )
    else:
        typed = list(candidates)
    if len(typed) > 1:
        raise_app_error(
            "TABLE_ANCHOR_AMBIGUOUS",
            message="Multiple package table anchors match this request.",
            details={
                "semantic_section": request.target_semantic_section,
                "binding_ids": [p.binding_id for p in typed],
            },
        )
    return typed[0]


def _effective_package_columns(
    rule: StructuredTableV1,
) -> tuple[StructuredTableColumnV1, ...]:
    if rule.table_type == "KEY_VALUE_TABLE":
        return rule.columns or KEY_VALUE_DEFAULT_COLUMNS
    return rule.columns


def _assert_no_style_authority(request: StructuredTableRequest) -> None:
    # Belt-and-suspenders: model already forbids extra fields; keep explicit
    # rejection surface for future adapters that merge raw dicts.
    raw = request.model_dump(mode="json")
    forbidden = {
        "style_profile",
        "borders",
        "colors",
        "widths",
        "fonts",
        "shading",
        "alignment",
        "ooxml",
        "body_child_index",
        "anchor_sha256",
        "prototype_table_index",
        "width_policy",
        "insertion_mode",
    }
    leaked = sorted(forbidden & set(raw))
    if leaked:
        raise_app_error(
            "TABLE_STYLE_FORBIDDEN",
            message="User/LLM may not control table appearance or placement.",
            details={"forbidden_fields": leaked},
        )


def _missing_cell_error(
    *,
    table_id: str,
    row_index: int,
    column_id: str,
    path: str,
) -> None:
    raise_app_error(
        "TABLE_VALUES_INCOMPLETE",
        message="Missing table cell values are not invented.",
        details={
            "table_id": table_id,
            "row_index": row_index,
            "column_id": column_id,
            "path": path,
        },
    )


def _build_key_value_payload(
    request: StructuredTableRequest,
    rule: StructuredTableV1,
) -> tuple[dict[str, Any], tuple[CellProvenanceRecord, ...]]:
    columns = _effective_package_columns(rule)
    col_ids = [c.column_id for c in columns]
    rows_out: list[dict[str, str]] = []
    provenance: list[CellProvenanceRecord] = []
    for index, row in enumerate(request.rows):
        if row.parameter is not None or row.option_values:
            raise_app_error(
                "TABLE_PAYLOAD_INVALID",
                message="KEY_VALUE_TABLE rows must use cells maps, not comparison fields.",
                details={"row_index": index},
            )
        if not row.cells:
            raise_app_error(
                "TABLE_VALUES_INCOMPLETE",
                message="KEY_VALUE_TABLE row has no cells.",
                details={"row_index": index},
            )
        built: dict[str, str] = {}
        for column_id in col_ids:
            if column_id not in row.cells or row.cells[column_id] is None:
                _missing_cell_error(
                    table_id=rule.table_id,
                    row_index=index,
                    column_id=column_id,
                    path=row.provenance.path,
                )
            value = str(row.cells[column_id])
            built[column_id] = value
            cell_prov = row.cell_provenance.get(column_id, row.provenance)
            provenance.append(
                CellProvenanceRecord(
                    table_id=rule.table_id,
                    row_index=index,
                    column_id=column_id,
                    value=value,
                    provenance=cell_prov,
                )
            )
        # Reject unexpected extras that look like invented columns from LLM.
        extras = set(row.cells) - set(col_ids)
        if extras:
            raise_app_error(
                "TABLE_PAYLOAD_INVALID",
                message="Row contains columns not approved for KEY_VALUE_TABLE.",
                details={"row_index": index, "extra_columns": sorted(extras)},
            )
        rows_out.append(built)
    return {"rows": rows_out}, tuple(provenance)


def _resolve_record_columns(
    request: StructuredTableRequest,
    rule: StructuredTableV1,
) -> tuple[StructuredTableColumnV1, ...]:
    package_cols = rule.columns
    if package_cols:
        if request.columns:
            req_ids = tuple(c.column_id for c in request.columns)
            pkg_ids = tuple(c.column_id for c in package_cols)
            if req_ids != pkg_ids:
                raise_app_error(
                    "TABLE_COLUMNS_MISMATCH",
                    message="Request columns must match the package-certified RECORD columns.",
                    details={
                        "requested": list(req_ids),
                        "package": list(pkg_ids),
                    },
                )
        return package_cols
    if not request.columns:
        raise_app_error(
            "TABLE_COLUMNS_REQUIRED",
            message="RECORD_TABLE requires package or request columns.",
            details={"table_id": rule.table_id},
        )
    return tuple(
        StructuredTableColumnV1(column_id=c.column_id, header=c.header)
        for c in request.columns
    )


def _build_record_payload(
    request: StructuredTableRequest,
    rule: StructuredTableV1,
) -> tuple[dict[str, Any], tuple[CellProvenanceRecord, ...]]:
    columns = _resolve_record_columns(request, rule)
    if rule.max_columns is not None and len(columns) > rule.max_columns:
        raise_app_error(
            "TABLE_CAPACITY_EXCEEDED",
            message="Requested RECORD_TABLE exceeds package max_columns.",
            details={
                "supplied_count": len(columns),
                "capacity": rule.max_columns,
                "kind": "columns",
            },
        )
    col_ids = [c.column_id for c in columns]
    rows_out: list[dict[str, str]] = []
    provenance: list[CellProvenanceRecord] = []
    for index, row in enumerate(request.rows):
        if not row.cells:
            raise_app_error(
                "TABLE_VALUES_INCOMPLETE",
                message="RECORD_TABLE row has no cells.",
                details={"row_index": index},
            )
        built: dict[str, str] = {}
        for column_id in col_ids:
            if column_id not in row.cells or row.cells[column_id] is None:
                _missing_cell_error(
                    table_id=rule.table_id,
                    row_index=index,
                    column_id=column_id,
                    path=row.provenance.path,
                )
            value = str(row.cells[column_id])
            built[column_id] = value
            cell_prov = row.cell_provenance.get(column_id, row.provenance)
            provenance.append(
                CellProvenanceRecord(
                    table_id=rule.table_id,
                    row_index=index,
                    column_id=column_id,
                    value=value,
                    provenance=cell_prov,
                )
            )
        rows_out.append(built)
    return {"rows": rows_out}, tuple(provenance)


def _build_comparison_payload(
    request: StructuredTableRequest,
    rule: StructuredTableV1,
) -> tuple[dict[str, Any], tuple[CellProvenanceRecord, ...]]:
    if not request.option_headers:
        raise_app_error(
            "TABLE_COLUMNS_REQUIRED",
            message="COMPARISON_TABLE requires option_headers.",
            details={"table_id": rule.table_id},
        )
    if any(not h.strip() for h in request.option_headers):
        raise_app_error(
            "TABLE_PAYLOAD_INVALID",
            message="COMPARISON option headers must be non-empty.",
            details={"table_id": rule.table_id},
        )
    total_cols = 1 + len(request.option_headers)
    if rule.max_columns is not None and total_cols > rule.max_columns:
        raise_app_error(
            "TABLE_CAPACITY_EXCEEDED",
            message="COMPARISON_TABLE exceeds package max_columns.",
            details={
                "supplied_count": total_cols,
                "capacity": rule.max_columns,
                "kind": "columns",
            },
        )
    rows_out: list[dict[str, Any]] = []
    provenance: list[CellProvenanceRecord] = []
    for index, row in enumerate(request.rows):
        if row.parameter is None:
            _missing_cell_error(
                table_id=rule.table_id,
                row_index=index,
                column_id="parameter",
                path=row.provenance.path,
            )
        if len(row.option_values) != len(request.option_headers):
            raise_app_error(
                "TABLE_VALUES_INCOMPLETE",
                message="Comparison row option_values length must match option_headers.",
                details={
                    "row_index": index,
                    "expected": len(request.option_headers),
                    "found": len(row.option_values),
                },
            )
        if any(v is None for v in row.option_values):
            missing_i = next(i for i, v in enumerate(row.option_values) if v is None)
            _missing_cell_error(
                table_id=rule.table_id,
                row_index=index,
                column_id=f"option_{missing_i}",
                path=row.provenance.path,
            )
        values = tuple(str(v) for v in row.option_values)
        rows_out.append({"parameter": str(row.parameter), "values": list(values)})
        provenance.append(
            CellProvenanceRecord(
                table_id=rule.table_id,
                row_index=index,
                column_id="parameter",
                value=str(row.parameter),
                provenance=row.cell_provenance.get("parameter", row.provenance),
            )
        )
        for opt_i, header in enumerate(request.option_headers):
            col_key = f"option_{opt_i}"
            provenance.append(
                CellProvenanceRecord(
                    table_id=rule.table_id,
                    row_index=index,
                    column_id=col_key,
                    value=values[opt_i],
                    provenance=row.cell_provenance.get(col_key, row.provenance),
                )
            )
            # Keep human header path discoverable without changing STRUCTURED_TABLE_V1.
            _ = header
    return (
        {
            "option_headers": [h.strip() for h in request.option_headers],
            "rows": rows_out,
        },
        tuple(provenance),
    )


def _set_nested(target: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cursor: dict[str, Any] = target
    for part in parts[:-1]:
        next_node = cursor.get(part)
        if not isinstance(next_node, dict):
            next_node = {}
            cursor[part] = next_node
        cursor = next_node
    cursor[parts[-1]] = value


def _activate(
    request: StructuredTableRequest,
    policy: PackageStructuredTablePolicy,
    *,
    authorization: str,
) -> ActivatedStructuredTable:
    _assert_no_style_authority(request)
    rule = StructuredTableV1.model_validate(policy.locator)
    table_type = request.table_type or rule.table_type
    if table_type != rule.table_type:
        raise_app_error(
            "TABLE_TYPE_UNSUPPORTED",
            message="Request table_type does not match package-approved type for this anchor.",
            details={
                "requested": table_type,
                "package": rule.table_type,
                "binding_id": policy.binding_id,
            },
        )
    if rule.max_rows is not None and len(request.rows) > rule.max_rows:
        raise_app_error(
            "TABLE_CAPACITY_EXCEEDED",
            message="Requested row count exceeds package max_rows.",
            details={
                "supplied_count": len(request.rows),
                "capacity": rule.max_rows,
                "kind": "rows",
            },
        )

    if table_type == "KEY_VALUE_TABLE":
        payload, provenance = _build_key_value_payload(request, rule)
    elif table_type == "RECORD_TABLE":
        payload, provenance = _build_record_payload(request, rule)
    elif table_type == "COMPARISON_TABLE":
        payload, provenance = _build_comparison_payload(request, rule)
    else:
        raise_app_error(
            "TABLE_TYPE_UNSUPPORTED",
            message=f"Unsupported table type {table_type}.",
            details={"table_type": table_type},
        )

    return ActivatedStructuredTable(
        binding_id=policy.binding_id,
        slot_id=policy.slot_id,
        table_id=rule.table_id,
        table_type=table_type,
        collection_path=rule.collection_path,
        title=request.title,
        assembly_payload=payload,
        provenance=provenance,
        authorization=authorization,  # type: ignore[arg-type]
    )


def resolve_table_intents(
    requests: Sequence[StructuredTableRequest | TableIntent],
    policies: Sequence[PackageStructuredTablePolicy],
    *,
    base_facts: Mapping[str, Any] | None = None,
) -> ResolvedStructuredTablePlan:
    """Resolve explicit table intents against package-approved anchors.

    - Explicit ``requested=True`` authorizes tabular representation.
    - Without explicit request, a table is created only when the package
      policy sets ``table_rendered_by_default``.
    - Style/anchor/capacity come only from the package policy.
    - Missing cell values fail closed (never invented).
    """

    by_section = _policies_by_section(policies)
    activated: list[ActivatedStructuredTable] = []
    skipped: list[SkippedStructuredTable] = []
    claimed_sections: set[str] = set()

    for request in requests:
        section = request.target_semantic_section
        if not request.requested:
            skipped.append(
                SkippedStructuredTable(
                    semantic_section=section,
                    reason="NO_EXPLICIT_TABLE_REQUEST",
                    details={"requested": False},
                )
            )
            continue
        if section in claimed_sections:
            raise_app_error(
                "TABLE_REQUEST_DUPLICATE",
                message=f"Duplicate table request for section '{section}'.",
                details={"semantic_section": section},
            )
        policy = _match_policy(request, by_section.get(section, ()))
        activated.append(
            _activate(request, policy, authorization="USER_EXPLICIT_REQUEST")
        )
        claimed_sections.add(section)

    # Package-declared table-rendered sites with no matching explicit request.
    request_sections = {r.target_semantic_section for r in requests if r.requested}
    for policy in policies:
        if policy.semantic_section in request_sections:
            continue
        if not policy.table_rendered_by_default:
            skipped.append(
                SkippedStructuredTable(
                    semantic_section=policy.semantic_section,
                    reason="NO_EXPLICIT_REQUEST_AND_NO_PACKAGE_TABLE_POLICY",
                    details={
                        "slot_id": policy.slot_id,
                        "binding_id": policy.binding_id,
                    },
                )
            )
            continue
        # Package table-rendered requires a request payload elsewhere; without
        # rows we cannot invent content. Mark skipped-incomplete.
        skipped.append(
            SkippedStructuredTable(
                semantic_section=policy.semantic_section,
                reason="PACKAGE_TABLE_RENDERED_NEEDS_VALUES",
                details={
                    "slot_id": policy.slot_id,
                    "hint": "Supply StructuredTableRequest with requested=True and rows.",
                },
            )
        )

    assembly_facts: dict[str, Any] = deepcopy(dict(base_facts or {}))
    all_provenance: list[CellProvenanceRecord] = []
    for item in activated:
        _set_nested(assembly_facts, item.collection_path, item.assembly_payload)
        all_provenance.extend(item.provenance)

    return ResolvedStructuredTablePlan(
        activated=tuple(activated),
        skipped=tuple(skipped),
        assembly_facts=assembly_facts,
        provenance=tuple(all_provenance),
    )


def validate_against_structured_table_v1(
    plan: ResolvedStructuredTablePlan,
    policies: Sequence[PackageStructuredTablePolicy],
) -> None:
    """Fail closed by projecting through the real STRUCTURED_TABLE_V1 projector."""

    policy_by_binding = {p.binding_id: p for p in policies}
    for item in plan.activated:
        policy = policy_by_binding.get(item.binding_id)
        if policy is None:
            raise_app_error(
                "TABLE_ANCHOR_UNRESOLVED",
                message="Activated table has no matching package policy.",
                details={"binding_id": item.binding_id},
            )
        binding = binding_from_policy(policy)
        try:
            project_structured_table(binding, plan.assembly_facts)
        except AssemblyError as error:
            code = error.code
            if code == "TEMPLATE_CAPACITY_EXCEEDED":
                app_code = "TABLE_CAPACITY_EXCEEDED"
            elif code == "STRUCTURED_TABLE_WIDTH_OVERFLOW":
                app_code = "TABLE_WIDTH_OVERFLOW"
            elif code == "STRUCTURED_TABLE_ANCHOR_INVALID":
                app_code = "TABLE_ANCHOR_UNRESOLVED"
            else:
                app_code = "TABLE_ASSEMBLY_REJECTED"
            raise_app_error(
                app_code,
                message=f"STRUCTURED_TABLE_V1 rejected the table plan ({code}).",
                details={"engine_code": code, **dict(error.details or {})},
            )
