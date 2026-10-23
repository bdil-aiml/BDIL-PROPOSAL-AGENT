"""Pre-compilation DOCX registration inspection and human review support.

The compiled package remains authoritative at runtime.  This module reads only a
source DOCX and produces registration evidence for an administrator before any
``ReviewedSlot`` or runtime package is created.
"""

from __future__ import annotations

from collections import Counter
from enum import Enum
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from typing import Any, Iterable, Mapping, Sequence
from zipfile import BadZipFile, ZipFile

from lxml import etree
from pydantic import Field, model_validator

from .models import FrozenModel
from .ooxml_binding import replace_zip_part
from .registry import canonical_json, digest_file


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
V = "urn:schemas-microsoft-com:vml"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
NS = {"w": W, "r": R, "mc": MC, "v": V, "a": A, "wp": WP}


class CandidateRegionType(str, Enum):
    PLACEHOLDER = "PLACEHOLDER"
    EMPTY_AFTER_HEADING = "EMPTY_AFTER_HEADING"
    EMPTY_TABLE_CELL = "EMPTY_TABLE_CELL"
    TEXTBOX = "TEXTBOX"
    CONTENT_CONTROL = "CONTENT_CONTROL"
    ADMIN_ADDED = "ADMIN_ADDED"


class ProposedRuntimeClassification(str, Enum):
    STATIC = "STATIC"
    DIRECT_FACT = "DIRECT_FACT"
    TABLE = "TABLE"
    NARRATIVE = "NARRATIVE"
    UNKNOWN = "UNKNOWN"


class RegistrationReviewStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    CORRECTED = "CORRECTED"
    IGNORE_APPROVED = "IGNORE_APPROVED"


class LocationKind(str, Enum):
    BODY_PARAGRAPH = "BODY_PARAGRAPH"
    BODY_INSERT_AFTER = "BODY_INSERT_AFTER"
    TABLE_CELL = "TABLE_CELL"
    TEXTBOX = "TEXTBOX"
    CONTENT_CONTROL = "CONTENT_CONTROL"
    PART_PARAGRAPH = "PART_PARAGRAPH"


class CandidateRegionLocation(FrozenModel):
    kind: LocationKind
    structural_location: str = Field(min_length=1)
    page_hint: int | None = Field(default=None, ge=1)
    body_index: int | None = Field(default=None, ge=0)
    paragraph_index: int | None = Field(default=None, ge=0)
    table_index: int | None = Field(default=None, ge=0)
    row_index: int | None = Field(default=None, ge=0)
    column_index: int | None = Field(default=None, ge=0)
    textbox_index: int | None = Field(default=None, ge=0)
    content_control_index: int | None = Field(default=None, ge=0)
    marker_index: int | None = Field(default=None, ge=0)


class CandidateRegion(FrozenModel):
    region_id: str = Field(pattern=r"^R-[0-9A-F]{12}$")
    region_type: CandidateRegionType
    package_part: str = Field(min_length=1)
    visible_context: str
    location: CandidateRegionLocation
    proposed_classification: ProposedRuntimeClassification
    confidence: float = Field(ge=0.0, le=1.0)
    review_status: RegistrationReviewStatus = RegistrationReviewStatus.PENDING
    detection_reason: tuple[str, ...] = Field(min_length=1)
    detector_types: tuple[CandidateRegionType, ...] = Field(min_length=1)
    physical_anchor: str = Field(min_length=1)
    anchor_fingerprint: str | None = Field(
        default=None, pattern=r"^[0-9a-fA-F]{64}$"
    )


class HeadingInventoryItem(FrozenModel):
    text: str
    level: int = Field(ge=1, le=9)
    style: str | None = None
    body_index: int = Field(ge=0)
    page_hint: int | None = Field(default=None, ge=1)


class TableInventoryItem(FrozenModel):
    package_part: str
    table_index: int = Field(ge=0)
    body_index: int | None = Field(default=None, ge=0)
    rows: int = Field(ge=0)
    columns: int = Field(ge=0)
    visible_text: tuple[tuple[str, ...], ...]


class ListInventoryItem(FrozenModel):
    package_part: str
    paragraph_index: int = Field(ge=0)
    body_index: int | None = Field(default=None, ge=0)
    style: str | None = None
    text: str


class BreakInventoryItem(FrozenModel):
    package_part: str
    break_type: str
    structural_location: str
    body_index: int | None = Field(default=None, ge=0)


class HeaderFooterInventoryItem(FrozenModel):
    package_part: str
    kind: str
    visible_text: str
    paragraph_count: int = Field(ge=0)
    table_count: int = Field(ge=0)


class TextboxInventoryItem(FrozenModel):
    package_part: str
    textbox_index: int = Field(ge=0)
    body_index: int | None = Field(default=None, ge=0)
    visible_text: str
    empty: bool
    placeholder_like: bool
    anchor_fingerprint: str


class ContentControlInventoryItem(FrozenModel):
    package_part: str
    content_control_index: int = Field(ge=0)
    tag: str | None = None
    title: str | None = None
    control_type: str
    visible_context: str
    meaningful_anchor: bool


class MediaInventoryItem(FrozenModel):
    package_part: str
    relationship_ids: tuple[str, ...] = ()
    referenced_from: tuple[str, ...] = ()


class RegistrationException(FrozenModel):
    exception_id: str = Field(pattern=r"^E-[0-9A-F]{12}$")
    package_part: str
    exception_type: str
    message: str
    structural_location: str | None = None
    blocks_certification: bool = True
    resolved: bool = False


class CandidateRegistrationInventory(FrozenModel):
    schema_version: str = "1"
    source_path: str
    source_sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    template_label: str
    headings: tuple[HeadingInventoryItem, ...] = ()
    tables: tuple[TableInventoryItem, ...] = ()
    lists: tuple[ListInventoryItem, ...] = ()
    page_breaks: tuple[BreakInventoryItem, ...] = ()
    section_breaks: tuple[BreakInventoryItem, ...] = ()
    headers_footers: tuple[HeaderFooterInventoryItem, ...] = ()
    textboxes: tuple[TextboxInventoryItem, ...] = ()
    content_controls: tuple[ContentControlInventoryItem, ...] = ()
    media: tuple[MediaInventoryItem, ...] = ()
    candidate_regions: tuple[CandidateRegion, ...] = ()
    exceptions: tuple[RegistrationException, ...] = ()

    @model_validator(mode="after")
    def unique_ids(self) -> "CandidateRegistrationInventory":
        region_ids = tuple(item.region_id for item in self.candidate_regions)
        exception_ids = tuple(item.exception_id for item in self.exceptions)
        if len(region_ids) != len(set(region_ids)):
            raise ValueError("candidate region IDs must be unique")
        if len(exception_ids) != len(set(exception_ids)):
            raise ValueError("registration exception IDs must be unique")
        return self


class AdminDecisionAction(str, Enum):
    APPROVE = "APPROVE"
    CHANGE_TYPE = "CHANGE_TYPE"
    IGNORE = "IGNORE"
    ADD_MISSED_REGION = "ADD_MISSED_REGION"
    RESOLVE_EXCEPTION = "RESOLVE_EXCEPTION"


