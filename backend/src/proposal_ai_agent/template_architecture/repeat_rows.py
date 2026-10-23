"""Certified row operations for the existing OOXML binder, never a publisher."""
from copy import deepcopy
from hashlib import sha256
import math
import re
from collections.abc import Mapping

from lxml import etree

from .assembly_contracts import RepeatRowV1

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}
TOKEN = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")


class AssemblyError(ValueError):
    def __init__(self, code, details):
        self.code = code
        self.details = details
        super().__init__(f"{code}: {details}")


def fingerprint(node):
    return sha256(etree.tostring(node, method="c14n")).hexdigest()


def _xml(node):
    return etree.tostring(node, method="c14n").decode() if node is not None else None


def _text(node):
    return "".join(node.xpath('.//w:t/text()', namespaces=NS))


def structure(table, row):
    """Human-readable snapshot accompanies authoritative full-XML hashes."""
    cells = row.findall('w:tc', NS) if row is not None else []
    return {
        "cell_count": len(cells),
        "grid_widths": table.xpath('./w:tblGrid/w:gridCol/@w:w', namespaces=NS),
        "table_properties": _xml(table.find('w:tblPr', NS)),
        "row_properties": _xml(row.find('w:trPr', NS)) if row is not None else None,
        "cells": [{
            "gridSpan": c.xpath('./w:tcPr/w:gridSpan/@w:val', namespaces=NS),
            "vMerge": [_xml(v) for v in c.xpath('./w:tcPr/w:vMerge', namespaces=NS)],
            "tokens": TOKEN.findall(_text(c)),
            "nested_tables": len(c.findall('.//w:tbl', NS)),
            "cell_properties": _xml(c.find('w:tcPr', NS)),
            "paragraph_properties": [_xml(p.find('w:pPr', NS)) for p in c.findall('w:p', NS)],
            "run_properties": [_xml(r.find('w:rPr', NS)) for r in c.findall('.//w:r', NS)],
        } for c in cells],
    }


def structural_diff(expected, actual, prefix=""):
    result = []
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(set(expected) | set(actual)):
            result.extend(structural_diff(expected.get(key), actual.get(key), f"{prefix}.{key}".strip('.')))
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            result.append(f"{prefix}: expected count {len(expected)}, found {len(actual)}")
        for i, (e, a) in enumerate(zip(expected, actual)):
            result.extend(structural_diff(e, a, f"{prefix}[{i}]"))
    elif expected != actual:
        # Keep properties readable without including unrelated document text.
        result.append(f"{prefix}: expected {str(expected)[:240]}, found {str(actual)[:240]}")
    return result


def _shape_errors(row, cell_count):
    errors = []
    if len(row.findall('w:tc', NS)) != cell_count:
        errors.append('physical cell count changed')
    for name in ('gridSpan', 'vMerge', 'hMerge', 'tbl', 'drawing', 'pict', 'bookmarkStart', 'bookmarkEnd', 'commentRangeStart', 'commentRangeEnd', 'commentReference', 'sdt', 'ins', 'del', 'fldChar', 'footnoteReference', 'endnoteReference'):
        if row.findall(f'.//w:{name}', NS):
            errors.append(f'unsupported prototype descendant w:{name}')
    if row.xpath('./w:trPr/w:tblHeader | ./w:trPr/w:gridBefore | ./w:trPr/w:gridAfter', namespaces=NS):
        errors.append('header or nonrectangular body row is unsupported')
    return errors


