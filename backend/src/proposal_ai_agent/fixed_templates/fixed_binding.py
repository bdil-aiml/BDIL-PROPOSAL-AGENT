"""Narrow replacement-only OOXML binder driven by exact current slot contracts."""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import tempfile
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

from lxml import etree

from .binding_contracts import ReplacementOnlyBindingPlan, ReplacementOperation
from .contracts import (
    AlternateContentMirroredInlineLocator,
    EmptyParagraphLocator,
    FixedSkeletonOperation,
    InlineTextPlaceholderLocator,
    SectionBodyParagraphLocator,
    TableCellLocator,
    TextLocator,
    template_identity_value,
)
from .resolver import ResolvedTemplate


_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_WORD_NS = {
    "w": _W_NS,
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "v": "urn:schemas-microsoft-com:vml",
}
_DOCUMENT_PART = "word/document.xml"


class FixedTemplateBindingError(RuntimeError):
    pass


def file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def _text(node) -> str:
    return "".join(node.xpath(".//w:t/text()", namespaces=_WORD_NS)).strip()


def _canonical_sha(node) -> str:
    return sha256(etree.tostring(node, method="c14n")).hexdigest()


def _table_matrix(table) -> tuple[tuple[str, ...], ...]:
    return tuple(
        tuple(_text(cell) for cell in row.xpath("./w:tc", namespaces=_WORD_NS))
        for row in table.xpath("./w:tr", namespaces=_WORD_NS)
    )


def _new_text_run(value: str):
    run = etree.Element(f"{{{_W_NS}}}r")
    text = etree.SubElement(run, f"{{{_W_NS}}}t")
    text.text = value
    return run


def _validate_plan_against_registry(
    plan: ReplacementOnlyBindingPlan,
    resolved: ResolvedTemplate,
) -> None:
    descriptor = resolved.descriptor
    if (
        template_identity_value(plan.template_id) != template_identity_value(descriptor.template_id)
        or plan.template_version != descriptor.version
        or plan.source_sha256.lower() != descriptor.sha256.lower()
        or plan.source_path != descriptor.source_path
    ):
        raise FixedTemplateBindingError("binding plan/template identity mismatch")
    if tuple(operation.slot_id for operation in plan.operations) != plan.expected_changed_slot_ids:
        raise FixedTemplateBindingError("binding plan changed-slot declaration mismatch")
    if len(plan.expected_changed_slot_ids) != len(set(plan.expected_changed_slot_ids)):
        raise FixedTemplateBindingError("binding plan contains duplicate targets")
    for operation in plan.operations:
        slot = resolved.slot(operation.slot_id)
        if (
            operation.request_id != plan.request_id
            or template_identity_value(operation.template_id) != template_identity_value(plan.template_id)
            or operation.template_version != plan.template_version
            or operation.template_hash.lower() != plan.source_sha256.lower()
            or operation.operation is not slot.allowed_operation
            or operation.value_owner is not slot.value_owner
            or operation.package_part != slot.package_part
            or operation.locator != slot.locator
            or operation.expected_current_state is not slot.expected_current_state
            or operation.preserve_formatting is not True
        ):
            raise FixedTemplateBindingError(
                f"operation differs from certified registry slot: {operation.slot_id}"
            )