class AdminReviewDecision(FrozenModel):
    action: AdminDecisionAction
    region_id: str | None = None
    exception_id: str | None = None
    classification: ProposedRuntimeClassification | None = None
    package_part: str | None = None
    visible_context: str | None = None
    structural_location: str | None = None

    @model_validator(mode="after")
    def validate_action(self) -> "AdminReviewDecision":
        if self.action in {
            AdminDecisionAction.APPROVE,
            AdminDecisionAction.CHANGE_TYPE,
            AdminDecisionAction.IGNORE,
        } and not self.region_id:
            raise ValueError("region decision requires region_id")
        if self.action is AdminDecisionAction.CHANGE_TYPE and self.classification is None:
            raise ValueError("CHANGE_TYPE requires classification")
        if self.action is AdminDecisionAction.ADD_MISSED_REGION:
            if not all((self.package_part, self.visible_context, self.structural_location)):
                raise ValueError("ADD_MISSED_REGION requires package part, context, and location")
        if self.action is AdminDecisionAction.RESOLVE_EXCEPTION and not self.exception_id:
            raise ValueError("RESOLVE_EXCEPTION requires exception_id")
        return self


class RegistrationCertificationResult(FrozenModel):
    certifiable: bool
    pending_region_ids: tuple[str, ...] = ()
    unresolved_exception_ids: tuple[str, ...] = ()
    missing_approved_binding_region_ids: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


class KnownBindingEvaluation(FrozenModel):
    known_binding_count: int = Field(ge=0)
    matched_known_slots: tuple[str, ...] = ()
    unmatched_known_slots: tuple[str, ...] = ()
    false_positive_region_ids: tuple[str, ...] = ()


class _Finding:
    def __init__(
        self,
        *,
        region_type: CandidateRegionType,
        package_part: str,
        visible_context: str,
        location: CandidateRegionLocation,
        proposed_classification: ProposedRuntimeClassification,
        confidence: float,
        reason: str,
        physical_key: str,
        anchor_fingerprint: str | None = None,
    ) -> None:
        self.region_type = region_type
        self.package_part = package_part
        self.visible_context = visible_context
        self.location = location
        self.proposed_classification = proposed_classification
        self.confidence = confidence
        self.reason = reason
        self.physical_key = physical_key
        self.anchor_fingerprint = anchor_fingerprint


_PLACEHOLDER_PATTERN = re.compile(
    r"_{3,}|\[(?:TBD|TODO|INSERT(?:\s+[^\]]+)?)\]|"
    r"<(?:TBD|TODO|INSERT(?:\s+[^>]+)?)>|\bX{4,}\b",
    re.IGNORECASE,
)


def _local(node: etree._Element) -> str:
    return etree.QName(node).localname


def _active_children(node: etree._Element) -> Iterable[etree._Element]:
    if _local(node) == "AlternateContent" and etree.QName(node).namespace == MC:
        choices = node.xpath("./mc:Choice", namespaces=NS)
        selected = choices[0] if choices else None
        if selected is None:
            fallbacks = node.xpath("./mc:Fallback", namespaces=NS)
            selected = fallbacks[0] if fallbacks else None
        if selected is not None:
            yield from selected
        return
    yield from node


def _is_in_inactive_fallback(node: etree._Element) -> bool:
    for ancestor in node.iterancestors():
        if _local(ancestor) != "Fallback" or etree.QName(ancestor).namespace != MC:
            continue
        parent = ancestor.getparent()
        if parent is not None and parent.xpath("./mc:Choice", namespaces=NS):
            return True
    return False


def _visible_text(node: etree._Element, *, exclude_textboxes: bool = False) -> str:
    fragments: list[str] = []

    def visit(current: etree._Element) -> None:
        if _is_in_inactive_fallback(current):
            return
        name = _local(current)
        if exclude_textboxes and name == "txbxContent":
            return
        if name == "t":
            fragments.append(current.text or "")
            return
        if name == "tab":
            fragments.append("\t")
            return
        if name in {"br", "cr"}:
            fragments.append("\n")
            return
        for child in _active_children(current):
            visit(child)

    visit(node)
    return re.sub(r"[ \f\v]+", " ", "".join(fragments)).strip()


def _context(value: str, limit: int = 280) -> str:
    normalized = re.sub(r"\s+", " ", value).strip()
    return normalized if len(normalized) <= limit else normalized[: limit - 1] + "…"


def _fingerprint(node: etree._Element) -> str:
    return sha256(etree.tostring(node, method="c14n")).hexdigest()


def _stable_id(prefix: str, value: str) -> str:
    return f"{prefix}-{sha256(value.encode('utf-8')).hexdigest()[:12].upper()}"


def _style_levels(styles: etree._Element | None) -> dict[str, int]:
    if styles is None:
        return {}
    result: dict[str, int] = {}
    for style in styles.xpath("./w:style[@w:type='paragraph']", namespaces=NS):
        style_id = style.get(f"{{{W}}}styleId")
        outlines = style.xpath("./w:pPr/w:outlineLvl/@w:val", namespaces=NS)
        names = style.xpath("./w:name/@w:val", namespaces=NS)
        level = int(outlines[0]) + 1 if outlines else None
        for candidate in tuple(filter(None, (style_id, names[0] if names else None))):
            match = re.search(r"heading\s*([1-9])", candidate, re.IGNORECASE)
            if level is None and match:
                level = int(match.group(1))
        if style_id and level:
            result[style_id] = level
    return result


def _paragraph_style(node: etree._Element) -> str | None:
    values = node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
    return str(values[0]) if values else None


def _heading_level(node: etree._Element, levels: Mapping[str, int]) -> int | None:
    style = _paragraph_style(node)
    if style in levels:
        return levels[style]
    match = re.search(r"heading\s*([1-9])", style or "", re.IGNORECASE)
    return int(match.group(1)) if match else None


def _page_hints(body_nodes: Sequence[etree._Element]) -> dict[int, int]:
    page = 1
    result: dict[int, int] = {}
    for index, node in enumerate(body_nodes):
        result[index] = page
        explicit = len(node.xpath(".//w:br[@w:type='page']", namespaces=NS))
        rendered = len(node.xpath(".//w:lastRenderedPageBreak", namespaces=NS))
        page += explicit + rendered
    return result


def _underlined_blank_runs(
    node: etree._Element,
    *,
    exclude_textboxes: bool = False,
) -> tuple[etree._Element, ...]:
    result: list[etree._Element] = []
    for run in node.xpath(".//w:r[w:rPr/w:u]", namespaces=NS):
        if _is_in_inactive_fallback(run):
            continue
        if exclude_textboxes and run.xpath("ancestor::w:txbxContent", namespaces=NS):
            continue
        owning_paragraphs = run.xpath("ancestor::w:p[1]", namespaces=NS)
        if owning_paragraphs and (_paragraph_style(owning_paragraphs[0]) or "").casefold().startswith("toc"):
            continue
        value = _visible_text(run)
        has_tab = bool(run.xpath(".//w:tab", namespaces=NS))
        has_preserved_space = any(
            (text.text or "").strip() == "" and (text.text or "")
            for text in run.xpath(".//w:t", namespaces=NS)
        )
        if (not value and (has_tab or has_preserved_space)) or re.fullmatch(r"_+", value):
            result.append(run)
    return tuple(result)


def _placeholder_count(
    node: etree._Element,
    *,
    exclude_textboxes: bool = False,
) -> tuple[int, tuple[str, ...]]:
    text = _visible_text(node, exclude_textboxes=exclude_textboxes)
    markers = tuple(match.group(0) for match in _PLACEHOLDER_PATTERN.finditer(text))
    underline_count = len(_underlined_blank_runs(
        node, exclude_textboxes=exclude_textboxes
    ))
    reasons = [f"visible fill marker {marker!r}" for marker in markers]
    reasons.extend("underlined blank/tab run" for _ in range(underline_count))
    return len(markers) + underline_count, tuple(reasons)


def _body_index_for(node: etree._Element, body_nodes: Sequence[etree._Element]) -> int | None:
    ancestors = {id(item) for item in node.iterancestors()}
    for index, body_node in enumerate(body_nodes):
        if body_node is node or id(body_node) in ancestors:
            return index
    return None