def prepare_repeat_rows(root, binding):
    """Verify before any mutation; retain exact nodes so other edits cannot move locators."""
    rule = RepeatRowV1.model_validate(binding.locator)
    tables = root.xpath('.//w:tbl', namespaces=NS)
    if rule.table_index >= len(tables):
        raise AssemblyError('REPEAT_ROW_STRUCTURE_MISMATCH', {'table': rule.table_label, 'differences': ['table locator is absent']})
    table = tables[rule.table_index]
    rows = table.findall('w:tr', NS)
    row = rows[rule.prototype_row_index] if rule.prototype_row_index < len(rows) else None
    actual = structure(table, row)
    differences = structural_diff(rule.expected_structure, actual)
    if row is None:
        differences.append('prototype row is absent')
    if fingerprint(table) != rule.table_sha256:
        differences.append('table identity fingerprint changed')
    if row is not None and fingerprint(row) != rule.prototype_sha256:
        differences.append('prototype row fingerprint changed')
    if actual['cell_count'] != rule.expected_cell_count:
        differences.append(f'expected physical cells {rule.expected_cell_count}, found {actual["cell_count"]}')
    if differences:
        raise AssemblyError('REPEAT_ROW_STRUCTURE_MISMATCH', {
            'table': rule.table_label, 'prototype_row_index': rule.prototype_row_index,
            'expected': rule.expected_structure, 'actual': actual, 'differences': differences})
    band = rows[rule.prototype_row_index:rule.prototype_row_index + rule.replace_row_count]
    errors = []
    if len(band) != rule.replace_row_count:
        errors.append('certified replacement band extends past the table')
    if len(band) == len(rows) and rule.empty_policy == 'REMOVE_REPEAT_ROWS':
        errors.append('removing all rows would leave an invalid empty table')
    if len(actual['grid_widths']) != rule.expected_cell_count:
        errors.append('prototype must cover exactly the fixed grid columns')
    for item in band:
        errors.extend(_shape_errors(item, rule.expected_cell_count))
    cells = row.findall('w:tc', NS)
    for mapping in rule.cells:
        text = _text(cells[mapping.cell_index])
        tokens = TOKEN.findall(text)
        if mapping.token and tokens != [mapping.token]:
            errors.append(f'cell {mapping.cell_index}: expected token {mapping.token} exactly once, found {tokens}')
        if mapping.fixed_text is not None and (text != mapping.fixed_text or tokens):
            errors.append(f'cell {mapping.cell_index}: certified fixed text does not match')
    if errors:
        raise AssemblyError('UNSUPPORTED_REPEAT_SHAPE', {'table': rule.table_label, 'differences': errors})
    return rule, table, row, band


def project_rows(binding, facts):
    """Select only certified paths. Missing and legitimate empty are distinct."""
    from .runtime import FactSelector
    rule = RepeatRowV1.model_validate(binding.locator)
    # FactSelector._resolve treats [] as missing; walk the final collection ourselves
    # while retaining its established mapping/index lookup for nonempty values.
    value = facts
    try:
        for part in rule.collection_path.split('.'):
            value = value[part] if isinstance(value, Mapping) else value[int(part)]
    except (KeyError, IndexError, TypeError, ValueError):
        raise AssemblyError('REPEAT_ROW_NEEDS_INPUT', {
            'path': rule.collection_path, 'destination_id': binding.slot_id,
        }) from None
    if not isinstance(value, (list, tuple)):
        raise AssemblyError('REPEAT_ROW_INVALID_COLLECTION', {
            'path': rule.collection_path, 'destination_id': binding.slot_id,
        })
    if rule.max_items is not None and len(value) > rule.max_items:
        raise AssemblyError('TEMPLATE_CAPACITY_EXCEEDED', {
            'path': rule.collection_path,
            'destination_id': binding.slot_id,
            'supplied_count': len(value),
            'capacity': rule.max_items,
        })
    if not value:
        if rule.empty_policy == 'NEEDS_INPUT':
            raise AssemblyError('REPEAT_ROW_NEEDS_INPUT', {
                'path': rule.collection_path,
                'destination_id': binding.slot_id,
                'reason': 'empty collection',
            })
        if rule.empty_policy == 'REMOVE_REPEAT_ROWS':
            return []
        return [[c.none_text if rule.empty_policy == 'RENDER_NONE_ROW' else '' for c in rule.cells]]
    result = []
    for i, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise AssemblyError('REPEAT_ROW_INVALID_ITEM', {'path': rule.collection_path, 'index': i})
        values = []
        for cell in rule.cells:
            found, selected = (True, i + rule.serial_start) if cell.serial else FactSelector._resolve(item, cell.item_path)
            if not found or not isinstance(selected, (str, int, float, bool)) or (isinstance(selected, float) and not math.isfinite(selected)):
                raise AssemblyError('REPEAT_ROW_NEEDS_INPUT', {'path': rule.collection_path, 'index': i, 'item_path': cell.item_path})
            text = str(selected)
            if '{{' in text or '}}' in text or any(ord(c) < 32 and c not in '\n\t\r' for c in text):
                raise AssemblyError('REPEAT_ROW_INVALID_VALUE', {'index': i, 'cell': cell.cell_index})
            budget = cell.content_budget
            if budget is not None:
                violations = []
                if budget.max_words is not None and len(text.split()) > budget.max_words:
                    violations.append('max_words')
                if budget.max_characters is not None and len(text) > budget.max_characters:
                    violations.append('max_characters')
                if violations:
                    raise AssemblyError('TABLE_CELL_CONTENT_BUDGET_EXCEEDED', {
                        'path': rule.collection_path, 'index': i,
                        'cell': cell.cell_index, 'violations': violations,
                        'word_count': len(text.split()), 'character_count': len(text),
                    })
            values.append(text.replace('\r\n', '\n').replace('\r', '\n'))
        result.append(values)
    return result


