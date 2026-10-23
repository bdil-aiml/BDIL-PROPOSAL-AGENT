"""Read-only OOXML audit of existing empty destinations and protected text."""

from __future__ import annotations

# Audit evidence only; empty paragraphs are not writable without SlotRegistry.
PRODUCTION_RUNTIME_AUTHORITY = False
COMPONENT_ROLE = "AUDIT_ONLY"

from dataclasses import dataclass
from hashlib import sha256
from zipfile import ZipFile

from lxml import etree

from .resolver import ResolvedTemplate
from .template_outline import TemplateOutlineDiscoverer


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS = {"w": W, "a": A}


@dataclass(frozen=True)
class EmptyParagraphAudit:
    body_child_index: int
    owner_heading_id: str
    fillable: bool
    exclusion_reasons: tuple[str, ...]


@dataclass(frozen=True)
class EmptyDestinationAudit:
    heading_count: int
    blank_paragraphs: tuple[EmptyParagraphAudit, ...]
    empty_table_cell_count: int
    empty_textbox_count: int
    section_property_count: int
    drawing_anchor_paragraph_count: int
    content_control_count: int
    bookmark_count: int
    protected_text_node_count: int
    protected_text_sha256: str

    @property
    def certified_blank_narrative_count(self) -> int:
        return sum(item.fillable for item in self.blank_paragraphs)


def _protected_text_baseline(package: ZipFile) -> tuple[int, str]:
    rows: list[str] = []
    for part in sorted(name for name in package.namelist() if name.endswith(".xml")):
        try:
            root = etree.fromstring(package.read(part))
        except etree.XMLSyntaxError:
            continue
        for index, node in enumerate(root.xpath(".//w:t | .//a:t", namespaces=NS)):
            value = node.text or ""
            if value:
                rows.append(f"{part}\0{index}\0{value}")
    payload = "\n".join(rows).encode("utf-8")
    return len(rows), sha256(payload).hexdigest()


def audit_empty_destinations(resolved: ResolvedTemplate) -> EmptyDestinationAudit:
    """Inventory empties without treating visual whitespace as authorization."""

    outline = TemplateOutlineDiscoverer().discover(resolved)
    with ZipFile(resolved.source_path) as package:
        document = etree.fromstring(package.read("word/document.xml"))
        protected_count, protected_hash = _protected_text_baseline(package)
    body = document.xpath("./w:body/*", namespaces=NS)
    headings = tuple(outline.headings)
    audited: list[EmptyParagraphAudit] = []
    for position, heading in enumerate(headings):
        start = heading.paragraph_locator.body_child_index + 1
        end = (
            headings[position + 1].paragraph_locator.body_child_index
            if position + 1 < len(headings)
            else len(body)
        )
        for body_index in range(start, end):
            paragraph = body[body_index]
            if etree.QName(paragraph).localname != "p":
                continue
            text = "".join(paragraph.xpath(".//w:t/text()|.//a:t/text()", namespaces=NS))
            if text.strip():
                continue
            reasons = ["NO_CERTIFIED_SEMANTIC_DESTINATION"]
            if paragraph.xpath("./w:pPr/w:sectPr", namespaces=NS):
                reasons.append("SECTION_PROPERTY_PARAGRAPH")
            if paragraph.xpath(".//w:drawing|.//w:pict", namespaces=NS):
                reasons.append("DRAWING_ANCHOR_PARAGRAPH")
            if paragraph.xpath(".//w:fldSimple|.//w:instrText|.//w:fldChar", namespaces=NS):
                reasons.append("PROTECTED_FIELD_PARAGRAPH")
            if paragraph.xpath(".//w:sdt", namespaces=NS):
                reasons.append("CONTENT_CONTROL_PARAGRAPH")
            if paragraph.xpath(".//w:bookmarkStart|.//w:bookmarkEnd", namespaces=NS):
                reasons.append("BOOKMARK_PARAGRAPH")
            if not paragraph.xpath("./w:r", namespaces=NS):
                reasons.append("LAYOUT_ONLY_EMPTY_PARAGRAPH")
            audited.append(EmptyParagraphAudit(
                body_child_index=body_index,
                owner_heading_id=heading.heading_id,
                fillable=False,
                exclusion_reasons=tuple(reasons),
            ))
    cells = document.xpath(".//w:tc", namespaces=NS)
    textboxes = document.xpath(".//w:txbxContent", namespaces=NS)
    return EmptyDestinationAudit(
        heading_count=len(headings),
        blank_paragraphs=tuple(audited),
        empty_table_cell_count=sum(
            not "".join(cell.xpath(".//w:t/text()", namespaces=NS)).strip()
            for cell in cells
        ),
        empty_textbox_count=sum(
            not "".join(box.xpath(".//w:t/text()", namespaces=NS)).strip()
            for box in textboxes
        ),
        section_property_count=len(document.xpath(".//w:sectPr", namespaces=NS)),
        drawing_anchor_paragraph_count=len(document.xpath(
            ".//w:p[.//w:drawing or .//w:pict]", namespaces=NS
        )),
        content_control_count=len(document.xpath(".//w:sdt", namespaces=NS)),
        bookmark_count=len(document.xpath(".//w:bookmarkStart", namespaces=NS)),
        protected_text_node_count=protected_count,
        protected_text_sha256=protected_hash,
    )


__all__ = [
    "EmptyDestinationAudit", "EmptyParagraphAudit", "audit_empty_destinations",
]
