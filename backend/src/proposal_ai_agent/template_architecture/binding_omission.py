"""Contract-driven optional paragraph omission for named-token bindings.

Separation of concerns:
- OPTIONAL_OMITTED / REQUIRED_MISSING are decided by binding contracts
  (fallback_behavior, required) and resolved publish values upstream.
- This module only answers STRUCTURAL_REMOVAL_SAFE and performs the
  mechanical paragraph removal after a blank named-token replace.

No template_id branches.
"""

from __future__ import annotations

from typing import Any

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}

_PROTECTED_LOCALNAMES = frozenset(
    {
        "bookmarkStart",
        "bookmarkEnd",
        "drawing",
        "pict",
        "object",
        "fldSimple",
        "fldChar",
        "instrText",
        "br",
        "cr",
        "hyperlink",
        "sdt",
        "ins",
        "del",
        "commentRangeStart",
        "commentRangeEnd",
        "commentReference",
        "footnoteReference",
        "endnoteReference",
    }
)


def paragraph_visible_text(paragraph: etree._Element) -> str:
    return "".join(paragraph.xpath(".//w:t/text()", namespaces=NS))


def paragraph_structural_removal_safe(paragraph: etree._Element) -> bool:
    """True when deleting this paragraph would not destroy protected OOXML."""

    if paragraph.tag != f"{{{W}}}p":
        return False
    # Section properties live on the final body paragraph — never remove.
    if paragraph.xpath("./w:pPr/w:sectPr | ./w:pPr/w:pageBreakBefore", namespaces=NS):
        return False
    for node in paragraph.iter():
        local = etree.QName(node).localname
        if local in _PROTECTED_LOCALNAMES:
            return False
    # Table cells must retain at least one paragraph.
    cells = paragraph.xpath("ancestor::w:tc[1]", namespaces=NS)
    if cells:
        siblings = cells[0].xpath("./w:p", namespaces=NS)
        if len(siblings) <= 1:
            return False
    parent = paragraph.getparent()
    if parent is None:
        return False
    return True


def omission_allowed_for_blank_binding(binding: Any) -> bool:
    """Semantic gate: only BLANK fallback may request structural omission."""

    locator = getattr(binding, "locator", None) or {}
    if not isinstance(locator, dict):
        return False
    return locator.get("fallback_behavior") == "BLANK"


def maybe_remove_blank_owned_paragraph(
    paragraph: etree._Element,
    *,
    binding: Any,
    quality_findings: list | None,
    controlling_operations: tuple = (),
    protected_owner: bool = False,
    paragraph_path: str | None = None,
) -> bool:
    """Remove a now-empty paragraph owned by an optional BLANK named token.

    Returns True when the paragraph was removed.
    """

    owners = controlling_operations or ((binding, ""),)
    if protected_owner or any(
        not omission_allowed_for_blank_binding(owner) or str(value).strip()
        for owner, value in owners
    ):
        return False
    if paragraph_visible_text(paragraph).strip():
        return False
    slot_id = getattr(binding, "slot_id", None)
    binding_id = getattr(binding, "binding_id", None)
    # Audit only: keep every controlling binding, without storing user text.
    audit = {}
    if quality_findings is not None:
        locator = binding.locator
        target_path = paragraph_path or paragraph.getroottree().getpath(paragraph)
        audit = {
            "structural_target": {
                "package_part": locator["package_part"],
                "paragraph_xpath": target_path,
                "coordinate_space": "SOURCE_XML" if paragraph_path else "PRE_OMISSION_XML",
                "xpath_namespaces": {k: v for k, v in paragraph.nsmap.items() if k and f"{k}:" in target_path},
                "source_template_sha256": locator.get("source_template_sha256"),
                "story": locator.get("story"),
                "textbox_index": locator.get("textbox_index"),
            },
            "controlling_owners": [
                {
                    "slot_id": owner.slot_id,
                    "binding_id": getattr(owner, "binding_id", None),
                    "fallback_behavior": owner.locator.get("fallback_behavior"),
                    "token_id": owner.locator.get("token_id"),
                    "occurrence_index": owner.locator.get("occurrence_index"),
                    "replace_scope": owner.locator.get("replace_scope"),
                    "resolved_value_blank": not str(value).strip(),
                    # Low-level callers do not carry slot/package contracts.
                    "requiredness_authority": {"status": "NOT_PROVIDED"},
                }
                for owner, value in owners
            ],
        }
    if not paragraph_structural_removal_safe(paragraph):
        if quality_findings is not None:
            quality_findings.append(
                {
                    "code": "OPTIONAL_BLANK_SHELL_RETAINED_PROTECTED",
                    "slot_id": slot_id,
                    "binding_id": binding_id,
                    "reason": "structural_removal_unsafe",
                    "omission_reason": "OPTIONAL_OMITTED",
                    "fallback_behavior": "BLANK",
                    "operation": "RETAIN_PARAGRAPH",
                    **audit,
                }
            )
        return False
    parent = paragraph.getparent()
    if parent is None:
        return False
    parent.remove(paragraph)
    if quality_findings is not None:
        quality_findings.append(
            {
                "code": "OPTIONAL_PARAGRAPH_OMITTED",
                "slot_id": slot_id,
                "binding_id": binding_id,
                "omission_reason": "OPTIONAL_OMITTED",
                "fallback_behavior": "BLANK",
                "operation": "REMOVE_PARAGRAPH",
                **audit,
            }
        )
    return True


__all__ = [
    "maybe_remove_blank_owned_paragraph",
    "omission_allowed_for_blank_binding",
    "paragraph_structural_removal_safe",
    "paragraph_visible_text",
]
