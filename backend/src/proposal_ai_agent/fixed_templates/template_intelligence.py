"""Deterministic, selected-template-local structural intelligence.

This module reads a resolved certified DOCX and never mutates it. It reports
mechanical structure and candidate evidence only. Candidate discovery never
creates writable authority; that remains exclusively in SlotRegistry.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

from lxml import etree

from .contracts import (
    InlineTextPlaceholderLocator,
    SlotDefinition,
    TableCellLocator,
    template_identity_value,
)
from .resolver import ResolvedTemplate


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
NS = {"w": W, "a": A, "mc": MC}
PRODUCTION_RUNTIME_AUTHORITY = True
COMPONENT_ROLE = "STRUCTURE_ONLY"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_UNDERLINE_NONE = {"none", "0", "false"}


class StructuralElementKind(str, Enum):
    PARAGRAPH = "PARAGRAPH"
    TABLE = "TABLE"
    CONTENT_CONTROL = "CONTENT_CONTROL"
    SECTION_PROPERTIES = "SECTION_PROPERTIES"
    OTHER = "OTHER"


class PlaceholderKind(str, Enum):
    UNDERSCORE_SEQUENCE = "UNDERSCORE_SEQUENCE"
    HYPHEN_SEQUENCE = "HYPHEN_SEQUENCE"
    BRACKETED_PLACEHOLDER = "BRACKETED_PLACEHOLDER"
    UNDERLINED_SPACE = "UNDERLINED_SPACE"
    UNDERLINED_TAB = "UNDERLINED_TAB"
    EMPTY_UNDERLINED_RUN = "EMPTY_UNDERLINED_RUN"


class CertificationState(str, Enum):
    CERTIFIED = "CERTIFIED"
    STATIC = "STATIC"
    LAYOUT_ONLY = "LAYOUT_ONLY"
    AMBIGUOUS_UNCERTIFIED = "AMBIGUOUS_UNCERTIFIED"
    UNUSABLE = "UNUSABLE"


class TableCellClassification(str, Enum):
    STATIC = "STATIC"
    INTENTIONALLY_BLANK_LAYOUT = "INTENTIONALLY_BLANK_LAYOUT"
    DYNAMIC_VALUE = "DYNAMIC_VALUE"
    AMBIGUOUS = "AMBIGUOUS"


@dataclass(frozen=True)
class RunStructure:
    run_index: int
    text: str
    has_tab: bool
    has_break: bool
    underline: str | None
    bold: bool
    italic: bool
    style_id: str | None


@dataclass(frozen=True)
class ParagraphStructure:
    structural_id: str
    body_child_index: int
    paragraph_index: int
    text: str
    style_id: str | None
    resolved_outline_level: int | None
    is_empty: bool
    has_page_break: bool
    has_drawing: bool
    has_section_properties: bool
    runs: tuple[RunStructure, ...]


@dataclass(frozen=True)
class HeadingStructure:
    heading_id: str
    visible_text: str
    level: int
    parent_heading_id: str | None
    parent_subheading_id: str | None
    body_child_index: int
    paragraph_index: int
    style_id: str | None
    fixed: bool
    content_start_body_index: int
    content_end_body_index: int


@dataclass(frozen=True)
class PlaceholderSpan:
    run_index: int
    start: int
    end: int


@dataclass(frozen=True)
class PlaceholderCandidate:
    candidate_id: str
    xml_path: str
    kind: PlaceholderKind
    package_part: str
    body_child_index: int
    paragraph_index: int | None
    table_index: int | None
    row_index: int | None
    column_index: int | None
    branch: str
    spans: tuple[PlaceholderSpan, ...]
    prefix: str
    suffix: str
    parent_heading_id: str | None
    parent_subheading_id: str | None
    registered_slot_id: str | None
    certification_state: CertificationState


@dataclass(frozen=True)
class TableCellStructure:
    row_index: int
    column_index: int
    text: str
    grid_span: int
    vertical_merge: str | None
    left_label: str | None
    column_header: str | None
    classification: TableCellClassification
    registered_slot_id: str | None


@dataclass(frozen=True)
class TableStructure:
    structural_id: str
    body_child_index: int
    table_index: int
    row_count: int
    cells: tuple[TableCellStructure, ...]


@dataclass(frozen=True)
class TemplateStructure:
    template_id: str
    source_sha256: str
    source_path: Path
    body_order: tuple[StructuralElementKind, ...]
    paragraphs: tuple[ParagraphStructure, ...]
    headings: tuple[HeadingStructure, ...]
    tables: tuple[TableStructure, ...]
    placeholders: tuple[PlaceholderCandidate, ...]


def _text(node: etree._Element) -> str:
    return "".join(node.xpath(".//w:t/text() | .//a:t/text()", namespaces=NS))


def _canonical_hash(node: etree._Element) -> str:
    return sha256(etree.tostring(node, method="c14n")).hexdigest()


def _direct_run_text(run: etree._Element) -> str:
    pieces: list[str] = []
    for child in run:
        local = etree.QName(child).localname
        if local in {"t", "instrText"}:
            pieces.append(child.text or "")
        elif local == "tab":
            pieces.append("\t")
    return "".join(pieces)


def _style_levels(styles: etree._Element) -> dict[str, int]:
    levels: dict[str, int] = {}
    style_nodes = {
        value: node
        for node in styles.xpath("./w:style[@w:type='paragraph']", namespaces=NS)
        for value in node.xpath("./@w:styleId", namespaces=NS)
    }

    def resolve(style_id: str, seen: frozenset[str] = frozenset()) -> int | None:
        if style_id in seen or style_id not in style_nodes:
            return None
        node = style_nodes[style_id]
        direct = node.xpath("./w:pPr/w:outlineLvl/@w:val", namespaces=NS)
        if direct:
            level = int(direct[0]) + 1
            return level if 1 <= level <= 9 else None
        name = node.xpath("./w:name/@w:val", namespaces=NS)
        if name:
            match = re.fullmatch(r"heading\s*([1-9])", name[0], re.IGNORECASE)
            if match:
                return int(match.group(1))
        based_on = node.xpath("./w:basedOn/@w:val", namespaces=NS)
        return resolve(based_on[0], seen | {style_id}) if based_on else None

    for style_id in style_nodes:
        level = resolve(style_id)
        if level is not None:
            levels[style_id] = level
    return levels


class TemplateStructuralAnalyzer:
    """Analyze only the selected, already-resolved certified template."""

    def analyze(self, resolved: ResolvedTemplate) -> TemplateStructure:
        if not isinstance(resolved, ResolvedTemplate):
            raise TypeError("analysis requires a ResolvedTemplate")
        try:
            with ZipFile(resolved.source_path) as package:
                document = etree.fromstring(package.read("word/document.xml"))
                styles = (
                    etree.fromstring(package.read("word/styles.xml"))
                    if "word/styles.xml" in package.namelist()
                    else etree.Element(f"{{{W}}}styles")
                )
        except (BadZipFile, KeyError, OSError, etree.XMLSyntaxError) as error:
            raise ValueError("selected template is not an analyzable DOCX") from error

        body = document.xpath("./w:body", namespaces=NS)[0]
        body_nodes = list(body)
        style_levels = _style_levels(styles)
        paragraphs: list[ParagraphStructure] = []
        paragraph_by_body: dict[int, ParagraphStructure] = {}
        paragraph_index = 0
        for body_index, node in enumerate(body_nodes):
            if etree.QName(node).localname != "p":
                continue
            direct_style = node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
            style_id = direct_style[0] if direct_style else None
            runs = tuple(self._run(run_index, run) for run_index, run in enumerate(
                node.xpath("./w:r", namespaces=NS)
            ))
            value = _text(node)
            item = ParagraphStructure(
                structural_id=f"p-{body_index:04d}-{_canonical_hash(node)[:12]}",
                body_child_index=body_index,
                paragraph_index=paragraph_index,
                text=value,
                style_id=style_id,
                resolved_outline_level=style_levels.get(style_id or ""),
                is_empty=not value.strip(),
                has_page_break=bool(node.xpath(".//w:br[@w:type='page']", namespaces=NS)),
                has_drawing=bool(node.xpath(".//w:drawing | .//w:pict", namespaces=NS)),
                has_section_properties=bool(node.xpath("./w:pPr/w:sectPr", namespaces=NS)),
                runs=runs,
            )
            paragraphs.append(item)
            paragraph_by_body[body_index] = item
            paragraph_index += 1

        headings = self._headings(paragraphs, len(body_nodes))
        heading_owner = self._heading_owners(headings, len(body_nodes))
        tables = self._tables(document, body_nodes, resolved)
        placeholders = self._placeholders(
            document, body, paragraph_by_body, heading_owner, resolved
        )
        kind_map = {
            "p": StructuralElementKind.PARAGRAPH,
            "tbl": StructuralElementKind.TABLE,
            "sdt": StructuralElementKind.CONTENT_CONTROL,
            "sectPr": StructuralElementKind.SECTION_PROPERTIES,
        }
        kinds = tuple(
            kind_map.get(etree.QName(node).localname, StructuralElementKind.OTHER)
            for node in body_nodes
        )
        return TemplateStructure(
            template_id=template_identity_value(resolved.descriptor.template_id),
            source_sha256=resolved.descriptor.sha256.upper(),
            source_path=resolved.source_path,
            body_order=kinds,
            paragraphs=tuple(paragraphs),
            headings=tuple(headings),
            tables=tuple(tables),
            placeholders=tuple(placeholders),
        )

    @staticmethod
    def _run(index: int, run: etree._Element) -> RunStructure:
        underline = run.xpath("./w:rPr/w:u/@w:val", namespaces=NS)
        style = run.xpath("./w:rPr/w:rStyle/@w:val", namespaces=NS)
        return RunStructure(
            run_index=index,
            text=_direct_run_text(run),
            has_tab=bool(run.xpath("./w:tab", namespaces=NS)),
            has_break=bool(run.xpath("./w:br", namespaces=NS)),
            underline=underline[0] if underline else None,
            bold=bool(run.xpath("./w:rPr/w:b[not(@w:val='0') and not(@w:val='false')]", namespaces=NS)),
            italic=bool(run.xpath("./w:rPr/w:i[not(@w:val='0') and not(@w:val='false')]", namespaces=NS)),
            style_id=style[0] if style else None,
        )

    @staticmethod
    def _headings(
        paragraphs: list[ParagraphStructure], body_count: int
    ) -> list[HeadingStructure]:
        candidates = [
            paragraph for paragraph in paragraphs
            if paragraph.resolved_outline_level is not None
            and paragraph.text.strip()
            and not paragraph.has_drawing
        ]
        provisional: list[HeadingStructure] = []
        parents: list[HeadingStructure] = []
        for position, paragraph in enumerate(candidates):
            level = paragraph.resolved_outline_level or 1
            while parents and parents[-1].level >= level:
                parents.pop()
            parent = parents[-1] if parents else None
            next_boundary = next(
                (
                    item.body_child_index
                    for item in candidates[position + 1 :]
                    if (item.resolved_outline_level or 1) <= level
                ),
                body_count,
            )
            slug = re.sub(r"[^a-z0-9]+", "-", paragraph.text.casefold()).strip("-")
            heading = HeadingStructure(
                heading_id=f"h-{paragraph.body_child_index:04d}-{slug[:64] or 'untitled'}",
                visible_text=paragraph.text.strip(),
                level=level,
                parent_heading_id=parent.heading_id if parent else None,
                parent_subheading_id=(
                    parent.heading_id if parent and parent.level > 1 else None
                ),
                body_child_index=paragraph.body_child_index,
                paragraph_index=paragraph.paragraph_index,
                style_id=paragraph.style_id,
                fixed=True,
                content_start_body_index=paragraph.body_child_index + 1,
                content_end_body_index=max(paragraph.body_child_index, next_boundary - 1),
            )
            provisional.append(heading)
            parents.append(heading)
        return provisional

    @staticmethod
    def _heading_owners(
        headings: list[HeadingStructure], body_count: int
    ) -> dict[int, HeadingStructure | None]:
        result: dict[int, HeadingStructure | None] = {}
        current: HeadingStructure | None = None
        by_index = {heading.body_child_index: heading for heading in headings}
        for index in range(body_count):
            if index in by_index:
                current = by_index[index]
            result[index] = current
        return result

    @staticmethod
    def _tables(
        document: etree._Element,
        body_nodes: list[etree._Element],
        resolved: ResolvedTemplate,
    ) -> list[TableStructure]:
        registered = {
            (slot.locator.table_index, slot.locator.row_index, slot.locator.column_index): slot.slot_id
            for slot in resolved.slot_registry.slots
            if isinstance(slot.locator, TableCellLocator)
        }
        body = document.xpath("./w:body", namespaces=NS)[0]
        tables = document.xpath("./w:body/w:tbl", namespaces=NS)
        results: list[TableStructure] = []
        for table_index, table in enumerate(tables):
            rows = table.xpath("./w:tr", namespaces=NS)
            cells_out: list[TableCellStructure] = []
            for row_index, row in enumerate(rows):
                cells = row.xpath("./w:tc", namespaces=NS)
                for column_index, cell in enumerate(cells):
                    value = _text(cell).strip()
                    slot_id = registered.get((table_index, row_index, column_index))
                    left = _text(cells[column_index - 1]).strip() if column_index else None
                    header_cells = rows[0].xpath("./w:tc", namespaces=NS) if rows else []
                    header = (
                        _text(header_cells[column_index]).strip()
                        if row_index and column_index < len(header_cells) else None
                    )
                    empty_paragraphs = sum(
                        not _text(paragraph).strip()
                        for paragraph in cell.xpath("./w:p", namespaces=NS)
                    )
                    classification = (
                        TableCellClassification.DYNAMIC_VALUE
                        if slot_id
                        else TableCellClassification.AMBIGUOUS
                        if not value and (left or header)
                        else TableCellClassification.INTENTIONALLY_BLANK_LAYOUT
                        if not value or empty_paragraphs
                        else TableCellClassification.STATIC
                    )
                    span = cell.xpath("./w:tcPr/w:gridSpan/@w:val", namespaces=NS)
                    merge = cell.xpath("./w:tcPr/w:vMerge/@w:val", namespaces=NS)
                    merge_node = cell.xpath("./w:tcPr/w:vMerge", namespaces=NS)
                    cells_out.append(TableCellStructure(
                        row_index=row_index,
                        column_index=column_index,
                        text=value,
                        grid_span=int(span[0]) if span else 1,
                        vertical_merge=(merge[0] if merge else "continue" if merge_node else None),
                        left_label=left or None,
                        column_header=header or None,
                        classification=classification,
                        registered_slot_id=slot_id,
                    ))
            results.append(TableStructure(
                structural_id=f"tbl-{table_index:03d}-{_canonical_hash(table)[:12]}",
                body_child_index=body.index(table),
                table_index=table_index,
                row_count=len(rows),
                cells=tuple(cells_out),
            ))
        return results

    def _placeholders(
        self,
        document: etree._Element,
        body: etree._Element,
        paragraphs: dict[int, ParagraphStructure],
        owners: dict[int, HeadingStructure | None],
        resolved: ResolvedTemplate,
    ) -> list[PlaceholderCandidate]:
        registered = {
            slot.locator.body_child_index: slot
            for slot in resolved.slot_registry.slots
            if isinstance(slot.locator, InlineTextPlaceholderLocator)
        }
        results: list[PlaceholderCandidate] = []
        logical_keys: set[tuple[object, ...]] = set()
        for paragraph in document.xpath(".//w:p[not(descendant::w:p)]", namespaces=NS):
            top = paragraph
            while top.getparent() is not None and top.getparent() is not body:
                top = top.getparent()
            if top.getparent() is not body:
                continue
            body_index = body.index(top)
            paragraph_meta = paragraphs.get(body_index)
            runs = paragraph.xpath("./w:r", namespaces=NS)
            values = [_direct_run_text(run) for run in runs]
            owner = owners.get(body_index)
            branch = (
                "ALTERNATECONTENT_CHOICE"
                if paragraph.xpath("ancestor::mc:Choice", namespaces=NS)
                else "ALTERNATECONTENT_FALLBACK"
                if paragraph.xpath("ancestor::mc:Fallback", namespaces=NS)
                else "MAIN"
            )
            for kind, spans in self._glyph_spans(values):
                self._append_placeholder(
                    results, logical_keys, kind, paragraph, body_index,
                    paragraph_meta, values, spans, branch, owner, registered,
                )
            for run_index, run in enumerate(runs):
                underline = run.xpath("./w:rPr/w:u/@w:val", namespaces=NS)
                if not underline or underline[0].casefold() in _UNDERLINE_NONE:
                    continue
                texts = run.xpath("./w:t", namespaces=NS)
                direct = "".join(node.text or "" for node in texts)
                if run.xpath("./w:tab", namespaces=NS):
                    kind = PlaceholderKind.UNDERLINED_TAB
                elif direct and not direct.strip():
                    kind = PlaceholderKind.UNDERLINED_SPACE
                elif not direct:
                    kind = PlaceholderKind.EMPTY_UNDERLINED_RUN
                else:
                    continue
                self._append_placeholder(
                    results, logical_keys, kind, paragraph, body_index,
                    paragraph_meta, values,
                    (PlaceholderSpan(run_index, 0, max(1, len(direct))),),
                    branch, owner, registered,
                )
        return results

    @staticmethod
    def _glyph_spans(values: list[str]) -> tuple[tuple[PlaceholderKind, tuple[PlaceholderSpan, ...]], ...]:
        flattened = "".join(values)
        offsets: list[tuple[int, int, int]] = []
        position = 0
        for run_index, value in enumerate(values):
            offsets.append((run_index, position, position + len(value)))
            position += len(value)
        found: list[tuple[PlaceholderKind, tuple[PlaceholderSpan, ...]]] = []
        patterns = (
            (PlaceholderKind.UNDERSCORE_SEQUENCE, r"_{3,}"),
            (PlaceholderKind.HYPHEN_SEQUENCE, r"-{4,}"),
            (PlaceholderKind.BRACKETED_PLACEHOLDER, r"\[(?:tbd|todo|insert|replace|placeholder)[^\]]*\]"),
        )
        for kind, pattern in patterns:
            for match in re.finditer(pattern, flattened, re.IGNORECASE):
                spans = tuple(
                    PlaceholderSpan(
                        run_index,
                        max(0, match.start() - start),
                        min(end, match.end()) - start,
                    )
                    for run_index, start, end in offsets
                    if start < match.end() and end > match.start()
                )
                found.append((kind, spans))
        return tuple(found)

    @staticmethod
    def _append_placeholder(
        results: list[PlaceholderCandidate],
        logical_keys: set[tuple[object, ...]],
        kind: PlaceholderKind,
        paragraph: etree._Element,
        body_index: int,
        paragraph_meta: ParagraphStructure | None,
        values: list[str],
        spans: tuple[PlaceholderSpan, ...],
        branch: str,
        owner: HeadingStructure | None,
        registered: dict[int, SlotDefinition],
    ) -> None:
        first, last = spans[0], spans[-1]
        prefix = "".join(values[: first.run_index]) + values[first.run_index][: first.start]
        suffix = values[last.run_index][last.end :] + "".join(values[last.run_index + 1 :])
        slot = registered.get(body_index)
        registered_slot_id = None
        if slot is not None:
            locator = slot.locator
            assert isinstance(locator, InlineTextPlaceholderLocator)
            if first.run_index in locator.placeholder_run_indices:
                registered_slot_id = slot.slot_id
        key = (body_index, branch, kind.value, tuple((s.run_index, s.start, s.end) for s in spans))
        if key in logical_keys:
            return
        logical_keys.add(key)
        ancestor_tables = paragraph.xpath("ancestor::w:tbl[1]", namespaces=NS)
        table_index = row_index = column_index = None
        if ancestor_tables:
            table = ancestor_tables[0]
            all_tables = paragraph.getroottree().xpath(
                "/w:document/w:body/w:tbl", namespaces=NS
            )
            table_index = all_tables.index(table) if table in all_tables else None
            rows = table.xpath("./w:tr", namespaces=NS)
            ancestor_rows = paragraph.xpath("ancestor::w:tr[1]", namespaces=NS)
            ancestor_cells = paragraph.xpath("ancestor::w:tc[1]", namespaces=NS)
            if ancestor_rows and ancestor_rows[0] in rows:
                row_index = rows.index(ancestor_rows[0])
                cells = ancestor_rows[0].xpath("./w:tc", namespaces=NS)
                if ancestor_cells and ancestor_cells[0] in cells:
                    column_index = cells.index(ancestor_cells[0])
        digest = sha256(repr(key).encode("utf-8")).hexdigest()[:12]
        results.append(PlaceholderCandidate(
            candidate_id=f"ph-{body_index:04d}-{digest}",
            xml_path=paragraph.getroottree().getpath(paragraph),
            kind=kind,
            package_part="word/document.xml",
            body_child_index=body_index,
            paragraph_index=paragraph_meta.paragraph_index if paragraph_meta else None,
            table_index=table_index,
            row_index=row_index,
            column_index=column_index,
            branch=branch,
            spans=spans,
            prefix=prefix.strip(),
            suffix=suffix.strip(),
            parent_heading_id=owner.heading_id if owner else None,
            parent_subheading_id=(owner.heading_id if owner and owner.level > 1 else None),
            registered_slot_id=registered_slot_id,
            certification_state=(
                CertificationState.CERTIFIED
                if registered_slot_id else CertificationState.AMBIGUOUS_UNCERTIFIED
            ),
        ))


__all__ = [
    "CertificationState",
    "HeadingStructure",
    "ParagraphStructure",
    "PlaceholderCandidate",
    "PlaceholderKind",
    "RunStructure",
    "StructuralElementKind",
    "TableCellClassification",
    "TableCellStructure",
    "TableStructure",
    "TemplateStructuralAnalyzer",
    "TemplateStructure",
]
