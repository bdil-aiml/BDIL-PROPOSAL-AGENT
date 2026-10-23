"""Named mustache/bracket token scan and OOXML replacement primitives.

Used by the production binder. Not a second publisher or Word editor.
Exact token matching only — never substring matching of token ids.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Literal, Sequence
from zipfile import ZipFile

from lxml import etree


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}


class NamedTokenError(RuntimeError):
    pass


StoryKind = Literal["BODY", "HEADER", "FOOTER", "TEXTBOX"]
TokenSyntax = Literal["MUSTACHE", "BRACKET"]
ReplaceScope = Literal["ONE", "CERTIFIED_GROUP"]

# Physical identifiers are not Python/semantic identifiers. Numeric outline
# prefixes are valid, but a number/citation alone is not a destination.
MUSTACHE_ANY = re.compile(r"\{\{\s*((?=[A-Za-z0-9_]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9_]*)\s*\}\}")
CERTIFIED_DESCRIPTIVE_BRACKETS = (
    "UDYAM_REGISTRATION_NUMBER, IF APPLICABLE",
    "SECURITY_CLASSIFICATION — e.g., Restricted / Company Confidential",
)
BRACKET_ANY = re.compile(
    r"\[(" + "|".join(re.escape(x) for x in CERTIFIED_DESCRIPTIVE_BRACKETS)
    + r"|[A-Z][A-Z0-9_]+)\]"
)
PACKAGE_PART = re.compile(r"^word/(document|header[0-9]+|footer[0-9]+)\.xml$")


@dataclass(frozen=True)
class TokenMatch:
    token_id: str
    syntax: TokenSyntax
    story: StoryKind
    package_part: str
    occurrence_index: int
    occurrence_count: int
    textbox_index: int | None
    start: int
    end: int
    preceding_visible_text: str
    following_visible_text: str
    visible_token: str
    in_table: bool = False
    in_repeating_section: bool = False
    in_locked_control: bool = False


def is_allowed_package_part(part: str) -> bool:
    return bool(PACKAGE_PART.fullmatch(part))


def mustache_pattern(token_id: str) -> re.Pattern[str]:
    return re.compile(r"\{\{\s*" + re.escape(token_id) + r"\s*\}\}")


def bracket_pattern(token_id: str) -> re.Pattern[str]:
    return re.compile(r"\[" + re.escape(token_id) + r"\]")


def _story_root(root: etree._Element, story: StoryKind, textbox_index: int | None) -> etree._Element:
    if story == "TEXTBOX":
        boxes = root.xpath(".//w:txbxContent", namespaces=NS)
        if textbox_index is None or textbox_index < 0 or textbox_index >= len(boxes):
            raise NamedTokenError("named token textbox is absent")
        return boxes[textbox_index]
    if story == "BODY":
        body = root.find(f"{{{W}}}body")
        if body is None:
            raise NamedTokenError("named token body is absent")
        return body
    return root


def story_text_nodes(
    root: etree._Element,
    *,
    story: StoryKind,
    textbox_index: int | None,
) -> list[etree._Element]:
    story_root = _story_root(root, story, textbox_index)
    nodes: list[etree._Element] = []
    for node in story_root.xpath(".//w:t", namespaces=NS):
        if story != "TEXTBOX" and node.xpath("ancestor::w:txbxContent", namespaces=NS):
            continue
        nodes.append(node)
    return nodes


def concatenated_text(nodes: list[etree._Element]) -> str:
    return "".join(node.text or "" for node in nodes)


def malformed_mustache_texts(visible: str) -> tuple[str, ...]:
    """Brace pairs that look like tokens but are not supported mustache ids."""
    found: list[str] = []
    for match in re.finditer(r"\{\{[^{}]*\}\}", visible):
        raw = match.group(0)
        if MUSTACHE_ANY.fullmatch(raw) is None:
            found.append(raw)
    return tuple(found)


def _token_context_flags(node: etree._Element) -> tuple[bool, bool, bool]:
    in_table = bool(node.xpath("ancestor::w:tbl", namespaces=NS))
    locked = False
    repeating = False
    for control in node.xpath("ancestor::w:sdt", namespaces=NS):
        properties = control.find(f"{{{W}}}sdtPr")
        if properties is None:
            continue
        names = {item.tag.rsplit("}", 1)[-1] for item in properties}
        if "repeatingSection" in names:
            repeating = True
        lock = properties.find(f"{{{W}}}lock")
        if lock is not None and lock.get(f"{{{W}}}val") in {
            "contentLocked",
            "sdtContentLocked",
            "sdtLocked",
        }:
            locked = True
    return in_table, repeating, locked


def _flags_at(nodes: list[etree._Element], start: int) -> tuple[bool, bool, bool]:
    for node, node_start, node_end in _offset_map(nodes):
        if node_start <= start < node_end:
            return _token_context_flags(node)
    return False, False, False


def _offset_map(nodes: list[etree._Element]) -> list[tuple[etree._Element, int, int]]:
    spans: list[tuple[etree._Element, int, int]] = []
    cursor = 0
    for node in nodes:
        text = node.text or ""
        spans.append((node, cursor, cursor + len(text)))
        cursor += len(text)
    return spans


def find_token_matches(
    root: etree._Element,
    *,
    package_part: str,
    token_id: str,
    syntax: TokenSyntax,
    story: StoryKind,
    textbox_index: int | None,
) -> tuple[TokenMatch, ...]:
    nodes = story_text_nodes(root, story=story, textbox_index=textbox_index)
    visible = concatenated_text(nodes)
    pattern = mustache_pattern(token_id) if syntax == "MUSTACHE" else bracket_pattern(token_id)
    found = tuple(pattern.finditer(visible))
    matches: list[TokenMatch] = []
    for index, item in enumerate(found):
        start, end = item.span()
        in_table, repeating, locked = _flags_at(nodes, start)
        matches.append(
            TokenMatch(
                token_id=token_id,
                syntax=syntax,
                story=story,
                package_part=package_part,
                occurrence_index=index,
                occurrence_count=len(found),
                textbox_index=textbox_index,
                start=start,
                end=end,
                preceding_visible_text=visible[max(0, start - 80):start],
                following_visible_text=visible[end:end + 80],
                visible_token=visible[start:end],
                in_table=in_table,
                in_repeating_section=repeating,
                in_locked_control=locked,
            )
        )
    return tuple(matches)


def scan_part_tokens(package_part: str, xml: bytes) -> tuple[TokenMatch, ...]:
    root = etree.fromstring(xml)
    discovered: list[TokenMatch] = []
    stories: list[tuple[StoryKind, int | None]] = []
    if package_part == "word/document.xml":
        stories.append(("BODY", None))
    elif "header" in package_part:
        stories.append(("HEADER", None))
    elif "footer" in package_part:
        stories.append(("FOOTER", None))
    boxes = root.xpath(".//w:txbxContent", namespaces=NS)
    for index in range(len(boxes)):
        stories.append(("TEXTBOX", index))
    for story, box_index in stories:
        nodes = story_text_nodes(root, story=story, textbox_index=box_index)
        visible = concatenated_text(nodes)
        for syntax, pattern in (("MUSTACHE", MUSTACHE_ANY), ("BRACKET", BRACKET_ANY)):
            hits = tuple(pattern.finditer(visible))
            by_token: dict[str, list[re.Match[str]]] = defaultdict(list)
            for item in hits:
                by_token[item.group(1)].append(item)
            for token_id, token_hits in by_token.items():
                for occurrence, item in enumerate(token_hits):
                    in_table, repeating, locked = _flags_at(nodes, item.start())
                    discovered.append(
                        TokenMatch(
                            token_id=token_id,
                            syntax=syntax,  # type: ignore[arg-type]
                            story=story,
                            package_part=package_part,
                            occurrence_index=occurrence,
                            occurrence_count=len(token_hits),
                            textbox_index=box_index,
                            start=item.start(),
                            end=item.end(),
                            preceding_visible_text=visible[max(0, item.start() - 80):item.start()],
                            following_visible_text=visible[item.end():item.end() + 80],
                            visible_token=visible[item.start():item.end()],
                            in_table=in_table,
                            in_repeating_section=repeating,
                            in_locked_control=locked,
                        )
                    )
    return tuple(discovered)


def scan_docx_tokens(path: Path) -> tuple[TokenMatch, ...]:
    """Scan every allowed Word XML part. Does not mutate the package."""
    discovered: list[TokenMatch] = []
    with ZipFile(path) as package:
        for name in package.namelist():
            if is_allowed_package_part(name):
                discovered.extend(scan_part_tokens(name, package.read(name)))
    return tuple(discovered)


def scan_docx_token_diagnostics(path: Path) -> tuple[tuple[str, str, str], ...]:
    """Return (package part, exception type, message) for token defects.

    Supported tokens stay in scan_docx_tokens. Malformed braces and tokens
    inside a locked content control are diagnostics, not silent omissions.
    """
    findings: list[tuple[str, str, str]] = []
    with ZipFile(path) as package:
        for name in package.namelist():
            if not is_allowed_package_part(name):
                continue
            root = etree.fromstring(package.read(name))
            visible = "".join(node.text or "" for node in root.xpath(".//w:t", namespaces=NS))
            for raw in malformed_mustache_texts(visible):
                findings.append((
                    name,
                    "MALFORMED_NAMED_TOKEN",
                    f"Malformed token {raw!r} is not a supported named token",
                ))
    for match in scan_docx_tokens(path):
        if match.in_locked_control:
            findings.append((
                match.package_part,
                "PROTECTED_CONTENT_TOKEN",
                f"Locked content control contains token {match.visible_token!r}",
            ))
    return tuple(findings)


def replace_span_with_value(nodes: list[etree._Element], start: int, end: int, value: str) -> None:
    spans = _offset_map(nodes)
    touched: list[etree._Element] = []
    first: etree._Element | None = None
    first_prefix = ""
    last_suffix = ""
    for node, node_start, node_end in spans:
        if node_end <= start or node_start >= end:
            continue
        text = node.text or ""
        local_start = max(0, start - node_start)
        local_end = min(len(text), end - node_start)
        if first is None:
            first = node
            first_prefix = text[:local_start]
        last_suffix = text[local_end:]
        touched.append(node)
    if first is None:
        raise NamedTokenError("named token span did not resolve to text nodes")
    first.text = first_prefix + value + (last_suffix if first is touched[-1] else "")
    if first.get("{http://www.w3.org/XML/1998/namespace}space") is None and (
        first.text.startswith(" ") or first.text.endswith(" ")
    ):
        first.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    for node in touched[1:]:
        if node is touched[-1]:
            node.text = last_suffix
        else:
            node.text = ""


def apply_named_token(
    root: etree._Element,
    *,
    package_part: str,
    token_id: str,
    syntax: TokenSyntax,
    story: StoryKind,
    textbox_index: int | None,
    occurrence_index: int,
    occurrence_count: int,
    preceding_visible_text: str,
    following_visible_text: str,
    replace_scope: ReplaceScope,
    value: str,
    slot_id: str,
) -> int:
    matches = find_token_matches(
        root,
        package_part=package_part,
        token_id=token_id,
        syntax=syntax,
        story=story,
        textbox_index=textbox_index,
    )
    if not matches or matches[0].occurrence_count != occurrence_count:
        raise NamedTokenError(f"named token count mismatch: {slot_id}")
    selected: tuple[TokenMatch, ...]
    if replace_scope == "CERTIFIED_GROUP":
        selected = matches
    else:
        if occurrence_index >= len(matches):
            raise NamedTokenError(f"named token occurrence is absent: {slot_id}")
        item = matches[occurrence_index]
        if (
            item.preceding_visible_text != preceding_visible_text
            or item.following_visible_text != following_visible_text
        ):
            raise NamedTokenError(f"named token context changed: {slot_id}")
        selected = (item,)
    nodes = story_text_nodes(root, story=story, textbox_index=textbox_index)
    # Apply from the end so earlier offsets stay valid.
    replaced = 0
    for item in reversed(selected):
        current = concatenated_text(nodes)
        pattern = mustache_pattern(token_id) if syntax == "MUSTACHE" else bracket_pattern(token_id)
        found = tuple(pattern.finditer(current))
        if item.occurrence_index >= len(found):
            raise NamedTokenError(f"named token disappeared during replace: {slot_id}")
        span = found[item.occurrence_index]
        replace_span_with_value(nodes, span.start(), span.end(), value)
        replaced += 1
    remaining = find_token_matches(
        root,
        package_part=package_part,
        token_id=token_id,
        syntax=syntax,
        story=story,
        textbox_index=textbox_index,
    )
    if replace_scope == "CERTIFIED_GROUP" and remaining:
        raise NamedTokenError(f"named token group was not fully replaced: {slot_id}")
    if replace_scope == "ONE":
        expected_left = occurrence_count - 1
        if len(remaining) != expected_left:
            raise NamedTokenError(f"named token uniqueness failed after replace: {slot_id}")
    return replaced


def apply_named_token_batch(root: etree._Element, operations: Sequence[tuple[Any, str]], *, quality_findings: list | None = None, protected_paragraphs: Sequence = (), paragraph_paths: dict | None = None) -> None:
    """Verify all named-token locators against the original story, then replace from the end.

    Sequential ONE replacements in the same story change neighboring visible text, so
    context must be certified before any mutation.
    """
    if paragraph_paths is None and quality_findings is not None:
        paragraph_paths = {p: root.getroottree().getpath(p) for p in root.iter(f"{{{W}}}p")}
    grouped: dict[tuple[StoryKind, int | None], list[tuple[Any, str]]] = defaultdict(list)
    for binding, value in operations:
        locator = binding.locator
        grouped[(locator["story"], locator["textbox_index"])].append((binding, value))
    for (story, box_index), items in grouped.items():
        _apply_named_token_story(root, story, box_index, items, quality_findings=quality_findings, protected_paragraphs=protected_paragraphs, paragraph_paths=paragraph_paths)


def _apply_named_token_story(
    root: etree._Element,
    story: StoryKind,
    box_index: int | None,
    operations: Sequence[tuple[Any, str]],
    *, quality_findings: list | None = None,
    protected_paragraphs: Sequence = (),
    paragraph_paths: dict | None = None,
) -> None:
    spans: list[tuple[int, int, str, Any]] = []
    for binding, value in operations:
        locator = binding.locator
        matches = find_token_matches(
            root,
            package_part=locator["package_part"],
            token_id=locator["token_id"],
            syntax=locator["token_syntax"],
            story=story,
            textbox_index=box_index,
        )
        if not matches or matches[0].occurrence_count != locator["occurrence_count"]:
            raise NamedTokenError(f"named token count mismatch: {binding.slot_id}")
        if locator["replace_scope"] == "CERTIFIED_GROUP":
            selected = matches
        else:
            if locator["occurrence_index"] >= len(matches):
                raise NamedTokenError(f"named token occurrence is absent: {binding.slot_id}")
            item = matches[locator["occurrence_index"]]
            if (
                item.preceding_visible_text != locator["preceding_visible_text"]
                or item.following_visible_text != locator["following_visible_text"]
            ):
                raise NamedTokenError(f"named token context changed: {binding.slot_id}")
            selected = (item,)
        for item in selected:
            spans.append((item.start, item.end, value, binding))
    ordered = sorted(spans, key=lambda item: (item[0], item[1]))
    for index, current in enumerate(ordered[1:], start=1):
        previous = ordered[index - 1]
        if current[0] < previous[1]:
            raise NamedTokenError(f"named token spans overlap: {previous[3].slot_id} {current[3].slot_id}")
    nodes = story_text_nodes(root, story=story, textbox_index=box_index)
    polish_targets = []
    paragraph_owners: dict[etree._Element, list[tuple[Any, str]]] = defaultdict(list)
    offset_map = _offset_map(nodes)
    # Resolve every controlling binding against the certified source before mutation.
    # Keep binding identity, including multiple bindings for one logical slot.
    for start, end, value, binding in ordered:
        paragraphs = []
        for node, node_start, node_end in offset_map:
            if node_end <= start or node_start >= end:
                continue
            parents = node.xpath("ancestor::w:p[1]", namespaces=NS)
            if parents and parents[0] not in paragraphs:
                paragraphs.append(parents[0])
        for paragraph in paragraphs:
            paragraph_owners[paragraph].append((binding, value))
        policy = binding.locator.get("polish_v1")
        if policy is not None:
            if len(paragraphs) != 1:
                raise NamedTokenError("polish requires a token inside one certified paragraph")
            polish_targets.append((paragraphs[0], policy))
    for start, end, value, _slot_id in reversed(ordered):
        replace_span_with_value(nodes, start, end, value)
    if polish_targets:
        from .document_polish import polish_paragraph, paragraph_quality
        for paragraph, policy in polish_targets:
            cells = paragraph.xpath('ancestor::w:tc[1]', namespaces=NS)
            if quality_findings is not None:
                quality_findings.extend({'code': code, 'stage': 'before_polish', 'advisory': True} for code in paragraph_quality(paragraph, policy))
            polish_paragraph(paragraph, policy, cell=cells[0] if cells else None)
    from .binding_omission import maybe_remove_blank_owned_paragraph

    for paragraph, owners in paragraph_owners.items():
        if paragraph.getparent() is None or not any(not str(value).strip() for _, value in owners):
            continue
        maybe_remove_blank_owned_paragraph(
            paragraph,
            binding=owners[0][0],
            controlling_operations=tuple(owners),
            protected_owner=paragraph in protected_paragraphs,
            quality_findings=quality_findings,
            paragraph_path=(paragraph_paths or {}).get(paragraph),
        )



__all__ = [
    "NamedTokenError",
    "PACKAGE_PART",
    "TokenMatch",
    "apply_named_token",
    "apply_named_token_batch",
    "find_token_matches",
    "is_allowed_package_part",
    "scan_docx_tokens",
    "scan_part_tokens",
    "story_text_nodes",
]
