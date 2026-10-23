"""Certified STRUCTURED_TABLE_V1 assembly for the existing OOXML binder.

Not a separate table engine: BindingIR → prepare/project/apply → mutate_package_xml.
Style is cloned from a package-certified prototype; the LLM never supplies OOXML.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from lxml import etree

from .assembly_contracts import (
    KEY_VALUE_DEFAULT_COLUMNS,
    StructuredTableColumnV1,
    StructuredTableV1,
)
from .repeat_rows import AssemblyError, NS, W, fingerprint

# Minimum readable column width used by BDIL_STANDARD_TABLE_V1 capacity checks.
_PROFILE_MIN_COL = {
    "BDIL_STANDARD_TABLE_V1": 720,
}


@dataclass(frozen=True)
class StructuredTableProjection:
    """Deterministic matrix ready for OOXML apply."""

    headers: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    remove: bool = False


def _text(node) -> str:
    return "".join(node.xpath(".//w:t/text()", namespaces=NS))


def _body_children(root):
    body = root.find("w:body", NS)
    if body is None:
        raise AssemblyError(
            "STRUCTURED_TABLE_ANCHOR_INVALID",
            {"differences": ["document body is absent"]},
        )
    return body, [c for c in body if etree.QName(c).localname != "sectPr"]


def _resolve_path(facts: Mapping, path: str) -> Any:
    value: Any = facts
    try:
        for part in path.split("."):
            value = value[part] if isinstance(value, Mapping) else value[int(part)]
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise AssemblyError("STRUCTURED_TABLE_NEEDS_INPUT", {"path": path}) from error
    return value


def _effective_columns(rule: StructuredTableV1) -> tuple[StructuredTableColumnV1, ...]:
    if rule.table_type == "KEY_VALUE_TABLE":
        return rule.columns or KEY_VALUE_DEFAULT_COLUMNS
    return rule.columns


def _validate_style_profile(table, rule: StructuredTableV1) -> list[str]:
    """BDIL_STANDARD_TABLE_V1 requires a cloneable bordered header+body prototype."""
    errors: list[str] = []
    if rule.style_profile != "BDIL_STANDARD_TABLE_V1":
        errors.append(f"unsupported style profile {rule.style_profile}")
        return errors
    tbl_pr = table.find("w:tblPr", NS)
    if tbl_pr is None:
        errors.append("prototype missing tblPr")
    elif tbl_pr.find("w:tblW", NS) is None:
        errors.append("prototype missing tblW")
    grid = table.find("w:tblGrid", NS)
    if grid is None or not grid.findall("w:gridCol", NS):
        errors.append("prototype missing tblGrid")
    rows = table.findall("w:tr", NS)
    if rule.header_row and len(rows) < 2:
        errors.append("prototype requires header row + body prototype row")
    elif not rows:
        errors.append("prototype has no rows")
    if rows:
        header = rows[0]
        has_shading = bool(
            header.xpath(".//w:tcPr/w:shd|.//w:shd", namespaces=NS)
            or (tbl_pr is not None and tbl_pr.find("w:shd", NS) is not None)
        )
        if not has_shading:
            errors.append("prototype header missing shading for BDIL_STANDARD_TABLE_V1")
        if any(cell.findall(".//w:tbl", NS) for cell in table.findall(".//w:tc", NS)):
            errors.append("nested tables are unsupported in V1")
        for name in ("gridSpan", "vMerge", "hMerge"):
            if table.findall(f".//w:{name}", NS):
                errors.append(f"merged cells ({name}) are unsupported in V1")
        has_border = bool(
            table.xpath(".//w:tblBorders|.//w:tcBorders|.//w:tcPr/w:tcBorders", namespaces=NS)
        )
        if not has_border:
            errors.append("prototype missing borders for BDIL_STANDARD_TABLE_V1")
    return errors


def prepare_structured_table(root, binding):
    """Verify certified anchor + prototype style before mutation."""
    rule = StructuredTableV1.model_validate(binding.locator)
    body, children = _body_children(root)
    if rule.body_child_index >= len(children):
        raise AssemblyError(
            "STRUCTURED_TABLE_ANCHOR_INVALID",
            {"table_id": rule.table_id, "differences": ["body_child_index is absent"]},
        )
    anchor = children[rule.body_child_index]
    if fingerprint(anchor) != rule.anchor_sha256:
        raise AssemblyError(
            "STRUCTURED_TABLE_ANCHOR_INVALID",
            {
                "table_id": rule.table_id,
                "differences": ["anchor fingerprint changed"],
                "expected": rule.anchor_sha256,
                "actual": fingerprint(anchor),
            },
        )
    tables = root.xpath(".//w:tbl", namespaces=NS)
    if rule.prototype_table_index >= len(tables):
        raise AssemblyError(
            "STRUCTURED_TABLE_STYLE_MISSING",
            {"table_id": rule.table_id, "differences": ["prototype table locator is absent"]},
        )
    prototype = tables[rule.prototype_table_index]
    if fingerprint(prototype) != rule.prototype_table_sha256:
        raise AssemblyError(
            "STRUCTURED_TABLE_STYLE_MISSING",
            {
                "table_id": rule.table_id,
                "differences": ["prototype table fingerprint changed"],
                "expected": rule.prototype_table_sha256,
                "actual": fingerprint(prototype),
            },
        )
    style_errors = _validate_style_profile(prototype, rule)
    if style_errors:
        raise AssemblyError(
            "STRUCTURED_TABLE_STYLE_MISSING",
            {"table_id": rule.table_id, "differences": style_errors},
        )
    columns = _effective_columns(rule)
    if not columns and rule.table_type != "COMPARISON_TABLE":
        raise AssemblyError(
            "STRUCTURED_TABLE_INVALID_COLUMNS",
            {"table_id": rule.table_id, "differences": ["zero columns"]},
        )
    return rule, body, children, anchor, prototype


def project_structured_table(binding, facts: Mapping) -> StructuredTableProjection:
    """Deterministic matrix from USER_FACT payload. No LLM OOXML."""
    rule = StructuredTableV1.model_validate(binding.locator)
    try:
        payload = _resolve_path(facts, rule.collection_path)
    except AssemblyError:
        if rule.empty_policy == "NEEDS_INPUT":
            raise
        if rule.empty_policy == "REMOVE_TABLE":
            return StructuredTableProjection(headers=(), rows=(), remove=True)
        return StructuredTableProjection(headers=(), rows=(), remove=False)

    if payload is None:
        if rule.empty_policy == "NEEDS_INPUT":
            raise AssemblyError("STRUCTURED_TABLE_NEEDS_INPUT", {"path": rule.collection_path})
        if rule.empty_policy == "REMOVE_TABLE":
            return StructuredTableProjection(headers=(), rows=(), remove=True)
        return StructuredTableProjection(headers=(), rows=(), remove=False)

    if not isinstance(payload, Mapping):
        raise AssemblyError(
            "STRUCTURED_TABLE_INVALID_PAYLOAD",
            {"path": rule.collection_path, "differences": ["payload must be an object"]},
        )

    rows_raw = payload.get("rows", [])
    if rows_raw is None:
        rows_raw = []
    if not isinstance(rows_raw, (list, tuple)):
        raise AssemblyError(
            "STRUCTURED_TABLE_INVALID_PAYLOAD",
            {"path": rule.collection_path, "differences": ["rows must be a list"]},
        )

    if not rows_raw:
        if rule.empty_policy == "NEEDS_INPUT":
            raise AssemblyError("STRUCTURED_TABLE_NEEDS_INPUT", {"path": rule.collection_path})
        if rule.empty_policy == "REMOVE_TABLE":
            return StructuredTableProjection(headers=(), rows=(), remove=True)
        columns = _effective_columns(rule)
        return StructuredTableProjection(
            headers=tuple(c.header for c in columns),
            rows=(),
            remove=False,
        )

    if rule.max_rows is not None and len(rows_raw) > rule.max_rows:
        raise AssemblyError(
            "TEMPLATE_CAPACITY_EXCEEDED",
            {
                "path": rule.collection_path,
                "supplied_count": len(rows_raw),
                "capacity": rule.max_rows,
                "kind": "rows",
            },
        )

    if rule.table_type == "COMPARISON_TABLE":
        return _project_comparison(rule, rows_raw, payload)

    columns = _effective_columns(rule)
    if not columns:
        raise AssemblyError(
            "STRUCTURED_TABLE_INVALID_COLUMNS",
            {"table_id": rule.table_id, "differences": ["zero columns"]},
        )
    headers = tuple(c.header for c in columns)
    matrix = []
    for index, item in enumerate(rows_raw):
        matrix.append(_row_from_item(item, columns, index=index, path=rule.collection_path))
    _assert_width_capacity(rule, len(headers))
    return StructuredTableProjection(headers=headers, rows=tuple(matrix))


def _project_comparison(rule, rows_raw, payload) -> StructuredTableProjection:
    option_headers = payload.get("option_headers")
    if not isinstance(option_headers, (list, tuple)) or not option_headers:
        raise AssemblyError(
            "STRUCTURED_TABLE_INVALID_COLUMNS",
            {"table_id": rule.table_id, "differences": ["option_headers required"]},
        )
    if any(not isinstance(h, str) or not h.strip() for h in option_headers):
        raise AssemblyError(
            "STRUCTURED_TABLE_INVALID_COLUMNS",
            {"table_id": rule.table_id, "differences": ["option headers must be non-empty strings"]},
        )
    parameter = rule.columns[0]
    total_cols = 1 + len(option_headers)
    if rule.max_columns is not None and total_cols > rule.max_columns:
        raise AssemblyError(
            "TEMPLATE_CAPACITY_EXCEEDED",
            {
                "path": rule.collection_path,
                "supplied_count": total_cols,
                "capacity": rule.max_columns,
                "kind": "columns",
            },
        )
    headers = (parameter.header, *(h.strip() for h in option_headers))
    matrix = []
    for index, item in enumerate(rows_raw):
        if not isinstance(item, Mapping):
            raise AssemblyError(
                "STRUCTURED_TABLE_INVALID_PAYLOAD",
                {"path": rule.collection_path, "index": index, "differences": ["row must be object"]},
            )
        parameter_value = item.get("parameter")
        values = item.get("values")
        if parameter_value is None or not isinstance(values, (list, tuple)):
            raise AssemblyError(
                "STRUCTURED_TABLE_INVALID_PAYLOAD",
                {
                    "path": rule.collection_path,
                    "index": index,
                    "differences": ["comparison row requires parameter + values list"],
                },
            )
        if len(values) != len(option_headers):
            raise AssemblyError(
                "STRUCTURED_TABLE_ROW_LENGTH_MISMATCH",
                {
                    "path": rule.collection_path,
                    "index": index,
                    "expected": len(option_headers),
                    "found": len(values),
                },
            )
        matrix.append((str(parameter_value), *(str(v) for v in values)))
    _assert_width_capacity(rule, len(headers))
    return StructuredTableProjection(headers=headers, rows=tuple(matrix))


def _row_from_item(
    item: Any,
    columns: Sequence[StructuredTableColumnV1],
    *,
    index: int,
    path: str,
) -> tuple[str, ...]:
    if isinstance(item, Mapping):
        cells = item.get("cells") if isinstance(item.get("cells"), Mapping) else item
        values = []
        for column in columns:
            if column.column_id not in cells:
                raise AssemblyError(
                    "STRUCTURED_TABLE_INVALID_PAYLOAD",
                    {
                        "path": path,
                        "index": index,
                        "differences": [f"missing cell {column.column_id}"],
                    },
                )
            values.append("" if cells[column.column_id] is None else str(cells[column.column_id]))
        return tuple(values)
    if isinstance(item, (list, tuple)):
        if len(item) != len(columns):
            raise AssemblyError(
                "STRUCTURED_TABLE_ROW_LENGTH_MISMATCH",
                {
                    "path": path,
                    "index": index,
                    "expected": len(columns),
                    "found": len(item),
                },
            )
        return tuple("" if v is None else str(v) for v in item)
    raise AssemblyError(
        "STRUCTURED_TABLE_INVALID_PAYLOAD",
        {"path": path, "index": index, "differences": ["row must be object or list"]},
    )


def _assert_width_capacity(rule: StructuredTableV1, column_count: int) -> None:
    if column_count < 1:
        raise AssemblyError(
            "STRUCTURED_TABLE_INVALID_COLUMNS",
            {"table_id": rule.table_id, "differences": ["zero columns"]},
        )
    if rule.max_columns is not None and column_count > rule.max_columns:
        raise AssemblyError(
            "TEMPLATE_CAPACITY_EXCEEDED",
            {
                "path": rule.collection_path,
                "supplied_count": column_count,
                "capacity": rule.max_columns,
                "kind": "columns",
            },
        )
    min_width = max(rule.min_column_width_twips, _PROFILE_MIN_COL.get(rule.style_profile, 720))
    needed = column_count * min_width
    if needed > rule.available_content_width_twips:
        raise AssemblyError(
            "STRUCTURED_TABLE_WIDTH_OVERFLOW",
            {
                "table_id": rule.table_id,
                "column_count": column_count,
                "min_column_width_twips": min_width,
                "needed_twips": needed,
                "available_content_width_twips": rule.available_content_width_twips,
            },
        )


def _set_cell_text(cell, text: str) -> None:
    """Replace visible text in the first paragraph/run; preserve cell/paragraph/run props."""
    paragraphs = cell.findall("w:p", NS)
    if not paragraphs:
        paragraph = etree.SubElement(cell, f"{{{W}}}p")
        run = etree.SubElement(paragraph, f"{{{W}}}r")
        node = etree.SubElement(run, f"{{{W}}}t")
        node.text = text
        node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        return
    paragraph = paragraphs[0]
    runs = paragraph.findall("w:r", NS)
    if not runs:
        run = etree.SubElement(paragraph, f"{{{W}}}r")
        node = etree.SubElement(run, f"{{{W}}}t")
        node.text = text
        node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        return
    texts = runs[0].findall("w:t", NS)
    if not texts:
        node = etree.SubElement(runs[0], f"{{{W}}}t")
        node.text = text
        node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    else:
        texts[0].text = text
        texts[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        for extra in texts[1:]:
            extra.text = ""
    for run in runs[1:]:
        for node in run.findall("w:t", NS):
            node.text = ""
    for paragraph in paragraphs[1:]:
        for node in paragraph.xpath(".//w:t", namespaces=NS):
            node.text = ""


def _apply_row_split_policy(row, policy: str) -> None:
    if policy == "INHERIT_TEMPLATE":
        return
    props = row.find("w:trPr", NS)
    if props is None:
        props = etree.Element(f"{{{W}}}trPr")
        row.insert(0, props)
    for node in props.findall("w:cantSplit", NS):
        props.remove(node)
    if policy == "KEEP_ROW_TOGETHER":
        etree.SubElement(props, f"{{{W}}}cantSplit")


def _grid_widths(prototype, rule: StructuredTableV1, column_count: int) -> list[str]:
    grid = prototype.find("w:tblGrid", NS)
    proto_widths = [int(w) for w in grid.xpath("./w:gridCol/@w:w", namespaces=NS)]
    if rule.width_policy == "CLONE_PROTOTYPE" and len(proto_widths) == column_count:
        return [str(w) for w in proto_widths]
    total = rule.available_content_width_twips
    if rule.width_policy == "CLONE_PROTOTYPE" and proto_widths:
        total = sum(proto_widths)
    if total < column_count * rule.min_column_width_twips:
        raise AssemblyError(
            "STRUCTURED_TABLE_WIDTH_OVERFLOW",
            {
                "table_id": rule.table_id,
                "column_count": column_count,
                "available_content_width_twips": total,
                "min_column_width_twips": rule.min_column_width_twips,
            },
        )
    base = total // column_count
    widths = [base] * column_count
    widths[-1] = total - base * (column_count - 1)
    return [str(w) for w in widths]


def _clone_row_template(prototype_row, column_count: int):
    """Clone a prototype row and expand/shrink cells while preserving per-cell style DNA."""
    cells = prototype_row.findall("w:tc", NS)
    if not cells:
        raise AssemblyError(
            "STRUCTURED_TABLE_STYLE_MISSING",
            {"differences": ["prototype row has no cells"]},
        )
    row = etree.Element(f"{{{W}}}tr")
    tr_pr = prototype_row.find("w:trPr", NS)
    if tr_pr is not None:
        row.append(deepcopy(tr_pr))
    for index in range(column_count):
        source = cells[min(index, len(cells) - 1)]
        row.append(deepcopy(source))
    return row


def _set_cell_width(cell, width: str) -> None:
    props = cell.find("w:tcPr", NS)
    if props is None:
        props = etree.Element(f"{{{W}}}tcPr")
        cell.insert(0, props)
    tc_w = props.find("w:tcW", NS)
    if tc_w is None:
        tc_w = etree.SubElement(props, f"{{{W}}}tcW")
    tc_w.set(f"{{{W}}}w", width)
    tc_w.set(f"{{{W}}}type", "dxa")


def _build_table(prototype, rule: StructuredTableV1, projection: StructuredTableProjection):
    column_count = len(projection.headers)
    widths = _grid_widths(prototype, rule, column_count)
    table = etree.Element(f"{{{W}}}tbl")
    tbl_pr = prototype.find("w:tblPr", NS)
    if tbl_pr is not None:
        cloned_pr = deepcopy(tbl_pr)
        tbl_w = cloned_pr.find("w:tblW", NS)
        if tbl_w is not None and rule.width_policy == "DISTRIBUTE_CONTENT_WIDTH":
            tbl_w.set(f"{{{W}}}w", str(rule.available_content_width_twips))
            tbl_w.set(f"{{{W}}}type", "dxa")
        table.append(cloned_pr)
    grid = etree.SubElement(table, f"{{{W}}}tblGrid")
    for width in widths:
        col = etree.SubElement(grid, f"{{{W}}}gridCol")
        col.set(f"{{{W}}}w", width)

    proto_rows = prototype.findall("w:tr", NS)
    header_proto = proto_rows[0]
    body_proto = proto_rows[1] if len(proto_rows) > 1 else proto_rows[0]

    if rule.header_row:
        header = _clone_row_template(header_proto, column_count)
        for cell, text, width in zip(header.findall("w:tc", NS), projection.headers, widths):
            _set_cell_width(cell, width)
            _set_cell_text(cell, text)
        table.append(header)

    for row_values in projection.rows:
        if len(row_values) != column_count:
            raise AssemblyError(
                "STRUCTURED_TABLE_ROW_LENGTH_MISMATCH",
                {"expected": column_count, "found": len(row_values)},
            )
        row = _clone_row_template(body_proto, column_count)
        _apply_row_split_policy(row, rule.row_split_policy)
        for cell, text, width in zip(row.findall("w:tc", NS), row_values, widths):
            _set_cell_width(cell, width)
            _set_cell_text(cell, text)
        table.append(row)
    return table


def apply_structured_table(prepared, projection: StructuredTableProjection) -> None:
    """Insert or remove the structured table at the certified anchor."""
    rule, body, _children, anchor, prototype = prepared
    if projection.remove:
        if rule.insertion_mode == "REPLACE_BODY_CHILD":
            body.remove(anchor)
        return
    # Optional empty: leave the certified anchor untouched (no header-only table).
    if rule.empty_policy == "KEEP_ANCHOR" and not projection.rows:
        return
    if not projection.headers:
        raise AssemblyError(
            "STRUCTURED_TABLE_INVALID_COLUMNS",
            {"table_id": rule.table_id, "differences": ["zero columns"]},
        )
    if fingerprint(anchor) != rule.anchor_sha256:
        raise AssemblyError(
            "STRUCTURED_TABLE_ANCHOR_INVALID",
            {"table_id": rule.table_id, "differences": ["anchor fingerprint changed before apply"]},
        )
    if fingerprint(prototype) != rule.prototype_table_sha256:
        raise AssemblyError(
            "STRUCTURED_TABLE_STYLE_MISSING",
            {"table_id": rule.table_id, "differences": ["prototype fingerprint changed before apply"]},
        )
    table = _build_table(prototype, rule, projection)
    if rule.insertion_mode == "REPLACE_BODY_CHILD":
        anchor.addprevious(table)
        body.remove(anchor)
    else:
        anchor.addnext(table)


__all__ = [
    "StructuredTableProjection",
    "prepare_structured_table",
    "project_structured_table",
    "apply_structured_table",
]