_TR_PROPERTY_ORDER = (
    'cnfStyle', 'divId', 'gridBefore', 'gridAfter', 'wBefore', 'wAfter', 'cantSplit',
    'trHeight', 'tblHeader', 'tblCellSpacing', 'jc', 'hidden', 'ins', 'del', 'trPrChange',
)


def apply_row_split_policy(row, policy):
    """Apply an explicit package policy to one clone. Never inspects cell text."""
    if policy == 'INHERIT_TEMPLATE':
        return
    properties = row.find('w:trPr', NS)
    if policy == 'ALLOW_ROW_SPLIT':
        if properties is not None:
            for node in list(properties.findall('w:cantSplit', NS)):
                properties.remove(node)
        return
    if policy != 'KEEP_ROW_TOGETHER':
        raise AssemblyError('UNSUPPORTED_REPEAT_SHAPE', {'differences': [f'unknown row split policy {policy}']})
    if properties is None:
        properties = etree.Element(f'{{{W}}}trPr')
        row.insert(0, properties)
    if properties.find('w:cantSplit', NS) is not None:
        return
    node = etree.Element(f'{{{W}}}cantSplit')
    rank = _TR_PROPERTY_ORDER.index('cantSplit')
    position = next((
        index for index, child in enumerate(properties)
        if etree.QName(child).localname in _TR_PROPERTY_ORDER
        and _TR_PROPERTY_ORDER.index(etree.QName(child).localname) > rank
    ), len(properties))
    properties.insert(position, node)


def apply_repeat_rows(prepared, values, quality_findings=None):
    from .named_token import replace_span_with_value
    from .document_polish import polish_paragraph, paragraph_quality
    rule, table, prototype, band = prepared
    grid = _xml(table.find('w:tblGrid', NS))
    properties = _xml(table.find('w:tblPr', NS))
    position = table.index(prototype)
    para_id = '{http://schemas.microsoft.com/office/word/2010/wordml}paraId'
    used_ids = {p.get(para_id) for p in table.getroottree().getroot().iter(f'{{{W}}}p') if p.get(para_id)}
    for offset, item in enumerate(values):
        clone = deepcopy(prototype)
        apply_row_split_policy(clone, rule.row_split_policy)
        # Cloning formatting must not duplicate Word's paragraph identity IDs.
        for p_index, paragraph in enumerate(clone.iter(f'{{{W}}}p')):
            if paragraph.get(para_id) is not None:
                salt = 0
                while True:
                    identity = f'{rule.table_sha256}:{rule.prototype_row_index}:{offset}:{p_index}:{salt}'
                    candidate = f'{int(sha256(identity.encode()).hexdigest()[:8], 16) & 0x7fffffff:08X}'
                    if candidate != '00000000' and candidate not in used_ids:
                        break
                    salt += 1
                paragraph.set(para_id, candidate); used_ids.add(candidate)
        for mapping, value in zip(rule.cells, item):
            cell = clone.findall('w:tc', NS)[mapping.cell_index]
            nodes = cell.xpath('.//w:t', namespaces=NS)
            text = ''.join(n.text or '' for n in nodes)
            if mapping.token:
                match = TOKEN.search(text)
                start, end = match.span()
            else:
                start, end = 0, len(text)
            replace_span_with_value(nodes, start, end, value)
            # Word line breaks rather than literal XML newlines; preserve run properties.
            for node in cell.xpath('.//w:t', namespaces=NS):
                if '\n' in (node.text or ''):
                    lines = node.text.split('\n'); node.text = lines[0]; cursor = node
                    for line in lines[1:]:
                        br = etree.Element(f'{{{W}}}br'); cursor.addnext(br)
                        next_text = etree.Element(f'{{{W}}}t'); next_text.text = line
                        next_text.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
                        br.addnext(next_text); cursor = next_text
            if mapping.polish:
                for paragraph in cell.findall('w:p', NS):
                    if quality_findings is not None:
                        quality_findings.extend({'code': code, 'table': rule.table_label, 'row': offset, 'cell': mapping.cell_index, 'stage': 'before_polish', 'advisory': True} for code in paragraph_quality(paragraph, mapping.polish))
                    polish_paragraph(paragraph, mapping.polish, cell=cell)
        table.insert(position + offset, clone)
    for row in band:
        table.remove(row)
    _drop_trailing_empty_rows(table)
    if _xml(table.find('w:tblGrid', NS)) != grid or _xml(table.find('w:tblPr', NS)) != properties:
        raise AssemblyError('TABLE_GRID_DRIFT', {'table': rule.table_label})


