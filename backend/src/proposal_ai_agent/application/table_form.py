"""Parse proposal form fields into StructuredTableRequest (no style/OOXML)."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from proposal_ai_agent.template_architecture.assembly_contracts import StructuredTableV1
from proposal_ai_agent.template_architecture.models import TemplatePackage

from .contracts import (
    PackageStructuredTablePolicy,
    StructuredTableColumnRequest,
    StructuredTableRequest,
    StructuredTableRowRequest,
    TableValueProvenance,
)
from .services.exceptions import ApplicationException, raise_app_error
from .table_intent import (
    resolve_table_intents,
    validate_against_structured_table_v1,
)

__all__ = [
    "parse_table_intents_from_form",
    "policies_from_package",
    "merge_table_intents_into_facts",
    "validate_table_intents_for_package",
    "table_sites_for_template",
    "serialize_table_intents_for_form",
    "humanize_table_error",
]


def _form_get(form: Mapping[str, Any], key: str, default: str = "") -> str:
    value = form.get(key, default)
    if value is None:
        return default
    if isinstance(value, (list, tuple)):
        value = value[0] if value else default
    return str(value).strip()


def _form_truthy(form: Mapping[str, Any], key: str) -> bool:
    raw = _form_get(form, key).lower()
    return raw in {"1", "true", "on", "yes"}


def _table_indices(form: Mapping[str, Any]) -> list[int]:
    indices: set[int] = set()
    for key in form.keys():
        text = str(key)
        if not text.startswith("table_"):
            continue
        parts = text.split("_")
        if len(parts) < 3:
            continue
        if parts[1].isdigit():
            indices.add(int(parts[1]))
    return sorted(indices)


def policies_from_package(package: TemplatePackage) -> list[PackageStructuredTablePolicy]:
    """Package-owned STRUCTURED_TABLE_V1 destinations only."""

    policies: list[PackageStructuredTablePolicy] = []
    for binding in package.bindings:
        if binding.operation != "STRUCTURED_TABLE_V1":
            continue
        StructuredTableV1.model_validate(binding.locator)
        policies.append(
            PackageStructuredTablePolicy(
                semantic_section=binding.slot_id,
                slot_id=binding.slot_id,
                binding_id=binding.binding_id,
                table_rendered_by_default=False,
                locator=dict(binding.locator),
            )
        )
    return policies


def table_sites_for_template(package: TemplatePackage) -> list[dict[str, str]]:
    """UI options: package-approved sections only (no free-form insertion)."""

    sites: list[dict[str, str]] = []
    for policy in policies_from_package(package):
        rule = StructuredTableV1.model_validate(policy.locator)
        sites.append(
            {
                "semantic_section": policy.semantic_section,
                "slot_id": policy.slot_id,
                "table_id": rule.table_id,
                "table_type": rule.table_type,
                "label": f"{policy.semantic_section} ({rule.table_type})",
            }
        )
    return sites


def _parse_one_table(form: Mapping[str, Any], index: int) -> StructuredTableRequest | None:
    prefix = f"table_{index}_"
    if not _form_truthy(form, f"{prefix}enabled"):
        return None

    table_type = _form_get(form, f"{prefix}type")
    section = _form_get(form, f"{prefix}section")
    title = _form_get(form, f"{prefix}title") or None

    if not section:
        raise_app_error(
            "TABLE_ANCHOR_UNRESOLVED",
            message="Choose a package-approved table destination section.",
            details={"table_index": index},
        )
    if table_type not in {"KEY_VALUE_TABLE", "RECORD_TABLE", "COMPARISON_TABLE"}:
        raise_app_error(
            "TABLE_TYPE_UNSUPPORTED",
            message="Select KEY_VALUE, RECORD, or COMPARISON table type.",
            details={"table_index": index, "requested_type": table_type or None},
        )

    if table_type == "KEY_VALUE_TABLE":
        rows = _parse_key_value_rows(form, index)
    elif table_type == "RECORD_TABLE":
        columns, rows = _parse_record(form, index)
        return StructuredTableRequest(
            requested=True,
            table_type=table_type,
            title=title,
            target_semantic_section=section,
            columns=columns,
            rows=rows,
        )
    else:
        option_headers, rows = _parse_comparison(form, index)
        return StructuredTableRequest(
            requested=True,
            table_type=table_type,
            title=title,
            target_semantic_section=section,
            option_headers=option_headers,
            rows=rows,
        )

    return StructuredTableRequest(
        requested=True,
        table_type=table_type,
        title=title,
        target_semantic_section=section,
        rows=rows,
    )


def _parse_key_value_rows(
    form: Mapping[str, Any], index: int
) -> tuple[StructuredTableRowRequest, ...]:
    row_indices = _indexed_children(form, f"table_{index}_row_", ("parameter", "value"))
    if not row_indices:
        raise_app_error(
            "TABLE_VALUES_INCOMPLETE",
            message="Add at least one table row with Parameter and Value.",
            details={"table_index": index, "kind": "rows"},
        )
    rows: list[StructuredTableRowRequest] = []
    for row_i in row_indices:
        parameter = _form_get(form, f"table_{index}_row_{row_i}_parameter")
        value = _form_get(form, f"table_{index}_row_{row_i}_value")
        if not parameter and not value:
            continue
        if not parameter or not value:
            raise_app_error(
                "TABLE_VALUES_INCOMPLETE",
                message="Each key/value row needs both Parameter and Value.",
                details={"table_index": index, "row_index": row_i},
            )
        path = f"ui.table[{index}].rows[{row_i}]"
        rows.append(
            StructuredTableRowRequest(
                cells={"parameter": parameter, "value": value},
                provenance=TableValueProvenance(source="USER_INPUT", path=path),
            )
        )
    if not rows:
        raise_app_error(
            "TABLE_VALUES_INCOMPLETE",
            message="Add at least one table row with Parameter and Value.",
            details={"table_index": index, "kind": "rows"},
        )
    return tuple(rows)


def _parse_record(
    form: Mapping[str, Any], index: int
) -> tuple[tuple[StructuredTableColumnRequest, ...], tuple[StructuredTableRowRequest, ...]]:
    col_indices = _indexed_children(form, f"table_{index}_col_", ("id", "header"))
    if not col_indices:
        raise_app_error(
            "TABLE_COLUMNS_REQUIRED",
            message="RECORD tables need at least one column.",
            details={"table_index": index},
        )
    columns: list[StructuredTableColumnRequest] = []
    for col_i in col_indices:
        col_id = _form_get(form, f"table_{index}_col_{col_i}_id")
        header = _form_get(form, f"table_{index}_col_{col_i}_header") or col_id
        if not col_id:
            raise_app_error(
                "TABLE_COLUMNS_REQUIRED",
                message="Each RECORD column needs a column id.",
                details={"table_index": index, "column_index": col_i},
            )
        columns.append(StructuredTableColumnRequest(column_id=col_id, header=header))

    row_indices = sorted(
        {
            int(parts[3])
            for key in form.keys()
            if (parts := str(key).split("_"))
            and len(parts) >= 5
            and parts[0] == "table"
            and parts[1] == str(index)
            and parts[2] == "row"
            and parts[3].isdigit()
            and parts[4] == "cell"
        }
    )
    if not row_indices:
        raise_app_error(
            "TABLE_VALUES_INCOMPLETE",
            message="Add at least one RECORD table row.",
            details={"table_index": index, "kind": "rows"},
        )
    rows: list[StructuredTableRowRequest] = []
    for row_i in row_indices:
        cells: dict[str, str | None] = {}
        empty = True
        for column in columns:
            raw = _form_get(form, f"table_{index}_row_{row_i}_cell_{column.column_id}")
            if raw:
                empty = False
            cells[column.column_id] = raw or None
        if empty:
            continue
        if any(cells[c.column_id] is None for c in columns):
            raise_app_error(
                "TABLE_VALUES_INCOMPLETE",
                message="Fill every cell in each RECORD row — missing values are not invented.",
                details={"table_index": index, "row_index": row_i},
            )
        path = f"ui.table[{index}].rows[{row_i}]"
        rows.append(
            StructuredTableRowRequest(
                cells=cells,
                provenance=TableValueProvenance(source="USER_INPUT", path=path),
            )
        )
    if not rows:
        raise_app_error(
            "TABLE_VALUES_INCOMPLETE",
            message="Add at least one RECORD table row.",
            details={"table_index": index, "kind": "rows"},
        )
    return tuple(columns), tuple(rows)


def _parse_comparison(
    form: Mapping[str, Any], index: int
) -> tuple[tuple[str, ...], tuple[StructuredTableRowRequest, ...]]:
    opt_indices = sorted(
        {
            int(parts[3])
            for key in form.keys()
            if (parts := str(key).split("_"))
            and len(parts) >= 4
            and parts[0] == "table"
            and parts[1] == str(index)
            and parts[2] == "option"
            and parts[3].isdigit()
        }
    )
    headers: list[str] = []
    for opt_i in opt_indices:
        header = _form_get(form, f"table_{index}_option_{opt_i}")
        if header:
            headers.append(header)
    if len(headers) < 2:
        raise_app_error(
            "TABLE_COLUMNS_REQUIRED",
            message="COMPARISON tables need at least two option columns.",
            details={"table_index": index, "found": len(headers)},
        )

    row_indices = sorted(
        {
            int(parts[3])
            for key in form.keys()
            if (parts := str(key).split("_"))
            and len(parts) >= 5
            and parts[0] == "table"
            and parts[1] == str(index)
            and parts[2] == "row"
            and parts[3].isdigit()
            and parts[4] in {"parameter", "opt"}
        }
    )
    if not row_indices:
        raise_app_error(
            "TABLE_VALUES_INCOMPLETE",
            message="Add at least one COMPARISON table row.",
            details={"table_index": index, "kind": "rows"},
        )
    rows: list[StructuredTableRowRequest] = []
    for row_i in row_indices:
        parameter = _form_get(form, f"table_{index}_row_{row_i}_parameter")
        values: list[str | None] = []
        for opt_i, _header in enumerate(headers):
            # Option indices in form may be sparse; map by header order from opt_indices.
            form_opt_i = opt_indices[opt_i]
            raw = _form_get(form, f"table_{index}_row_{row_i}_opt_{form_opt_i}")
            values.append(raw or None)
        if not parameter and all(v is None for v in values):
            continue
        if not parameter or any(v is None for v in values):
            raise_app_error(
                "TABLE_VALUES_INCOMPLETE",
                message="Each comparison row needs a parameter and a value for every option.",
                details={"table_index": index, "row_index": row_i},
            )
        path = f"ui.table[{index}].rows[{row_i}]"
        rows.append(
            StructuredTableRowRequest(
                parameter=parameter,
                option_values=tuple(values),
                provenance=TableValueProvenance(source="USER_INPUT", path=path),
            )
        )
    if not rows:
        raise_app_error(
            "TABLE_VALUES_INCOMPLETE",
            message="Add at least one COMPARISON table row.",
            details={"table_index": index, "kind": "rows"},
        )
    return tuple(headers), tuple(rows)


def _indexed_children(
    form: Mapping[str, Any], prefix: str, suffixes: Sequence[str]
) -> list[int]:
    """Collect numeric indices for keys like prefix{i}_suffix."""

    indices: set[int] = set()
    for key in form.keys():
        text = str(key)
        if not text.startswith(prefix):
            continue
        rest = text[len(prefix) :]
        head, _, tail = rest.partition("_")
        if head.isdigit() and (not suffixes or any(tail == s or tail.startswith(s) for s in suffixes)):
            indices.add(int(head))
        elif head.isdigit() and not suffixes:
            indices.add(int(head))
    # Also accept bare index presence via any matching suffix scan
    if not indices:
        for key in form.keys():
            text = str(key)
            if not text.startswith(prefix):
                continue
            rest = text[len(prefix) :]
            head = rest.split("_", 1)[0]
            if head.isdigit():
                indices.add(int(head))
    return sorted(indices)


def parse_table_intents_from_form(
    form: Mapping[str, Any],
) -> tuple[StructuredTableRequest, ...]:
    """Map normal HTML form fields → StructuredTableRequest.

    Returns an empty tuple when no table is enabled (existing flow unchanged).
    Rejects style/anchor internals if smuggled via unexpected keys.
    """

    forbidden_tokens = (
        "style_profile",
        "anchor_sha",
        "anchor_hash",
        "body_child",
        "insertion_mode",
        "prototype_table",
        "prototype_index",
        "width_policy",
        "min_column_width",
        "available_content_width",
        "ooxml",
        "tblborders",
        "tbl_borders",
        "border_color",
        "shading",
        "font_color",
        "cant_split",
    )
    forbidden_hits = [
        str(key)
        for key in form.keys()
        if any(token in str(key).lower() for token in forbidden_tokens)
    ]
    if forbidden_hits:
        raise_app_error(
            "TABLE_STYLE_FORBIDDEN",
            message="Table appearance and placement are controlled by the template package.",
            details={"forbidden_fields": forbidden_hits[:12]},
        )

    intents: list[StructuredTableRequest] = []
    for index in _table_indices(form):
        item = _parse_one_table(form, index)
        if item is not None:
            intents.append(item)
    # Deterministic order by form index; re-serialize later renumbers 0..n-1.
    return tuple(intents)


def merge_table_intents_into_facts(
    *,
    prepared_facts: Mapping[str, Any],
    intents: Sequence[StructuredTableRequest],
    package: TemplatePackage,
) -> dict[str, Any]:
    """Derive an assembly mapping for STRUCTURED_TABLE_V1 presentation.

    ``table_intents`` are presentation intent only — not ProjectFacts authority.
    Always returns a deep-copied derived mapping. Never mutates ``prepared_facts``.
    When ``intents`` is empty, returns a shallow ``dict`` copy of the input (no
    table keys added) so callers can skip this path for byte-equivalent no-table
    behavior.
    """

    from copy import deepcopy

    if not intents:
        return dict(prepared_facts)
    # Freeze a snapshot so nested mutations cannot touch the caller's object.
    canonical_snapshot = deepcopy(dict(prepared_facts))
    policies = policies_from_package(package)
    plan = resolve_table_intents(intents, policies, base_facts=canonical_snapshot)
    validate_against_structured_table_v1(plan, policies)
    # plan.assembly_facts is already a deepcopy overlay; return it as presentation mapping.
    return plan.assembly_facts


def validate_table_intents_for_package(
    *,
    prepared_facts: Mapping[str, Any],
    intents: Sequence[StructuredTableRequest],
    package: TemplatePackage,
) -> None:
    """Fail-closed package validation without promoting intents into ProjectFacts."""

    if not intents:
        return
    merge_table_intents_into_facts(
        prepared_facts=prepared_facts,
        intents=intents,
        package=package,
    )


def serialize_table_intents_for_form(
    intents: Sequence[StructuredTableRequest],
) -> list[dict[str, Any]]:
    """Template context: rebuild editor state / hidden carry-forward fields.

    Indices are renumbered 0..n-1 in submission order so removed tables leave no gaps
    and Generate POST reconstructs the same ordered intents.
    """

    serialized: list[dict[str, Any]] = []
    for index, intent in enumerate(intents):
        entry: dict[str, Any] = {
            "index": index,
            "enabled": True,
            "type": intent.table_type,
            "section": intent.target_semantic_section,
            "title": intent.title or "",
            "request_id": f"table_req_{index}",
            "rows": [],
            "columns": [],
            "options": list(intent.option_headers),
        }
        if intent.table_type == "COMPARISON_TABLE":
            for row in intent.rows:
                entry["rows"].append(
                    {
                        "parameter": row.parameter or "",
                        "values": list(row.option_values),
                    }
                )
        else:
            for row in intent.rows:
                entry["rows"].append(dict(row.cells))
            if intent.columns:
                entry["columns"] = [
                    {"id": c.column_id, "header": c.header} for c in intent.columns
                ]
        serialized.append(entry)
    return serialized


def humanize_table_error(error: ApplicationException) -> str:
    """Prefer mapper message; append a short detail when helpful."""

    message = error.error.message
    details = error.error.details or {}
    if error.error.code == "TABLE_CAPACITY_EXCEEDED":
        kind = details.get("kind") or "capacity"
        capacity = details.get("capacity")
        supplied = details.get("supplied_count")
        if capacity is not None and supplied is not None:
            return f"{message} ({kind}: {supplied} requested, max {capacity})."
    if error.error.code == "TABLE_ANCHOR_UNRESOLVED":
        section = details.get("semantic_section")
        if section:
            return f"{message} (section: {section})."
    return message
