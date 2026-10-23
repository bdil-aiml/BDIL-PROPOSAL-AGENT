"""Isolated one-slot local-model benchmark with one bounded targeted repair."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Protocol

from .evidence_richness import (
    SPARSE_EVIDENCE_WORD_THRESHOLD,
    evidence_is_sparse,
    evidence_word_count,
    flatten_fact_text,
)
from .generation import (
    LocalGenerationResponse,
    LocalOllamaTextProvider,
    derive_output_token_budget,
)
from .models import SlotContract, VerifiedFactRenderItem
from .provider_contracts import CompletionStatus
from .prompt_engine import JinjaPromptRenderer
from .quantitative_provenance import (
    QuantitativeClaimEvidence,
    QuantitativeClaimProvenanceEngine,
    QuantitativeEvidenceIndex,
)
from .registry import TemplateRegistry
from .runtime import PromptPreview, TemplateRuntime


TEMPLATE_ID = "project_pru"
TEMPLATE_VERSION = "1.0.0"
SLOT_ID = "integration_timeline"
MODELS = ("qwen3.5:9b", "ministral-3:14b")
REPAIR_POLICY_ID = "repair_policy_v1"
REPAIR_TEMPLATE = "repair_v1.j2"

REPAIRABLE_FAILURE_CODES = frozenset({
    "WORD_COUNT_BELOW_MINIMUM",
    "WORD_COUNT_ABOVE_MAXIMUM",
    "PARAGRAPH_COUNT_MISMATCH",
    "MISSING_REQUIRED_COVERAGE",
})
NON_REPAIRABLE_FAILURE_CODES = frozenset({
    "MISSING_REQUIRED_FACTS",
    "UNSUPPORTED_FACT",
    "UNSUPPORTED_QUANTITY",
    "UNSUPPORTED_ASSURANCE",
    "GROUNDING_FAILURE",
    "FACTUAL_AUTHORITY_FAILURE",
    "EMPTY_OUTPUT",
    "PROVIDER_FAILURE",
    "MALFORMED_PROVIDER_RESPONSE",
    "TRUNCATED_OUTPUT",
    "PROVIDER_REFUSAL",
    "CONTENT_FILTERED",
    "CONTEXT_LIMIT",
    "UNKNOWN_CRITICAL_VALIDATION_FAILURE",
})

_ASSURANCE = re.compile(
    r"\b(?:certified|compliant|qualified|guaranteed|guarantees|warranted)\b",
    re.IGNORECASE,
)
_WEAK_STATUS = re.compile(
    r"\b(?:target(?:ed|s)?|planned|proposed|intended|aim(?:s|ed)?|aspirational|reference(?:-only)?)\b",
    re.IGNORECASE,
)
_STRONG_STATUS = re.compile(
    r"\b(?:achieved|completed|proven|demonstrated|certified|compliant|qualified|guaranteed|operational|commissioned)\b",
    re.IGNORECASE,
)
_STANDARD_CLAIM = re.compile(
    r"\b(?:iso|iec|mil-std|as\s?\d+|ce\s+mark(?:ed)?|certified\s+to|compliant\s+with)\b",
    re.IGNORECASE,
)
_WORD = re.compile(r"[a-z0-9]+")
_COVERAGE_STOPWORDS = frozenset({
    "and", "the", "for", "with", "major", "overall", "required", "relevant",
})
_STYLE_QUANTITY = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:km|m|mm|cm|mi|kg|g|w|kw|mw|v|a|hz|mhz|ghz|%|percent|"
    r"hours?|days?|weeks?|months?|years?|trl)\b",
    re.IGNORECASE,
)
_STYLE_TRL = re.compile(r"\bTRL\s*([0-9]{1,2})\b", re.IGNORECASE)
_STYLE_PROPER = re.compile(
    r"\b(?:Customer|Client|Ministry|Department)\s+[A-Z][A-Za-z0-9_-]*(?:\s+[A-Z][A-Za-z0-9_-]*)?\b"
)
_STYLE_STATE = re.compile(r"\bState\s+[A-Z][A-Za-z0-9_-]*\b")
_STYLE_ASSURANCE_CLAIM = re.compile(
    r"\b(?:certified|compliant|qualified)\b(?:\s+\w+){0,6}",
    re.IGNORECASE,
)


class BenchmarkProvider(Protocol):
    model: str

    def generate_response(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        output_token_budget: int | None,
    ) -> LocalGenerationResponse: ...


@dataclass(frozen=True)
class NarrativeValidationResult:
    failures: tuple[str, ...]
    normalized_output: str
    word_count: int
    paragraph_count: int
    missing_coverage: tuple[str, ...]
    quantitative_evidence: tuple[QuantitativeClaimEvidence, ...] = ()

    @property
    def passed(self) -> bool:
        return not self.failures

    def report(self) -> dict[str, Any]:
        bases = {_failure_base(item) for item in self.failures}
        content_not_run = bool(bases & {
            "MISSING_REQUIRED_FACTS", "EMPTY_OUTPUT", "PROVIDER_FAILURE",
            "MALFORMED_PROVIDER_RESPONSE",
        })
        factual_codes = {
            "UNSUPPORTED_FACT", "UNSUPPORTED_QUANTITY", "UNSUPPORTED_ASSURANCE",
            "FACTUAL_AUTHORITY_FAILURE",
        }
        grounding_codes = factual_codes | {"GROUNDING_FAILURE"}
        return {
            "status": "PASS" if self.passed else "FAIL",
            "failures": list(self.failures),
            "missing_coverage": list(self.missing_coverage),
            "word_count": self.word_count,
            "paragraph_count": self.paragraph_count,
            "factual_validation": "NOT_RUN" if content_not_run else (
                "PASS" if not bases & factual_codes else "FAIL"
            ),
            "grounding_validation": "NOT_RUN" if content_not_run else (
                "PASS" if not bases & grounding_codes else "FAIL"
            ),
            "coverage_validation": "NOT_RUN" if content_not_run else (
                "PASS" if "MISSING_REQUIRED_COVERAGE" not in bases else "FAIL"
            ),
            "word_compliance": "NOT_RUN" if content_not_run else ("PASS" if not bases & {
                "WORD_COUNT_BELOW_MINIMUM", "WORD_COUNT_ABOVE_MAXIMUM"
            } else "FAIL"),
            "paragraph_compliance": "NOT_RUN" if content_not_run else (
                "PASS" if "PARAGRAPH_COUNT_MISMATCH" not in bases else "FAIL"
            ),
            "unsupported_quantity": "NOT_RUN" if content_not_run else (
                "FAIL" if "UNSUPPORTED_QUANTITY" in bases else "PASS"
            ),
            "quantitative_evidence": [
                item.model_dump(mode="json") for item in self.quantitative_evidence
            ],
            "unsupported_assurance": "NOT_RUN" if content_not_run else (
                "FAIL" if "UNSUPPORTED_ASSURANCE" in bases else "PASS"
            ),
        }


def _failure_base(code: str) -> str:
    return code.split(":", 1)[0]


def _legacy_completion_status(response: LocalGenerationResponse) -> CompletionStatus:
    """Normalize old benchmark doubles before data reaches the validator."""

    supplied = response.metrics.get("completion_status")
    if supplied is not None:
        try:
            return CompletionStatus(supplied)
        except ValueError:
            return CompletionStatus.MALFORMED_RESPONSE
    reason = str(response.metrics.get("done_reason") or "").casefold().strip()
    if reason in {"length", "max_tokens", "token_limit", "num_predict"}:
        return CompletionStatus.TRUNCATED_OUTPUT
    if not response.raw_output.strip():
        return CompletionStatus.EMPTY_OUTPUT
    return CompletionStatus.COMPLETE


def classify_failures(failures: Sequence[str]) -> dict[str, list[str]]:
    """Classify exact validator codes without allowing unknown failures to repair."""

    repairable: list[str] = []
    non_repairable: list[str] = []
    for failure in failures:
        base = _failure_base(failure)
        if base in REPAIRABLE_FAILURE_CODES:
            repairable.append(failure)
        else:
            non_repairable.append(failure)
    return {"repairable": repairable, "non_repairable": non_repairable}


def _stem(token: str) -> str:
    if len(token) > 5 and token.endswith("ies"):
        return token[:-3] + "y"
    for suffix in ("ation", "ing", "ed", "s"):
        if len(token) > len(suffix) + 3 and token.endswith(suffix):
            return token[:-len(suffix)]
    return token


_PARAPHRASE_TERM_EQUIVALENTS = {
    "obstruction": "obstacle",
    "obstructions": "obstacle",
    "sensing": "detection",
    "sens": "detection",
}


def _semantic_stem(token: str) -> str:
    """Normalize a small, regression-backed vocabulary without semantic guessing."""

    normalized = _stem(token)
    return _PARAPHRASE_TERM_EQUIVALENTS.get(normalized, normalized)


def _coverage_terms(requirement: str) -> set[str]:
    return {
        _stem(token)
        for token in _WORD.findall(requirement.casefold())
        if token not in _COVERAGE_STOPWORDS and len(token) >= 4
    }


def _style_only_claim_markers(style_texts: Sequence[str], fact_text: str) -> tuple[str, ...]:
    """Extract factual markers present in style references but absent from project facts."""
    fact_folded = " ".join(fact_text.casefold().split())
    markers: list[str] = []
    for text in style_texts:
        if not text or not str(text).strip():
            continue
        raw = str(text)
        folded = " ".join(raw.casefold().split())
        for match in _STYLE_QUANTITY.findall(raw):
            marker = " ".join(str(match).casefold().split())
            if marker and marker not in fact_folded:
                markers.append(marker)
        for match in _STYLE_TRL.finditer(raw):
            marker = f"trl {match.group(1)}"
            if marker not in fact_folded:
                markers.append(marker)
        for match in _STYLE_PROPER.finditer(raw):
            marker = " ".join(match.group(0).casefold().split())
            if marker and marker not in fact_folded:
                markers.append(marker)
        for match in _STYLE_STATE.finditer(raw):
            marker = " ".join(match.group(0).casefold().split())
            if marker and marker not in fact_folded:
                markers.append(marker)
        if _ASSURANCE.search(raw) and not _ASSURANCE.search(fact_text):
            for token in ("certified", "compliant", "qualified", "guaranteed", "warranted"):
                if token in folded and token not in fact_folded:
                    markers.append(token)
    return tuple(dict.fromkeys(markers))


def _flatten_fact_text(selected_facts: Mapping[str, Any]) -> str:
    return flatten_fact_text(selected_facts)


def _evidence_stems(selected_facts: Mapping[str, Any]) -> set[str]:
    return {
        _semantic_stem(token)
        for token in _WORD.findall(_flatten_fact_text(selected_facts).casefold())
        if token not in _COVERAGE_STOPWORDS and len(token) >= 4
    }


_CLAIM_STATUS = re.compile(
    r"\b(?:achieved|completed|proven|demonstrated|certified|compliant|qualified|guaranteed|guarantees|warranted|operational|commissioned|robust|reliable|superior|mission[- ]ready)\b", re.I
)
_SUBJECT_STOP = {"the", "a", "an", "this", "that", "these", "those", "they", "them", "their", "its", "proposed", "planned", "separate", "already", "currently"}
_CAUTIOUS = re.compile(r"\b(?:not|never|neither|no longer|may|might|could|would|should|if|unless|whether|planned to|proposed to|intended to|aims? to|target(?:s|ed)? to|exclud(?:es|ing|ed)?|precludes?|prevents?|omits?)\b", re.I)
# Postposed exclusion: "... operational deployment ... are excluded from ..."
_POSTPOSED_EXCLUSION = re.compile(
    r"\b(?:are|is|was|were)\s+(?:exclud(?:ed)|precluded|omitted|prevented)\b|"
    r"\b(?:exclud(?:ed)|precluded|omitted)\s+from\b",
    re.I,
)
# Predicative complement immediately before a status predicate.
_PREDICATIVE_LINK = re.compile(
    r"\b(?:is|are|was|were|be|being|been|become|becomes|became|remain(?:s|ed)?|"
    r"makes?|made|deemed|declared|considered)\s+$",
    re.I,
)


_LOCAL_STATUS_NEGATION = re.compile(r"(?:non-|non\s+|no\s+)$", re.I)


def _status_hit_is_locally_negated(clause: str, match: re.Match[str]) -> bool:
    """True for an immediate denial such as non-operational or no operational.

    A hyphen is a word boundary, so ``non-operational`` otherwise matches the
    positive predicate ``operational``. Negation must be the immediate prefix.
    An earlier unrelated ``no`` does not authorize a later positive claim.
    """
    return bool(_LOCAL_STATUS_NEGATION.search(clause[:match.start()]))


def _status_hit_is_attributive(clause: str, match: re.Match[str]) -> bool:
    """True when a status adjective modifies a following noun, not a predicative claim."""
    if _PREDICATIVE_LINK.search(clause[:match.start()]):
        return False
    return bool(re.match(r"\s+[A-Za-z][A-Za-z0-9-]*\b", clause[match.end():]))


def _clauses(text):
    return [c.strip() for c in re.split(r"[.!?;]\s*|\b(?:but|whereas|while)\b|,?\s+and\s+(?=(?:the|a|an|this)\s)", text, flags=re.I) if c.strip()]


def _subject(clause):
    prefix = re.split(r"\b(?:is|are|was|were|has|have|will|can|may|might|could|would|should|includes?|incorporates?|provides?|supports?|enables?)\b", clause, maxsplit=1, flags=re.I)[0]
    return frozenset(w for w in _WORD.findall(prefix.casefold()) if w not in _SUBJECT_STOP)


def _fact_clauses(facts):
    def strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, Mapping):
            for v in value.values():
                yield from strings(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                yield from strings(v)
    return [c for value in strings(facts) for c in _clauses(value)]


def _qualitative_status_failures(narrative, selected_facts):
    """A positive predicate needs positive evidence for the same subject.

    These are conservative lexical propositions, not global word permissions.
    A negative/conditional proposition grants no positive authority.
    Attributive adjectives (``operational targets``) are not predicative claims.
    """
    evidence = _fact_clauses(selected_facts)
    failures = []
    for clause in _clauses(narrative):
        subject = _subject(clause)
        for match in _CLAIM_STATUS.finditer(clause):
            prefix = clause[:match.start()]
            suffix = clause[match.end():]
            if _CAUTIOUS.search(prefix) or _POSTPOSED_EXCLUSION.search(suffix):
                continue
            if _status_hit_is_locally_negated(clause, match) or _status_hit_is_attributive(clause, match):
                continue
            predicate = match.group().casefold().replace("-", " ")
            authorized = False
            for source in evidence:
                for supported in _CLAIM_STATUS.finditer(source):
                    if supported.group().casefold().replace("-", " ") != predicate:
                        continue
                    src_prefix = source[:supported.start()]
                    src_suffix = source[supported.end():]
                    if (
                        _CAUTIOUS.search(src_prefix)
                        or _POSTPOSED_EXCLUSION.search(src_suffix)
                        or _WEAK_STATUS.search(src_prefix)
                        or "reference_only" in source.casefold()
                        or _status_hit_is_locally_negated(source, supported)
                        or _status_hit_is_attributive(source, supported)
                    ):
                        continue
                    if subject and subject == _subject(source):
                        authorized = True
            if not authorized:
                failures.append(f"GROUNDING_FAILURE:STATUS_STRENGTHENING:{predicate}")
                if _ASSURANCE.fullmatch(match.group()):
                    failures.append("UNSUPPORTED_ASSURANCE")
    return tuple(dict.fromkeys(failures))


def _unsupported_elaboration_failures(
    narrative: str,
    selected_facts: Mapping[str, Any],
    *,
    sparse: bool,
) -> tuple[str, ...]:
    # Check new capability objects even when attached to an evidenced sentence.
    # Destination-selected facts are already scoped. Prefer same-subject clauses,
    # but fall back to the full destination evidence set so paraphrase subjects
    # do not false-fail on fully evidenced objects.
    evidence = _fact_clauses(selected_facts)
    authorized_terms = _evidence_stems(selected_facts)
    capability = re.compile(r"\b(?:includes?|incorporates?|provides?|supports?|enables?|uses?|equipped with)\s+([^.;!?]+)", re.I)
    capability_upgrade = re.compile(r"\b(?:capabilities?|solutions?)\b", re.I)
    for clause in _clauses(narrative):
        subject = _subject(clause)
        sources = [c for c in evidence if _subject(c) == subject]
        source_terms = (
            _evidence_stems({"evidence": sources}) if sources else authorized_terms
        )
        for match in capability.finditer(clause):
            if re.search(r"\b(?:not|never)\b", clause[:match.start()], re.I):
                continue
            object_text = match.group(1)
            terms = _evidence_stems({"evidence": object_text}) - {"evid", "evidence"}
            novel = terms - source_terms
            if len(novel) >= 2 and len(novel) > len(terms) / 2:
                return ("GROUNDING_FAILURE:UNSUPPORTED_ELABORATION",)
            subject_stems = {_stem(token) for token in subject}
            if (
                not sources
                and subject_stems
                and not (subject_stems & authorized_terms)
                and bool(terms & source_terms)
                and (bool(novel) or bool(capability_upgrade.search(object_text)))
            ):
                return ("GROUNDING_FAILURE:UNSUPPORTED_ELABORATION",)
    if not sparse:
        return ()
    stems = _evidence_stems(selected_facts)
    if not stems:
        return ()
    sentences = tuple(
        item.strip()
        for item in re.split(r"(?<=[.!?])\s+", narrative)
        if item.strip()
    )
    if len(sentences) < 2:
        return ()
    unsupported = 0
    for sentence in sentences:
        terms = {
            _stem(token)
            for token in _WORD.findall(sentence.casefold())
            if token not in _COVERAGE_STOPWORDS and len(token) >= 4
        }
        if not terms & stems:
            unsupported += 1
    if unsupported >= max(2, (len(sentences) + 1) // 2):
        return ("GROUNDING_FAILURE:UNSUPPORTED_ELABORATION",)
    return ()


def _style_authority_failures(
    narrative: str,
    selected_facts: Mapping[str, Any],
    style_reference_texts: Sequence[str] | None,
) -> tuple[str, ...]:
    """Fail when output adopts style-only facts not authorized by project evidence."""
    if not style_reference_texts:
        return ()
    fact_text = json.dumps(selected_facts, ensure_ascii=False, sort_keys=True)
    narrative_folded = " ".join(narrative.casefold().split())
    failures: list[str] = []
    for marker in _style_only_claim_markers(style_reference_texts, fact_text):
        if marker and marker in narrative_folded:
            failures.append(f"FACTUAL_AUTHORITY_FAILURE:STYLE_LEAK:{marker}")
    return tuple(dict.fromkeys(failures))


_ENTITY_WORD = re.compile(r"\b[A-Z][A-Za-z0-9]*(?:[-'][A-Za-z0-9]+)*\b")
_PROSE_SUBJECTS = frozenset({
    "the", "this", "that", "these", "those", "a", "an", "it", "its", "they",
    "planned", "proposed", "purpose", "scope", "milestone", "delivery",
    "section", "programme", "project", "platform", "review", "evidence",
})


def _named_entities(clause: str) -> tuple[str, ...]:
    """Conservative proper-name/acronym spans, including single named actors.

    This is a deterministic lexical gate, not an external entity resolver.
    Sentence-initial grammatical words alone are not names.
    """
    matches = list(_ENTITY_WORD.finditer(clause))
    spans = []
    for match in matches:
        if match.group().casefold() in {"the", "a", "an", "this", "that"}:
            continue
        if spans and clause[spans[-1][1]:match.start()].isspace():
            spans[-1] = (spans[-1][0], match.end())
        else:
            spans.append((match.start(), match.end()))
    result = []
    for start, end in spans:
        value = clause[start:end]
        initial = not clause[:start].strip()
        single = " " not in value
        if single and initial and not value.isupper():
            if value.casefold() in _PROSE_SUBJECTS or not re.match(
                r"\s+(?:is|was|has|will|develops?|provides?|supports?)\b", clause[end:], re.I
            ):
                continue
        result.append(value)
    return tuple(result)


def _entity_grounding_failures(narrative: str, selected_facts: Mapping[str, Any]) -> tuple[str, ...]:
    # Values only: neither selector paths, style references nor coverage labels
    # confer entity authority. An explicitly selected entity allowlist is a value.
    evidence = " ".join(_fact_clauses(selected_facts))
    failures = []
    for clause in _clauses(narrative):
        for entity in _named_entities(clause):
            pattern = r"(?<!\w)" + r"\s+".join(re.escape(w) for w in entity.split()) + r"(?!\w)"
            if not re.search(pattern, evidence, re.I):
                failures.append("GROUNDING_FAILURE:UNSUPPORTED_ENTITY:" + entity)
    return tuple(dict.fromkeys(failures))


# Grammatical framing can introduce a selected noun phrase without inventing a
# predicate. Capability/action verbs deliberately do not belong in this set.
_COVERAGE_FRAMING = frozenset(_stem(w) for w in (
    "the a an this that these those is are was were be being been of to for with "
    "and or as by from in on at its it their remains remain stated verified "
    "note noted evidence supplied selected described describes description "
    "purpose objective scope section activity role limited only"
).split())

_GENERIC_NONRESPONSIVE_TERMS = frozenset(_stem(w) for w in (
    "project programme proposal document section solution system approach "
    "planned proposed intended general professional appropriate relevant"
).split())


def _proposition_terms(text: str) -> set[str]:
    return {_semantic_stem(w) for w in _WORD.findall(text.casefold())} - _COVERAGE_FRAMING


def _coverage_clause_supported(
    clause: str, selected_facts: Mapping[str, Any], *, fragment: bool = False
) -> bool:
    """Require one destination-local proposition, not a bag of sibling words.

    A complete source clause must support all content terms in the coverage
    clause. Named actors and ordered subject/predicate roles cannot be pooled
    across clauses. Fragment records can supply ordinary descriptive framing.
    Unknown paraphrases fail closed; existing quantity/modality gates also run.
    """
    # A selected field may be introduced as "The objective is: <its value>".
    # Strip only that leading field label. The following proposition must still
    # be destination-supported; the label itself is not a validator exemption.
    for key, value in selected_facts.items():
        label = str(key).split(".")[-1].replace("_", " ").strip()
        if not label or label == "value":
            continue
        match = re.match(r"^(?:the\s+)?" + re.escape(label) + r"\s*(?::|\bis\b|\bare\b)\s*:?\s*", clause, re.I)
        if match:
            return _coverage_clause_supported(
                clause[match.end():], {"_value": value}, fragment=True
            )
    terms = _proposition_terms(clause)
    if not terms:
        return False
    subject = _subject(clause) - _PROSE_SUBJECTS
    for source in _fact_clauses(selected_facts):
        if not terms <= _proposition_terms(source):
            continue
        source_subject = _subject(source) - _PROSE_SUBJECTS
        source_has_predicate = bool(re.search(r"\b(?:is|are|was|were|has|have|will|can|develops?|provides?|supports?)\b", source, re.I))
        if (
            not fragment
            and subject
            and source_has_predicate
            and subject != source_subject
        ):
            continue
        if _CAUTIOUS.search(source) and not _CAUTIOUS.search(clause):
            continue
        return True
    return False


_PARAPHRASE_OVERLAP_RATIO = 0.4
_PARAPHRASE_MIN_SHARED_TERMS = 2
_PARAPHRASE_MIN_SOURCE_TERMS = 3


def _paraphrase_clause_supported(clause: str, selected_facts: Mapping[str, Any]) -> bool:
    """Accept a faithful paraphrase of one destination-local evidence clause.

    ``_coverage_clause_supported`` requires the output clause's terms to be a
    strict subset of a single evidence clause's terms, which is exact-wording
    grounding, not a completeness floor. A paraphrase that keeps most of a
    single evidence clause's distinctive content (majority term overlap, not
    a coincidental one-word match) is still destination-local and non-vacuous,
    even when synonyms or restructuring change the wording. This does not
    relax unsupported-claim, entity, quantity, status, or elaboration
    grounding, which run as separate independent checks.
    """
    clause_terms = _proposition_terms(clause) - _GENERIC_NONRESPONSIVE_TERMS
    if not clause_terms:
        return False
    for source in _fact_clauses(selected_facts):
        source_terms = _proposition_terms(source) - _GENERIC_NONRESPONSIVE_TERMS
        if len(source_terms) < _PARAPHRASE_MIN_SOURCE_TERMS:
            continue
        overlap = clause_terms & source_terms
        if len(overlap) < _PARAPHRASE_MIN_SHARED_TERMS:
            continue
        if len(overlap) / len(source_terms) >= _PARAPHRASE_OVERLAP_RATIO:
            return True
    return False


def _destination_evidence_is_meaningfully_used(
    narrative: str, selected_facts: Mapping[str, Any]
) -> bool:
    """Require at least one destination-local evidence proposition in prose.

    This is the non-vacuous floor beneath explicit semantic coverage. It
    reuses the closed-world proposition matcher and ignores generic proposal
    boilerplate. When the evidence itself contains only generic terms, exact
    locally-supported expression remains sufficient. A faithful paraphrase of
    a destination-local evidence clause also satisfies the floor even when it
    does not survive the stricter exact-subset coverage check.
    """

    evidence_terms = _evidence_stems(selected_facts) - _GENERIC_NONRESPONSIVE_TERMS
    for clause in _clauses(narrative):
        if _coverage_clause_supported(clause, selected_facts, fragment=True):
            clause_terms = _proposition_terms(clause) - _GENERIC_NONRESPONSIVE_TERMS
            if not evidence_terms or clause_terms & evidence_terms:
                return True
            continue
        if _paraphrase_clause_supported(clause, selected_facts):
            return True
    return False


class NarrativeValidator:
    """Deterministic compliance checks applicable to compiled narrative slots."""

    policy_version = "narrative_grounding_v9_negated_status_compound"

    def __init__(
        self,
        quantitative_engine: QuantitativeClaimProvenanceEngine | None = None,
    ) -> None:
        self.quantitative_engine = quantitative_engine or QuantitativeClaimProvenanceEngine()

    def build_quantitative_evidence_index(
        self,
        *,
        slot: SlotContract,
        selected_facts: Mapping[str, Any],
    ) -> QuantitativeEvidenceIndex:
        return self.quantitative_engine.build_evidence_index(
            selected_facts=selected_facts,
            slot=slot,
        )

    def validate(
        self,
        *,
        slot: SlotContract,
        selected_facts: Mapping[str, Any],
        raw_output: str,
        completion_status: CompletionStatus | str | None = None,
        quantitative_evidence_index: QuantitativeEvidenceIndex | None = None,
        style_reference_texts: Sequence[str] | None = None,
        target_words: int | None = None,
        soft_length_guidance: bool = False,
    ) -> NarrativeValidationResult:
        if not isinstance(raw_output, str):
            return NarrativeValidationResult(
                failures=("MALFORMED_PROVIDER_RESPONSE",), normalized_output="",
                word_count=0, paragraph_count=0, missing_coverage=(),
            )
        normalized = raw_output.strip().replace("\r\n", "\n").replace("\r", "\n")
        try:
            normalized_status = (
                CompletionStatus(completion_status)
                if completion_status is not None
                else None
            )
        except ValueError:
            normalized_status = CompletionStatus.MALFORMED_RESPONSE
        truncated = normalized_status is CompletionStatus.TRUNCATED_OUTPUT
        terminal_failure = {
            CompletionStatus.PROVIDER_REFUSAL: "PROVIDER_REFUSAL",
            CompletionStatus.CONTENT_FILTERED: "CONTENT_FILTERED",
            CompletionStatus.CONTEXT_LIMIT: "CONTEXT_LIMIT",
            CompletionStatus.MALFORMED_RESPONSE: "MALFORMED_PROVIDER_RESPONSE",
            CompletionStatus.EMPTY_OUTPUT: "EMPTY_OUTPUT",
        }.get(normalized_status)
        if not normalized:
            return NarrativeValidationResult(
                failures=(
                    (terminal_failure,)
                    if terminal_failure is not None
                    else (("TRUNCATED_OUTPUT",) if truncated else ("EMPTY_OUTPUT",))
                ),
                normalized_output="", word_count=0,
                paragraph_count=0, missing_coverage=(),
            )
        failures: list[str] = ["TRUNCATED_OUTPUT"] if truncated else []
        if terminal_failure is not None:
            failures.append(terminal_failure)
        if normalized.startswith(("#", "- ", "* ", "```", "{")):
            failures.append("MALFORMED_PROVIDER_RESPONSE")

        words = normalized.split()
        paragraphs = tuple(part.strip() for part in normalized.split("\n\n") if part.strip())
        sparse = evidence_is_sparse(selected_facts)
        from .evidence_richness import effective_length_slot
        from .length_flexibility import publication_failure_codes, resolve_narrative_length
        slot = effective_length_slot(slot, selected_facts=selected_facts)
        bounds = resolve_narrative_length(
            content_type=slot.content_type.value,
            min_words=slot.length.min_words,
            preferred_words=slot.length.preferred_words,
            max_words=slot.length.max_words,
            target_words=target_words,
        )
        # soft_length_guidance and sparse evidence skip only the minimum check.
        failures.extend(
            publication_failure_codes(
                len(words),
                bounds,
                soft_length_guidance=bool(soft_length_guidance or sparse),
            )
        )
        if not sparse and not slot.paragraphs.min <= len(paragraphs) <= slot.paragraphs.max:
            failures.append("PARAGRAPH_COUNT_MISMATCH")
        elif sparse and len(paragraphs) > slot.paragraphs.max:
            failures.append("PARAGRAPH_COUNT_MISMATCH")

        fact_text = json.dumps(selected_facts, ensure_ascii=False, sort_keys=True)
        quantitative = self.quantitative_engine.validate(
            narrative=normalized,
            selected_facts=selected_facts,
            slot=slot,
            evidence_index=quantitative_evidence_index,
        )
        if not quantitative.passed:
            failures.append("UNSUPPORTED_QUANTITY")
        failures.extend(_qualitative_status_failures(normalized, selected_facts))
        failures.extend(_entity_grounding_failures(normalized, selected_facts))
        failures.extend(
            _unsupported_elaboration_failures(
                normalized, selected_facts, sparse=sparse,
            )
        )
        failures.extend(
            _style_authority_failures(
                normalized,
                selected_facts,
                style_reference_texts,
            )
        )
        if selected_facts and not _destination_evidence_is_meaningfully_used(
            normalized, selected_facts
        ):
            failures.append(
                "GROUNDING_FAILURE:NON_RESPONSIVE_TO_DESTINATION_EVIDENCE"
            )

        from .runtime import model_facing_coverage, split_coverage_requirements

        # Routing ordinals are metadata; validate only semantic coverage phrases.
        semantic_coverage, _routing_metadata = split_coverage_requirements(
            slot.coverage_requirements
        )
        coverage_for_validation = semantic_coverage or model_facing_coverage(
            slot.coverage_requirements
        )
        output_terms = {_stem(token) for token in _WORD.findall(normalized.casefold())}
        clauses = _clauses(normalized)
        missing_coverage = tuple(
            requirement
            for requirement in coverage_for_validation
            if not (_coverage_terms(requirement) & output_terms)
        )
        failures.extend(
            f"MISSING_REQUIRED_COVERAGE:{requirement}"
            for requirement in missing_coverage
        )
        for requirement in coverage_for_validation:
            if requirement in missing_coverage:
                continue
            candidates = [c for c in clauses if _coverage_terms(requirement) &
                          {_stem(t) for t in _WORD.findall(c.casefold())}]
            if not all(_coverage_clause_supported(c, selected_facts) for c in candidates):
                failures.append(f"GROUNDING_FAILURE:UNSUPPORTED_COVERAGE:{requirement}")

        folded_paragraphs = tuple(" ".join(item.casefold().split()) for item in paragraphs)
        if len(folded_paragraphs) != len(set(folded_paragraphs)):
            failures.append("UNKNOWN_CRITICAL_VALIDATION_FAILURE:DETERMINISTIC_REPETITION")

        return NarrativeValidationResult(
            failures=tuple(dict.fromkeys(failures)),
            normalized_output=normalized,
            word_count=len(words),
            paragraph_count=len(paragraphs),
            missing_coverage=missing_coverage,
            quantitative_evidence=quantitative.claims,
        )


def _verified_fact_items(selected_facts: Mapping[str, Any]) -> tuple[VerifiedFactRenderItem, ...]:
    return tuple(
        VerifiedFactRenderItem(
            label=key.replace("_", " ").replace(".", " / ").title(),
            value=value if isinstance(value, str) else json.dumps(value, ensure_ascii=False),
        )
        for key, value in selected_facts.items()
    )


def render_repair_prompt(
    *,
    slot: SlotContract,
    selected_facts: Mapping[str, Any],
    existing_narrative: str,
    failures: Sequence[str],
    renderer: JinjaPromptRenderer | None = None,
) -> str:
    from .evidence_richness import effective_length_slot
    from .runtime import model_facing_coverage, model_facing_purpose, model_facing_section_label

    slot = effective_length_slot(slot, selected_facts=selected_facts)
    context = {
        "section_display_name": model_facing_section_label(slot.display_name),
        "semantic_purpose": model_facing_purpose(slot),
        "required_coverage": model_facing_coverage(slot.coverage_requirements),
        "verified_facts": tuple(
            item.model_dump(mode="python") for item in _verified_fact_items(selected_facts)
        ),
        "existing_narrative": existing_narrative,
        "validation_failures": tuple(failures),
        "minimum_words": slot.length.min_words,
        "preferred_words": slot.length.preferred_words,
        "maximum_words": slot.length.max_words,
        "minimum_paragraphs": slot.paragraphs.min,
        "preferred_paragraphs": slot.paragraphs.preferred,
        "maximum_paragraphs": slot.paragraphs.max,
    }
    return (renderer or JinjaPromptRenderer()).render_template(REPAIR_TEMPLATE, context)


def _seconds(value: Any) -> float | None:
    return round(value / 1_000_000_000, 6) if isinstance(value, (int, float)) else None


def _metric_report(call_metrics: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    count_names = ("prompt_eval_count", "eval_count")
    duration_names = (
        "load_duration", "prompt_eval_duration", "eval_duration", "total_duration",
    )
    totals: dict[str, Any] = {}
    for name in count_names + duration_names:
        values = [item.get(name) for item in call_metrics]
        totals[name] = sum(value for value in values if isinstance(value, (int, float))) or None
    eval_seconds = _seconds(totals["eval_duration"])
    totals.update({
        "load_seconds": _seconds(totals["load_duration"]),
        "prompt_eval_seconds": _seconds(totals["prompt_eval_duration"]),
        "generation_seconds": eval_seconds,
        "total_seconds": _seconds(totals["total_duration"]),
        "generation_tokens_per_second": (
            round(totals["eval_count"] / eval_seconds, 3)
            if totals["eval_count"] is not None and eval_seconds
            else None
        ),
        "calls": [dict(item) for item in call_metrics],
    })
    return totals


ProviderFactory = Callable[[str], BenchmarkProvider]


class OneSlotBenchmark:
    """Run the fixed registered target against the two approved local models."""

    def __init__(
        self,
        runtime: TemplateRuntime,
        *,
        provider_factory: ProviderFactory | None = None,
        validator: NarrativeValidator | None = None,
        renderer: JinjaPromptRenderer | None = None,
    ):
        self.runtime = runtime
        self.provider_factory = provider_factory or (
            lambda model: LocalOllamaTextProvider(model=model)
        )
        self.validator = validator or NarrativeValidator()
        self.renderer = renderer or JinjaPromptRenderer()

    def run(
        self, facts: Mapping[str, Any], *, models: Sequence[str] = MODELS
    ) -> dict[str, Any]:
        requested_models = tuple(models)
        if not requested_models or any(model not in MODELS for model in requested_models):
            raise ValueError("benchmark models must be a non-empty subset of the approved models")
        if len(requested_models) != len(set(requested_models)):
            raise ValueError("benchmark models must be unique")
        package = self.runtime.load_package(TEMPLATE_ID, TEMPLATE_VERSION)
        slot = package.slot(SLOT_ID)
        preview = self.runtime.preview_prompt(
            TEMPLATE_ID, TEMPLATE_VERSION, SLOT_ID, facts
        )
        selected_facts = json.loads(json.dumps(preview.selected_facts, ensure_ascii=False))
        output_budget = derive_output_token_budget(slot)

        if preview.status != "READY":
            results = {
                model: self._missing_fact_result(model, preview)
                for model in requested_models
            }
        else:
            results = {
                model: self._run_model(
                    model=model, slot=slot, preview=preview,
                    selected_facts=selected_facts, output_budget=output_budget,
                )
                for model in requested_models
            }

        initial_prompts = {
            (item.get("initial_system_prompt"), item.get("initial_user_prompt"))
            for item in results.values()
        }
        selected_payloads = {
            json.dumps(item["selected_facts"], ensure_ascii=False, sort_keys=True)
            for item in results.values()
        }
        prompt_equality = len(initial_prompts) == 1
        fact_equality = len(selected_payloads) == 1
        if not prompt_equality or not fact_equality:
            raise AssertionError("benchmark fairness invariant failed")

        for item in results.values():
            item.pop("initial_system_prompt", None)
            item.pop("initial_user_prompt", None)

        return {
            "benchmark_target": {
                "template_id": TEMPLATE_ID,
                "template_version": TEMPLATE_VERSION,
                "slot_id": SLOT_ID,
            },
            "prompt_policy_version": preview.prompt_policy_id,
            "repair_policy_version": REPAIR_POLICY_ID,
            "selected_facts": selected_facts,
            "final_system_prompt": preview.system_prompt,
            "final_user_prompt": preview.user_prompt,
            "prompt_equality": "PASS" if prompt_equality else "FAIL",
            "fact_equality": "PASS" if fact_equality else "FAIL",
            "generation_settings": {
                "stream": False, "think": False, "temperature": 0.0,
                "output_token_budget": output_budget,
            },
            "models": results,
        }

    @staticmethod
    def _missing_fact_result(model: str, preview: PromptPreview) -> dict[str, Any]:
        validation = NarrativeValidationResult(
            failures=("MISSING_REQUIRED_FACTS",), normalized_output="",
            word_count=0, paragraph_count=0, missing_coverage=(),
        )
        return {
            "model": model, "template_id": TEMPLATE_ID,
            "template_version": TEMPLATE_VERSION, "slot_id": SLOT_ID,
            "prompt_policy_version": preview.prompt_policy_id,
            "repair_policy_version": REPAIR_POLICY_ID,
            "selected_facts": preview.selected_facts,
            "initial_system_prompt": preview.system_prompt,
            "initial_user_prompt": preview.user_prompt,
            "initial_raw_output": "", "initial_word_count": 0,
            "initial_paragraph_count": 0,
            "initial_validation_status": "FAIL",
            "initial_validation_failures": list(validation.failures),
            "initial_validation_checks": validation.report(),
            "repair_required": False, "repair_used": False,
            "final_output": "", "final_word_count": 0,
            "final_paragraph_count": 0, "final_validation_status": "FAIL",
            "final_validation_failures": list(validation.failures),
            "final_validation_checks": validation.report(),
            "model_call_count": 0, "metrics": _metric_report(()),
        }

    def _run_model(
        self,
        *,
        model: str,
        slot: SlotContract,
        preview: PromptPreview,
        selected_facts: Mapping[str, Any],
        output_budget: int,
    ) -> dict[str, Any]:
        provider = self.provider_factory(model)
        index_builder = getattr(self.validator, "build_quantitative_evidence_index", None)
        quantitative_evidence_index = (
            index_builder(slot=slot, selected_facts=selected_facts)
            if callable(index_builder)
            else None
        )
        calls = 0
        metrics: list[Mapping[str, Any]] = []
        system_prompt = preview.system_prompt or ""
        user_prompt = preview.user_prompt or ""

        try:
            calls += 1
            initial_response = provider.generate_response(
                system_prompt=system_prompt, user_prompt=user_prompt,
                output_token_budget=output_budget,
            )
            initial_raw = initial_response.raw_output
            metrics.append(initial_response.metrics)
            validation_arguments = {
                "slot": slot,
                "selected_facts": selected_facts,
                "raw_output": initial_raw,
                "completion_status": _legacy_completion_status(initial_response),
            }
            if quantitative_evidence_index is not None:
                validation_arguments["quantitative_evidence_index"] = quantitative_evidence_index
            initial_validation = self.validator.validate(**validation_arguments)
        except Exception as error:
            failure = (
                "MALFORMED_PROVIDER_RESPONSE"
                if isinstance(error, (TypeError, ValueError))
                else "PROVIDER_FAILURE"
            )
            initial_raw = ""
            initial_validation = NarrativeValidationResult(
                failures=(failure,), normalized_output="", word_count=0,
                paragraph_count=0, missing_coverage=(),
            )

        classification = classify_failures(initial_validation.failures)
        repair_required = bool(initial_validation.failures) and not classification["non_repairable"]
        repair_used = False
        repair_prompt: str | None = None
        repaired_raw: str | None = None
        final_validation = initial_validation
        final_output = initial_raw

        if repair_required:
            repair_used = True
            repair_prompt = render_repair_prompt(
                slot=slot, selected_facts=selected_facts,
                existing_narrative=initial_raw,
                failures=initial_validation.failures, renderer=self.renderer,
            )
            try:
                calls += 1
                repair_response = provider.generate_response(
                    system_prompt=system_prompt, user_prompt=repair_prompt,
                    output_token_budget=output_budget,
                )
                repaired_raw = repair_response.raw_output
                metrics.append(repair_response.metrics)
                final_output = repaired_raw
                validation_arguments = {
                    "slot": slot,
                    "selected_facts": selected_facts,
                    "raw_output": repaired_raw,
                    "completion_status": _legacy_completion_status(repair_response),
                }
                if quantitative_evidence_index is not None:
                    validation_arguments["quantitative_evidence_index"] = quantitative_evidence_index
                final_validation = self.validator.validate(**validation_arguments)
            except Exception as error:
                failure = (
                    "MALFORMED_PROVIDER_RESPONSE"
                    if isinstance(error, (TypeError, ValueError))
                    else "PROVIDER_FAILURE"
                )
                repaired_raw = ""
                final_output = ""
                final_validation = NarrativeValidationResult(
                    failures=(failure,), normalized_output="", word_count=0,
                    paragraph_count=0, missing_coverage=(),
                )

        if calls > 2:
            raise AssertionError("maximum two model calls per benchmark model")

        result = {
            "model": model, "template_id": TEMPLATE_ID,
            "template_version": TEMPLATE_VERSION, "slot_id": SLOT_ID,
            "prompt_policy_version": preview.prompt_policy_id,
            "repair_policy_version": REPAIR_POLICY_ID,
            "selected_facts": dict(selected_facts),
            "initial_system_prompt": system_prompt,
            "initial_user_prompt": user_prompt,
            "initial_raw_output": initial_raw,
            "initial_word_count": initial_validation.word_count,
            "initial_paragraph_count": initial_validation.paragraph_count,
            "initial_validation_status": "PASS" if initial_validation.passed else "FAIL",
            "initial_validation_failures": list(initial_validation.failures),
            "initial_validation_checks": initial_validation.report(),
            "repair_required": repair_required,
            "repair_used": repair_used,
            "final_output": final_output,
            "final_word_count": final_validation.word_count,
            "final_paragraph_count": final_validation.paragraph_count,
            "final_validation_status": "PASS" if final_validation.passed else "FAIL",
            "final_validation_failures": list(final_validation.failures),
            "final_validation_checks": final_validation.report(),
            "model_call_count": calls,
            "metrics": _metric_report(metrics),
        }
        if repair_used:
            result["repair_prompt"] = repair_prompt
            result["repaired_raw_output"] = repaired_raw
        return result


def write_benchmark_artifact(result: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main(argv: Sequence[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[3]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input", type=Path,
        default=root / "debug" / "phase2d" / "tactical_uav_corrected.json",
    )
    parser.add_argument(
        "--output", type=Path,
        default=root / "debug" / "benchmarks" / "one_slot_benchmark.json",
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument(
        "--timeout", type=int, default=300,
        help="Equal per-call local-provider timeout for both benchmark models.",
    )
    parser.add_argument(
        "--resume-provider-failures", action="store_true",
        help="Rerun only approved models recorded as provider failures in the artifact.",
    )
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")

    facts = json.loads(args.input.read_text(encoding="utf-8"))
    runtime = TemplateRuntime(TemplateRegistry(root / "template_registry"))
    benchmark = OneSlotBenchmark(
        runtime,
        provider_factory=lambda model: LocalOllamaTextProvider(
            model=model, base_url=args.base_url, timeout=args.timeout
        ),
    )
    if args.resume_provider_failures:
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        failed_models = tuple(
            model for model in MODELS
            if previous.get("models", {}).get(model, {}).get("final_validation_failures")
            == ["PROVIDER_FAILURE"]
        )
        if failed_models:
            resumed = benchmark.run(facts, models=failed_models)
            for field in (
                "benchmark_target", "prompt_policy_version", "repair_policy_version",
                "selected_facts", "final_system_prompt", "final_user_prompt",
            ):
                if previous.get(field) != resumed.get(field):
                    raise AssertionError(f"resume benchmark changed shared field: {field}")
            previous["models"].update(resumed["models"])
            for model in failed_models:
                previous["models"][model]["transport_timeout_seconds"] = args.timeout
        for model in MODELS:
            previous["models"][model].setdefault("transport_timeout_seconds", 300)
        result = previous
    else:
        result = benchmark.run(facts)
        for item in result["models"].values():
            item["transport_timeout_seconds"] = args.timeout
    result["generation_settings"].pop("transport_timeout_seconds", None)
    write_benchmark_artifact(result, args.output)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if all(
        item["final_validation_status"] == "PASS"
        for item in result["models"].values()
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "MODELS", "NON_REPAIRABLE_FAILURE_CODES", "NarrativeValidationResult",
    "NarrativeValidator", "OneSlotBenchmark", "REPAIRABLE_FAILURE_CODES",
    "REPAIR_POLICY_ID", "SLOT_ID", "TEMPLATE_ID", "TEMPLATE_VERSION",
    "classify_failures", "render_repair_prompt", "write_benchmark_artifact",
]