def _resolve_targets(root, plan: ReplacementOnlyBindingPlan):
    body_nodes = root.xpath("./w:body/*", namespaces=_WORD_NS)
    tables = root.xpath("./w:body/w:tbl", namespaces=_WORD_NS)
    targets = []
    for operation in plan.operations:
        locator = operation.locator
        if isinstance(locator, AlternateContentMirroredInlineLocator):
            if locator.body_child_index >= len(body_nodes):
                raise FixedTemplateBindingError(
                    f"mirrored-inline owner is absent: {operation.slot_id}"
                )
            owner = body_nodes[locator.body_child_index]
            if etree.QName(owner).localname != "p" or _canonical_sha(owner) != locator.owning_paragraph_sha256:
                raise FixedTemplateBindingError(
                    f"mirrored-inline owner drifted: {operation.slot_id}"
                )
            alternate = root.xpath(locator.alternate_content_xpath, namespaces=_WORD_NS)
            if len(alternate) != locator.expected_alternate_content_count or alternate[0] not in owner.xpath(
                ".//mc:AlternateContent", namespaces=_WORD_NS
            ):
                raise FixedTemplateBindingError(
                    f"mirrored AlternateContent identity mismatch: {operation.slot_id}"
                )
            alternate = alternate[0]
            if _canonical_sha(alternate) != locator.alternate_content_sha256:
                raise FixedTemplateBindingError(
                    f"mirrored AlternateContent fingerprint mismatch: {operation.slot_id}"
                )
            if len(alternate.xpath("./mc:Choice", namespaces=_WORD_NS)) != locator.expected_choice_count:
                raise FixedTemplateBindingError(
                    f"mirrored Choice branch count mismatch: {operation.slot_id}"
                )
            if len(alternate.xpath("./mc:Fallback", namespaces=_WORD_NS)) != locator.expected_fallback_count:
                raise FixedTemplateBindingError(
                    f"mirrored Fallback branch count mismatch: {operation.slot_id}"
                )
            choice = alternate.xpath(locator.choice_target_xpath, namespaces=_WORD_NS)
            fallback = alternate.xpath(locator.fallback_target_xpath, namespaces=_WORD_NS)
            if len(choice) != 1 or len(fallback) != 1:
                raise FixedTemplateBindingError(
                    f"mirrored branch target mismatch: {operation.slot_id}"
                )
            branch_evidence = []
            for branch_name, run, paragraph_hash, property_hash in (
                ("Choice", choice[0], locator.choice_paragraph_sha256, locator.choice_run_property_hash),
                ("Fallback", fallback[0], locator.fallback_paragraph_sha256, locator.fallback_run_property_hash),
            ):
                paragraphs = run.xpath("ancestor::w:p[1]", namespaces=_WORD_NS)
                if len(paragraphs) != 1 or _canonical_sha(paragraphs[0]) != paragraph_hash:
                    raise FixedTemplateBindingError(
                        f"mirrored {branch_name} paragraph drifted: {operation.slot_id}"
                    )
                rpr = run.find(f"{{{_W_NS}}}rPr")
                if rpr is None or _canonical_sha(rpr) != property_hash:
                    raise FixedTemplateBindingError(
                        f"mirrored {branch_name} formatting drifted: {operation.slot_id}"
                    )
                if len(run.xpath("./w:tab", namespaces=_WORD_NS)) != 1 or run.xpath(
                    "./w:t", namespaces=_WORD_NS
                ):
                    raise FixedTemplateBindingError(
                        f"mirrored {branch_name} placeholder drifted: {operation.slot_id}"
                    )
                runs = paragraphs[0].xpath("./w:r", namespaces=_WORD_NS)
                index = runs.index(run)
                prefix = "".join(
                    text for item in runs[:index]
                    for text in item.xpath(".//w:t/text()", namespaces=_WORD_NS)
                )
                suffix = "".join(
                    text for item in runs[index + 1:]
                    for text in item.xpath(".//w:t/text()", namespaces=_WORD_NS)
                )
                branch_evidence.append((prefix, suffix))
            if branch_evidence[0] != branch_evidence[1] or branch_evidence[0] != (
                locator.expected_prefix, locator.expected_suffix
            ):
                raise FixedTemplateBindingError(
                    f"mirrored branch semantics disagree: {operation.slot_id}"
                )
            targets.append((operation, (choice[0], fallback[0])))
            continue
        if isinstance(locator, InlineTextPlaceholderLocator):
            candidates = [
                node for node in body_nodes
                if etree.QName(node).localname == "p"
                and _canonical_sha(node) == locator.paragraph_sha256
            ]
            if len(candidates) != locator.occurrence_count or len(candidates) != 1:
                raise FixedTemplateBindingError(
                    f"inline placeholder did not resolve exactly once: {operation.slot_id}"
                )
            if locator.body_child_index >= len(body_nodes):
                raise FixedTemplateBindingError(
                    f"inline placeholder paragraph is absent: {operation.slot_id}"
                )
            paragraph = body_nodes[locator.body_child_index]
            if paragraph is not candidates[0]:
                raise FixedTemplateBindingError(
                    f"inline placeholder location changed: {operation.slot_id}"
                )
            ppr = paragraph.find(f"{{{_W_NS}}}pPr")
            if ppr is None or _canonical_sha(ppr) != locator.paragraph_property_hash:
                raise FixedTemplateBindingError(
                    f"inline placeholder paragraph properties changed: {operation.slot_id}"
                )
            runs = paragraph.xpath("./w:r", namespaces=_WORD_NS)
            if any(index >= len(runs) for index in locator.placeholder_run_indices):
                raise FixedTemplateBindingError(
                    f"inline placeholder run is absent: {operation.slot_id}"
                )
            hashes = tuple(
                _canonical_sha(runs[index].find(f"{{{_W_NS}}}rPr"))
                for index in locator.placeholder_run_indices
            )
            if hashes != locator.run_property_hashes:
                raise FixedTemplateBindingError(
                    f"inline placeholder formatting changed: {operation.slot_id}"
                )
            visible = "".join(paragraph.xpath(".//w:t/text()", namespaces=_WORD_NS))
            if not visible.startswith(locator.xml_fixed_prefix) or not visible.endswith(
                locator.fixed_suffix
            ):
                raise FixedTemplateBindingError(
                    f"inline placeholder fixed text changed: {operation.slot_id}"
                )
            placeholder_runs = [runs[index] for index in locator.placeholder_run_indices]
            if locator.placeholder_representation == "UNDERLINED_TAB":
                if len(placeholder_runs) != 1 or len(
                    placeholder_runs[0].xpath("./w:tab", namespaces=_WORD_NS)
                ) != 1 or placeholder_runs[0].xpath("./w:t", namespaces=_WORD_NS):
                    raise FixedTemplateBindingError(
                        f"inline tab placeholder changed: {operation.slot_id}"
                    )
            elif locator.placeholder_representation.startswith(
                "UNDERLINED_PRESERVED_SPACES:"
            ):
                expected_spaces = int(locator.placeholder_representation.rsplit(":", 1)[1])
                texts = paragraph.xpath(".//w:t", namespaces=_WORD_NS)
                if any(index >= len(texts) for index in locator.placeholder_text_node_indices):
                    raise FixedTemplateBindingError(
                        f"inline space placeholder is absent: {operation.slot_id}"
                    )
                nodes = [texts[index] for index in locator.placeholder_text_node_indices]
                if "".join(node.text or "" for node in nodes) != " " * expected_spaces:
                    raise FixedTemplateBindingError(
                        f"inline space placeholder changed: {operation.slot_id}"
                    )
            else:
                raise FixedTemplateBindingError(
                    f"unsupported inline placeholder representation: {operation.slot_id}"
                )
            targets.append((operation, paragraph))
            continue
        if isinstance(locator, TableCellLocator):
            if locator.table_index >= len(tables):
                raise FixedTemplateBindingError(f"table is absent: {operation.slot_id}")
            table = tables[locator.table_index]
            matching_tables = [item for item in tables if _canonical_sha(item) == locator.table_sha256]
            if len(matching_tables) != 1 or matching_tables[0] is not table:
                raise FixedTemplateBindingError(
                    f"table fingerprint did not resolve exactly once: {operation.slot_id}"
                )
            rows = table.xpath("./w:tr", namespaces=_WORD_NS)
            if len(rows) != locator.row_count or any(
                len(row.xpath("./w:tc", namespaces=_WORD_NS)) != locator.column_count
                for row in rows
            ):
                raise FixedTemplateBindingError(f"table dimensions changed: {operation.slot_id}")
            if _table_matrix(table) != locator.expected_table_text:
                raise FixedTemplateBindingError(f"table pre-state changed: {operation.slot_id}")
            try:
                cell = rows[locator.row_index].xpath("./w:tc", namespaces=_WORD_NS)[
                    locator.column_index
                ]
            except IndexError as error:
                raise FixedTemplateBindingError(f"cell is absent: {operation.slot_id}") from error
            if _text(cell):
                raise FixedTemplateBindingError(f"cell is not empty: {operation.slot_id}")
            paragraphs = cell.xpath("./w:p", namespaces=_WORD_NS)
            if len(paragraphs) != 1:
                raise FixedTemplateBindingError(
                    f"cell must contain exactly one existing paragraph: {operation.slot_id}"
                )
            targets.append((operation, paragraphs[0]))
            continue
        if isinstance(locator, SectionBodyParagraphLocator):
            indices = (
                locator.preceding_heading_body_child_index,
                locator.body_child_index,
                locator.following_boundary_body_child_index,
            )
            if any(index < 0 or index >= len(body_nodes) for index in indices):
                raise FixedTemplateBindingError(
                    f"section-body bounds are absent: {operation.slot_id}"
                )
            heading = body_nodes[locator.preceding_heading_body_child_index]
            paragraph = body_nodes[locator.body_child_index]
            boundary = body_nodes[locator.following_boundary_body_child_index]
            if (
                _text(heading) != locator.preceding_heading
                or _text(boundary) != locator.following_boundary_text
                or _canonical_sha(boundary) != locator.following_boundary_sha256
            ):
                raise FixedTemplateBindingError(
                    f"section-body boundary text drifted: {operation.slot_id}"
                )
            if etree.QName(paragraph).localname != "p" or _text(paragraph):
                raise FixedTemplateBindingError(
                    f"section-body destination is not empty: {operation.slot_id}"
                )
            if _canonical_sha(paragraph) != locator.paragraph_sha256:
                raise FixedTemplateBindingError(
                    f"section-body paragraph fingerprint mismatch: {operation.slot_id}"
                )
            style_values = paragraph.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_WORD_NS)
            style = style_values[0] if style_values else None
            if style != locator.expected_style:
                raise FixedTemplateBindingError(
                    f"section-body paragraph style mismatch: {operation.slot_id}"
                )
            structure = tuple(
                tuple(etree.QName(child).localname for child in run)
                for run in paragraph.xpath("./w:r", namespaces=_WORD_NS)
            )
            if structure != locator.expected_run_structure:
                raise FixedTemplateBindingError(
                    f"section-body run structure mismatch: {operation.slot_id}"
                )
            targets.append((operation, paragraph))
            continue
        if isinstance(locator, EmptyParagraphLocator):
            candidates = []
            for index in range(1, len(body_nodes) - 1):
                node = body_nodes[index]
                if etree.QName(node).localname != "p" or _text(node):
                    continue
                if (
                    _text(body_nodes[index - 1]) == locator.preceding_heading
                    and _text(body_nodes[index + 1]) == locator.following_text
                    and _canonical_sha(node) == locator.paragraph_sha256
                ):
                    candidates.append(node)
            if len(candidates) != 1:
                raise FixedTemplateBindingError(
                    f"empty paragraph did not resolve exactly once: {operation.slot_id}"
                )
            paragraph = candidates[0]
            runs = paragraph.xpath("./w:r", namespaces=_WORD_NS)
            try:
                breaks = runs[locator.page_break_run_index].xpath(
                    "./w:br", namespaces=_WORD_NS
                )
            except IndexError as error:
                raise FixedTemplateBindingError(
                    f"page-break run is absent: {operation.slot_id}"
                ) from error
            if (
                len(breaks) != 1
                or breaks[0].get(f"{{{_W_NS}}}type") != locator.page_break_type
            ):
                raise FixedTemplateBindingError(
                    f"page-break pre-state changed: {operation.slot_id}"
                )
            targets.append((operation, paragraph))
            continue
        if isinstance(locator, TextLocator):
            paragraphs = root.xpath(".//w:p", namespaces=_WORD_NS)
            candidates = [item for item in paragraphs if _text(item) == locator.expected_text]
            if len(candidates) != locator.occurrence_count or len(candidates) != 1:
                raise FixedTemplateBindingError(
                    f"existing text did not resolve exactly once: {operation.slot_id}"
                )
            paragraph = candidates[0]
            run_text = tuple(
                "".join(run.xpath(".//w:t/text()", namespaces=_WORD_NS))
                for run in paragraph.xpath("./w:r", namespaces=_WORD_NS)
            )
            if run_text != locator.expected_run_text:
                raise FixedTemplateBindingError(
                    f"existing text run structure changed: {operation.slot_id}"
                )
            if locator.parent_table_sha256 is not None:
                ancestors = paragraph.xpath("ancestor::w:tbl", namespaces=_WORD_NS)
                if len(ancestors) != 1 or _canonical_sha(ancestors[0]) != locator.parent_table_sha256:
                    raise FixedTemplateBindingError(
                        f"existing text table context changed: {operation.slot_id}"
                    )
            else:
                positions = [index for index, node in enumerate(body_nodes) if node is paragraph]
                if len(positions) != 1:
                    raise FixedTemplateBindingError(
                        f"existing text body context is ambiguous: {operation.slot_id}"
                    )
                position = positions[0]
                if (
                    position == 0
                    or position + 1 >= len(body_nodes)
                    or _text(body_nodes[position - 1]) != locator.preceding_body_text
                    or _text(body_nodes[position + 1]) != locator.following_body_text
                ):
                    raise FixedTemplateBindingError(
                        f"existing text nearby context changed: {operation.slot_id}"
                    )
            targets.append((operation, paragraph))
            continue
        raise FixedTemplateBindingError(f"unsupported locator: {operation.slot_id}")
    return targets


