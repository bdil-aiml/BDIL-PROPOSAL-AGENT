"""Neutral, frozen-binding OOXML mutation primitives.

This module knows structural binding mechanics only. It has no template registry,
semantic compiler, prompt, provider, or template-specific policy dependency.
"""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
from typing import Any, Mapping, Sequence
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

from lxml import etree

from .models import BindingIR


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {
    "w": W,
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "v": "urn:schemas-microsoft-com:vml",
}


class CompiledBindingError(RuntimeError):
    pass


def _text(node: etree._Element) -> str:
    return "".join(node.xpath(".//w:t/text()", namespaces=NS)).strip()


def _sha(node: etree._Element) -> str:
    return sha256(etree.tostring(node, method="c14n")).hexdigest()


def _freeze(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _table_matrix(table: etree._Element) -> tuple[tuple[str, ...], ...]:
    return tuple(
        tuple(_text(cell) for cell in row.xpath("./w:tc", namespaces=NS))
        for row in table.xpath("./w:tr", namespaces=NS)
    )


def _new_text_run(value: str) -> etree._Element:
    run = etree.Element(f"{{{W}}}r")
    text = etree.SubElement(run, f"{{{W}}}t")
    text.text = value
    return run


def _resolve(root: etree._Element, binding: BindingIR):
    locator = binding.locator
    body_nodes = root.xpath("./w:body/*", namespaces=NS)
    locator_type = binding.locator_type
    slot_id = binding.slot_id
    if locator_type == "TABLE_CELL":
        tables = root.xpath("./w:body/w:tbl", namespaces=NS)
        index = locator["table_index"]
        if index >= len(tables):
            raise CompiledBindingError(f"table is absent: {slot_id}")
        table = tables[index]
        matches = [item for item in tables if _sha(item) == locator["table_sha256"]]
        if len(matches) != 1 or matches[0] is not table:
            raise CompiledBindingError(f"table fingerprint is not exact: {slot_id}")
        rows = table.xpath("./w:tr", namespaces=NS)
        if len(rows) != locator["row_count"] or any(
            len(row.xpath("./w:tc", namespaces=NS)) != locator["column_count"] for row in rows
        ):
            raise CompiledBindingError(f"table dimensions changed: {slot_id}")
        if _table_matrix(table) != _freeze(locator["expected_table_text"]):
            raise CompiledBindingError(f"table pre-state changed: {slot_id}")
        try:
            cell = rows[locator["row_index"]].xpath("./w:tc", namespaces=NS)[locator["column_index"]]
        except IndexError as error:
            raise CompiledBindingError(f"table cell is absent: {slot_id}") from error
        paragraphs = cell.xpath("./w:p", namespaces=NS)
        if _text(cell) or len(paragraphs) != 1:
            raise CompiledBindingError(f"table destination is not exactly empty: {slot_id}")
        return paragraphs[0]

    if locator_type == "SECTION_BODY_PARAGRAPH":
        indices = (
            locator["preceding_heading_body_child_index"], locator["body_child_index"],
            locator["following_boundary_body_child_index"],
        )
        if any(index >= len(body_nodes) for index in indices):
            raise CompiledBindingError(f"section bounds are absent: {slot_id}")
        heading, paragraph, boundary = (body_nodes[index] for index in indices)
        if (
            _text(heading) != locator["preceding_heading"]
            or _text(boundary) != locator["following_boundary_text"]
            or _sha(boundary) != locator["following_boundary_sha256"]
            or etree.QName(paragraph).localname != "p"
            or _text(paragraph)
            or _sha(paragraph) != locator["paragraph_sha256"]
        ):
            raise CompiledBindingError(f"section destination changed: {slot_id}")
        style = paragraph.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
        if (style[0] if style else None) != locator["expected_style"]:
            raise CompiledBindingError(f"section style changed: {slot_id}")
        structure = tuple(
            tuple(etree.QName(child).localname for child in run)
            for run in paragraph.xpath("./w:r", namespaces=NS)
        )
        if structure != _freeze(locator["expected_run_structure"]):
            raise CompiledBindingError(f"section run structure changed: {slot_id}")
        return paragraph

    if locator_type == "EMPTY_PARAGRAPH":
        matches = []
        for index in range(1, len(body_nodes) - 1):
            node = body_nodes[index]
            if (
                etree.QName(node).localname == "p" and not _text(node)
                and _text(body_nodes[index - 1]) == locator["preceding_heading"]
                and _text(body_nodes[index + 1]) == locator["following_text"]
                and _sha(node) == locator["paragraph_sha256"]
            ):
                matches.append(node)
        if len(matches) != 1:
            raise CompiledBindingError(f"empty paragraph is not exact: {slot_id}")
        paragraph = matches[0]
        runs = paragraph.xpath("./w:r", namespaces=NS)
        try:
            breaks = runs[locator["page_break_run_index"]].xpath("./w:br", namespaces=NS)
        except IndexError as error:
            raise CompiledBindingError(f"page-break run is absent: {slot_id}") from error
        if len(breaks) != 1 or breaks[0].get(f"{{{W}}}type") != locator["page_break_type"]:
            raise CompiledBindingError(f"page-break pre-state changed: {slot_id}")
        return paragraph

    if locator_type == "TEXT":
        paragraphs = root.xpath(".//w:p", namespaces=NS)
        matches = [item for item in paragraphs if _text(item) == locator["expected_text"]]
        if len(matches) != locator["occurrence_count"] or len(matches) != 1:
            raise CompiledBindingError(f"text target is not exact: {slot_id}")
        paragraph = matches[0]
        run_text = tuple(
            "".join(run.xpath(".//w:t/text()", namespaces=NS))
            for run in paragraph.xpath("./w:r", namespaces=NS)
        )
        if run_text != _freeze(locator["expected_run_text"]):
            raise CompiledBindingError(f"text run structure changed: {slot_id}")
        if locator["parent_table_sha256"] is not None:
            ancestors = paragraph.xpath("ancestor::w:tbl", namespaces=NS)
            cells = paragraph.xpath("ancestor::w:tc[1]", namespaces=NS)
            if len(ancestors) != 1 or _sha(ancestors[0]) != locator["parent_table_sha256"] or len(cells) != 1:
                raise CompiledBindingError(f"text table context changed: {slot_id}")
            cell_text = tuple(_text(item) for item in cells[0].xpath("./w:p", namespaces=NS))
            if cell_text != _freeze(locator["expected_cell_paragraph_text"]):
                raise CompiledBindingError(f"text cell context changed: {slot_id}")
        else:
            positions = [index for index, node in enumerate(body_nodes) if node is paragraph]
            if len(positions) != 1 or positions[0] == 0 or positions[0] + 1 >= len(body_nodes):
                raise CompiledBindingError(f"text body context is incomplete: {slot_id}")
            position = positions[0]
            if (
                _text(body_nodes[position - 1]) != locator["preceding_body_text"]
                or _text(body_nodes[position + 1]) != locator["following_body_text"]
            ):
                raise CompiledBindingError(f"text nearby context changed: {slot_id}")
            expected_page_break = locator["following_paragraph_has_page_break"]
            if expected_page_break is not None:
                actual_page_break = bool(body_nodes[position + 1].xpath(
                    ".//w:br[@w:type='page']", namespaces=NS
                ))
                if actual_page_break is not expected_page_break:
                    raise CompiledBindingError(f"text following-page-break context changed: {slot_id}")
        return paragraph

    if locator_type == "INLINE_TEXT_PLACEHOLDER":
        index = locator["body_child_index"]
        if index >= len(body_nodes):
            raise CompiledBindingError(f"inline owner is absent: {slot_id}")
        paragraph = body_nodes[index]
        if etree.QName(paragraph).localname != "p" or _sha(paragraph) != locator["paragraph_sha256"]:
            raise CompiledBindingError(f"inline owner changed: {slot_id}")
        ppr = paragraph.find(f"{{{W}}}pPr")
        if ppr is None or _sha(ppr) != locator["paragraph_property_hash"]:
            raise CompiledBindingError(f"inline paragraph properties changed: {slot_id}")
        runs = paragraph.xpath("./w:r", namespaces=NS)
        indices = locator["placeholder_run_indices"]
        if any(index >= len(runs) for index in indices):
            raise CompiledBindingError(f"inline run is absent: {slot_id}")
        hashes = tuple(_sha(runs[index].find(f"{{{W}}}rPr")) for index in indices)
        if hashes != _freeze(locator["run_property_hashes"]):
            raise CompiledBindingError(f"inline formatting changed: {slot_id}")
        visible = "".join(paragraph.xpath(".//w:t/text()", namespaces=NS))
        if not visible.startswith(locator["xml_fixed_prefix"]) or not visible.endswith(locator["fixed_suffix"]):
            raise CompiledBindingError(f"inline fixed text changed: {slot_id}")
        representation = locator["placeholder_representation"]
        if representation == "UNDERLINED_TAB":
            target = runs[indices[0]]
            if len(indices) != 1 or len(target.xpath("./w:tab", namespaces=NS)) != 1:
                raise CompiledBindingError(f"inline tab changed: {slot_id}")
        elif representation.startswith("UNDERLINED_PRESERVED_SPACES:"):
            texts = paragraph.xpath(".//w:t", namespaces=NS)
            text_indices = locator["placeholder_text_node_indices"]
            expected = int(representation.rsplit(":", 1)[1])
            if any(index >= len(texts) for index in text_indices) or "".join(
                texts[index].text or "" for index in text_indices
            ) != " " * expected:
                raise CompiledBindingError(f"inline spaces changed: {slot_id}")
        else:
            raise CompiledBindingError(f"unsupported inline representation: {slot_id}")
        return paragraph

    if locator_type == "ALTERNATE_CONTENT_MIRRORED_INLINE":
        index = locator["body_child_index"]
        if index >= len(body_nodes) or _sha(body_nodes[index]) != locator["owning_paragraph_sha256"]:
            raise CompiledBindingError(f"mirrored owner changed: {slot_id}")
        alternates = root.xpath(locator["alternate_content_xpath"], namespaces=NS)
        if len(alternates) != 1 or _sha(alternates[0]) != locator["alternate_content_sha256"]:
            raise CompiledBindingError(f"mirrored content changed: {slot_id}")
        alternate = alternates[0]
        choice = alternate.xpath(locator["choice_target_xpath"], namespaces=NS)
        fallback = alternate.xpath(locator["fallback_target_xpath"], namespaces=NS)
        if len(choice) != 1 or len(fallback) != 1:
            raise CompiledBindingError(f"mirrored branch target changed: {slot_id}")
        for branch, paragraph_hash, property_hash in (
            (choice[0], locator["choice_paragraph_sha256"], locator["choice_run_property_hash"]),
            (fallback[0], locator["fallback_paragraph_sha256"], locator["fallback_run_property_hash"]),
        ):
            paragraphs = branch.xpath("ancestor::w:p[1]", namespaces=NS)
            rpr = branch.find(f"{{{W}}}rPr")
            if (
                len(paragraphs) != 1 or _sha(paragraphs[0]) != paragraph_hash
                or rpr is None or _sha(rpr) != property_hash
                or len(branch.xpath("./w:tab", namespaces=NS)) != 1
            ):
                raise CompiledBindingError(f"mirrored branch changed: {slot_id}")
        return choice[0], fallback[0]
    if locator_type == "NAMED_TOKEN":
        return root
    raise CompiledBindingError(f"unsupported locator type: {locator_type}")


def mutate_document_xml(
    source_xml: bytes, operations: Sequence[tuple[BindingIR, str]]
) -> tuple[bytes, tuple[str, ...]]:
    return mutate_package_xml(source_xml, operations)


def mutate_package_xml(
    source_xml: bytes, operations: Sequence[tuple[BindingIR, str]], *,
    repeat_operations: Sequence[tuple[BindingIR, list[list[str]]]] = (),
    section_operations: Sequence[tuple[BindingIR, Sequence]] = (),
    structured_table_operations: Sequence[tuple[BindingIR, object]] = (),
    quality_findings: list | None = None,
    display_section_numbers: Mapping[str, str] | None = None,
) -> tuple[bytes, tuple[str, ...]]:
    try:
        root = etree.fromstring(source_xml)
    except etree.XMLSyntaxError as error:
        raise CompiledBindingError("source document XML is malformed") from error
    # Snapshot source coordinates before structural operations can shift indices.
    paragraph_paths = (
        {p: root.getroottree().getpath(p) for p in root.iter(f"{{{W}}}p")}
        if quality_findings is not None else None
    )
    from .repeat_rows import prepare_repeat_rows, apply_repeat_rows, AssemblyError, TOKEN
    from .section_groups import (
        apply_display_section_numbers,
        collapse_system_modules_lead_in,
        prepare_section_group,
        apply_section_group,
    )
    from .structured_tables import prepare_structured_table, apply_structured_table
    # Prepare section bands and global repeats against the certified tree first.
    # Section clones shift body/table indices; prepare_repeat_rows must run before that.
    prepared_sections = [
        (prepare_section_group(root, binding), instances)
        for binding, instances in section_operations
    ]
    prepared_structured = [
        (prepare_structured_table(root, binding), projection)
        for binding, projection in structured_table_operations
    ]
    for (rule, _body, band, _prototype), _instances in prepared_sections:
        band_tokens = {token for node in band for token in TOKEN.findall(_text(node))}
        body_children = [
            child for child in list(_body) if etree.QName(child).localname != "sectPr"
        ]
        band_ids = {id(node) for node in band}
        outside_tokens = {
            token
            for node in body_children
            if id(node) not in band_ids
            for token in TOKEN.findall(_text(node))
        }
        # Shared token ids still bind static sibling modules; only exclusive band
        # tokens are reserved for section-group content binds.
        exclusive_band_tokens = band_tokens - outside_tokens
        for binding, value in operations:
            if (
                binding.locator_type == "NAMED_TOKEN"
                and binding.locator["token_id"] in exclusive_band_tokens
            ):
                raise AssemblyError("SECTION_GROUP_BINDING_OVERLAP", {"binding_id": binding.binding_id})
    prepared = [(prepare_repeat_rows(root, binding), values) for binding, values in repeat_operations]
    # Fail closed: populated top-level repeat tables must not be applied when their
    # entire owner section band is omitted (REMOVE_GROUP / empty bindable filter).
    # Does not invent retention rules — successor mapping must nest owned tables.
    for row_operation, values in prepared:
        if not values:
            continue
        row_rule, table, _prototype, _band = row_operation
        for section_operation, instances in prepared_sections:
            if instances:
                continue
            section_rule, _body, band, _clones = section_operation
            if any(node is table or node in table.iterancestors() for node in band):
                raise AssemblyError(
                    "REPEAT_ROW_OWNER_OMITTED",
                    {
                        "table": row_rule.table_label,
                        "collection_path": row_rule.collection_path,
                        "owner_collection_path": section_rule.collection_path,
                        "supplied_row_count": len(values),
                    },
                )
    claimed = set()
    for (rule, table, prototype, band), values in prepared:
        if table in claimed:
            raise AssemblyError('UNSUPPORTED_REPEAT_SHAPE', {'differences': ['multiple repeat bindings for one table']})
        claimed.add(table)
        band_tokens = {token for row in band for token in TOKEN.findall(_text(row))}
        for binding, value in operations:
            if binding.locator_type == 'NAMED_TOKEN':
                if binding.locator['token_id'] in band_tokens:
                    raise AssemblyError('REPEAT_BINDING_OVERLAP', {'binding_id': binding.binding_id})
            elif binding.locator_type == 'TABLE_CELL' and binding.locator['table_sha256'] == rule.table_sha256:
                raise AssemblyError('REPEAT_BINDING_OVERLAP', {'binding_id': binding.binding_id})
    # Apply certified slot fills and global repeats against the original tree first.
    # Section-group cloning shifts body layout and named-token contexts; run it last.
    named_ops = tuple(
        (binding, value)
        for binding, value in operations
        if binding.operation == "REPLACE_NAMED_TOKEN"
    )
    other_ops = tuple(
        (binding, value)
        for binding, value in operations
        if binding.operation != "REPLACE_NAMED_TOKEN"
    )
    targets = tuple((binding, value, _resolve(root, binding)) for binding, value in other_ops)
    for binding, value, target in targets:
        nodes = target if isinstance(target, tuple) else (target,)
        for node in nodes:
            for (_, _, _, band), _ in prepared:
                if any(row is node or row in node.iterancestors() for row in band):
                    raise AssemblyError('REPEAT_BINDING_OVERLAP', {'binding_id': binding.binding_id})
    # Non-token owners retain their structural paragraphs even if their text is blank.
    protected_paragraphs = set()
    for _binding, _value, target in targets:
        for node in (target if isinstance(target, tuple) else (target,)):
            if node.tag == f"{{{W}}}p":
                protected_paragraphs.add(node)
            protected_paragraphs.update(node.xpath("ancestor::w:p[1] | .//w:p", namespaces=NS))
    changed: list[str] = []
    for binding, value, target in targets:
        if 'polish_v1' in binding.locator:
            value = '\n\n'.join(p for p in value.split('\n\n') if p.strip())
        locator = binding.locator
        if binding.operation == "FILL_EXISTING_EMPTY_TABLE_CELL":
            target.append(_new_text_run(value))
        elif binding.operation == "FILL_EXISTING_EMPTY_PARAGRAPH":
            ppr = target.find(f"{{{W}}}pPr")
            if ppr is None:
                ppr = etree.Element(f"{{{W}}}pPr")
                target.insert(0, ppr)
            if binding.alignment_policy == "JUSTIFY_NARRATIVE":
                justification = ppr.find(f"{{{W}}}jc")
                if justification is None:
                    justification = etree.SubElement(ppr, f"{{{W}}}jc")
                justification.set(f"{{{W}}}val", "both")
            paragraphs = value.split("\n\n")
            if binding.locator_type == "SECTION_BODY_PARAGRAPH":
                target.append(_new_text_run(paragraphs[0]))
                current = target
                for paragraph_text in paragraphs[1:]:
                    new_paragraph = etree.Element(f"{{{W}}}p")
                    new_paragraph.append(etree.fromstring(etree.tostring(ppr)))
                    new_paragraph.append(_new_text_run(paragraph_text))
                    current.addnext(new_paragraph)
                    current = new_paragraph
            else:
                runs = target.xpath("./w:r", namespaces=NS)
                page_break_run = runs[locator["page_break_run_index"]]
                page_break_run.addprevious(_new_text_run(paragraphs[0]))
                current = target
                for index, paragraph_text in enumerate(paragraphs[1:], start=1):
                    new_paragraph = etree.Element(f"{{{W}}}p")
                    new_paragraph.append(etree.fromstring(etree.tostring(ppr)))
                    new_paragraph.append(_new_text_run(paragraph_text))
                    if index == len(paragraphs) - 1:
                        target.remove(page_break_run)
                        new_paragraph.append(page_break_run)
                    current.addnext(new_paragraph)
                    current = new_paragraph
        elif binding.operation == "REPLACE_EXISTING_TEXT":
            run_index = locator["target_run_index"]
            text_nodes = (
                target.xpath("./w:r", namespaces=NS)[run_index].xpath("./w:t", namespaces=NS)
                if run_index is not None else target.xpath(".//w:t", namespaces=NS)
            )
            expected = locator["expected_run_text"][run_index] if run_index is not None else locator["expected_text"]
            if len(text_nodes) != 1 or text_nodes[0].text != expected:
                raise CompiledBindingError(f"text node pre-state changed: {binding.slot_id}")
            text_nodes[0].text = value
        elif binding.operation == "FILL_INLINE_PLACEHOLDER":
            if binding.locator_type == "ALTERNATE_CONTENT_MIRRORED_INLINE":
                for run in target:
                    text = etree.Element(f"{{{W}}}t")
                    text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    text.text = value
                    tab = run.xpath("./w:tab", namespaces=NS)[0]
                    tab.getparent().replace(tab, text)
            else:
                runs = target.xpath("./w:r", namespaces=NS)
                if locator["placeholder_representation"] == "UNDERLINED_TAB":
                    run = runs[locator["placeholder_run_indices"][0]]
                    tab = run.xpath("./w:tab", namespaces=NS)[0]
                    text = etree.Element(f"{{{W}}}t")
                    text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    text.text = value + " "
                    tab.getparent().replace(tab, text)
                else:
                    text_nodes = target.xpath(".//w:t", namespaces=NS)
                    indices = locator["placeholder_text_node_indices"]
                    text_nodes[indices[0]].text = value
                    for index in indices[1:]:
                        text_nodes[index].text = ""
        else:
            raise CompiledBindingError(f"forbidden binding operation: {binding.slot_id}")
        if 'polish_v1' in binding.locator:
            from .document_polish import polish_paragraph, paragraph_quality
            paragraphs = [target] if target.tag == f'{{{W}}}p' else target.xpath('.//w:p', namespaces=NS)
            for paragraph in paragraphs:
                cells = paragraph.xpath('ancestor::w:tc[1]', namespaces=NS)
                if quality_findings is not None:
                    quality_findings.extend({'code': code, 'binding_id': binding.binding_id, 'stage': 'before_polish', 'advisory': True} for code in paragraph_quality(paragraph, binding.locator['polish_v1']))
                polish_paragraph(paragraph, binding.locator['polish_v1'], cell=cells[0] if cells else None)
        changed.append(binding.slot_id)
    if named_ops:
        from .named_token import NamedTokenError, apply_named_token_batch

        try:
            apply_named_token_batch(root, named_ops, quality_findings=quality_findings, protected_paragraphs=tuple(protected_paragraphs), paragraph_paths=paragraph_paths)
        except NamedTokenError as error:
            raise CompiledBindingError(str(error)) from error
        changed.extend(binding.slot_id for binding, _value in named_ops)
    for row_operation, values in prepared:
        apply_repeat_rows(row_operation, values, quality_findings)
    for prepared_section, instances in prepared_sections:
        apply_section_group(prepared_section, instances)
    for prepared_table, projection in prepared_structured:
        apply_structured_table(prepared_table, projection)
    if display_section_numbers:
        apply_display_section_numbers(root, display_section_numbers)
    collapse_system_modules_lead_in(root)
    changed.extend(binding.slot_id for binding, _ in repeat_operations)
    changed.extend(binding.slot_id for binding, _ in section_operations)
    changed.extend(binding.slot_id for binding, _ in structured_table_operations)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True), tuple(changed)


def replace_zip_part(package_path: Path, part_name: str, payload: bytes) -> None:
    rewritten = package_path.with_name(f".{package_path.name}.rewrite")
    if rewritten.exists():
        raise CompiledBindingError("stale package rewrite file exists")
    try:
        with ZipFile(package_path) as source, ZipFile(rewritten, "w", compression=ZIP_DEFLATED) as output:
            found = False
            for source_info in source.infolist():
                item_payload = source.read(source_info.filename)
                if source_info.filename == part_name:
                    item_payload = payload
                    found = True
                info = ZipInfo(source_info.filename, date_time=source_info.date_time)
                for attribute in (
                    "compress_type", "comment", "extra", "internal_attr", "external_attr", "create_system"
                ):
                    setattr(info, attribute, getattr(source_info, attribute))
                output.writestr(info, item_payload)
            if not found:
                raise CompiledBindingError(f"package part is absent: {part_name}")
        os.replace(rewritten, package_path)
    except (BadZipFile, OSError) as error:
        raise CompiledBindingError("working copy is not a writable valid DOCX package") from error
    finally:
        if rewritten.exists():
            rewritten.unlink()


__all__ = ["CompiledBindingError", "mutate_document_xml", "mutate_package_xml", "replace_zip_part"]
