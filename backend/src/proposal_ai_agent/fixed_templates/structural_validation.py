"""OPC/OOXML validation for replacement-only fixed-template output."""

from __future__ import annotations

from pathlib import Path
from zipfile import BadZipFile, ZipFile

from lxml import etree

from .binding_contracts import ReplacementOnlyBindingPlan, StructuralValidationResult
from .contracts import ContentMode, EmptyParagraphLocator, SectionBodyParagraphLocator
from .fixed_binding import mutate_document_xml
from .resolver import ResolvedTemplate


_DOCUMENT_PART = "word/document.xml"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_WORD_NS = {"w": _W_NS}


def _canonical(payload: bytes) -> bytes:
    return etree.tostring(etree.fromstring(payload), method="c14n")


def _canonical_nodes(root, xpath: str) -> tuple[bytes, ...]:
    return tuple(
        etree.tostring(node, method="c14n")
        for node in root.xpath(xpath, namespaces=_WORD_NS)
    )


class FixedTemplateStructuralValidator:
    def validate(
        self,
        source: Path,
        output: Path,
        plan: ReplacementOnlyBindingPlan,
        resolved: ResolvedTemplate,
        changed_slot_ids: tuple[str, ...],
    ) -> StructuralValidationResult:
        checks: list[str] = []
        failures: list[str] = []
        try:
            with ZipFile(source) as source_package, ZipFile(output) as output_package:
                if source_package.testzip() is not None or output_package.testzip() is not None:
                    failures.append("source or output ZIP contains a corrupt member")
                source_names = tuple(source_package.namelist())
                output_names = tuple(output_package.namelist())
                if source_names != output_names:
                    failures.append("package part set or order changed")
                else:
                    checks.append("package part set and order unchanged")
                common = set(source_names) & set(output_names)
                for name in sorted(common - {_DOCUMENT_PART}):
                    if source_package.read(name) != output_package.read(name):
                        failures.append(f"protected package part changed: {name}")
                if not any(item.startswith("protected package part changed") for item in failures):
                    checks.append("all non-document package parts byte-identical")
                source_xml = source_package.read(_DOCUMENT_PART)
                output_xml = output_package.read(_DOCUMENT_PART)
        except (BadZipFile, KeyError, OSError) as error:
            return StructuralValidationResult(
                passed=False,
                changed_slot_ids=(),
                checks=tuple(checks),
                failures=(f"output is not a valid DOCX OPC package: {error}",),
            )

        try:
            expected_xml, expected_changed = mutate_document_xml(
                source_xml, plan, resolved
            )
            source_root = etree.fromstring(source_xml)
            output_root = etree.fromstring(output_xml)
            if _canonical(expected_xml) != _canonical(output_xml):
                failures.append("document XML differs outside the exact planned mutations")
            else:
                checks.append("document XML equals independently reconstructed expected output")
            if expected_changed != plan.expected_changed_slot_ids:
                failures.append("expected mutation set differs from binding plan")
            if changed_slot_ids != plan.expected_changed_slot_ids:
                failures.append("binding mutation evidence differs from binding plan")
            if expected_changed == changed_slot_ids == plan.expected_changed_slot_ids:
                checks.append("every planned slot changed exactly once")

            expected_para_delta = sum(
                len(op.value.split("\n\n")) - 1
                for op in plan.operations
                if op.content_mode is ContentMode.NARRATIVE
            )
            count_xpaths = {
                "paragraph": ".//w:p",
                "table": ".//w:tbl",
                "row": ".//w:tr",
                "cell": ".//w:tc",
                "page break": ".//w:br[@w:type='page']",
                "drawing": ".//w:drawing",
                "bookmark": ".//w:bookmarkStart | .//w:bookmarkEnd",
                "content control": ".//w:sdt",
                "field": ".//w:fldSimple | .//w:instrText",
                "hyperlink": ".//w:hyperlink",
            }
            for label, xpath in count_xpaths.items():
                source_count = len(source_root.xpath(xpath, namespaces=_WORD_NS))
                output_count = len(output_root.xpath(xpath, namespaces=_WORD_NS))
                if label == "paragraph":
                    if output_count != source_count + expected_para_delta:
                        failures.append("paragraph count changed unexpectedly")
                else:
                    if source_count != output_count:
                        failures.append(f"{label} count changed")
            if not any(item.endswith("count changed") or item.endswith("changed unexpectedly") for item in failures):
                checks.append("paragraph/table/row/cell/break/protected-object counts unchanged or matching narrative additions")

            if _canonical_nodes(source_root, ".//w:br") != _canonical_nodes(output_root, ".//w:br"):
                failures.append("page/line break nodes changed")
            else:
                checks.append("all existing break nodes preserved byte-semantically")
            if _canonical_nodes(source_root, ".//w:sectPr") != _canonical_nodes(
                output_root, ".//w:sectPr"
            ):
                failures.append("section properties changed")
            else:
                checks.append("section properties unchanged")

            for operation in plan.operations:
                if isinstance(operation.locator, EmptyParagraphLocator):
                    locator = operation.locator
                    body_nodes = output_root.xpath("./w:body/*", namespaces=_WORD_NS)
                    paragraphs = operation.value.split("\n\n")
                    k = len(paragraphs)
                    if k == 1:
                        ordered = [
                            paragraph for index, paragraph in enumerate(body_nodes)
                            if 0 < index < len(body_nodes) - 1
                            and etree.QName(paragraph).localname == "p"
                            and "".join(
                                paragraph.xpath(".//w:t/text()", namespaces=_WORD_NS)
                            ).strip() == operation.value
                            and "".join(
                                body_nodes[index - 1].xpath(
                                    ".//w:t/text()", namespaces=_WORD_NS
                                )
                            ).strip() == locator.preceding_heading
                            and "".join(
                                body_nodes[index + 1].xpath(
                                    ".//w:t/text()", namespaces=_WORD_NS
                                )
                            ).strip() == locator.following_text
                            and paragraph.xpath("./w:r/w:t", namespaces=_WORD_NS)
                            and paragraph.xpath("./w:r/w:br[@w:type='page']", namespaces=_WORD_NS)
                            and paragraph.index(paragraph.xpath("./w:r[w:t]", namespaces=_WORD_NS)[0])
                            < paragraph.index(paragraph.xpath(
                                "./w:r[w:br[@w:type='page']]", namespaces=_WORD_NS
                            )[0])
                        ]
                        if len(ordered) != 1:
                            failures.append(
                                f"slot text does not precede its preserved page break: {operation.slot_id}"
                            )
                    else:
                        matches = []
                        for index in range(1, len(body_nodes) - k):
                            if (
                                "".join(body_nodes[index - 1].xpath(".//w:t/text()", namespaces=_WORD_NS)).strip() == locator.preceding_heading
                                and "".join(body_nodes[index + k].xpath(".//w:t/text()", namespaces=_WORD_NS)).strip() == locator.following_text
                            ):
                                match_paragraphs = body_nodes[index:index + k]
                                if all(etree.QName(p).localname == "p" for p in match_paragraphs):
                                    texts = tuple(
                                        "".join(p.xpath(".//w:t/text()", namespaces=_WORD_NS)).strip()
                                        for p in match_paragraphs
                                    )
                                    last_p = match_paragraphs[-1]
                                    has_break = bool(last_p.xpath("./w:r/w:br[@w:type='page']", namespaces=_WORD_NS))
                                    has_text = bool(last_p.xpath("./w:r/w:t", namespaces=_WORD_NS))
                                    break_after_text = (
                                        has_break and has_text
                                        and last_p.index(last_p.xpath("./w:r[w:t]", namespaces=_WORD_NS)[0])
                                        < last_p.index(last_p.xpath("./w:r[w:br[@w:type='page']]", namespaces=_WORD_NS)[0])
                                    )
                                    if texts == tuple(paragraphs) and break_after_text:
                                        matches.append(match_paragraphs)
                        if len(matches) != 1:
                            failures.append(
                                f"narrative slot text does not precede its preserved page break: {operation.slot_id}"
                            )
                elif isinstance(operation.locator, SectionBodyParagraphLocator):
                    locator = operation.locator
                    body_nodes = output_root.xpath("./w:body/*", namespaces=_WORD_NS)
                    expected = tuple(operation.value.split("\n\n"))
                    matches = []
                    for index, node in enumerate(body_nodes):
                        if "".join(
                            node.xpath(".//w:t/text()", namespaces=_WORD_NS)
                        ).strip() != locator.preceding_heading:
                            continue
                        boundary_index = index + len(expected) + 1
                        if boundary_index >= len(body_nodes):
                            continue
                        candidate = body_nodes[index + 1:boundary_index]
                        boundary = body_nodes[boundary_index]
                        actual = tuple(
                            "".join(item.xpath(".//w:t/text()", namespaces=_WORD_NS)).strip()
                            for item in candidate
                        )
                        if (
                            actual == expected
                            and "".join(
                                boundary.xpath(".//w:t/text()", namespaces=_WORD_NS)
                            ).strip() == locator.following_boundary_text
                        ):
                            matches.append(candidate)
                    if len(matches) != 1:
                        failures.append(
                            f"section-body narrative is outside its certified bounds: {operation.slot_id}"
                        )
            if not any(
                "does not precede" in item or "outside its certified bounds" in item
                for item in failures
            ):
                checks.append("narrative slot text remains inside certified section boundaries")
        except (etree.XMLSyntaxError, ValueError, IndexError) as error:
            failures.append(f"document structural validation failed: {error}")

        return StructuralValidationResult(
            passed=not failures,
            changed_slot_ids=(changed_slot_ids if not failures else ()),
            checks=tuple(checks),
            failures=tuple(failures),
        )


__all__ = ["FixedTemplateStructuralValidator"]