def _deduplicate(findings: Sequence[_Finding]) -> tuple[CandidateRegion, ...]:
    grouped: dict[tuple[str, str], list[_Finding]] = {}
    for finding in findings:
        grouped.setdefault((finding.package_part, finding.physical_key), []).append(finding)
    precedence = {
        CandidateRegionType.CONTENT_CONTROL: 5,
        CandidateRegionType.PLACEHOLDER: 4,
        CandidateRegionType.EMPTY_TABLE_CELL: 3,
        CandidateRegionType.EMPTY_AFTER_HEADING: 2,
        CandidateRegionType.TEXTBOX: 1,
        CandidateRegionType.ADMIN_ADDED: 0,
    }
    result: list[CandidateRegion] = []
    for (part, key), items in sorted(grouped.items()):
        primary = max(items, key=lambda item: (item.confidence, precedence[item.region_type]))
        reasons = tuple(dict.fromkeys(item.reason for item in items))
        detector_types = tuple(sorted(
            {item.region_type for item in items}, key=lambda item: item.value
        ))
        contexts = tuple(item.visible_context for item in items if item.visible_context)
        fingerprint = next((item.anchor_fingerprint for item in items if item.anchor_fingerprint), None)
        result.append(CandidateRegion(
            region_id=_stable_id("R", f"{part}|{key}"),
            region_type=primary.region_type,
            package_part=part,
            visible_context=max(contexts, key=len) if contexts else "",
            location=primary.location,
            proposed_classification=primary.proposed_classification,
            confidence=max(item.confidence for item in items),
            detection_reason=reasons,
            detector_types=detector_types,
            physical_anchor=key,
            anchor_fingerprint=fingerprint,
        ))
    return tuple(sorted(result, key=lambda item: (
        item.package_part,
        item.location.body_index if item.location.body_index is not None else 10**9,
        item.location.table_index if item.location.table_index is not None else 10**9,
        item.location.row_index if item.location.row_index is not None else 10**9,
        item.location.column_index if item.location.column_index is not None else 10**9,
        item.location.textbox_index if item.location.textbox_index is not None else 10**9,
        item.region_id,
    )))


