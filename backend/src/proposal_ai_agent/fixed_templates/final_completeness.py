"""Post-publication completeness gate for the existing certified pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

from lxml import etree

from .contracts import (
    AlternateContentMirroredInlineLocator,
    InlineTextPlaceholderLocator,
    TextLocator,
    template_identity_value,
)
from .fixed_binding import file_sha256
from .generation_contracts import FixedTemplateGenerationResult
from .resolver import ResolvedTemplate
from .effective_content_planner import (
    AuthoritativeFactCapacity,
    EffectiveContentPlanner,
)
from .slot_context import ContentShape, SlotContextBuilder
from .template_intelligence import TemplateStructuralAnalyzer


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
_PLACEHOLDER = re.compile(
    r"_{3,}|-{4,}|\[(?:tbd|todo|insert|replace|placeholder)[^\]]*\]",
    re.IGNORECASE,
)


def _canonical_sha(node) -> str:
    return sha256(etree.tostring(node, method="c14n")).hexdigest()


def _verify_resolved_inline_placeholder(
    root, locator: InlineTextPlaceholderLocator, value: str
) -> bool:
    """Verify one certified inline mutation without relying on shifted body indices."""

    inserted_text = (
        value + " "
        if locator.placeholder_representation == "UNDERLINED_TAB"
        else value
    )
    expected_text = locator.xml_fixed_prefix + inserted_text + locator.fixed_suffix
    candidates = [
        paragraph
        for paragraph in root.xpath("./w:body/w:p", namespaces=NS)
        if "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)) == expected_text
    ]
    if len(candidates) != 1:
        return False
    paragraph = candidates[0]
    ppr = paragraph.find(f"{{{W}}}pPr")
    if ppr is None or _canonical_sha(ppr) != locator.paragraph_property_hash:
        return False
    runs = paragraph.xpath("./w:r", namespaces=NS)
    if any(index >= len(runs) for index in locator.placeholder_run_indices):
        return False
    if tuple(
        _canonical_sha(runs[index].find(f"{{{W}}}rPr"))
        for index in locator.placeholder_run_indices
    ) != locator.run_property_hashes:
        return False
    if locator.placeholder_representation == "UNDERLINED_TAB":
        target = runs[locator.placeholder_run_indices[0]]
        return (
            not target.xpath("./w:tab", namespaces=NS)
            and target.xpath("./w:t/text()", namespaces=NS) == [inserted_text]
        )
    if locator.placeholder_representation.startswith("UNDERLINED_PRESERVED_SPACES:"):
        text_nodes = paragraph.xpath(".//w:t", namespaces=NS)
        indices = locator.placeholder_text_node_indices
        if not indices or any(index >= len(text_nodes) for index in indices):
            return False
        return (text_nodes[indices[0]].text or "") == value and all(
            not (text_nodes[index].text or "") for index in indices[1:]
        )
    return False


def _verify_resolved_text_locator(root, locator: TextLocator, value: str) -> bool:
    """Verify the certified post-bind state for body or table-contained text."""

    if locator.parent_table_sha256 is not None:
        expected_cell = tuple(
            value if text == locator.expected_text else text
            for text in locator.expected_cell_paragraph_text
        )
        candidates = []
        for paragraph in root.xpath(".//w:p", namespaces=NS):
            if "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)).strip() != value:
                continue
            cells = paragraph.xpath("ancestor::w:tc[1]", namespaces=NS)
            if len(cells) != 1:
                continue
            cell_text = tuple(
                "".join(item.xpath(".//w:t/text()", namespaces=NS)).strip()
                for item in cells[0].xpath("./w:p", namespaces=NS)
            )
            if cell_text == expected_cell:
                candidates.append(paragraph)
        if len(candidates) != 1:
            return False
        paragraph = candidates[0]
    else:
        body = root.xpath("./w:body/*", namespaces=NS)
        candidates = []
        for index in range(1, len(body) - 1):
            if (
                "".join(body[index - 1].xpath(".//w:t/text()", namespaces=NS)).strip()
                == (locator.preceding_body_text or "")
                and "".join(body[index + 1].xpath(".//w:t/text()", namespaces=NS)).strip()
                == (locator.following_body_text or "")
            ):
                candidates.append(body[index])
        if len(candidates) != 1:
            return False
        paragraph = candidates[0]

    actual_runs = tuple(
        "".join(run.xpath(".//w:t/text()", namespaces=NS))
        for run in paragraph.xpath("./w:r", namespaces=NS)
    )
    if locator.target_run_index is None:
        expected_runs = tuple(
            value if text == locator.expected_text else text
            for text in locator.expected_run_text
        )
        return actual_runs == expected_runs
    return (
        locator.target_run_index < len(actual_runs)
        and actual_runs[locator.target_run_index] == value
    )


class FinalCompletenessError(RuntimeError):
    pass


@dataclass(frozen=True)
class FinalCompletenessResult:
    passed: bool
    required_slot_ids: tuple[str, ...]
    populated_slot_ids: tuple[str, ...]
    verified_heading_ids: tuple[str, ...]
    verified_value_sha256: tuple[tuple[str, str], ...]


class FixedTemplateFinalCompletenessGate:
    """Reopen the published package and fail closed on incomplete certified slots."""

    def validate(
        self,
        *,
        resolved: ResolvedTemplate,
        output_path: Path,
        generation_result: FixedTemplateGenerationResult,
        populated_slot_ids: tuple[str, ...],
    ) -> FinalCompletenessResult:
        if file_sha256(resolved.source_path) != resolved.descriptor.sha256.upper():
            raise FinalCompletenessError("source template changed before final completeness")
        try:
            with ZipFile(output_path) as package:
                if package.testzip() is not None:
                    raise FinalCompletenessError("published DOCX contains a corrupt member")
                root = etree.fromstring(package.read("word/document.xml"))
        except (BadZipFile, KeyError, OSError, etree.XMLSyntaxError) as error:
            raise FinalCompletenessError("published DOCX cannot be reopened") from error

        structure = TemplateStructuralAnalyzer().analyze(resolved)
        contexts = SlotContextBuilder().build(resolved, structure)
        contexts_by_slot = {item.slot_id: item for item in contexts}
        required = tuple(item.slot_id for item in contexts if item.required)
        populated = tuple(populated_slot_ids)
        missing = sorted(set(required) - set(populated))
        if missing:
            raise FinalCompletenessError(
                f"required certified slots are unpopulated: {missing}"
            )

        values = {
            item.slot_id: item.value
            for item in (
                generation_result.mapped_deterministic_fields
                + generation_result.mapped_llm_slots
            )
        }
        output_text = "\n".join(root.xpath(".//w:t/text()", namespaces=NS))
        verified: list[tuple[str, str]] = []
        for slot_id in populated:
            if slot_id not in values:
                raise FinalCompletenessError(f"published slot lacks a validated value: {slot_id}")
            value = values[slot_id]
            if _PLACEHOLDER.search(value):
                raise FinalCompletenessError(
                    f"published value contains an unresolved placeholder: {slot_id}"
                )
            for paragraph in value.split("\n\n"):
                if paragraph not in output_text:
                    raise FinalCompletenessError(
                        f"validated slot text is absent from final DOCX: {slot_id}"
                    )
            slot = resolved.slot(slot_id)
            relevant_facts = tuple(
                item for item in generation_result.mapped_user_facts
                if item.target_slot_id == slot_id
            )
            context = contexts_by_slot[slot_id]
            plan = EffectiveContentPlanner().plan(
                slot,
                destination_capacity=context.capacity_evidence,
                heading_context=context,
                authoritative_fact_capacity=AuthoritativeFactCapacity.from_facts(
                    relevant_facts
                ),
            )
            words = len(value.split())
            paragraphs = len(value.split("\n\n"))
            if slot.content_mode.value == "narrative" and not (
                plan.minimum_words <= words <= plan.maximum_words
                and plan.minimum_paragraphs <= paragraphs <= plan.maximum_paragraphs
            ):
                raise FinalCompletenessError(
                    f"final narrative violates its certified content plan: {slot_id}"
                )
            if isinstance(slot.locator, InlineTextPlaceholderLocator):
                if not _verify_resolved_inline_placeholder(root, slot.locator, value):
                    raise FinalCompletenessError(
                        f"certified inline placeholder remains unresolved: {slot_id}"
                    )
            if isinstance(slot.locator, AlternateContentMirroredInlineLocator):
                locator = slot.locator
                alternate = root.xpath(locator.alternate_content_xpath, namespaces=NS)
                if len(alternate) != 1:
                    raise FinalCompletenessError(
                        f"certified mirrored inline owner is unresolved: {slot_id}"
                    )
                choice = alternate[0].xpath(locator.choice_target_xpath, namespaces=NS)
                fallback = alternate[0].xpath(locator.fallback_target_xpath, namespaces=NS)
                if (
                    len(choice) != 1
                    or len(fallback) != 1
                    or choice[0].xpath("./w:t/text()", namespaces=NS) != [value]
                    or fallback[0].xpath("./w:t/text()", namespaces=NS) != [value]
                ):
                    raise FinalCompletenessError(
                        f"certified mirrored inline branches disagree: {slot_id}"
                    )
            if isinstance(slot.locator, TextLocator):
                if not _verify_resolved_text_locator(root, slot.locator, value):
                    raise FinalCompletenessError(
                        f"certified cover destination is unresolved: {slot_id}"
                    )
            verified.append((slot_id, sha256(value.encode("utf-8")).hexdigest()))

        if template_identity_value(resolved.descriptor.template_id) == "company_proposal":
            body = root.xpath("./w:body/*", namespaces=NS)
            if len(body) <= 4 or "".join(
                body[4].xpath(".//w:t/text()", namespaces=NS)
            ).strip() != "PROPOSAL":
                raise FinalCompletenessError("static normal-flow PROPOSAL cover text changed")
            broken_fragments = (
                "Bharati Exicom and , aimed",
                "at . Bharati Exicom offers",
                "This collaboration positions not merely",
            )
            compact_output = " ".join(output_text.split())
            if any(fragment in compact_output for fragment in broken_fragments):
                raise FinalCompletenessError(
                    "Executive Summary contains a grammatically broken certified sentence"
                )

        output_headings = {
            "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)).strip()
            for paragraph in root.xpath("./w:body/w:p", namespaces=NS)
            if paragraph.xpath("./w:pPr/w:pStyle", namespaces=NS)
        }
        inline_heading_indices = {
            slot.locator.body_child_index
            for slot in resolved.slot_registry.slots
            if isinstance(slot.locator, InlineTextPlaceholderLocator)
        }
        missing_headings = [
            item.visible_text for item in structure.headings
            if item.body_child_index not in inline_heading_indices
            and item.visible_text not in output_headings
        ]
        if missing_headings:
            raise FinalCompletenessError(
                f"required selected-template headings changed or disappeared: {missing_headings}"
            )
        return FinalCompletenessResult(
            passed=True,
            required_slot_ids=required,
            populated_slot_ids=populated,
            verified_heading_ids=tuple(item.heading_id for item in structure.headings),
            verified_value_sha256=tuple(verified),
        )


__all__ = [
    "FinalCompletenessError",
    "FinalCompletenessResult",
    "FixedTemplateFinalCompletenessGate",
]