def mutate_document_xml(
    source_xml: bytes,
    plan: ReplacementOnlyBindingPlan,
    resolved: ResolvedTemplate,
) -> tuple[bytes, tuple[str, ...]]:
    _validate_plan_against_registry(plan, resolved)
    try:
        root = etree.fromstring(source_xml)
    except etree.XMLSyntaxError as error:
        raise FixedTemplateBindingError("source document XML is malformed") from error
    targets = _resolve_targets(root, plan)
    changed = []
    for operation, target in targets:
        if operation.operation is FixedSkeletonOperation.FILL_EXISTING_EMPTY_TABLE_CELL:
            target.append(_new_text_run(operation.value))
        elif operation.operation is FixedSkeletonOperation.FILL_EXISTING_EMPTY_PARAGRAPH:
            locator = operation.locator
            paragraph_properties = target.find(f"{{{_W_NS}}}pPr")
            if paragraph_properties is None:
                paragraph_properties = etree.Element(f"{{{_W_NS}}}pPr")
                target.insert(0, paragraph_properties)
            justification = paragraph_properties.find(f"{{{_W_NS}}}jc")
            if justification is None:
                justification = etree.SubElement(
                    paragraph_properties, f"{{{_W_NS}}}jc"
                )
            justification.set(f"{{{_W_NS}}}val", "both")

            paragraphs = operation.value.split("\n\n")
            if isinstance(locator, SectionBodyParagraphLocator):
                target.append(_new_text_run(paragraphs[0]))
                current_p = target
                for para_text in paragraphs[1:]:
                    new_p = etree.Element(f"{{{_W_NS}}}p")
                    new_p.append(etree.fromstring(etree.tostring(paragraph_properties)))
                    new_p.append(_new_text_run(para_text))
                    current_p.addnext(new_p)
                    current_p = new_p
            else:
                assert isinstance(locator, EmptyParagraphLocator)
                runs = target.xpath("./w:r", namespaces=_WORD_NS)
                page_break_run = runs[locator.page_break_run_index]
                if len(paragraphs) == 1:
                    page_break_run.addprevious(_new_text_run(paragraphs[0]))
                else:
                    page_break_run.addprevious(_new_text_run(paragraphs[0]))
                    current_p = target
                    for i, para_text in enumerate(paragraphs[1:], start=1):
                        new_p = etree.Element(f"{{{_W_NS}}}p")
                        new_pPr = etree.fromstring(etree.tostring(paragraph_properties))
                        new_p.append(new_pPr)
                        new_p.append(_new_text_run(para_text))
                        if i == len(paragraphs) - 1:
                            target.remove(page_break_run)
                            new_p.append(page_break_run)
                        current_p.addnext(new_p)
                        current_p = new_p
        elif operation.operation is FixedSkeletonOperation.REPLACE_EXISTING_TEXT:
            locator = operation.locator
            assert isinstance(locator, TextLocator)
            text_nodes = (
                target.xpath("./w:r", namespaces=_WORD_NS)[locator.target_run_index].xpath(
                    "./w:t", namespaces=_WORD_NS
                )
                if locator.target_run_index is not None
                else target.xpath(".//w:t", namespaces=_WORD_NS)
            )
            expected_target = (
                locator.expected_run_text[locator.target_run_index]
                if locator.target_run_index is not None
                else locator.expected_text
            )
            if len(text_nodes) != 1 or text_nodes[0].text != expected_target:
                raise FixedTemplateBindingError(
                    f"existing text node pre-state changed: {operation.slot_id}"
                )
            text_nodes[0].text = operation.value
        elif operation.operation is FixedSkeletonOperation.FILL_INLINE_PLACEHOLDER:
            locator = operation.locator
            if isinstance(locator, AlternateContentMirroredInlineLocator):
                assert isinstance(target, tuple) and len(target) == 2
                replacement_nodes = []
                for _ in target:
                    text = etree.Element(f"{{{_W_NS}}}t")
                    text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    text.text = operation.value
                    replacement_nodes.append(text)
                for run, text in zip(target, replacement_nodes):
                    tab = run.xpath("./w:tab", namespaces=_WORD_NS)[0]
                    tab.getparent().replace(tab, text)
            else:
                assert isinstance(locator, InlineTextPlaceholderLocator)
                runs = target.xpath("./w:r", namespaces=_WORD_NS)
                if locator.placeholder_representation == "UNDERLINED_TAB":
                    run = runs[locator.placeholder_run_indices[0]]
                    tab = run.xpath("./w:tab", namespaces=_WORD_NS)[0]
                    text = etree.Element(f"{{{_W_NS}}}t")
                    text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    text.text = operation.value + " "
                    tab.getparent().replace(tab, text)
                else:
                    text_nodes = target.xpath(".//w:t", namespaces=_WORD_NS)
                    indices = locator.placeholder_text_node_indices
                    text_nodes[indices[0]].text = operation.value
                    for index in indices[1:]:
                        text_nodes[index].text = ""
        else:
            raise FixedTemplateBindingError("forbidden binding operation")
        changed.append(operation.slot_id)
    return (
        etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True),
        tuple(changed),
    )