class TemplateRegistrationInspector:
    """Inspect one DOCX without consulting a compiled package or known binding map."""

    def inspect(self, source: Path, *, template_label: str | None = None) -> CandidateRegistrationInventory:
        source = source.resolve()
        if not source.is_file() or source.suffix.casefold() != ".docx":
            raise FileNotFoundError(source)
        findings: list[_Finding] = []
        exceptions: list[RegistrationException] = []
        headings: list[HeadingInventoryItem] = []
        tables: list[TableInventoryItem] = []
        lists: list[ListInventoryItem] = []
        page_breaks: list[BreakInventoryItem] = []
        section_breaks: list[BreakInventoryItem] = []
        header_footer_items: list[HeaderFooterInventoryItem] = []
        textboxes: list[TextboxInventoryItem] = []
        content_controls: list[ContentControlInventoryItem] = []
        media: list[MediaInventoryItem] = []
        try:
            with ZipFile(source) as package:
                names = tuple(package.namelist())
                part_names = ["word/document.xml"] + sorted(
                    name for name in names
                    if re.fullmatch(r"word/(?:header|footer)\d+\.xml", name)
                )
                try:
                    styles = etree.fromstring(package.read("word/styles.xml"))
                except (KeyError, etree.XMLSyntaxError):
                    styles = None
                levels = _style_levels(styles)
                roots: dict[str, etree._Element] = {}
                for part_name in part_names:
                    try:
                        roots[part_name] = etree.fromstring(package.read(part_name))
                    except (KeyError, etree.XMLSyntaxError) as error:
                        exceptions.append(self._exception(
                            part_name,
                            "IMPORTANT_PART_PARSE_FAILURE",
                            f"Could not inspect important XML part: {type(error).__name__}",
                        ))
                for name in sorted(item for item in names if item.startswith("word/media/")):
                    relationship_ids: list[str] = []
                    referenced_from: list[str] = []
                    leaf = name.removeprefix("word/")
                    for part_name, root in roots.items():
                        ids = tuple(root.xpath(".//a:blip/@r:embed | .//v:imagedata/@r:id", namespaces=NS))
                        rel_name = (
                            "word/_rels/document.xml.rels"
                            if part_name == "word/document.xml"
                            else f"word/_rels/{Path(part_name).name}.rels"
                        )
                        try:
                            rel_root = etree.fromstring(package.read(rel_name))
                        except (KeyError, etree.XMLSyntaxError):
                            continue
                        for rel in rel_root.xpath("//*[local-name()='Relationship']"):
                            if rel.get("Target", "").lstrip("/").endswith(leaf):
                                rel_id = rel.get("Id")
                                if rel_id and rel_id in ids:
                                    relationship_ids.append(rel_id)
                                    referenced_from.append(part_name)
                    media.append(MediaInventoryItem(
                        package_part=name,
                        relationship_ids=tuple(sorted(set(relationship_ids))),
                        referenced_from=tuple(sorted(set(referenced_from))),
                    ))
        except (BadZipFile, KeyError, etree.XMLSyntaxError) as error:
            raise ValueError("source template is not a valid DOCX package") from error

        for part_name, root in roots.items():
            is_document = part_name == "word/document.xml"
            body_nodes = list(root.xpath("./w:body/*", namespaces=NS)) if is_document else []
            page_hints = _page_hints(body_nodes)
            if is_document:
                self._inspect_document_body(
                    root=root,
                    part_name=part_name,
                    levels=levels,
                    body_nodes=body_nodes,
                    page_hints=page_hints,
                    headings=headings,
                    findings=findings,
                )
            else:
                header_footer_items.append(HeaderFooterInventoryItem(
                    package_part=part_name,
                    kind="header" if "/header" in part_name else "footer",
                    visible_text=_context(_visible_text(root), 1000),
                    paragraph_count=len(root.xpath(".//w:p", namespaces=NS)),
                    table_count=len(root.xpath(".//w:tbl", namespaces=NS)),
                ))

            part_tables = (
                root.xpath("./w:body/w:tbl", namespaces=NS)
                if is_document
                else [item for item in root.xpath(".//w:tbl", namespaces=NS) if not _is_in_inactive_fallback(item)]
            )
            for table_index, table in enumerate(part_tables):
                body_index = _body_index_for(table, body_nodes) if is_document else None
                rows = table.xpath("./w:tr", namespaces=NS)
                matrix = tuple(tuple(
                    _context(_visible_text(cell))
                    for cell in row.xpath("./w:tc", namespaces=NS)
                ) for row in rows)
                tables.append(TableInventoryItem(
                    package_part=part_name,
                    table_index=table_index,
                    body_index=body_index,
                    rows=len(matrix),
                    columns=max((len(row) for row in matrix), default=0),
                    visible_text=matrix,
                ))
                self._detect_table_cells(
                    table=table,
                    table_index=table_index,
                    part_name=part_name,
                    body_index=body_index,
                    page_hint=page_hints.get(body_index) if body_index is not None else None,
                    findings=findings,
                )

            paragraphs = [
                item for item in root.xpath(".//w:p", namespaces=NS)
                if not _is_in_inactive_fallback(item)
            ]
            paragraph_counter = 0
            for paragraph in paragraphs:
                if paragraph.xpath("ancestor::w:txbxContent | ancestor::w:tc", namespaces=NS):
                    continue
                body_index = _body_index_for(paragraph, body_nodes) if is_document else None
                if paragraph.xpath("./w:pPr/w:numPr", namespaces=NS) or "list" in (_paragraph_style(paragraph) or "").casefold():
                    lists.append(ListInventoryItem(
                        package_part=part_name,
                        paragraph_index=paragraph_counter,
                        body_index=body_index,
                        style=_paragraph_style(paragraph),
                        text=_context(_visible_text(paragraph, exclude_textboxes=True)),
                    ))
                self._detect_placeholders(
                    node=paragraph,
                    part_name=part_name,
                    location=self._paragraph_location(
                        part_name=part_name,
                        paragraph=paragraph,
                        paragraph_index=paragraph_counter,
                        body_index=body_index,
                        page_hint=page_hints.get(body_index) if body_index is not None else None,
                        root=root,
                    ),
                    physical_base=(
                        f"body/p[{body_index}]" if body_index is not None
                        else f"part/p[{paragraph_counter}]"
                    ),
                    anchor_fingerprint=_fingerprint(paragraph),
                    findings=findings,
                    exclude_textboxes=True,
                )
                paragraph_counter += 1

            active_textboxes = [
                item for item in root.xpath(".//w:txbxContent", namespaces=NS)
                if not _is_in_inactive_fallback(item)
            ]
            for textbox_index, textbox in enumerate(active_textboxes):
                body_index = _body_index_for(textbox, body_nodes) if is_document else None
                text = _context(_visible_text(textbox))
                count, _ = _placeholder_count(textbox)
                fingerprint = _fingerprint(textbox)
                owning_fingerprint = (
                    _fingerprint(body_nodes[body_index])
                    if body_index is not None else fingerprint
                )
                textboxes.append(TextboxInventoryItem(
                    package_part=part_name,
                    textbox_index=textbox_index,
                    body_index=body_index,
                    visible_text=text,
                    empty=not bool(text),
                    placeholder_like=count > 0,
                    anchor_fingerprint=fingerprint,
                ))
                location = CandidateRegionLocation(
                    kind=LocationKind.TEXTBOX,
                    structural_location=f"textbox {textbox_index + 1}",
                    page_hint=page_hints.get(body_index) if body_index is not None else None,
                    body_index=body_index,
                    textbox_index=textbox_index,
                )
                base = f"textbox[{textbox_index}]"
                self._detect_placeholders(
                    node=textbox,
                    part_name=part_name,
                    location=location,
                    physical_base=base,
                    anchor_fingerprint=owning_fingerprint,
                    findings=findings,
                )
                if not text or count == 0:
                    findings.append(_Finding(
                        region_type=CandidateRegionType.TEXTBOX,
                        package_part=part_name,
                        visible_context=text or "<empty textbox>",
                        location=location,
                        proposed_classification=ProposedRuntimeClassification.UNKNOWN,
                        confidence=0.75 if not text else 0.35,
                        reason=(
                            "empty textbox requires admin confirmation"
                            if not text else
                            "unbound textbox requires admin classification or explicit ignore"
                        ),
                        physical_key=base,
                        anchor_fingerprint=fingerprint,
                    ))

            active_sdts = [
                item for item in root.xpath(".//w:sdt", namespaces=NS)
                if not _is_in_inactive_fallback(item)
            ]
            for sdt_index, sdt in enumerate(active_sdts):
                properties = sdt.xpath("./w:sdtPr", namespaces=NS)
                props = properties[0] if properties else None
                tag_values = props.xpath("./w:tag/@w:val", namespaces=NS) if props is not None else []
                aliases = props.xpath("./w:alias/@w:val", namespaces=NS) if props is not None else []
                tag = str(tag_values[0]).strip() if tag_values else None
                title = str(aliases[0]).strip() if aliases else None
                control_type = self._content_control_type(props)
                meaningful = bool(tag and tag.casefold() not in {"toc", "tableofcontents", "table of contents"})
                text = _context(_visible_text(sdt))
                content_controls.append(ContentControlInventoryItem(
                    package_part=part_name,
                    content_control_index=sdt_index,
                    tag=tag,
                    title=title,
                    control_type=control_type,
                    visible_context=text,
                    meaningful_anchor=meaningful,
                ))
                if meaningful:
                    location, base, fingerprint = self._content_control_location(
                        sdt=sdt,
                        sdt_index=sdt_index,
                        part_name=part_name,
                        root=root,
                        body_nodes=body_nodes,
                        page_hints=page_hints,
                    )
                    findings.append(_Finding(
                        region_type=CandidateRegionType.CONTENT_CONTROL,
                        package_part=part_name,
                        visible_context=text or f"Content Control tag={tag}",
                        location=location,
                        proposed_classification=ProposedRuntimeClassification.DIRECT_FACT,
                        confidence=0.97,
                        reason=f"explicit Word Content Control tag: {tag}",
                        physical_key=base,
                        anchor_fingerprint=fingerprint,
                    ))

            for index, node in enumerate(body_nodes if is_document else [root]):
                for break_node in node.xpath(".//w:br[@w:type='page'] | .//w:lastRenderedPageBreak", namespaces=NS):
                    if not _is_in_inactive_fallback(break_node):
                        page_breaks.append(BreakInventoryItem(
                            package_part=part_name,
                            break_type="PAGE",
                            structural_location=f"body[{index}]" if is_document else "part",
                            body_index=index if is_document else None,
                        ))
                if is_document and node.xpath("./w:pPr/w:sectPr", namespaces=NS):
                    section_breaks.append(BreakInventoryItem(
                        package_part=part_name,
                        break_type="SECTION_PARAGRAPH",
                        structural_location=f"body[{index}]",
                        body_index=index,
                    ))
            if is_document and root.xpath("./w:body/w:sectPr", namespaces=NS):
                section_breaks.append(BreakInventoryItem(
                    package_part=part_name,
                    break_type="SECTION_BODY",
                    structural_location="body/sectPr",
                ))

            unsupported_shapes = [
                item for item in root.xpath(".//w:drawing | .//v:shape | .//w:pict", namespaces=NS)
                if not _is_in_inactive_fallback(item)
                and not item.xpath(".//w:txbxContent", namespaces=NS)
            ]
            if unsupported_shapes:
                exceptions.append(self._exception(
                    part_name,
                    "UNSUPPORTED_NON_TEXT_SHAPES",
                    f"{len(unsupported_shapes)} non-textbox DrawingML/VML shape nodes were inventoried but not treated as fillable regions",
                    blocks_certification=False,
                ))

        from .named_token import scan_docx_token_diagnostics

        for part_name, exception_type, message in scan_docx_token_diagnostics(source):
            exceptions.append(self._exception(part_name, exception_type, message))

        return CandidateRegistrationInventory(
            source_path=str(source),
            source_sha256=digest_file(source),
            template_label=template_label or source.stem,
            headings=tuple(headings),
            tables=tuple(tables),
            lists=tuple(lists),
            page_breaks=tuple(page_breaks),
            section_breaks=tuple(section_breaks),
            headers_footers=tuple(header_footer_items),
            textboxes=tuple(textboxes),
            content_controls=tuple(content_controls),
            media=tuple(media),
            candidate_regions=_deduplicate(findings),
            exceptions=tuple(exceptions),
        )

    def _inspect_document_body(
        self,
        *,
        root: etree._Element,
        part_name: str,
        levels: Mapping[str, int],
        body_nodes: Sequence[etree._Element],
        page_hints: Mapping[int, int],
        headings: list[HeadingInventoryItem],
        findings: list[_Finding],
    ) -> None:
        heading_rows: list[tuple[int, etree._Element, str, int]] = []
        for body_index, node in enumerate(body_nodes):
            if _local(node) != "p":
                continue
            level = _heading_level(node, levels)
            text = _context(_visible_text(node, exclude_textboxes=True))
            if level is not None and text:
                headings.append(HeadingInventoryItem(
                    text=text,
                    level=level,
                    style=_paragraph_style(node),
                    body_index=body_index,
                    page_hint=page_hints.get(body_index),
                ))
                heading_rows.append((body_index, node, text, level))
        for position, (body_index, heading, text, level) in enumerate(heading_rows):
            next_heading = heading_rows[position + 1] if position + 1 < len(heading_rows) else None
            end = next_heading[0] if next_heading else len(body_nodes)
            nodes = [node for node in body_nodes[body_index + 1 : end] if _local(node) != "sectPr"]
            direct_paragraphs = [node for node in nodes if _local(node) == "p"]
            visible = [
                _visible_text(node)
                for node in nodes
                if _local(node) in {"p", "tbl"}
            ]
            has_visible_content = any(item.strip() for item in visible)
            next_is_deeper = bool(next_heading and next_heading[3] > level)
            leading_blanks: list[etree._Element] = []
            for node in nodes:
                if _local(node) == "p" and not _visible_text(node):
                    if _heading_level(node, levels) is None:
                        leading_blanks.append(node)
                    continue
                if _local(node) in {"p", "tbl"} and _visible_text(node):
                    break
            strong_leading_blank_run = len(leading_blanks) >= 2
            if (has_visible_content or next_is_deeper) and not strong_leading_blank_run:
                continue
            blank = next(iter(leading_blanks), None)
            if blank is None:
                blank = next((
                    node for node in direct_paragraphs
                    if not _visible_text(node, exclude_textboxes=True)
                    and _heading_level(node, levels) is None
                ), None)
            if blank is not None:
                blank_index = body_nodes.index(blank)
                location = CandidateRegionLocation(
                    kind=LocationKind.BODY_PARAGRAPH,
                    structural_location=f"empty paragraph after heading {text!r}; body index {blank_index}",
                    page_hint=page_hints.get(blank_index),
                    body_index=blank_index,
                )
                key = f"body/p[{blank_index}]"
                fingerprint = _fingerprint(blank)
            else:
                location = CandidateRegionLocation(
                    kind=LocationKind.BODY_INSERT_AFTER,
                    structural_location=f"zero-content region after heading {text!r}; after body index {body_index}",
                    page_hint=page_hints.get(body_index),
                    body_index=body_index,
                )
                key = f"body/after-p[{body_index}]"
                fingerprint = _fingerprint(heading)
            findings.append(_Finding(
                region_type=CandidateRegionType.EMPTY_AFTER_HEADING,
                package_part=part_name,
                visible_context=text,
                location=location,
                proposed_classification=ProposedRuntimeClassification.NARRATIVE,
                confidence=0.88 if blank is not None else 0.78,
                reason=(
                    "heading region contains only empty/whitespace paragraphs before the next heading or block boundary"
                    if blank is not None else
                    "leaf heading has no body content before the next same-level or higher-level heading"
                ),
                physical_key=key,
                anchor_fingerprint=fingerprint,
            ))

    def _detect_table_cells(
        self,
        *,
        table: etree._Element,
        table_index: int,
        part_name: str,
        body_index: int | None,
        page_hint: int | None,
        findings: list[_Finding],
    ) -> None:
        rows = table.xpath("./w:tr", namespaces=NS)
        for row_index, row in enumerate(rows):
            cells = row.xpath("./w:tc", namespaces=NS)
            for column_index, cell in enumerate(cells):
                text = _context(_visible_text(cell))
                left = _context(_visible_text(cells[column_index - 1])) if column_index else ""
                upper = ""
                if row_index:
                    upper_cells = rows[row_index - 1].xpath("./w:tc", namespaces=NS)
                    if column_index < len(upper_cells):
                        upper = _context(_visible_text(upper_cells[column_index]))
                location = CandidateRegionLocation(
                    kind=LocationKind.TABLE_CELL,
                    structural_location=(
                        f"table {table_index + 1}, row {row_index + 1}, column {column_index + 1}"
                    ),
                    page_hint=page_hint,
                    body_index=body_index,
                    table_index=table_index,
                    row_index=row_index,
                    column_index=column_index,
                )
                base = f"table[{table_index}]/row[{row_index}]/cell[{column_index}]"
                if not text:
                    labels = "; ".join(filter(None, (
                        f"left label: {left}" if left else "",
                        f"upper label: {upper}" if upper else "",
                    )))
                    findings.append(_Finding(
                        region_type=CandidateRegionType.EMPTY_TABLE_CELL,
                        package_part=part_name,
                        visible_context=labels or "<empty table cell without adjacent visible label>",
                        location=location,
                        proposed_classification=(
                            ProposedRuntimeClassification.DIRECT_FACT
                            if labels else ProposedRuntimeClassification.UNKNOWN
                        ),
                        confidence=0.90 if labels else 0.48,
                        reason=(
                            "empty table cell adjacent to visible label context"
                            if labels else "empty table cell requires admin confirmation"
                        ),
                        physical_key=base,
                        anchor_fingerprint=_fingerprint(cell),
                    ))
                self._detect_placeholders(
                    node=cell,
                    part_name=part_name,
                    location=location,
                    physical_base=base,
                    anchor_fingerprint=_fingerprint(cell),
                    findings=findings,
                )

    def _detect_placeholders(
        self,
        *,
        node: etree._Element,
        part_name: str,
        location: CandidateRegionLocation,
        physical_base: str,
        anchor_fingerprint: str,
        findings: list[_Finding],
        exclude_textboxes: bool = False,
    ) -> None:
        count, reasons = _placeholder_count(
            node, exclude_textboxes=exclude_textboxes
        )
        if not count:
            return
        text = _context(_visible_text(node, exclude_textboxes=exclude_textboxes))
        for marker_index, reason in enumerate(reasons):
            key = physical_base if count == 1 else f"{physical_base}/marker[{marker_index}]"
            marker_location = location.model_copy(update={
                "marker_index": marker_index,
                "structural_location": f"{location.structural_location}; fill marker {marker_index + 1}",
            })
            findings.append(_Finding(
                region_type=CandidateRegionType.PLACEHOLDER,
                package_part=part_name,
                visible_context=text or "<underlined blank placeholder>",
                location=marker_location,
                proposed_classification=ProposedRuntimeClassification.UNKNOWN,
                confidence=0.94 if "visible fill marker" in reason else 0.86,
                reason=f"placeholder detector: {reason}; visible text reconstructed across runs",
                physical_key=key,
                anchor_fingerprint=anchor_fingerprint,
            ))

    @staticmethod
    def _paragraph_location(
        *,
        part_name: str,
        paragraph: etree._Element,
        paragraph_index: int,
        body_index: int | None,
        page_hint: int | None,
        root: etree._Element,
    ) -> CandidateRegionLocation:
        if body_index is not None:
            return CandidateRegionLocation(
                kind=LocationKind.BODY_PARAGRAPH,
                structural_location=f"body paragraph at index {body_index}",
                page_hint=page_hint,
                body_index=body_index,
                paragraph_index=paragraph_index,
            )
        return CandidateRegionLocation(
            kind=LocationKind.PART_PARAGRAPH,
            structural_location=f"{part_name} paragraph {paragraph_index + 1}",
            paragraph_index=paragraph_index,
        )

    def _content_control_location(
        self,
        *,
        sdt: etree._Element,
        sdt_index: int,
        part_name: str,
        root: etree._Element,
        body_nodes: Sequence[etree._Element],
        page_hints: Mapping[int, int],
    ) -> tuple[CandidateRegionLocation, str, str]:
        ancestor_paragraphs = sdt.xpath("ancestor::w:p[1]", namespaces=NS)
        paragraphs = (
            list(ancestor_paragraphs)
            if ancestor_paragraphs else
            [item for item in sdt.xpath(".//w:p", namespaces=NS) if not _is_in_inactive_fallback(item)]
        )
        paragraph = paragraphs[0] if paragraphs else None
        if paragraph is not None:
            body_index = _body_index_for(paragraph, body_nodes)
            if body_index is not None:
                return (
                    CandidateRegionLocation(
                        kind=LocationKind.BODY_PARAGRAPH,
                        structural_location=f"Content Control in body paragraph {body_index}",
                        page_hint=page_hints.get(body_index),
                        body_index=body_index,
                        content_control_index=sdt_index,
                    ),
                    f"body/p[{body_index}]",
                    _fingerprint(paragraph),
                )
        return (
            CandidateRegionLocation(
                kind=LocationKind.CONTENT_CONTROL,
                structural_location=f"Content Control {sdt_index + 1} in {part_name}",
                content_control_index=sdt_index,
            ),
            f"sdt[{sdt_index}]",
            _fingerprint(sdt),
        )

    @staticmethod
    def _content_control_type(properties: etree._Element | None) -> str:
        if properties is None:
            return "UNKNOWN"
        known = (
            "text", "richText", "comboBox", "dropDownList", "date", "picture",
            "checkbox", "repeatingSection", "docPartObj", "group",
        )
        children = {_local(item) for item in properties}
        return next((name for name in known if name in children), "UNKNOWN")

    @staticmethod
    def _exception(
        package_part: str,
        exception_type: str,
        message: str,
        *,
        structural_location: str | None = None,
        blocks_certification: bool = True,
    ) -> RegistrationException:
        key = f"{package_part}|{exception_type}|{structural_location or ''}|{message}"
        return RegistrationException(
            exception_id=_stable_id("E", key),
            package_part=package_part,
            exception_type=exception_type,
            message=message,
            structural_location=structural_location,
            blocks_certification=blocks_certification,
        )


