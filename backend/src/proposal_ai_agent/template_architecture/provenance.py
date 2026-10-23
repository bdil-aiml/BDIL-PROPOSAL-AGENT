"""Generic content/control-plane provenance classification.

Applies to every template (current and future) via structural detection over
runtime-supplied identifiers, never per-template hardcoded strings.

Three source types drive every downstream trust decision:

- ``FACT_CONTENT``: a real semantic proposition about the project, verified
  against ``ProjectFacts``.
- ``STYLE_CONTENT``: approved prose body text used for writing-style guidance
  only (never factual evidence).
- ``CONTROL_METADATA``: routing/orchestration identifiers the application
  uses to address destinations, facts, blocks, or RAG records — slot IDs,
  fact selector paths, binding IDs, block IDs, occurrence/physical-copy
  indexes, RAG section/chunk/document IDs, planner metadata. These exist to
  let the system find things; they carry no proposition about the project
  and must never become prose, evidence, style text, or a coverage
  requirement on their own.

Nothing here is aware of ``project_pru`` or any other specific template. All
detection is built from identifiers the caller supplies from the live
runtime (the current package's slot/binding/block IDs, RAG section IDs,
etc.), so a brand-new template gets exactly the same protection for free.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from functools import cached_property
from typing import Iterable, Mapping


class SourceType(str, Enum):
    FACT_CONTENT = "FACT_CONTENT"
    STYLE_CONTENT = "STYLE_CONTENT"
    CONTROL_METADATA = "CONTROL_METADATA"


# Universal English function/filler words that never carry a semantic
# proposition on their own. Template/domain-neutral by construction — this is
# not a per-template or per-project word list.
_FILLER_WORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "for", "of", "to", "in", "on", "at", "and", "or", "as", "by", "with",
    "value", "values", "demo", "sample", "example", "placeholder", "internal",
    "planned", "proposed", "estimated", "draft", "field", "entry", "item",
    "row", "column", "cell", "tbd", "tba", "xxxx", "n", "na", "none", "null",
    "unset", "unknown", "pending", "todo", "note", "notes", "data",
})

_TOKEN_SPLIT = re.compile(r"[^0-9a-zA-Z]+")
_TRAILING_ORDINAL = re.compile(r"\s+\d+$")
_EXPLICIT_PLACEHOLDER_SENTINELS = frozenset({
    "tbd", "tba", "todo", "xxxx", "xxx", "unset", "unknown", "null",
})


def _words(text: str) -> tuple[str, ...]:
    return tuple(w for w in _TOKEN_SPLIT.split(text.casefold()) if w)


def _identifier_variants(identifier: str) -> frozenset[str]:
    """Normalize one raw identifier into the textual forms it could surface as.

    Covers verbatim (``duration_month_1_4_week_1_16_1``), space-joined
    (``duration month 1 4 week 1 16 1``), and dot-segment projections
    (``milestone_plan.duration_month_1_4_week_1_16_1`` -> both segments), so
    detection is not defeated by the routing/display projections every
    template already applies (title-casing, underscore-to-space, etc).
    """
    raw = (identifier or "").strip()
    if not raw:
        return frozenset()
    variants = {raw.casefold()} if _looks_identifier_shaped(raw) else set()
    for segment in raw.split("."):
        segment = segment.strip()
        if not segment or not _looks_identifier_shaped(segment):
            # A lone dotted segment that is itself an ordinary dictionary
            # word ("planned", "status", "item") is schema vocabulary, not a
            # routing identifier — including it would flag any prose that
            # happens to use that common word. Only compound/indexed
            # segments (containing "_", "-", or a digit) are control
            # metadata on their own.
            continue
        variants.add(segment.casefold())
        spaced = segment.replace("_", " ").replace("-", " ").strip()
        if spaced:
            variants.add(spaced.casefold())
    return frozenset(v for v in variants if v)


def _looks_identifier_shaped(token: str) -> bool:
    """A routing identifier is compound and/or indexed, never a bare word.

    True for ``duration_month_1_4``, ``t19_endurance``, ``occ1`` (contains an
    underscore or a digit); false for an ordinary single dictionary word like
    ``planned`` or ``status`` that merely happens to be one dotted-path
    segment.
    """
    # A bare numeric path index is routing syntax only in the context of its
    # complete selector. Registering the isolated segment ("0", "1", ...)
    # makes legitimate atomic scalar values collide with control metadata.
    if token.isdecimal():
        return False
    return "_" in token or "-" in token or any(ch.isdigit() for ch in token)


@dataclass(frozen=True)
class ControlMetadataRegistry:
    """Runtime-derived set of CONTROL_METADATA identifiers for one call.

    Build one of these from whatever the current template/runtime actually
    knows about (slot IDs, fact paths, binding/block IDs, RAG section IDs,
    physical-copy/occurrence indexes) — never from a fixed template-specific
    list. A future template gets full coverage automatically as long as its
    package/plan supplies the same generic identifier shapes.
    """

    tokens: frozenset[str] = field(default_factory=frozenset)
    machine_tokens: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def build(
        cls,
        *,
        slot_ids: Iterable[str] = (),
        fact_paths: Iterable[str] = (),
        binding_ids: Iterable[str] = (),
        block_ids: Iterable[str] = (),
        section_ids: Iterable[str] = (),
        extra_ids: Iterable[str] = (),
    ) -> "ControlMetadataRegistry":
        tokens: set[str] = set()
        machine_tokens: set[str] = set()
        for identifier in (
            *slot_ids, *fact_paths, *binding_ids,
            *block_ids, *section_ids, *extra_ids,
        ):
            tokens |= _identifier_variants(identifier)
            raw = (identifier or "").strip().casefold()
            if raw and _looks_identifier_shaped(raw):
                machine_tokens.add(raw)
        return cls(
            tokens=frozenset(tokens), machine_tokens=frozenset(machine_tokens)
        )

    def __or__(self, other: "ControlMetadataRegistry") -> "ControlMetadataRegistry":
        return ControlMetadataRegistry(
            tokens=self.tokens | other.tokens,
            machine_tokens=self.machine_tokens | other.machine_tokens,
        )

    @cached_property
    def _pattern(self) -> re.Pattern[str] | None:
        """One compiled alternation over all tokens, built once per registry.

        A package the size of project_pru compiles thousands of tokens; a
        fresh ``re.search`` per token per fact value is quadratic and far too
        slow for a gate that runs over every required fact. Longer tokens are
        tried first so containment checks still prefer the most specific
        identifier.
        """
        # Humanized aliases can be real domain concepts when embedded in a
        # proposition (for example "obstacle detection is provided"). Keep
        # them for exact-value detection, but strip only machine-shaped forms
        # from surrounding prose.
        usable = sorted(
            (t for t in self.machine_tokens if len(t) >= 3),
            key=len,
            reverse=True,
        )
        if not usable:
            return None
        return re.compile(
            r"(?<!\w)(?:" + "|".join(re.escape(t) for t in usable) + r")(?!\w)",
            re.IGNORECASE,
        )

    def contains_token(self, text: str) -> bool:
        """True if any known control-metadata token appears in ``text``."""
        pattern = self._pattern
        return pattern is not None and pattern.search(text) is not None

    def strip_tokens(self, text: str) -> str:
        """Remove every known control-metadata token occurrence from ``text``."""
        pattern = self._pattern
        return text if pattern is None else pattern.sub(" ", text)


def classify_value(
    value: str,
    registry: ControlMetadataRegistry,
    *,
    min_meaningful_words: int = 3,
) -> SourceType:
    """Classify a candidate fact/style value's dominant source type.

    A value is CONTROL_METADATA when, once every known routing identifier is
    stripped out of it, what remains is not an independent semantic
    proposition (fewer than ``min_meaningful_words`` non-filler words). This
    is a structural test — it never checks for a specific template's exact
    strings, only whether the *meaning* of the value reduces to "this is the
    identifier X" once the identifier itself is removed.
    """
    text = (value or "").strip()
    if not text:
        return SourceType.CONTROL_METADATA
    if registry.tokens and text.casefold() in registry.tokens:
        return SourceType.CONTROL_METADATA
    # Pure filler/placeholder check: applies regardless of whether a runtime
    # registry was supplied — "TBD", "N/A", "XXXX" carry no proposition on
    # their own, with or without a known identifier nearby.
    all_words = [w for w in _words(text) if w]
    non_filler = [w for w in all_words if w not in _FILLER_WORDS]
    if all_words and not non_filler:
        return SourceType.CONTROL_METADATA
    if registry.tokens and registry.contains_token(text):
        remainder = registry.strip_tokens(text)
        meaningful = [w for w in _words(remainder) if w not in _FILLER_WORDS and not w.isdigit()]
        if len(meaningful) < min_meaningful_words:
            return SourceType.CONTROL_METADATA
    return SourceType.FACT_CONTENT


def fact_value_control_metadata_leak(
    value: object,
    registry: ControlMetadataRegistry,
    *,
    min_meaningful_words: int = 3,
    requires_semantic_prose: bool = True,
) -> tuple[bool, str | None]:
    """Gate-2 fact-quality check: does this value merely repeat routing metadata?

    Returns ``(True, reason)`` when the fact's only real content is an
    internal control-metadata identifier (a selector path, slot/destination
    ID, or a wrapper phrase like "value for <id>") rather than a semantic
    proposition. Never flags legitimate prose for containing digits,
    underscores, or technical identifiers that are *not* known routing
    metadata.
    """
    if not isinstance(value, str):
        return False, None
    text = value.strip()
    if not text:
        return True, "EMPTY_VALUE"
    if text.casefold() in _EXPLICIT_PLACEHOLDER_SENTINELS:
        return True, "VALUE_IS_EXPLICIT_PLACEHOLDER_SENTINEL"
    # Control-plane protection applies to every contract, including atomic
    # scalar/direct facts. It is independent of prose-quality expectations.
    if registry.tokens and text.casefold() in registry.tokens:
        return True, "VALUE_REDUCES_TO_CONTROL_METADATA_IDENTIFIER"
    if registry.tokens and registry.contains_token(text):
        remainder = registry.strip_tokens(text)
        meaningful = [
            word for word in _words(remainder)
            if word not in _FILLER_WORDS and not word.isdigit()
        ]
        if len(meaningful) < min_meaningful_words:
            return True, "VALUE_REDUCES_TO_CONTROL_METADATA_IDENTIFIER"
    if requires_semantic_prose:
        classification = classify_value(
            text, registry, min_meaningful_words=min_meaningful_words
        )
        if classification is SourceType.CONTROL_METADATA:
            return True, "VALUE_IS_PLACEHOLDER_WITH_NO_SEMANTIC_CONTENT"
    return False, None


def strip_control_metadata_from_coverage(
    coverage: tuple[str, ...],
    registry: ControlMetadataRegistry,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split coverage/label phrases into (semantic, routing) generically.

    Generalizes the previous project_pru-only trailing-ordinal heuristic:
    a phrase is routing metadata when stripping known control-metadata
    tokens (not just a trailing digit run) leaves nothing semantically new
    versus another phrase already kept, or leaves too little content on its
    own.
    """
    semantic: list[str] = []
    routing: list[str] = []
    for item in coverage:
        raw = (item or "").strip()
        if not raw:
            continue
        cleaned = _TRAILING_ORDINAL.sub("", raw).strip()
        stripped = registry.strip_tokens(raw).strip() if registry.tokens else raw
        meaningful = [w for w in _words(stripped) if w not in _FILLER_WORDS and not w.isdigit()]
        if (cleaned and cleaned != raw) or (registry.tokens and registry.contains_token(raw) and len(meaningful) >= 1):
            candidate = cleaned or " ".join(meaningful)
            routing.append(raw)
            if candidate and candidate not in semantic:
                semantic.append(candidate)
        elif raw not in semantic:
            semantic.append(raw)
    return tuple(semantic), tuple(routing)


def semantic_query_concept(
    *,
    semantic_role: str,
    section_concept: str | None = None,
) -> str:
    """Build a RAG-query-safe concept phrase from approved semantic metadata only.

    Never accepts a raw slot_id/fact_path/binding_id/block_id — callers must
    not pass those in. ``section_concept`` is an already-human-authored label
    (not a mechanical projection of an internal ID); when absent, the
    ``semantic_role`` alone is used.
    """
    role = (semantic_role or "").strip().replace("_", " ")
    concept = (section_concept or "").strip()
    parts = [p for p in (concept, role) if p]
    return " ".join(parts) if parts else role


__all__ = [
    "SourceType",
    "ControlMetadataRegistry",
    "classify_value",
    "fact_value_control_metadata_leak",
    "strip_control_metadata_from_coverage",
    "semantic_query_concept",
]
