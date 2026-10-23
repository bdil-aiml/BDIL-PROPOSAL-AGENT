"""Structural fixed-template outline discovery independent of visible-number regexes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from pathlib import Path
import re
from zipfile import ZipFile

from lxml import etree

from .contracts import (
    EmptyParagraphLocator,
    InlineTextPlaceholderLocator,
    SectionBodyParagraphLocator,
    StructuralLocator,
)
from .resolver import ResolvedTemplate, TemplateResolver


_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS = {"w": _W}


class HeadingClassification(str, Enum):
    CONTAINER_HEADING = "CONTAINER_HEADING"
    STATIC_WITH_CONTENT = "STATIC_WITH_CONTENT"
    FILLABLE_EMPTY_NARRATIVE = "FILLABLE_EMPTY_NARRATIVE"
    FILLABLE_EMPTY_TABLE_CELL = "FILLABLE_EMPTY_TABLE_CELL"
    FILLABLE_EMPTY_TEXTBOX = "FILLABLE_EMPTY_TEXTBOX"
    FILLABLE_EXISTING_TEXT = "FILLABLE_EXISTING_TEXT"
    FILLABLE_INLINE_PLACEHOLDER = "FILLABLE_INLINE_PLACEHOLDER"
    STATIC_SECTION = "STATIC_SECTION"
    VISUAL_ONLY = "VISUAL_ONLY"
    REPEATABLE_CANDIDATE = "REPEATABLE_CANDIDATE"
    UNSUPPORTED_NO_DESTINATION = "UNSUPPORTED_NO_DESTINATION"
    UNSUPPORTED_TARGET = "UNSUPPORTED_NO_DESTINATION"
    AMBIGUOUS_EMPTY_DESTINATION = "AMBIGUOUS_EMPTY_DESTINATION"
    AMBIGUOUS_TARGET = "AMBIGUOUS_EMPTY_DESTINATION"
    FILLABLE_NARRATIVE = "FILLABLE_EMPTY_NARRATIVE"
    FILLABLE_TABLE = "FILLABLE_EMPTY_TABLE_CELL"


class DestinationKind(str, Enum):
    EXISTING_PARAGRAPH = "EXISTING_PARAGRAPH"
    EXISTING_TABLE = "EXISTING_TABLE"
    EXISTING_TEXT = "EXISTING_TEXT"
    INLINE_TEXT_PLACEHOLDER = "INLINE_TEXT_PLACEHOLDER"
    EXISTING_EMPTY_TEXTBOX = "EXISTING_EMPTY_TEXTBOX"
    NONE = "NONE"


@dataclass(frozen=True)
class ParagraphLocator:
    package_part: str
    body_child_index: int
    paragraph_sha256: str


@dataclass(frozen=True)
class OutlineHeading:
    heading_id: str
    visible_text: str
    normalized_title: str
    normalized_heading_path: tuple[str, ...]
    heading_level: int
    numbering_label: str | None
    parent_heading_id: str | None
    ordered_position: int
    paragraph_locator: ParagraphLocator
    destination_locator: StructuralLocator | None
    destination_kind: DestinationKind
    fillability_classification: HeadingClassification
    confidence: float
    evidence: tuple[str, ...]
    source_template_hash: str
    slot_id: str | None = None

    @property
    def heading_path(self) -> tuple[str, ...]:
        return self.normalized_heading_path


@dataclass(frozen=True)
class TemplateOutline:
    template_id: object
    source_template_hash: str
    headings: tuple[OutlineHeading, ...]

    def heading(self, heading_id: str) -> OutlineHeading:
        matches = [item for item in self.headings if item.heading_id == heading_id]
        if len(matches) != 1:
            raise KeyError(heading_id)
        return matches[0]


def _paragraph_hash(paragraph) -> str:
    return sha256(etree.tostring(paragraph, method="c14n")).hexdigest()


def _visible(paragraph) -> str:
    return "".join(paragraph.xpath(".//w:t/text()", namespaces=_NS)).strip()


def _normalize(text: str) -> tuple[str | None, str]:
    match = re.match(r"^(\d+(?:\.\d+)*)\.?\s+(.+)$", text.strip())
    label, title = (match.group(1), match.group(2)) if match else (None, text.strip())
    normalized = re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()
    return label, normalized


class TemplateOutlineDiscoverer:
    """Detect headings from resolved Word styles, then certify destinations."""

    def discover(self, resolved: ResolvedTemplate) -> TemplateOutline:
        if not isinstance(resolved, ResolvedTemplate):
            raise TypeError("outline discovery requires an explicitly resolved template")
        with ZipFile(resolved.source_path) as package:
            document = etree.fromstring(package.read("word/document.xml"))
            styles = etree.fromstring(package.read("word/styles.xml"))
            numbering = (
                etree.fromstring(package.read("word/numbering.xml"))
                if "word/numbering.xml" in package.namelist() else None
            )
        style_levels = self._style_outline_levels(styles)
        body = document.xpath("./w:body", namespaces=_NS)[0]
        body_nodes = list(body)
        automatic_labels = self._automatic_numbering_labels(document, numbering)
        detected: list[tuple[int, object, str, int, str | None]] = []
        for index, node in enumerate(body_nodes):
            if etree.QName(node).localname != "p":
                continue
            style = node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_NS)
            if style and style[0] in style_levels:
                visible = _visible(node)
                manual_label, _ = _normalize(visible)
                detected.append((
                    index, node, visible, style_levels[style[0]],
                    manual_label or automatic_labels.get(id(node)),
                ))

        slots_by_heading = {
            slot.locator.preceding_heading: slot
            for slot in resolved.slot_registry.slots
            if isinstance(slot.locator, (EmptyParagraphLocator, SectionBodyParagraphLocator))
        }
        inline_slots_by_body_index = {
            slot.locator.body_child_index: slot
            for slot in resolved.slot_registry.slots
            if isinstance(slot.locator, InlineTextPlaceholderLocator)
        }
        parents: list[OutlineHeading] = []
        results: list[OutlineHeading] = []
        for position, (body_index, paragraph, text, level, structural_number) in enumerate(detected, start=1):
            while parents and parents[-1].heading_level >= level:
                parents.pop()
            parent = parents[-1] if parents else None
            visible_number, title = _normalize(text)
            number = visible_number or structural_number
            hierarchy_conflict = self._numbering_conflicts(number, parent)
            slot = slots_by_heading.get(text)
            inline_slot = inline_slots_by_body_index.get(body_index)
            later_boundary = next(
                (candidate[0] for candidate in detected[position:]
                 if candidate[3] <= level),
                len(body_nodes),
            )
            safe_paragraphs = [
                node for node in body_nodes[body_index + 1:later_boundary]
                if etree.QName(node).localname == "p"
                and not _visible(node)
                and node.xpath("./w:r/w:br[@w:type='page']", namespaces=_NS)
            ]
            destination = (
                slot.locator
                if slot is not None
                and (
                    isinstance(slot.locator, SectionBodyParagraphLocator)
                    or len(safe_paragraphs) == 1
                )
                else None
            )
            has_child = position < len(detected) and detected[position][3] > level
            if hierarchy_conflict:
                classification = HeadingClassification.AMBIGUOUS_TARGET
                destination = None
                slot_id = None
            elif inline_slot is not None:
                classification = HeadingClassification.FILLABLE_INLINE_PLACEHOLDER
                destination = inline_slot.locator
                slot_id = inline_slot.slot_id
            elif destination is not None:
                classification = HeadingClassification.FILLABLE_EMPTY_NARRATIVE
                slot_id = slot.slot_id
            elif has_child:
                classification = HeadingClassification.CONTAINER_HEADING
                slot_id = None
            elif level >= 3 and any(
                node.xpath(".//w:drawing|.//w:pict", namespaces=_NS)
                for node in body_nodes[body_index + 1:later_boundary]
            ):
                classification = HeadingClassification.VISUAL_ONLY
                slot_id = None
            elif not text.strip():
                classification = HeadingClassification.AMBIGUOUS_EMPTY_DESTINATION
                slot_id = None
            elif title in resolved.outline_policy:
                classification = HeadingClassification(resolved.outline_policy[title])
                slot_id = None
            elif any(
                _visible(node) or node.xpath(".//w:drawing|.//w:pict", namespaces=_NS)
                for node in body_nodes[body_index + 1:later_boundary]
            ):
                classification = HeadingClassification.STATIC_WITH_CONTENT
                slot_id = None
            else:
                classification = HeadingClassification.UNSUPPORTED_NO_DESTINATION
                slot_id = None
            slug = re.sub(r"[^a-z0-9]+", "-", title).strip("-") or "untitled"
            local_id = f"h{position:02d}-{slug}"
            heading_id = f"{parent.heading_id}/{local_id}" if parent else local_id
            evidence = (
                f"paragraph style resolves to outline level {level}",
                "body story paragraph outside TOC/header/footer",
                self._numbering_evidence(paragraph, number),
                "numbering/hierarchy conflict" if hierarchy_conflict else "numbering compatible with structural hierarchy",
                "one certified existing destination" if destination else "no authorized unique destination",
            )
            item = OutlineHeading(
                heading_id=heading_id, visible_text=text, normalized_title=title,
                normalized_heading_path=((parent.normalized_heading_path if parent else ()) + (title,)),
                heading_level=level, numbering_label=number,
                parent_heading_id=(parent.heading_id if parent else None),
                ordered_position=position,
                paragraph_locator=ParagraphLocator("word/document.xml", body_index, _paragraph_hash(paragraph)),
                destination_locator=destination,
                destination_kind=(
                    DestinationKind.INLINE_TEXT_PLACEHOLDER
                    if isinstance(destination, InlineTextPlaceholderLocator)
                    else DestinationKind.EXISTING_PARAGRAPH
                    if isinstance(destination, (EmptyParagraphLocator, SectionBodyParagraphLocator))
                    else DestinationKind.NONE
                ),
                fillability_classification=classification,
                confidence=(1.0 if classification is not HeadingClassification.AMBIGUOUS_TARGET else 0.5),
                evidence=evidence, source_template_hash=resolved.descriptor.sha256,
                slot_id=slot_id,
            )
            results.append(item)
            parents.append(item)
        return TemplateOutline(resolved.descriptor.template_id, resolved.descriptor.sha256, tuple(results))

    @staticmethod
    def _numbering_evidence(paragraph, label: str | None) -> str:
        num_id = paragraph.xpath("./w:pPr/w:numPr/w:numId/@w:val", namespaces=_NS)
        ilvl = paragraph.xpath("./w:pPr/w:numPr/w:ilvl/@w:val", namespaces=_NS)
        if num_id:
            return f"numbering numId={num_id[0]} ilvl={(ilvl or ['0'])[0]} resolves label={label}"
        return f"visible numbering label={label}" if label else "no numbering definition"

    @staticmethod
    def _automatic_numbering_labels(document, numbering) -> dict[int, str]:
        if numbering is None:
            return {}
        abstract_by_num = {
            node.get(f"{{{_W}}}numId"): (
                node.xpath("./w:abstractNumId/@w:val", namespaces=_NS) or [None]
            )[0]
            for node in numbering.xpath("./w:num", namespaces=_NS)
        }
        definitions: dict[tuple[str, int], tuple[int, str]] = {}
        for abstract in numbering.xpath("./w:abstractNum", namespaces=_NS):
            abstract_id = abstract.get(f"{{{_W}}}abstractNumId")
            for level in abstract.xpath("./w:lvl", namespaces=_NS):
                ilvl = int(level.get(f"{{{_W}}}ilvl"))
                start = int((level.xpath("./w:start/@w:val", namespaces=_NS) or ["1"])[0])
                text = (level.xpath("./w:lvlText/@w:val", namespaces=_NS) or [f"%{ilvl + 1}"])[0]
                definitions[(abstract_id, ilvl)] = (start, text)
        counters: dict[str, list[int]] = {}
        labels: dict[int, str] = {}
        for paragraph in document.xpath("./w:body/w:p", namespaces=_NS):
            num_id = paragraph.xpath("./w:pPr/w:numPr/w:numId/@w:val", namespaces=_NS)
            if not num_id:
                continue
            ilvl = int((paragraph.xpath("./w:pPr/w:numPr/w:ilvl/@w:val", namespaces=_NS) or ["0"])[0])
            abstract_id = abstract_by_num.get(num_id[0])
            if abstract_id is None or (abstract_id, ilvl) not in definitions:
                continue
            values = counters.setdefault(num_id[0], [0] * 9)
            start, pattern = definitions[(abstract_id, ilvl)]
            for parent_level in range(ilvl):
                if values[parent_level] == 0:
                    values[parent_level] = definitions.get(
                        (abstract_id, parent_level), (1, "")
                    )[0]
            values[ilvl] = values[ilvl] + 1 if values[ilvl] else start
            for deeper in range(ilvl + 1, len(values)):
                values[deeper] = 0
            label = pattern
            for level_index, value in enumerate(values, start=1):
                label = label.replace(f"%{level_index}", str(value or 1))
            labels[id(paragraph)] = label.rstrip(".")
        return labels

    @staticmethod
    def _style_outline_levels(styles) -> dict[str, int]:
        levels: dict[str, int] = {}
        for style in styles.xpath("./w:style[@w:type='paragraph']", namespaces=_NS):
            style_id = style.get(f"{{{_W}}}styleId")
            name = style.xpath("./w:name/@w:val", namespaces=_NS)
            if name and re.fullmatch(r"heading [1-9]", name[0], re.I):
                levels[style_id] = int(name[0][-1])
                continue
            outline = style.xpath("./w:pPr/w:outlineLvl/@w:val", namespaces=_NS)
            if outline:
                levels[style_id] = int(outline[0]) + 1
                continue
        return levels

    @staticmethod
    def _numbering_conflicts(number: str | None, parent: OutlineHeading | None) -> bool:
        if number is None:
            return False
        parts = number.split(".")
        if parent is None:
            return len(parts) != 1
        parent_number = parent.numbering_label
        return parent_number is None or len(parts) != parent.heading_level + 1 or parts[:-1] != parent_number.split(".")


__all__ = ["DestinationKind", "HeadingClassification", "OutlineHeading", "ParagraphLocator", "TemplateOutline", "TemplateOutlineDiscoverer"]