def apply_admin_decisions(
    inventory: CandidateRegistrationInventory,
    decisions: Sequence[AdminReviewDecision],
) -> CandidateRegistrationInventory:
    regions = {item.region_id: item for item in inventory.candidate_regions}
    exceptions = {item.exception_id: item for item in inventory.exceptions}
    for decision in decisions:
        if decision.action is AdminDecisionAction.ADD_MISSED_REGION:
            assert decision.package_part and decision.visible_context and decision.structural_location
            key = f"admin|{decision.package_part}|{decision.structural_location}"
            region_id = _stable_id("R", key)
            if region_id in regions:
                raise ValueError(f"admin-added region already exists: {region_id}")
            regions[region_id] = CandidateRegion(
                region_id=region_id,
                region_type=CandidateRegionType.ADMIN_ADDED,
                package_part=decision.package_part,
                visible_context=decision.visible_context,
                location=CandidateRegionLocation(
                    kind=LocationKind.CONTENT_CONTROL,
                    structural_location=decision.structural_location,
                ),
                proposed_classification=(
                    decision.classification or ProposedRuntimeClassification.UNKNOWN
                ),
                confidence=1.0,
                review_status=RegistrationReviewStatus.PENDING,
                detection_reason=("administrator added a detector miss",),
                detector_types=(CandidateRegionType.ADMIN_ADDED,),
                physical_anchor=key,
            )
            continue
        if decision.action is AdminDecisionAction.RESOLVE_EXCEPTION:
            assert decision.exception_id
            if decision.exception_id not in exceptions:
                raise KeyError(f"unknown registration exception: {decision.exception_id}")
            exceptions[decision.exception_id] = exceptions[decision.exception_id].model_copy(
                update={"resolved": True}
            )
            continue
        assert decision.region_id
        if decision.region_id not in regions:
            raise KeyError(f"unknown candidate region: {decision.region_id}")
        region = regions[decision.region_id]
        if decision.action is AdminDecisionAction.APPROVE:
            region = region.model_copy(update={
                "review_status": RegistrationReviewStatus.APPROVED
            })
        elif decision.action is AdminDecisionAction.CHANGE_TYPE:
            region = region.model_copy(update={
                "review_status": RegistrationReviewStatus.CORRECTED,
                "proposed_classification": decision.classification,
            })
        elif decision.action is AdminDecisionAction.IGNORE:
            region = region.model_copy(update={
                "review_status": RegistrationReviewStatus.IGNORE_APPROVED,
                "proposed_classification": ProposedRuntimeClassification.STATIC,
            })
        regions[region.region_id] = region
    return inventory.model_copy(update={
        "candidate_regions": tuple(sorted(regions.values(), key=lambda item: item.region_id)),
        "exceptions": tuple(sorted(exceptions.values(), key=lambda item: item.exception_id)),
    })