def replace_zip_part(package_path: Path, part_name: str, payload: bytes) -> None:
    temporary_handle = tempfile.NamedTemporaryFile(
        prefix="fixed-template-package-",
        suffix=".docx",
        dir=package_path.parent,
        delete=False,
    )
    rewritten = Path(temporary_handle.name)
    temporary_handle.close()
    try:
        with ZipFile(package_path) as source, ZipFile(rewritten, "w", compression=ZIP_DEFLATED) as output:
            found = False
            for source_info in source.infolist():
                item_payload = source.read(source_info.filename)
                if source_info.filename == part_name:
                    item_payload = payload
                    found = True
                info = ZipInfo(source_info.filename, date_time=source_info.date_time)
                info.compress_type = source_info.compress_type
                info.comment = source_info.comment
                info.extra = source_info.extra
                info.internal_attr = source_info.internal_attr
                info.external_attr = source_info.external_attr
                info.create_system = source_info.create_system
                output.writestr(info, item_payload)
            if not found:
                raise FixedTemplateBindingError(f"package part is absent: {part_name}")
        os.replace(rewritten, package_path)
    except (BadZipFile, OSError) as error:
        raise FixedTemplateBindingError("working copy is not a writable valid DOCX package") from error
    finally:
        if rewritten.exists():
            rewritten.unlink()


class FixedTemplateBinding:
    """Apply one registry-derived plan to an already-created working copy."""

    def apply(
        self,
        plan: ReplacementOnlyBindingPlan,
        resolved: ResolvedTemplate,
        working_copy: Path,
    ) -> tuple[str, ...]:
        if working_copy.resolve() == resolved.source_path.resolve():
            raise FixedTemplateBindingError("source master cannot be used as a working copy")
        if file_sha256(working_copy) != plan.source_sha256.upper():
            raise FixedTemplateBindingError("working copy does not match the source master hash")
        try:
            with ZipFile(working_copy) as package:
                source_xml = package.read(_DOCUMENT_PART)
        except (BadZipFile, KeyError, OSError) as error:
            raise FixedTemplateBindingError("working copy is not a valid DOCX package") from error
        output_xml, changed = mutate_document_xml(source_xml, plan, resolved)
        replace_zip_part(working_copy, _DOCUMENT_PART, output_xml)
        return changed


__all__ = [
    "FixedTemplateBinding",
    "FixedTemplateBindingError",
    "file_sha256",
    "mutate_document_xml",
    "replace_zip_part",
]