def build_reviewed_repeat_binding(
    *,
    document_xml: bytes,
    destination_id: str,
    binding_id: str,
    table_index: int,
    table_label: str,
    prototype_row_index: int,
    replace_row_count: int,
    collection_path: str,
    cells: tuple[dict, ...] | list[dict],
    empty_policy: str,
    header_row_indexes: tuple[int, ...] | list[int] = (),
    max_items: int | None = None,
    package_part: str = "word/document.xml",
):
    """Build one RepeatRowV1 binding from an explicit review. Hashes are measured, not guessed."""
    from .models import BindingIR

    if empty_policy == "OMIT_TABLE":
        raise AssemblyError("UNSUPPORTED_REPEAT_SHAPE", {
            "table": table_label,
            "destination_id": destination_id,
            "differences": ["RepeatRowV1 cannot omit the table; choose REMOVE_REPEAT_ROWS to drop only the reviewed body band"],
        })
    allowed = {"NEEDS_INPUT", "KEEP_PROTOTYPE_BLANK", "REMOVE_REPEAT_ROWS", "RENDER_NONE_ROW"}
    if empty_policy not in allowed:
        raise AssemblyError("UNSUPPORTED_REPEAT_SHAPE", {
            "table": table_label,
            "destination_id": destination_id,
            "differences": [f"unsupported zero-row policy {empty_policy}"],
        })
    root = etree.fromstring(document_xml)
    tables = root.xpath(".//w:tbl", namespaces=NS)
    if table_index >= len(tables):
        raise AssemblyError("REPEAT_ROW_STRUCTURE_MISMATCH", {
            "table": table_label,
            "destination_id": destination_id,
            "differences": ["table locator is absent"],
        })
    table = tables[table_index]
    rows = table.findall("w:tr", NS)
    band = range(prototype_row_index, prototype_row_index + replace_row_count)
    if set(header_row_indexes) & set(band):
        raise AssemblyError("UNSUPPORTED_REPEAT_SHAPE", {
            "table": table_label,
            "destination_id": destination_id,
            "differences": ["a declared header row is inside the prototype band"],
        })
    for index in header_row_indexes:
        if index < 0 or index >= len(rows):
            raise AssemblyError("REPEAT_ROW_STRUCTURE_MISMATCH", {
                "table": table_label,
                "destination_id": destination_id,
                "differences": [f"header row {index} is absent"],
            })
        if TOKEN.findall(_text(rows[index])):
            raise AssemblyError("UNSUPPORTED_REPEAT_SHAPE", {
                "table": table_label,
                "destination_id": destination_id,
                "differences": [f"header row {index} contains a token"],
            })
    row = rows[prototype_row_index] if prototype_row_index < len(rows) else None
    if row is None:
        raise AssemblyError("REPEAT_ROW_STRUCTURE_MISMATCH", {
            "table": table_label,
            "destination_id": destination_id,
            "differences": ["prototype row is absent"],
        })
    locator = {
        "schema_version": "REPEAT_TABLE_ROW_V1",
        "package_part": package_part,
        "table_index": table_index,
        "table_label": table_label,
        "table_sha256": fingerprint(table),
        "prototype_row_index": prototype_row_index,
        "prototype_sha256": fingerprint(row),
        "replace_row_count": replace_row_count,
        "expected_cell_count": len(row.findall("w:tc", NS)),
        "expected_structure": structure(table, row),
        "collection_path": collection_path,
        "cells": list(cells),
        "empty_policy": empty_policy,
        "max_items": max_items,
    }
    binding = BindingIR(
        binding_id=binding_id,
        slot_id=destination_id,
        package_part=package_part,
        locator_type="REPEAT_TABLE_ROW_V1",
        locator=locator,
        operation="REPEAT_TABLE_ROW_V1",
        expected_current_state="CERTIFIED_PROTOTYPE_ROW",
        value_owner="USER_FACT",
        visual_overflow_policy="ALLOW_NATURAL_REFLOW",
        alignment_policy="PRESERVE_EXISTING",
    )
    prepare_repeat_rows(root, binding)
    return binding


def _row_visible_text(row) -> str:
    return "".join(row.xpath(".//w:t/text()", namespaces=NS)).strip()


def _drop_trailing_empty_rows(table) -> None:
    """Remove certified trailing blank capacity rows left outside the replace band."""
    rows = table.findall("w:tr", NS)
    # Keep at least a header row when present.
    while len(rows) > 1 and not _row_visible_text(rows[-1]):
        table.remove(rows[-1])
        rows = table.findall("w:tr", NS)