def validate_registration_review(
    inventory: CandidateRegistrationInventory,
    *,
    intended_dynamic_region_ids: Sequence[str] = (),
    approved_binding_region_ids: Sequence[str] = (),
) -> RegistrationCertificationResult:
    region_ids = {item.region_id for item in inventory.candidate_regions}
    intended = set(intended_dynamic_region_ids)
    approved_bindings = set(approved_binding_region_ids)
    unknown_intended = sorted(intended - region_ids)
    if unknown_intended:
        raise ValueError("intended dynamic region IDs are absent from inventory")
    pending = tuple(sorted(
        item.region_id for item in inventory.candidate_regions
        if item.review_status is RegistrationReviewStatus.PENDING
    ))
    unresolved_exceptions = tuple(sorted(
        item.exception_id for item in inventory.exceptions
        if item.blocks_certification and not item.resolved
    ))
    missing_bindings = tuple(sorted(intended - approved_bindings))
    errors: list[str] = []
    if pending:
        errors.append(f"{len(pending)} candidate regions remain PENDING")
    if unresolved_exceptions:
        errors.append(f"{len(unresolved_exceptions)} blocking registration exceptions remain unresolved")
    if missing_bindings:
        errors.append(f"{len(missing_bindings)} intended dynamic regions have no approved binding")
    return RegistrationCertificationResult(
        certifiable=not errors,
        pending_region_ids=pending,
        unresolved_exception_ids=unresolved_exceptions,
        missing_approved_binding_region_ids=missing_bindings,
        errors=tuple(errors),
    )


def _known_binding_keys(binding: Mapping[str, Any]) -> tuple[str, ...]:
    locator_type = str(binding.get("locator_type", ""))
    locator = binding.get("locator", {})
    keys: list[str] = []
    if locator_type == "TABLE_CELL":
        keys.append(
            f"table[{locator.get('table_index')}]/row[{locator.get('row_index')}]/cell[{locator.get('column_index')}]"
        )
    body_index = locator.get("body_child_index")
    if isinstance(body_index, int):
        keys.append(f"body/p[{body_index}]")
    for name in ("paragraph_sha256", "owning_paragraph_sha256"):
        value = locator.get(name)
        if isinstance(value, str) and value:
            keys.append(f"fingerprint:{value.casefold()}")
    return tuple(keys)


