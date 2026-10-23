"""Fail-closed fixed-template resolution and structural slot verification."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType
from typing import Mapping
from zipfile import BadZipFile, ZipFile

from lxml import etree

from .contracts import (
    AlternateContentMirroredInlineLocator,
    EmptyParagraphLocator,
    InlineTextPlaceholderLocator,
    LocatorType,
    SectionBodyParagraphLocator,
    SlotDefinition,
    SlotRegistry,
    TableCellLocator,
    TemplateDescriptor,
    TemplateId,
    TextLocator,
    template_identity_value,
)
from .registry import DESCRIPTORS, SLOT_REGISTRIES
from .catalog import (
    TemplateCapability,
    TemplateCatalog,
    TemplateCatalogError,
    TemplateSelection,
)


_CONTENT_TYPES_PART = "[Content_Types].xml"
_DOCUMENT_PART = "word/document.xml"
_CONTENT_TYPES_NS = {
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types"
}
_WORD_NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "v": "urn:schemas-microsoft-com:vml",
}


class TemplateResolutionError(RuntimeError):
    """Base error for a fixed-template resolution failure."""


class UnknownTemplateError(TemplateResolutionError):
    pass


class UnknownSlotError(TemplateResolutionError):
    pass


class TemplateIntegrityError(TemplateResolutionError):
    pass


class SlotResolutionError(TemplateResolutionError):
    pass


@dataclass(frozen=True)
class ResolvedTemplate:
    descriptor: TemplateDescriptor
    source_path: Path
    slot_registry: SlotRegistry
    capabilities: frozenset[TemplateCapability] = frozenset(TemplateCapability)
    outline_policy: Mapping[str, str] = MappingProxyType({})

    def slot(self, slot_id: str) -> SlotDefinition:
        matches = tuple(slot for slot in self.slot_registry.slots if slot.slot_id == slot_id)
        if len(matches) != 1:
            raise UnknownSlotError(
                f"slot {slot_id!r} is not registered for {template_identity_value(self.descriptor.template_id)}"
            )
        return matches[0]


def _repository_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def _text(node) -> str:
    return "".join(node.xpath(".//w:t/text()", namespaces=_WORD_NS)).strip()


def _table_matrix(table) -> tuple[tuple[str, ...], ...]:
    return tuple(
        tuple(_text(cell) for cell in row.xpath("./w:tc", namespaces=_WORD_NS))
        for row in table.xpath("./w:tr", namespaces=_WORD_NS)
    )


def _table_sha256(table) -> str:
    return sha256(etree.tostring(table, method="c14n")).hexdigest()


class TemplateRegistry:
    """Immutable association between exact descriptors and their slot registries."""

    def __init__(
        self,
        descriptors: Mapping[TemplateId, TemplateDescriptor] = DESCRIPTORS,
        slot_registries: Mapping[TemplateId, SlotRegistry] = SLOT_REGISTRIES,
    ) -> None:
        descriptor_copy = dict(descriptors)
        registry_copy = dict(slot_registries)
        if set(descriptor_copy) != set(TemplateId) or set(registry_copy) != set(TemplateId):
            raise TemplateIntegrityError("registry must define exactly both fixed TemplateIds")
        for template_id in TemplateId:
            descriptor = descriptor_copy[template_id]
            slots = registry_copy[template_id]
            if descriptor != DESCRIPTORS[template_id]:
                raise TemplateIntegrityError(
                    "descriptor does not match fixed application configuration"
                )
            if slots != SLOT_REGISTRIES[template_id]:
                raise TemplateIntegrityError(
                    "slot registry does not match fixed application configuration"
                )
            if descriptor.template_id is not template_id:
                raise TemplateIntegrityError("descriptor key/template identity mismatch")
            if slots.template_id is not template_id:
                raise TemplateIntegrityError("slot registry key/template identity mismatch")
            if descriptor.slot_registry_id != slots.registry_id:
                raise TemplateIntegrityError("descriptor/slot registry identity mismatch")
            if descriptor.version != slots.template_version:
                raise TemplateIntegrityError("descriptor/slot registry version mismatch")
            if descriptor.sha256.lower() != slots.template_sha256.lower():
                raise TemplateIntegrityError("descriptor/slot registry SHA mismatch")
        self._descriptors = MappingProxyType(descriptor_copy)
        self._slot_registries = MappingProxyType(registry_copy)

    def descriptor(self, template_id: TemplateId) -> TemplateDescriptor:
        if not isinstance(template_id, TemplateId):
            raise UnknownTemplateError(f"unknown TemplateId: {template_id!r}")
        return self._descriptors[template_id]

    def slots(self, template_id: TemplateId) -> SlotRegistry:
        if not isinstance(template_id, TemplateId):
            raise UnknownTemplateError(f"unknown TemplateId: {template_id!r}")
        return self._slot_registries[template_id]


class TemplateResolver:
    """Resolve only application-owned template identities from a fixed root."""

    def __init__(
        self,
        registry: TemplateRegistry | None = None,
        repository_root: str | Path | None = None,
        catalog: TemplateCatalog | None = None,
    ) -> None:
        if registry is not None and catalog is not None:
            raise ValueError("resolver accepts either a legacy registry or a catalog")
        if registry is None and catalog is None:
            from .certified_packages import default_template_catalog

            catalog = default_template_catalog()
        self._registry = registry
        self._catalog = catalog
        self._repository_root = Path(repository_root or _repository_root()).resolve()

    def resolve(
        self, template_id: TemplateId | TemplateSelection | str,
    ) -> ResolvedTemplate:
        if self._catalog is not None:
            if isinstance(template_id, TemplateSelection):
                selection = template_id
            else:
                key = template_id.value if isinstance(template_id, TemplateId) else template_id
                try:
                    selection = TemplateSelection.create(key)
                except (TypeError, ValueError) as error:
                    raise UnknownTemplateError(f"unknown template selection: {template_id!r}") from error
            try:
                package = self._catalog.resolve(selection)
            except TemplateCatalogError as error:
                if "unknown" in str(error):
                    raise UnknownTemplateError(
                        f"unknown TemplateId or manifest key: {template_id!r}"
                    ) from error
                raise TemplateIntegrityError(str(error)) from error
            descriptor = package.descriptor
            slot_registry = package.slot_registry
        else:
            assert self._registry is not None
            if not isinstance(template_id, TemplateId):
                raise UnknownTemplateError(f"unknown TemplateId: {template_id!r}")
            descriptor = self._registry.descriptor(template_id)
            slot_registry = self._registry.slots(template_id)
        source_path = self._resolve_source_path(descriptor)
        root = self._load_and_validate_package(source_path, descriptor)
        self._verify_slot_registry(root, descriptor, slot_registry)
        capabilities = (
            package.manifest.capabilities
            if self._catalog is not None
            else frozenset(TemplateCapability)
        )
        outline_policy = (
            package.outline_policy if self._catalog is not None else MappingProxyType({})
        )
        return ResolvedTemplate(
            descriptor, source_path, slot_registry, capabilities, outline_policy
        )

    def _resolve_source_path(self, descriptor: TemplateDescriptor) -> Path:
        relative = Path(*descriptor.source_path.parts)
        candidate = (self._repository_root / relative).resolve()
        if not candidate.is_relative_to(self._repository_root):
            raise TemplateIntegrityError("template path escapes the repository root")
        if not candidate.is_file():
            raise TemplateIntegrityError(f"template file is missing: {descriptor.source_path}")
        if candidate.suffix.lower() != ".docx":
            raise TemplateIntegrityError("resolved template is not a DOCX path")
        if _file_sha256(candidate) != descriptor.sha256.upper():
            raise TemplateIntegrityError("template SHA-256 does not match its descriptor")
        return candidate

    @staticmethod
    def _load_and_validate_package(path: Path, descriptor: TemplateDescriptor):
        try:
            with ZipFile(path) as package:
                if package.testzip() is not None:
                    raise TemplateIntegrityError("DOCX package contains a corrupt member")
                names = set(package.namelist())
                required = {_CONTENT_TYPES_PART, "_rels/.rels", _DOCUMENT_PART}
                if not required.issubset(names):
                    raise TemplateIntegrityError("DOCX package is missing required parts")
                content_types = etree.fromstring(package.read(_CONTENT_TYPES_PART))
                matches = content_types.xpath(
                    './ct:Override[@PartName="/word/document.xml"]',
                    namespaces=_CONTENT_TYPES_NS,
                )
                if len(matches) != 1 or matches[0].get("ContentType") != descriptor.package_type:
                    raise TemplateIntegrityError("unexpected DOCX main-document package type")
                return etree.fromstring(package.read(_DOCUMENT_PART))
        except (BadZipFile, etree.XMLSyntaxError, KeyError, OSError) as error:
            raise TemplateIntegrityError("template is not a valid DOCX package") from error

    @classmethod
    def _verify_slot_registry(
        cls,
        document_root,
        descriptor: TemplateDescriptor,
        registry: SlotRegistry,
    ) -> None:
        if template_identity_value(registry.template_id) != template_identity_value(descriptor.template_id):
            raise TemplateIntegrityError("slot registry belongs to a different template")
        if registry.template_version != descriptor.version:
            raise TemplateIntegrityError("slot registry template version mismatch")
        if registry.template_sha256.lower() != descriptor.sha256.lower():
            raise TemplateIntegrityError("slot registry template SHA mismatch")
        for slot in registry.slots:
            if template_identity_value(slot.template_id) != template_identity_value(descriptor.template_id):
                raise TemplateIntegrityError("slot belongs to a different template")
            if slot.locator_type is LocatorType.TABLE_CELL:
                cls._verify_table_cell(document_root, slot)
            elif slot.locator_type is LocatorType.TEXT:
                cls._verify_text(document_root, slot)
            elif slot.locator_type is LocatorType.EMPTY_PARAGRAPH:
                cls._verify_empty_paragraph(document_root, slot)
            elif slot.locator_type is LocatorType.SECTION_BODY_PARAGRAPH:
                cls._verify_section_body_paragraph(document_root, slot)
            elif slot.locator_type is LocatorType.INLINE_TEXT_PLACEHOLDER:
                cls._verify_inline_placeholder(document_root, slot)
            elif slot.locator_type is LocatorType.ALTERNATE_CONTENT_MIRRORED_INLINE:
                cls._verify_alternate_content_mirrored_inline(document_root, slot)
            else:
                raise SlotResolutionError("unsupported locator type")

    @staticmethod
    def _verify_table_cell(document_root, slot: SlotDefinition) -> None:
        locator = slot.locator
        if not isinstance(locator, TableCellLocator):
            raise SlotResolutionError("table-cell slot has an invalid locator")
        tables = document_root.xpath("./w:body/w:tbl", namespaces=_WORD_NS)
        if locator.table_index >= len(tables):
            raise SlotResolutionError(f"table is absent for slot {slot.slot_id}")
        table = tables[locator.table_index]
        fingerprint_matches = tuple(
            candidate for candidate in tables
            if _table_sha256(candidate) == locator.table_sha256
        )
        if len(fingerprint_matches) != 1 or fingerprint_matches[0] is not table:
            raise SlotResolutionError(
                f"table fingerprint did not resolve exactly once for slot {slot.slot_id}"
            )
        rows = table.xpath("./w:tr", namespaces=_WORD_NS)
        if len(rows) != locator.row_count:
            raise SlotResolutionError(f"table row count mismatch for slot {slot.slot_id}")
        if any(
            len(row.xpath("./w:tc", namespaces=_WORD_NS)) != locator.column_count
            for row in rows
        ):
            raise SlotResolutionError(f"table column count mismatch for slot {slot.slot_id}")
        if _table_matrix(table) != locator.expected_table_text:
            raise SlotResolutionError(f"table context mismatch for slot {slot.slot_id}")
        try:
            target = rows[locator.row_index].xpath("./w:tc", namespaces=_WORD_NS)[
                locator.column_index
            ]
        except IndexError as error:
            raise SlotResolutionError(f"cell is absent for slot {slot.slot_id}") from error
        if locator.table_index == 1:
            label = _text(rows[locator.row_index].xpath("./w:tc", namespaces=_WORD_NS)[0])
        else:
            label = _text(rows[0].xpath("./w:tc", namespaces=_WORD_NS)[locator.column_index])
        if label != locator.contextual_label:
            raise SlotResolutionError(f"context label mismatch for slot {slot.slot_id}")
        if _text(target):
            raise SlotResolutionError(f"target cell is not blank for slot {slot.slot_id}")
        if not target.xpath("./w:p", namespaces=_WORD_NS):
            raise SlotResolutionError(f"target cell has no existing paragraph for slot {slot.slot_id}")

    @staticmethod
    def _verify_text(document_root, slot: SlotDefinition) -> None:
        locator = slot.locator
        if not isinstance(locator, TextLocator):
            raise SlotResolutionError("text slot has an invalid locator")
        paragraphs = document_root.xpath(".//w:p", namespaces=_WORD_NS)
        matches = [paragraph for paragraph in paragraphs if _text(paragraph) == locator.expected_text]
        if len(matches) != locator.occurrence_count or len(matches) != 1:
            raise SlotResolutionError(f"text locator did not resolve exactly once: {slot.slot_id}")
        paragraph = matches[0]
        run_text = tuple(
            "".join(run.xpath(".//w:t/text()", namespaces=_WORD_NS))
            for run in paragraph.xpath("./w:r", namespaces=_WORD_NS)
        )
        if run_text != locator.expected_run_text:
            raise SlotResolutionError(f"run structure mismatch for slot {slot.slot_id}")
        if locator.target_run_index is not None:
            target = paragraph.xpath("./w:r", namespaces=_WORD_NS)[locator.target_run_index]
            target_nodes = target.xpath("./w:t", namespaces=_WORD_NS)
            if len(target_nodes) != 1 or target_nodes[0].text != run_text[locator.target_run_index]:
                raise SlotResolutionError(f"target text run mismatch for slot {slot.slot_id}")
        if locator.parent_table_sha256 is not None:
            ancestors = paragraph.xpath("ancestor::w:tbl", namespaces=_WORD_NS)
            if len(ancestors) != 1 or _table_sha256(ancestors[0]) != locator.parent_table_sha256:
                raise SlotResolutionError(f"parent table mismatch for slot {slot.slot_id}")
            cells = paragraph.xpath("ancestor::w:tc[1]", namespaces=_WORD_NS)
            if len(cells) != 1:
                raise SlotResolutionError(f"parent cell mismatch for slot {slot.slot_id}")
            cell_paragraphs = tuple(
                _text(item) for item in cells[0].xpath("./w:p", namespaces=_WORD_NS)
            )
            if cell_paragraphs != locator.expected_cell_paragraph_text:
                raise SlotResolutionError(f"cell context mismatch for slot {slot.slot_id}")
            return
        body_nodes = document_root.xpath("./w:body/*", namespaces=_WORD_NS)
        positions = [index for index, node in enumerate(body_nodes) if node is paragraph]
        if len(positions) != 1:
            raise SlotResolutionError(f"body context is ambiguous for slot {slot.slot_id}")
        position = positions[0]
        if position == 0 or position + 1 >= len(body_nodes):
            raise SlotResolutionError(f"body context is incomplete for slot {slot.slot_id}")
        before, after = body_nodes[position - 1], body_nodes[position + 1]
        if _text(before) != locator.preceding_body_text or _text(after) != locator.following_body_text:
            raise SlotResolutionError(f"nearby text mismatch for slot {slot.slot_id}")
        if locator.following_paragraph_has_page_break is not None:
            has_break = bool(after.xpath(".//w:br[@w:type='page']", namespaces=_WORD_NS))
            if has_break is not locator.following_paragraph_has_page_break:
                raise SlotResolutionError(f"page-break context mismatch for slot {slot.slot_id}")

    @staticmethod
    def _verify_empty_paragraph(document_root, slot: SlotDefinition) -> None:
        locator = slot.locator
        if not isinstance(locator, EmptyParagraphLocator):
            raise SlotResolutionError("empty-paragraph slot has an invalid locator")
        body_nodes = document_root.xpath("./w:body/*", namespaces=_WORD_NS)
        matches = []
        for index in range(1, len(body_nodes) - 1):
            paragraph = body_nodes[index]
            if etree.QName(paragraph).localname != "p" or _text(paragraph):
                continue
            if (
                _text(body_nodes[index - 1]) == locator.preceding_heading
                and _text(body_nodes[index + 1]) == locator.following_text
            ):
                matches.append(paragraph)
        if len(matches) != 1:
            raise SlotResolutionError(
                f"empty paragraph did not resolve exactly once: {slot.slot_id}"
            )
        paragraph = matches[0]
        if _table_sha256(paragraph) != locator.paragraph_sha256:
            raise SlotResolutionError(f"paragraph fingerprint mismatch for slot {slot.slot_id}")
        style_values = paragraph.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_WORD_NS)
        style = style_values[0] if style_values else None
        if style != locator.expected_style:
            raise SlotResolutionError(f"paragraph style mismatch for slot {slot.slot_id}")
        runs = paragraph.xpath("./w:r", namespaces=_WORD_NS)
        structure = tuple(
            tuple(
                f"br:{child.get(f'{{{_WORD_NS['w']}}}type') or 'textWrapping'}"
                if etree.QName(child).localname == "br"
                else etree.QName(child).localname
                for child in run
            )
            for run in runs
        )
        if structure != locator.expected_run_structure:
            raise SlotResolutionError(f"paragraph run structure mismatch for slot {slot.slot_id}")
        try:
            break_nodes = runs[locator.page_break_run_index].xpath(
                "./w:br", namespaces=_WORD_NS
            )
        except IndexError as error:
            raise SlotResolutionError(f"page-break run is absent for slot {slot.slot_id}") from error
        if (
            len(break_nodes) != 1
            or break_nodes[0].get(f"{{{_WORD_NS['w']}}}type") != locator.page_break_type
        ):
            raise SlotResolutionError(f"page-break structure mismatch for slot {slot.slot_id}")

    @staticmethod
    def _verify_section_body_paragraph(document_root, slot: SlotDefinition) -> None:
        locator = slot.locator
        if not isinstance(locator, SectionBodyParagraphLocator):
            raise SlotResolutionError("section-body slot has an invalid locator")
        body_nodes = document_root.xpath("./w:body/*", namespaces=_WORD_NS)
        indices = (
            locator.preceding_heading_body_child_index,
            locator.body_child_index,
            locator.following_boundary_body_child_index,
        )
        if any(index < 0 or index >= len(body_nodes) for index in indices):
            raise SlotResolutionError(f"section-body bounds are absent: {slot.slot_id}")
        if not (
            locator.preceding_heading_body_child_index
            < locator.body_child_index
            < locator.following_boundary_body_child_index
        ):
            raise SlotResolutionError(f"section-body bounds are invalid: {slot.slot_id}")
        heading = body_nodes[locator.preceding_heading_body_child_index]
        paragraph = body_nodes[locator.body_child_index]
        boundary = body_nodes[locator.following_boundary_body_child_index]
        if (
            _text(heading) != locator.preceding_heading
            or _text(boundary) != locator.following_boundary_text
            or _table_sha256(boundary) != locator.following_boundary_sha256
        ):
            raise SlotResolutionError(f"section-body boundary text drifted: {slot.slot_id}")
        if etree.QName(paragraph).localname != "p" or _text(paragraph):
            raise SlotResolutionError(f"section-body destination is not an empty paragraph: {slot.slot_id}")
        if _table_sha256(paragraph) != locator.paragraph_sha256:
            raise SlotResolutionError(f"section-body paragraph fingerprint mismatch: {slot.slot_id}")
        style_values = paragraph.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_WORD_NS)
        style = style_values[0] if style_values else None
        if style != locator.expected_style:
            raise SlotResolutionError(f"section-body paragraph style mismatch: {slot.slot_id}")
        runs = paragraph.xpath("./w:r", namespaces=_WORD_NS)
        structure = tuple(
            tuple(etree.QName(child).localname for child in run)
            for run in runs
        )
        if structure != locator.expected_run_structure:
            raise SlotResolutionError(f"section-body run structure mismatch: {slot.slot_id}")

    @staticmethod
    def _verify_inline_placeholder(document_root, slot: SlotDefinition) -> None:
        locator = slot.locator
        if not isinstance(locator, InlineTextPlaceholderLocator):
            raise SlotResolutionError("inline slot has an invalid locator")
        body_nodes = document_root.xpath("./w:body/*", namespaces=_WORD_NS)
        if locator.body_child_index >= len(body_nodes):
            raise SlotResolutionError(f"inline paragraph is absent for slot {slot.slot_id}")
        paragraph = body_nodes[locator.body_child_index]
        if (
            etree.QName(paragraph).localname != "p"
            or _table_sha256(paragraph) != locator.paragraph_sha256
        ):
            raise SlotResolutionError(f"inline paragraph fingerprint mismatch: {slot.slot_id}")
        matches = [
            item for item in body_nodes
            if etree.QName(item).localname == "p"
            and _table_sha256(item) == locator.paragraph_sha256
        ]
        if len(matches) != locator.occurrence_count or len(matches) != 1:
            raise SlotResolutionError(f"inline locator did not resolve exactly once: {slot.slot_id}")
        ppr = paragraph.find(f"{{{_WORD_NS['w']}}}pPr")
        if ppr is None or _table_sha256(ppr) != locator.paragraph_property_hash:
            raise SlotResolutionError(f"inline paragraph properties mismatch: {slot.slot_id}")
        runs = paragraph.xpath("./w:r", namespaces=_WORD_NS)
        if any(index >= len(runs) for index in locator.placeholder_run_indices):
            raise SlotResolutionError(f"inline placeholder run is absent: {slot.slot_id}")
        hashes = tuple(
            _table_sha256(runs[index].find(f"{{{_WORD_NS['w']}}}rPr"))
            for index in locator.placeholder_run_indices
        )
        if hashes != locator.run_property_hashes:
            raise SlotResolutionError(f"inline run formatting mismatch: {slot.slot_id}")
        if locator.placeholder_representation == "UNDERLINED_TAB":
            run = runs[locator.placeholder_run_indices[0]]
            if len(run.xpath("./w:tab", namespaces=_WORD_NS)) != 1:
                raise SlotResolutionError(f"inline tab placeholder mismatch: {slot.slot_id}")
        elif locator.placeholder_representation.startswith("UNDERLINED_PRESERVED_SPACES:"):
            count = int(locator.placeholder_representation.rsplit(":", 1)[1])
            texts = paragraph.xpath(".//w:t", namespaces=_WORD_NS)
            if "".join(texts[i].text or "" for i in locator.placeholder_text_node_indices) != " " * count:
                raise SlotResolutionError(f"inline space placeholder mismatch: {slot.slot_id}")
        else:
            raise SlotResolutionError(f"unsupported inline representation: {slot.slot_id}")

    @staticmethod
    def _verify_alternate_content_mirrored_inline(document_root, slot: SlotDefinition) -> None:
        locator = slot.locator
        if not isinstance(locator, AlternateContentMirroredInlineLocator):
            raise SlotResolutionError("mirrored-inline slot has an invalid locator")
        body_nodes = document_root.xpath("./w:body/*", namespaces=_WORD_NS)
        if locator.body_child_index >= len(body_nodes):
            raise SlotResolutionError(f"mirrored-inline owner is absent: {slot.slot_id}")
        owner = body_nodes[locator.body_child_index]
        if etree.QName(owner).localname != "p" or _table_sha256(owner) != locator.owning_paragraph_sha256:
            raise SlotResolutionError(f"mirrored-inline owner drifted: {slot.slot_id}")
        alternate = document_root.xpath(locator.alternate_content_xpath, namespaces=_WORD_NS)
        if len(alternate) != locator.expected_alternate_content_count or alternate[0] not in owner.xpath(
            ".//mc:AlternateContent", namespaces=_WORD_NS
        ):
            raise SlotResolutionError(f"mirrored AlternateContent identity mismatch: {slot.slot_id}")
        alternate = alternate[0]
        if _table_sha256(alternate) != locator.alternate_content_sha256:
            raise SlotResolutionError(f"mirrored AlternateContent fingerprint mismatch: {slot.slot_id}")
        if len(alternate.xpath("./mc:Choice", namespaces=_WORD_NS)) != locator.expected_choice_count:
            raise SlotResolutionError(f"mirrored Choice branch count mismatch: {slot.slot_id}")
        if len(alternate.xpath("./mc:Fallback", namespaces=_WORD_NS)) != locator.expected_fallback_count:
            raise SlotResolutionError(f"mirrored Fallback branch count mismatch: {slot.slot_id}")
        choice = alternate.xpath(locator.choice_target_xpath, namespaces=_WORD_NS)
        fallback = alternate.xpath(locator.fallback_target_xpath, namespaces=_WORD_NS)
        if len(choice) != 1:
            raise SlotResolutionError(f"mirrored Choice target mismatch: {slot.slot_id}")
        if len(fallback) != 1:
            raise SlotResolutionError(f"mirrored Fallback target mismatch: {slot.slot_id}")
        evidence = []
        for branch_name, run, paragraph_hash, property_hash in (
            ("Choice", choice[0], locator.choice_paragraph_sha256, locator.choice_run_property_hash),
            ("Fallback", fallback[0], locator.fallback_paragraph_sha256, locator.fallback_run_property_hash),
        ):
            paragraphs = run.xpath("ancestor::w:p[1]", namespaces=_WORD_NS)
            if len(paragraphs) != 1 or _table_sha256(paragraphs[0]) != paragraph_hash:
                raise SlotResolutionError(f"mirrored {branch_name} paragraph drifted: {slot.slot_id}")
            rpr = run.find(f"{{{_WORD_NS['w']}}}rPr")
            if rpr is None or _table_sha256(rpr) != property_hash:
                raise SlotResolutionError(f"mirrored {branch_name} formatting drifted: {slot.slot_id}")
            if len(run.xpath("./w:tab", namespaces=_WORD_NS)) != 1 or run.xpath(
                "./w:t", namespaces=_WORD_NS
            ):
                raise SlotResolutionError(f"mirrored {branch_name} placeholder drifted: {slot.slot_id}")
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
            evidence.append((prefix, suffix))
        if evidence[0] != evidence[1] or evidence[0] != (
            locator.expected_prefix, locator.expected_suffix
        ):
            raise SlotResolutionError(f"mirrored branch semantics disagree: {slot.slot_id}")


__all__ = [
    "ResolvedTemplate",
    "SlotResolutionError",
    "TemplateIntegrityError",
    "TemplateRegistry",
    "TemplateResolutionError",
    "TemplateResolver",
    "UnknownSlotError",
    "UnknownTemplateError",
]
