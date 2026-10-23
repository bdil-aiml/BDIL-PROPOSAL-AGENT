"""Regressions for optional named-token paragraph omission (Milestone 1).

These tests must FAIL on baseline publisher behavior that leaves empty
numbered shells when optional BLANK bindings clear a token-only paragraph.
"""

from __future__ import annotations

from types import SimpleNamespace

from lxml import etree
import pytest

from proposal_ai_agent.template_architecture.named_token import (
    NS,
    W,
    apply_named_token_batch,
    find_token_matches,
)


def _doc(*paragraph_xml: str) -> etree._Element:
    body = "".join(paragraph_xml)
    return etree.fromstring(
        f'<w:document xmlns:w="{W}"><w:body>{body}<w:sectPr/></w:body></w:document>'
    )


def _numbered_token_para(token: str) -> str:
    return (
        "<w:p>"
        "<w:pPr><w:numPr><w:ilvl w:val=\"0\"/><w:numId w:val=\"1\"/></w:numPr></w:pPr>"
        f"<w:r><w:t>{{{{ {token} }}}}</w:t></w:r>"
        "</w:p>"
    )


def _plain_token_para(token: str, prefix: str = "", suffix: str = "") -> str:
    return (
        "<w:p>"
        f"<w:r><w:t>{prefix}{{{{ {token} }}}}{suffix}</w:t></w:r>"
        "</w:p>"
    )


def _binding(
    *,
    slot_id: str,
    token_id: str,
    match,
    fallback_behavior: str,
    binding_id: str | None = None,
):
    return SimpleNamespace(
        slot_id=slot_id,
        binding_id=binding_id or f"binding_{slot_id}",
        locator_type="NAMED_TOKEN",
        package_part="word/document.xml",
        locator={
            "package_part": "word/document.xml",
            "token_id": token_id,
            "token_syntax": "MUSTACHE",
            "story": "BODY",
            "textbox_index": None,
            "occurrence_index": match.occurrence_index,
            "occurrence_count": match.occurrence_count,
            "preceding_visible_text": match.preceding_visible_text,
            "following_visible_text": match.following_visible_text,
            "replace_scope": "ONE",
            "fallback_behavior": fallback_behavior,
        },
    )


def _visible_paragraph_texts(root: etree._Element) -> list[str]:
    texts = []
    for p in root.xpath(".//w:p", namespaces=NS):
        text = "".join(p.xpath(".//w:t/text()", namespaces=NS))
        texts.append(text)
    return texts


def _empty_numbered_count(root: etree._Element) -> int:
    count = 0
    for p in root.xpath(".//w:p", namespaces=NS):
        if not p.xpath("./w:pPr/w:numPr", namespaces=NS):
            continue
        text = "".join(p.xpath(".//w:t/text()", namespaces=NS)).strip()
        if not text:
            count += 1
    return count


def test_case_a_optional_omitted_safe_removes_numbered_paragraph() -> None:
    """CASE A — optional BLANK, token-only numbered paragraph → omit paragraph."""
    root = _doc(_numbered_token_para("scope_2"), _plain_token_para("scope_1", prefix="Kept "))
    matches = find_token_matches(
        root,
        package_part="word/document.xml",
        token_id="scope_2",
        syntax="MUSTACHE",
        story="BODY",
        textbox_index=None,
    )
    assert len(matches) == 1
    binding = _binding(
        slot_id="scope_2",
        token_id="scope_2",
        match=matches[0],
        fallback_behavior="BLANK",
    )
    findings: list[dict] = []
    apply_named_token_batch(root, ((binding, ""),), quality_findings=findings)
    assert _empty_numbered_count(root) == 0
    texts = _visible_paragraph_texts(root)
    assert not any("scope_2" in t for t in texts)
    assert any("Kept" in t and "scope_1" in t for t in texts)
    assert any(f.get("code") == "OPTIONAL_PARAGRAPH_OMITTED" for f in findings)


def test_case_b_required_blank_without_blank_fallback_is_not_silently_removed() -> None:
    """CASE B — required FAIL fallback empty value must not delete paragraph via omission.

    Publisher rejects empty non-BLANK earlier; named-token layer must not treat
    FAIL-fallback empties as removable omissions if somehow invoked.
    """
    root = _doc(_numbered_token_para("scope_1"))
    matches = find_token_matches(
        root,
        package_part="word/document.xml",
        token_id="scope_1",
        syntax="MUSTACHE",
        story="BODY",
        textbox_index=None,
    )
    binding = _binding(
        slot_id="scope_1",
        token_id="scope_1",
        match=matches[0],
        fallback_behavior="FAIL",
    )
    findings: list[dict] = []
    apply_named_token_batch(root, ((binding, ""),), quality_findings=findings)
    # Token cleared mechanically, but paragraph must remain (not treated as optional omit).
    assert len(root.xpath(".//w:p", namespaces=NS)) >= 1
    assert not any(f.get("code") == "OPTIONAL_PARAGRAPH_OMITTED" for f in findings)