def evaluate_against_known_bindings(
    inventory: CandidateRegistrationInventory,
    bindings: Sequence[Mapping[str, Any]],
) -> KnownBindingEvaluation:
    """Evaluate only after detection; bindings never influence detector output."""

    region_keys: dict[str, set[str]] = {}
    for region in inventory.candidate_regions:
        keys = {region.physical_anchor}
        base = re.sub(r"/marker\[\d+\]$", "", region.physical_anchor)
        keys.add(base)
        if region.anchor_fingerprint:
            keys.add(f"fingerprint:{region.anchor_fingerprint.casefold()}")
        region_keys[region.region_id] = keys
    matched_slots: list[str] = []
    matched_regions: set[str] = set()
    unmatched_slots: list[str] = []
    for binding in bindings:
        known = set(_known_binding_keys(binding))
        matches = {
            region_id for region_id, keys in region_keys.items() if known & keys
        }
        if matches:
            matched_slots.append(str(binding["slot_id"]))
            matched_regions.update(matches)
        else:
            unmatched_slots.append(str(binding["slot_id"]))
    return KnownBindingEvaluation(
        known_binding_count=len(bindings),
        matched_known_slots=tuple(sorted(matched_slots)),
        unmatched_known_slots=tuple(sorted(unmatched_slots)),
        false_positive_region_ids=tuple(sorted(set(region_keys) - matched_regions)),
    )


def _marker_run(text: str) -> etree._Element:
    run = etree.Element(f"{{{W}}}r")
    properties = etree.SubElement(run, f"{{{W}}}rPr")
    etree.SubElement(properties, f"{{{W}}}b")
    color = etree.SubElement(properties, f"{{{W}}}color")
    color.set(f"{{{W}}}val", "C00000")
    highlight = etree.SubElement(properties, f"{{{W}}}highlight")
    highlight.set(f"{{{W}}}val", "yellow")
    value = etree.SubElement(run, f"{{{W}}}t")
    value.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    value.text = text
    return run


def _plain_run(text: str) -> etree._Element:
    run = etree.Element(f"{{{W}}}r")
    value = etree.SubElement(run, f"{{{W}}}t")
    value.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    value.text = text
    return run


def _append_annotation_index(
    root: etree._Element,
    regions: Sequence[CandidateRegion],
) -> None:
    bodies = root.xpath("./w:body", namespaces=NS)
    if not bodies:
        return
    body = bodies[0]
    insertion_index = len(body)
    if insertion_index and _local(body[-1]) == "sectPr":
        insertion_index -= 1
    page = etree.Element(f"{{{W}}}p")
    run = etree.SubElement(page, f"{{{W}}}r")
    etree.SubElement(run, f"{{{W}}}br").set(f"{{{W}}}type", "page")
    body.insert(insertion_index, page)
    insertion_index += 1
    title = etree.Element(f"{{{W}}}p")
    title.append(_marker_run("TEMPLATE REGISTRATION LABEL INDEX"))
    body.insert(insertion_index, title)
    insertion_index += 1
    explanation = etree.Element(f"{{{W}}}p")
    explanation.append(_plain_run(
        "This temporary review index maps every detected region to its Word-visible context and structural location. Direct labels remain at the detected regions where the source layout permits."
    ))
    body.insert(insertion_index, explanation)
    insertion_index += 1
    for region in sorted(regions, key=lambda item: item.region_id):
        paragraph = etree.Element(f"{{{W}}}p")
        paragraph.append(_marker_run(
            f"[{region.region_id}: {region.proposed_classification.value}?] "
        ))
        paragraph.append(_plain_run(
            f"{region.visible_context or '<no visible text>'} | {region.package_part} | {region.location.structural_location}"
        ))
        body.insert(insertion_index, paragraph)
        insertion_index += 1


def _annotation_target(
    root: etree._Element,
    region: CandidateRegion,
) -> tuple[etree._Element | None, bool]:
    location = region.location
    if location.kind in {LocationKind.BODY_PARAGRAPH, LocationKind.BODY_INSERT_AFTER}:
        body = root.xpath("./w:body", namespaces=NS)
        if not body or location.body_index is None or location.body_index >= len(body[0]):
            return None, False
        node = body[0][location.body_index]
        if location.kind is LocationKind.BODY_INSERT_AFTER:
            paragraph = etree.Element(f"{{{W}}}p")
            node.addnext(paragraph)
            return paragraph, False
        return node, False
    if location.kind is LocationKind.TABLE_CELL:
        tables = root.xpath("./w:body/w:tbl", namespaces=NS) if root.xpath("./w:body", namespaces=NS) else root.xpath(".//w:tbl", namespaces=NS)
        if location.table_index is None or location.table_index >= len(tables):
            return None, False
        rows = tables[location.table_index].xpath("./w:tr", namespaces=NS)
        if location.row_index is None or location.row_index >= len(rows):
            return None, False
        cells = rows[location.row_index].xpath("./w:tc", namespaces=NS)
        if location.column_index is None or location.column_index >= len(cells):
            return None, False
        paragraphs = cells[location.column_index].xpath("./w:p", namespaces=NS)
        if paragraphs:
            return paragraphs[0], False
        paragraph = etree.SubElement(cells[location.column_index], f"{{{W}}}p")
        return paragraph, False
    if location.kind is LocationKind.TEXTBOX:
        textboxes = [
            item for item in root.xpath(".//w:txbxContent", namespaces=NS)
            if not _is_in_inactive_fallback(item)
        ]
        if location.textbox_index is None or location.textbox_index >= len(textboxes):
            return None, False
        paragraphs = textboxes[location.textbox_index].xpath("./w:p", namespaces=NS)
        if paragraphs:
            return paragraphs[0], False
        return etree.SubElement(textboxes[location.textbox_index], f"{{{W}}}p"), False
    if location.kind is LocationKind.CONTENT_CONTROL:
        sdts = [
            item for item in root.xpath(".//w:sdt", namespaces=NS)
            if not _is_in_inactive_fallback(item)
        ]
        if location.content_control_index is None or location.content_control_index >= len(sdts):
            return None, False
        paragraphs = sdts[location.content_control_index].xpath(".//w:p", namespaces=NS)
        return (paragraphs[0], False) if paragraphs else (None, False)
    if location.kind is LocationKind.PART_PARAGRAPH:
        paragraphs = [
            item for item in root.xpath(".//w:p", namespaces=NS)
            if not _is_in_inactive_fallback(item)
            and not item.xpath("ancestor::w:txbxContent | ancestor::w:tc", namespaces=NS)
        ]
        if location.paragraph_index is None or location.paragraph_index >= len(paragraphs):
            return None, False
        return paragraphs[location.paragraph_index], False
    return None, False


def create_annotated_review_docx(
    source: Path,
    inventory: CandidateRegistrationInventory,
    output: Path,
) -> dict[str, Any]:
    source = source.resolve()
    output = output.resolve()
    if output == source:
        raise ValueError("annotated review output may not overwrite source template")
    if output.exists():
        raise FileExistsError(output)
    source_hash = digest_file(source)
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, output)
    by_part: dict[str, list[CandidateRegion]] = {}
    for region in inventory.candidate_regions:
        by_part.setdefault(region.package_part, []).append(region)
    annotated: list[str] = []
    missed: list[str] = []
    for part_name, regions in by_part.items():
        try:
            with ZipFile(output) as package:
                root = etree.fromstring(package.read(part_name))
        except (KeyError, etree.XMLSyntaxError):
            missed.extend(region.region_id for region in regions)
            continue
        for region in sorted(regions, key=lambda item: item.region_id, reverse=True):
            target, _ = _annotation_target(root, region)
            if target is None or _local(target) != "p":
                missed.append(region.region_id)
                continue
            label = f"[{region.region_id}: {region.proposed_classification.value}?] "
            target.insert(0, _marker_run(label))
            annotated.append(region.region_id)
        replace_zip_part(
            output,
            part_name,
            etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True),
        )
    with ZipFile(output) as package:
        document_root = etree.fromstring(package.read("word/document.xml"))
    _append_annotation_index(document_root, inventory.candidate_regions)
    replace_zip_part(
        output,
        "word/document.xml",
        etree.tostring(
            document_root,
            xml_declaration=True,
            encoding="UTF-8",
            standalone=True,
        ),
    )
    if digest_file(source) != source_hash:
        raise RuntimeError("source template changed during annotation")
    return {
        "status": "PASS" if not missed else "PARTIAL",
        "source_path": str(source),
        "source_sha256": source_hash,
        "annotated_path": str(output),
        "annotated_sha256": digest_file(output),
        "annotated_region_ids": sorted(set(annotated)),
        "unannotated_region_ids": sorted(set(missed)),
        "visual_label_index_included": True,
        "source_unchanged": True,
    }


def render_human_review_report(
    inventory: CandidateRegistrationInventory,
    *,
    evaluation: KnownBindingEvaluation | None = None,
    annotated_docx_path: Path | None = None,
    annotated_pdf_path: Path | None = None,
) -> str:
    gate = validate_registration_review(inventory)
    counts = Counter(
        detector.value
        for region in inventory.candidate_regions
        for detector in region.detector_types
    )
    low_confidence = tuple(
        item for item in inventory.candidate_regions if item.confidence < 0.60
    )
    lines = [
        f"# Template Registration Review — {inventory.template_label}",
        "",
        "## Template summary",
        "",
        f"- Source: `{inventory.source_path}`",
        f"- Source SHA-256: `{inventory.source_sha256}`",
        f"- Headings: `{len(inventory.headings)}`",
        f"- Tables: `{len(inventory.tables)}`",
        f"- Lists: `{len(inventory.lists)}`",
        f"- Textboxes: `{len(inventory.textboxes)}`",
        f"- Content Controls / SDTs: `{len(inventory.content_controls)}`",
        f"- Candidate fillable regions: `{len(inventory.candidate_regions)}`",
        f"- Needing review: `{len(gate.pending_region_ids)}`",
        f"- Zero-unknown gate: `{'PASS' if gate.certifiable else 'FAIL'}`",
        f"- Annotated DOCX copy: `{annotated_docx_path or 'NOT GENERATED'}`",
        f"- Annotated PDF: `{annotated_pdf_path or 'NOT GENERATED'}`",
        "- Visual fallback: the annotated copy includes a final label-index page mapping every region ID to visible context and structural location.",
        "",
        "## Exceptions-first punch list",
        "",
        f"- {counts.get(CandidateRegionType.EMPTY_AFTER_HEADING.value, 0)} blank/absent regions after leaf headings",
        f"- {counts.get(CandidateRegionType.EMPTY_TABLE_CELL.value, 0)} empty table cells",
        f"- {counts.get(CandidateRegionType.PLACEHOLDER.value, 0)} explicit or underlined placeholders",
        f"- {counts.get(CandidateRegionType.TEXTBOX.value, 0)} textboxes requiring bind/ignore review",
        f"- {counts.get(CandidateRegionType.CONTENT_CONTROL.value, 0)} meaningful Content Control anchors",
        f"- {len(low_confidence)} low-confidence candidate regions",
        f"- {len(tuple(item for item in inventory.exceptions if item.blocks_certification and not item.resolved))} unresolved blocking inspection exceptions",
        "",
        "Review every PENDING region as APPROVE, CHANGE TYPE, or IGNORE. Add a missed region through the admin decision CLI; do not edit compiled runtime JSON.",
        "",
        "## Detected headings",
        "",
    ]
    lines.extend(
        f"- H{item.level}: `{item.text}` — body index {item.body_index}"
        for item in inventory.headings
    )
    lines.extend(["", "## Detected tables", ""])
    lines.extend(
        f"- Table {item.table_index + 1} in `{item.package_part}`: {item.rows} rows × {item.columns} columns"
        for item in inventory.tables
    )
    lines.extend(["", "## Detected Content Controls", ""])
    if inventory.content_controls:
        lines.extend(
            f"- SDT {item.content_control_index + 1} in `{item.package_part}`: tag=`{item.tag or ''}`, alias=`{item.title or ''}`, type=`{item.control_type}`, meaningful anchor=`{item.meaningful_anchor}`, context=`{item.visible_context}`"
            for item in inventory.content_controls
        )
    else:
        lines.append("- None detected.")
    lines.extend(["", "## Candidate regions", ""])
    for region in inventory.candidate_regions:
        suggested = {
            ProposedRuntimeClassification.NARRATIVE: "Approve as NARRATIVE if prose belongs here; otherwise change type or ignore.",
            ProposedRuntimeClassification.DIRECT_FACT: "Approve as DIRECT_FACT if the adjacent label is a real input destination.",
            ProposedRuntimeClassification.TABLE: "Confirm the intended table-shaped destination and binding boundary.",
            ProposedRuntimeClassification.STATIC: "Confirm this region is intentionally static/ignored.",
            ProposedRuntimeClassification.UNKNOWN: "Choose DIRECT_FACT, TABLE, NARRATIVE, or explicit IGNORE.",
        }[region.proposed_classification]
        lines.extend([
            f"### {region.region_id}",
            "",
            f"- Page/Context: `{region.visible_context or '<no visible text>'}`",
            f"- Finding: `{region.region_type.value}`",
            f"- Suggested: `{region.proposed_classification.value}`",
            f"- Confidence: `{region.confidence:.2f}`",
            f"- Status: `{region.review_status.value}`",
            f"- Location: `{region.package_part}` — {region.location.structural_location}",
            f"- Reason: {'; '.join(region.detection_reason)}",
            f"- Suggested action: {suggested}",
            "",
        ])
    lines.extend(["## Registration exceptions", ""])
    if inventory.exceptions:
        lines.extend(
            f"- `{item.exception_id}` `{item.exception_type}` in `{item.package_part}`: {item.message}; blocks certification=`{item.blocks_certification}`; resolved=`{item.resolved}`"
            for item in inventory.exceptions
        )
    else:
        lines.append("- None.")
    if evaluation is not None:
        lines.extend([
            "",
            "## Post-detection evaluation against known bindings",
            "",
            f"- Known bindings: `{evaluation.known_binding_count}`",
            f"- Matched known regions: `{len(evaluation.matched_known_slots)}`",
            f"- Unmatched known dynamic regions: `{len(evaluation.unmatched_known_slots)}` — {', '.join(evaluation.unmatched_known_slots) or 'none'}",
            f"- Detector candidates not matched to the approved map: `{len(evaluation.false_positive_region_ids)}`",
            "",
            "The approved map was loaded only after the inventory was complete and did not drive detection.",
        ])
    lines.extend([
        "",
        "## Gate",
        "",
        f"Certification: `{'PASS' if gate.certifiable else 'FAIL'}`",
        "",
    ])
    lines.extend(f"- {error}" for error in gate.errors)
    return "\n".join(lines).rstrip() + "\n"


def write_inventory(path: Path, inventory: CandidateRegistrationInventory) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical_json(inventory.model_dump(mode="json")))


def load_admin_decisions(path: Path) -> tuple[AdminReviewDecision, ...]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("admin decision file must contain a list")
    return tuple(AdminReviewDecision.model_validate(item) for item in payload)


__all__ = [
    "AdminDecisionAction", "AdminReviewDecision", "CandidateRegion",
    "CandidateRegionLocation", "CandidateRegionType",
    "CandidateRegistrationInventory", "KnownBindingEvaluation",
    "ProposedRuntimeClassification", "RegistrationCertificationResult",
    "RegistrationReviewStatus", "TemplateRegistrationInspector",
    "apply_admin_decisions", "create_annotated_review_docx",
    "evaluate_against_known_bindings", "load_admin_decisions",
    "render_human_review_report", "validate_registration_review", "write_inventory",
]