def test_case_c_mixed_static_text_does_not_delete_paragraph() -> None:
    """CASE C — optional blank shares paragraph with static text → keep paragraph."""
    root = _doc(_plain_token_para("note_2", prefix="Leading static ", suffix=""))
    # Make it numbered for shell-risk realism
    p = root.xpath(".//w:p", namespaces=NS)[0]
    p_pr = etree.Element(f"{{{W}}}pPr")
    num_pr = etree.SubElement(p_pr, f"{{{W}}}numPr")
    etree.SubElement(num_pr, f"{{{W}}}ilvl").set(f"{{{W}}}val", "0")
    etree.SubElement(num_pr, f"{{{W}}}numId").set(f"{{{W}}}val", "1")
    p.insert(0, p_pr)
    matches = find_token_matches(
        root,
        package_part="word/document.xml",
        token_id="note_2",
        syntax="MUSTACHE",
        story="BODY",
        textbox_index=None,
    )
    binding = _binding(
        slot_id="note_2",
        token_id="note_2",
        match=matches[0],
        fallback_behavior="BLANK",
    )
    apply_named_token_batch(root, ((binding, ""),), quality_findings=[])
    texts = [t for t in _visible_paragraph_texts(root) if t.strip()]
    assert any("Leading static" in t for t in texts)
    assert _empty_numbered_count(root) == 0  # not empty — static remains


def test_case_d_protected_bookmark_blocks_paragraph_deletion() -> None:
    """CASE D — optional blank with bookmark in paragraph → no blind deletion."""
    root = _doc(
        "<w:p>"
        "<w:pPr><w:numPr><w:ilvl w:val=\"0\"/><w:numId w:val=\"1\"/></w:numPr></w:pPr>"
        '<w:bookmarkStart w:id="1" w:name="bm_scope"/>'
        "<w:r><w:t>{{ scope_2 }}</w:t></w:r>"
        '<w:bookmarkEnd w:id="1"/>'
        "</w:p>"
    )
    matches = find_token_matches(
        root,
        package_part="word/document.xml",
        token_id="scope_2",
        syntax="MUSTACHE",
        story="BODY",
        textbox_index=None,
    )
    binding = _binding(
        slot_id="scope_2",
        token_id="scope_2",
        match=matches[0],
        fallback_behavior="BLANK",
    )
    findings: list[dict] = []
    apply_named_token_batch(root, ((binding, ""),), quality_findings=findings)
    assert len(root.xpath(".//w:p", namespaces=NS)) >= 1
    assert not any(f.get("code") == "OPTIONAL_PARAGRAPH_OMITTED" for f in findings)
    assert any(f.get("code") == "OPTIONAL_BLANK_SHELL_RETAINED_PROTECTED" for f in findings)


def test_case_e_cross_template_token_shapes_omit_when_safe() -> None:
    """CASE E — representative optional token ids from multiple families."""
    # technical-like + shipping-like optional capacity tokens
    root = _doc(
        _numbered_token_para("1_1_what_quantum_radar_means_technically_3"),
        _numbered_token_para("maritime_amrit_kaal_vision_2047_2"),
        _plain_token_para("executive_summary_1", prefix="Summary "),
    )
    findings: list[dict] = []
    ops = []
    for token, slot in (
        ("1_1_what_quantum_radar_means_technically_3", "token_1_1_what_quantum_radar_means_technically_3"),
        ("maritime_amrit_kaal_vision_2047_2", "maritime_amrit_kaal_vision_2047_2"),
    ):
        matches = find_token_matches(
            root,
            package_part="word/document.xml",
            token_id=token,
            syntax="MUSTACHE",
            story="BODY",
            textbox_index=None,
        )
        ops.append(
            (
                _binding(
                    slot_id=slot,
                    token_id=token,
                    match=matches[0],
                    fallback_behavior="BLANK",
                ),
                "",
            )
        )
    apply_named_token_batch(root, tuple(ops), quality_findings=findings)
    assert _empty_numbered_count(root) == 0
    assert sum(1 for f in findings if f.get("code") == "OPTIONAL_PARAGRAPH_OMITTED") == 2
