"""Deterministic, provider-neutral quantitative claim provenance."""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum
from fractions import Fraction
import re
from typing import Any, Mapping, Sequence

from pint import DimensionalityError, UndefinedUnitError, UnitRegistry
from pydantic import Field, field_validator

from .models import FrozenModel, SlotContract


class QuantitativeClaimType(str, Enum):
    MEASUREMENT = "MEASUREMENT"
    COUNT = "COUNT"
    DURATION = "DURATION"
    PERCENTAGE = "PERCENTAGE"
    CURRENCY = "CURRENCY"
    RATIO = "RATIO"
    RANGE = "RANGE"
    TOLERANCE = "TOLERANCE"
    DATE = "DATE"
    YEAR = "YEAR"
    PERIOD = "PERIOD"
    TRL = "TRL"
    VERSION = "VERSION"
    IDENTIFIER = "IDENTIFIER"
    MODEL_IDENTIFIER = "MODEL_IDENTIFIER"
    RATING_IDENTIFIER = "RATING_IDENTIFIER"
    STRUCTURAL_NUMBER = "STRUCTURAL_NUMBER"
    ORDINAL = "ORDINAL"
    DERIVED_VALUE = "DERIVED_VALUE"
    OTHER = "OTHER"


class QuantitativeOperator(str, Enum):
    EQ = "EQ"
    LT = "LT"
    LTE = "LTE"
    GT = "GT"
    GTE = "GTE"
    APPROXIMATE = "APPROXIMATE"
    TARGET = "TARGET"
    RANGE = "RANGE"
    PLUS_MINUS = "PLUS_MINUS"


class QuantitativeAuthority(str, Enum):
    VERIFIED = "VERIFIED"
    OBSERVED = "OBSERVED"
    PROPOSED = "PROPOSED"
    TARGET = "TARGET"
    PLANNED = "PLANNED"
    ESTIMATED = "ESTIMATED"
    MAXIMUM = "MAXIMUM"
    MINIMUM = "MINIMUM"
    UNSPECIFIED = "UNSPECIFIED"


class QuantitativeMatchStatus(str, Enum):
    EXACT = "EXACT"
    NORMALIZED_EQUIVALENT = "NORMALIZED_EQUIVALENT"
    UNIT_EQUIVALENT = "UNIT_EQUIVALENT"
    DERIVED_SUPPORTED = "DERIVED_SUPPORTED"
    ALLOWED_IDENTIFIER = "ALLOWED_IDENTIFIER"
    ALLOWED_STRUCTURE = "ALLOWED_STRUCTURE"
    UNSUPPORTED = "UNSUPPORTED"
    UNRESOLVED = "UNRESOLVED"


class ApprovedDerivationRule(FrozenModel):
    """An internal, explicitly approved arithmetic rule over selected fact paths."""

    formula_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    expression: str = Field(min_length=1, max_length=256)
    input_fact_paths: dict[str, str] = Field(min_length=1)
    output_unit: str = Field(min_length=1, max_length=64)

    @field_validator("input_fact_paths")
    @classmethod
    def validate_inputs(cls, value: Mapping[str, str]) -> dict[str, str]:
        result = dict(value)
        if any(re.fullmatch(r"^[A-Za-z_][A-Za-z0-9_]*$", name) is None for name in result):
            raise ValueError("derivation input names must be safe identifiers")
        if any(not isinstance(path, str) or not path.strip() for path in result.values()):
            raise ValueError("derivation input paths must be non-empty")
        return result


class QuantitativeClaim(FrozenModel):
    surface_text: str
    start_offset: int = Field(ge=0)
    end_offset: int = Field(ge=0)
    claim_type: QuantitativeClaimType
    numeric_value: Decimal | None = None
    secondary_value: Decimal | None = None
    unit: str | None = None
    normalized_value: str | None = None
    normalized_unit: str | None = None
    operator: QuantitativeOperator = QuantitativeOperator.EQ
    currency: str | None = None
    numerator: int | None = None
    denominator: int | None = None
    date_value: date | None = None
    period_value: str | None = None
    identifier_value: str | None = None
    semantic_context: str
    source_sentence: str
    authority_interpretation: QuantitativeAuthority


class DerivedClaimEvidence(FrozenModel):
    formula_id: str
    input_fact_paths: tuple[str, ...]
    normalized_inputs: tuple[str, ...]
    operation: str
    calculated_result: str
    match: str = "EXACT_DERIVATION"


class QuantitativeClaimEvidence(FrozenModel):
    claim: QuantitativeClaim
    candidate_fact_paths: tuple[str, ...] = ()
    matched_fact_paths: tuple[str, ...] = ()
    matched_fact_surfaces: tuple[str, ...] = ()
    match_status: QuantitativeMatchStatus
    rejection_reason: str | None = None
    derivation: DerivedClaimEvidence | None = None

    @property
    def supported(self) -> bool:
        return self.match_status not in {
            QuantitativeMatchStatus.UNSUPPORTED,
            QuantitativeMatchStatus.UNRESOLVED,
        }


class QuantitativeValidationResult(FrozenModel):
    claims: tuple[QuantitativeClaimEvidence, ...] = ()

    @property
    def passed(self) -> bool:
        return all(item.supported for item in self.claims)


class QuantitativeFactEvidence(FrozenModel):
    fact_path: str
    source_text: str
    claim: QuantitativeClaim


@dataclass(frozen=True)
class _DerivedResult:
    normalized_value: Decimal
    normalized_unit: str
    trace: DerivedClaimEvidence


@dataclass(frozen=True)
class QuantitativeEvidenceIndex:
    facts: tuple[QuantitativeFactEvidence, ...]
    by_type: Mapping[QuantitativeClaimType, tuple[QuantitativeFactEvidence, ...]]
    by_identifier: Mapping[str, tuple[QuantitativeFactEvidence, ...]]
    derived_results: tuple[_DerivedResult, ...]
    selected_fact_paths: tuple[str, ...] = ()


_UREG = UnitRegistry(non_int_type=Decimal)
_NUMBER = (
    r"(?:[+-]?\d+(?:\.\d+)?\s*[×x]\s*10\s*\^\s*[+-]?\d+|"
    r"[+-]?\d+\s*/\s*\d+|"
    r"[+-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)"
)
_UNIT = r"(?:°\s*C|[A-Za-zµμ°][A-Za-z0-9µμ°]*(?:\s*/\s*[A-Za-zµμ°][A-Za-z0-9µμ°]*)?)"
_GENERAL_QUANTITY = re.compile(
    rf"(?<![A-Za-z0-9_.])(?P<number>{_NUMBER})(?:\s*[-‐‑]?\s*(?P<unit>{_UNIT}))?",
    re.IGNORECASE,
)
# Duration words must not act as count-phrase fillers, or
# ``4 weeks of system integration`` is stolen as COUNT ``weeks of system``.
_COUNT_DURATION_FILLERS = (
    r"weeks?|days?|hours?|hrs?|minutes?|mins?|seconds?|secs?|months?|years?|yrs?"
)
_COUNT_PHRASE = re.compile(
    rf"(?<![A-Za-z0-9_.])(?P<number>{_NUMBER})\s+"
    rf"(?P<unit>(?:(?!(?:{_COUNT_DURATION_FILLERS})\b)[A-Za-z-]+\s+){{0,2}}"
    r"(?:units?|prototypes?|facilit(?:y|ies)|vehicles?|sites?|sensors?|motors?|"
    r"systems?|platforms?|persons?|people|employees?|teams?))\b",
    re.IGNORECASE,
)
_TOLERANCE = re.compile(
    rf"(?<![A-Za-z0-9_.])(?P<value>{_NUMBER})\s*(?:±|\+/-)\s*"
    rf"(?P<tolerance>{_NUMBER})\s*(?P<unit>{_UNIT})",
    re.IGNORECASE,
)
_RANGE = re.compile(
    rf"(?<![A-Za-z0-9_.])(?:between\s+)?(?P<low>{_NUMBER})\s*"
    rf"(?:[–—]|\s-\s|\bto\b|\band\b)\s*"
    rf"(?P<high>{_NUMBER})\s*(?P<unit>{_UNIT})",
    re.IGNORECASE,
)
_PERCENTAGE = re.compile(
    rf"(?<![A-Za-z0-9_.])(?P<value>{_NUMBER})\s*(?:%|percent\b)",
    re.IGNORECASE,
)
_RATIO = re.compile(
    rf"(?<![A-Za-z0-9_.])(?P<numerator>{_NUMBER})\s*:\s*(?P<denominator>{_NUMBER})(?![A-Za-z0-9_.])"
)
_CURRENCY = re.compile(
    rf"(?<![A-Za-z0-9])(?P<currency>INR|USD|EUR|GBP|₹|\$|€|£)\s*"
    rf"(?P<value>{_NUMBER})\s*(?P<scale>crore|lakh|million|billion|thousand|[KMB])?"
    rf"(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_FULL_DATE = re.compile(
    r"\b(?P<day>0?[1-9]|[12]\d|3[01])\s+"
    r"(?P<month>January|February|March|April|May|June|July|August|September|October|November|December)\s+"
    r"(?P<year>\d{4})\b",
    re.IGNORECASE,
)
_ISO_DATE = re.compile(r"\b(?P<year>\d{4})-(?P<month>0[1-9]|1[0-2])-(?P<day>0[1-9]|[12]\d|3[01])\b")
_QUARTER = re.compile(r"\bQ(?P<quarter>[1-4])\s+(?P<year>\d{4})\b", re.IGNORECASE)
_MONTH_PERIOD = re.compile(
    r"\bMonths?\s+(?P<first>\d{1,2})(?:\s*[-–—]\s*(?P<second>\d{1,2}))?\b",
    re.IGNORECASE,
)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_TRL = re.compile(
    r"\b(?:TRL|Technology\s+Readiness\s+Level)\s*:?\s*[- ]?\s*(?P<level>\d{1,2})\b",
    re.IGNORECASE,
)
_VERSION = re.compile(
    r"\b(?:version|ver\.?|v)\s*(?P<version>\d+(?:\.\d+){1,4})\b",
    re.IGNORECASE,
)
_PRODUCT_VERSION = re.compile(
    r"\b(?P<product>(?!Milestone|Level|Phase|Section|Clause|Figure|Table|Appendix)"
    r"[A-Z][A-Za-z0-9]{1,24})\s+(?P<product_version>\d+\.\d+(?:\.\d+){0,2})\b"
)
_STRUCTURE = re.compile(
    r"\b(?P<label>Milestone|Level|Phase|Section|Clause|Figure|Table|Module|Subsystem)\s*[- ]?\s*"
    r"(?P<number>\d+(?:\.\d+)*)\b|\b(?P<appendix>Appendix\s+[A-Z])\b",
    re.IGNORECASE,
)
_ORDINAL = re.compile(r"\b(?:first|second|third|fourth|fifth|\d+(?:st|nd|rd|th))\b", re.IGNORECASE)
_IDENTIFIER_PATTERNS = (
    (
        QuantitativeClaimType.RATING_IDENTIFIER,
        re.compile(
            # Resolution/matrix ratings: 640×512, 640 x 512, and prose form 640 by 512.
            r"\b(?:AES[- ]?\d+|IP\d{2,3}|Class\s+\d+|\d{2,5}\s*(?:[x×]|by)\s*\d{2,5}|"
            r"\d+(?:\.\d+)?x|\d+S)\b|\b\d+(?:\.\d+)?K(?=\s+(?:camera|video|display|resolution))",
            re.IGNORECASE,
        ),
    ),
    (
        QuantitativeClaimType.MODEL_IDENTIFIER,
        # Case-sensitive model codes (MX-1, AB-12). Keep legacy families
        # case-insensitive; do not let [A-Z] with IGNORECASE match "the 5".
        re.compile(
            r"\b(?:C[- ]?\d+[A-Z]?|T[- ]?\d+|Mi[- ]?\d+|Mk\s+(?:I|II|III|IV|V|\d+))\b"
            r"|\b[A-Z]{2,4}-\d{1,4}[A-Z]?\b",
            re.IGNORECASE,
        ),
    ),
    (
        QuantitativeClaimType.IDENTIFIER,
        re.compile(
            r"\b(?:MIL[- ]STD[- ]\d+[A-Z]?|STANAG\s+\d+|DO[- ]\d+|ISO\s+\d+|"
            r"802\.\d+[a-z]*|Wi[- ]Fi\s+\d+|[1-9]G|[A-Z]{2,}(?:/[A-Z0-9-]+){2,})\b",
            re.IGNORECASE,
        ),
    ),
)

_OPERATOR_PREFIXES = (
    (QuantitativeOperator.LTE, re.compile(r"(?:<=|≤|up to|at most|no more than|maximum(?: of)?)\s*$", re.IGNORECASE)),
    (QuantitativeOperator.GTE, re.compile(r"(?:>=|≥|at least|no less than|minimum(?: of)?)\s*$", re.IGNORECASE)),
    (QuantitativeOperator.LT, re.compile(r"(?:<|less than|below)\s*$", re.IGNORECASE)),
    (QuantitativeOperator.GT, re.compile(r"(?:>|more than|greater than|above)\s*$", re.IGNORECASE)),
    (QuantitativeOperator.APPROXIMATE, re.compile(r"(?:approximately|approx\.?|about|around)\s*$", re.IGNORECASE)),
    (QuantitativeOperator.TARGET, re.compile(r"(?:target(?: of)?)\s*$", re.IGNORECASE)),
    (QuantitativeOperator.EQ, re.compile(r"(?:=|exactly)\s*$", re.IGNORECASE)),
)

_CURRENCY_CODES = {"₹": "INR", "$": "USD", "€": "EUR", "£": "GBP"}
_CURRENCY_SCALES = {
    None: Decimal(1),
    "": Decimal(1),
    "thousand": Decimal(1000),
    "k": Decimal(1000),
    "lakh": Decimal(100000),
    "million": Decimal(1000000),
    "m": Decimal(1000000),
    "crore": Decimal(10000000),
    "billion": Decimal(1000000000),
    "b": Decimal(1000000000),
}
_MONTHS = {
    name.casefold(): number
    for number, name in enumerate(
        ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"),
        start=1,
    )
}
_CALENDAR_UNITS = {
    "month": "month",
    "months": "month",
    "quarter": "quarter",
    "quarters": "quarter",
    "year": "year",
    "years": "year",
}
_COUNT_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "in", "is", "of", "on", "or", "that", "the", "this", "to", "was", "were",
    "will", "with",
}
_EXPLICIT_COUNT_NOUNS = {
    "unit", "units", "prototype", "prototypes", "facility", "facilities",
    "vehicle", "vehicles", "site", "sites", "sensor", "sensors", "motor",
    "motors", "system", "systems", "platform", "platforms", "person",
    "people", "employee", "employees", "team", "teams", "core", "cores",
}
_SEMANTIC_STOPWORDS = _COUNT_STOPWORDS | {
    "about", "above", "approximately", "at", "below", "between", "exactly",
    "maximum", "minimum", "more", "less", "planned", "proposed", "target",
    "verified", "observed", "measured", "achieved", "achieves", "requirement",
    "requirements", "value", "values", "up", "least", "most", "than", "within",
}
_PATH_UNIT_SUFFIXES = {
    "w": "W", "kw": "kW", "v": "V", "a": "A", "wh": "Wh",
    "kwh": "kWh", "hz": "Hz", "mhz": "MHz", "ghz": "GHz",
    "bps": "bps", "mbps": "Mbps", "gbps": "Gbps", "ms": "ms",
    "sec": "second", "secs": "second", "min": "minute", "mins": "minute",
    "h": "hour", "hr": "hour", "hrs": "hour", "m": "m", "km": "km",
    "kg": "kg", "pa": "Pa", "bar": "bar", "rpm": "rpm",
}


class QuantitativeClaimProvenanceEngine:
    """Extract and match claims against one pre-indexed selected-fact universe."""

    engine_name = "Quantitative Claim Provenance Engine V1"

    def build_evidence_index(
        self,
        *,
        selected_facts: Mapping[str, Any],
        slot: SlotContract,
        derivation_rules: Sequence[ApprovedDerivationRule] = (),
    ) -> QuantitativeEvidenceIndex:
        facts: list[QuantitativeFactEvidence] = []
        declared_units = _declared_unit_contexts(selected_facts)
        flattened = _flatten_selected_facts(selected_facts)
        selected_fact_paths = tuple(path for path, _ in flattened)
        for path, value in flattened:
            text = _fact_text(value)
            claims = self.extract_claims(text, source_is_fact=True, semantic_hint=path)
            inferred_unit = _inferred_fact_unit(path, value, declared_units)
            if (
                inferred_unit is not None
                and not any(claim.claim_type is not QuantitativeClaimType.OTHER for claim in claims)
            ):
                claims = self.extract_claims(
                    f"{text} {inferred_unit}",
                    source_is_fact=True,
                    semantic_hint=path,
                )
            for claim in claims:
                facts.append(QuantitativeFactEvidence(fact_path=path, source_text=text, claim=claim))
        by_type_lists: dict[QuantitativeClaimType, list[QuantitativeFactEvidence]] = defaultdict(list)
        identifiers: dict[str, list[QuantitativeFactEvidence]] = defaultdict(list)
        for item in facts:
            by_type_lists[item.claim.claim_type].append(item)
            if item.claim.identifier_value:
                identifiers[_normalize_identifier(item.claim.identifier_value)].append(item)
        facts_tuple = tuple(facts)
        preliminary = QuantitativeEvidenceIndex(
            facts=facts_tuple,
            by_type={key: tuple(value) for key, value in by_type_lists.items()},
            by_identifier={key: tuple(value) for key, value in identifiers.items()},
            derived_results=(),
            selected_fact_paths=selected_fact_paths,
        )
        derived = tuple(
            result
            for rule in derivation_rules
            if (result := _evaluate_derivation(rule, preliminary)) is not None
        )
        return QuantitativeEvidenceIndex(
            facts=preliminary.facts,
            by_type=preliminary.by_type,
            by_identifier=preliminary.by_identifier,
            derived_results=derived,
            selected_fact_paths=selected_fact_paths,
        )

    def validate(
        self,
        *,
        narrative: str,
        selected_facts: Mapping[str, Any],
        slot: SlotContract,
        evidence_index: QuantitativeEvidenceIndex | None = None,
        derivation_rules: Sequence[ApprovedDerivationRule] = (),
    ) -> QuantitativeValidationResult:
        index = evidence_index or self.build_evidence_index(
            selected_facts=selected_facts,
            slot=slot,
            derivation_rules=derivation_rules,
        )
        claims = self.extract_claims(narrative, source_is_fact=False)
        return QuantitativeValidationResult(
            claims=tuple(self._match_claim(claim, index, slot) for claim in claims)
        )

    def extract_claims(
        self,
        text: str,
        *,
        source_is_fact: bool = False,
        semantic_hint: str | None = None,
    ) -> tuple[QuantitativeClaim, ...]:
        if not isinstance(text, str):
            raise TypeError("quantitative claim input must be text")
        claims: list[QuantitativeClaim] = []
        occupied: list[tuple[int, int]] = []

        def available(start: int, end: int) -> bool:
            return not any(start < used_end and end > used_start for used_start, used_end in occupied)

        def add(claim: QuantitativeClaim | None, raw_span: tuple[int, int]) -> None:
            if claim is None or not available(*raw_span):
                return
            claims.append(claim)
            occupied.append(raw_span)

        for match in _FULL_DATE.finditer(text):
            add(_date_claim(text, match, source_is_fact, semantic_hint), match.span())
        for match in _ISO_DATE.finditer(text):
            add(_date_claim(text, match, source_is_fact, semantic_hint), match.span())
        for match in _QUARTER.finditer(text):
            add(_period_claim(text, match, source_is_fact, semantic_hint), match.span())
        for match in _MONTH_PERIOD.finditer(text):
            add(_period_claim(text, match, source_is_fact, semantic_hint), match.span())
        for match in _VERSION.finditer(text):
            add(_identifier_claim(text, match, QuantitativeClaimType.VERSION, source_is_fact, semantic_hint), match.span())
        for match in _PRODUCT_VERSION.finditer(text):
            add(_identifier_claim(text, match, QuantitativeClaimType.VERSION, source_is_fact, semantic_hint), match.span())
        for match in _TRL.finditer(text):
            add(_trl_claim(text, match, source_is_fact, semantic_hint), match.span())
        for claim_type, pattern in _IDENTIFIER_PATTERNS:
            for match in pattern.finditer(text):
                add(_identifier_claim(text, match, claim_type, source_is_fact, semantic_hint), match.span())
        for match in _STRUCTURE.finditer(text):
            add(_structural_claim(text, match, source_is_fact, semantic_hint), match.span())
        for match in _CURRENCY.finditer(text):
            add(_currency_claim(text, match, source_is_fact, semantic_hint), match.span())
        for match in _TOLERANCE.finditer(text):
            add(_bounded_claim(text, match, QuantitativeClaimType.TOLERANCE, source_is_fact, semantic_hint), match.span())
        for match in _RANGE.finditer(text):
            add(_bounded_claim(text, match, QuantitativeClaimType.RANGE, source_is_fact, semantic_hint), match.span())
        for match in _COUNT_PHRASE.finditer(text):
            add(_count_phrase_claim(text, match, source_is_fact, semantic_hint), match.span())
        for match in _RATIO.finditer(text):
            add(_ratio_claim(text, match, source_is_fact, semantic_hint), match.span())
        for match in _PERCENTAGE.finditer(text):
            add(_percentage_claim(text, match, source_is_fact, semantic_hint), match.span())
        for match in _YEAR.finditer(text):
            add(_year_claim(text, match, source_is_fact, semantic_hint), match.span())
        for match in _ORDINAL.finditer(text):
            if (
                match.group(0).casefold() in {"first", "second", "third", "fourth", "fifth"}
                and re.search(r"\d\s*$", text[:match.start()])
            ):
                # A word such as ``second`` is a physical unit in ``1 second``,
                # not an ordinal claim. The general quantity extractor owns it.
                continue
            add(_ordinal_claim(text, match, source_is_fact, semantic_hint), match.span())
        for match in _GENERAL_QUANTITY.finditer(text):
            add(_general_claim(text, match, source_is_fact, semantic_hint), match.span())
        return tuple(sorted(claims, key=lambda item: (item.start_offset, item.end_offset)))

    def _match_claim(
        self,
        claim: QuantitativeClaim,
        index: QuantitativeEvidenceIndex,
        slot: SlotContract,
    ) -> QuantitativeClaimEvidence:
        if claim.claim_type is QuantitativeClaimType.STRUCTURAL_NUMBER:
            direct = _matching_facts(claim, index.by_type.get(claim.claim_type, ()))
            if direct:
                return _supported_evidence(claim, direct)
            if _structure_allowed(claim, slot, index=index):
                return QuantitativeClaimEvidence(
                    claim=claim,
                    match_status=QuantitativeMatchStatus.ALLOWED_STRUCTURE,
                )
            return QuantitativeClaimEvidence(
                claim=claim,
                candidate_fact_paths=tuple(
                    item.fact_path for item in index.by_type.get(claim.claim_type, ())
                ),
                match_status=QuantitativeMatchStatus.UNSUPPORTED,
                rejection_reason="STRUCTURE_NOT_AUTHORIZED_BY_SLOT_OR_SELECTED_FACT",
            )
        if claim.identifier_value is not None:
            candidates = index.by_identifier.get(
                _normalize_identifier(claim.identifier_value), ()
            )
            direct = _matching_facts(claim, candidates)
            if direct:
                return QuantitativeClaimEvidence(
                    claim=claim,
                    candidate_fact_paths=tuple(item.fact_path for item in candidates),
                    matched_fact_paths=tuple(item.fact_path for item in direct),
                    matched_fact_surfaces=tuple(item.claim.surface_text for item in direct),
                    match_status=QuantitativeMatchStatus.ALLOWED_IDENTIFIER,
                )
            # Identifier key may be present while operator/authority/semantics fail.
            # Reserve IDENTIFIER_ABSENT for true absence from the selected index.
            reason = "IDENTIFIER_ABSENT_FROM_SELECTED_FACTS"
            if candidates and any(
                _values_equivalent(claim, item.claim) for item in candidates
            ):
                if not any(
                    _operator_compatible(item.claim.operator, claim.operator)
                    for item in candidates
                ):
                    reason = "OPERATOR_OR_BOUND_MISMATCH"
                elif not any(
                    _authority_compatible(
                        item.claim.authority_interpretation,
                        claim.authority_interpretation,
                    )
                    for item in candidates
                ):
                    reason = "AUTHORITY_MISMATCH"
                else:
                    reason = "SEMANTIC_CONTEXT_MISMATCH"
            return QuantitativeClaimEvidence(
                claim=claim,
                candidate_fact_paths=tuple(item.fact_path for item in candidates),
                match_status=QuantitativeMatchStatus.UNSUPPORTED,
                rejection_reason=reason,
            )
        if claim.normalized_value is None and claim.claim_type not in {
            QuantitativeClaimType.DATE,
            QuantitativeClaimType.PERIOD,
        }:
            return QuantitativeClaimEvidence(
                claim=claim,
                match_status=QuantitativeMatchStatus.UNRESOLVED,
                rejection_reason="UNSAFE_OR_UNRESOLVED_QUANTITATIVE_UNIT",
            )
        candidates = index.by_type.get(claim.claim_type, ())
        direct = _matching_facts(claim, candidates)
        if direct:
            return _supported_evidence(claim, direct)
        if claim.claim_type in {QuantitativeClaimType.MEASUREMENT, QuantitativeClaimType.DURATION}:
            for derived in index.derived_results:
                if (
                    claim.normalized_unit == derived.normalized_unit
                    and _decimal_from_normalized(claim.normalized_value) == derived.normalized_value
                ):
                    return QuantitativeClaimEvidence(
                        claim=claim,
                        candidate_fact_paths=derived.trace.input_fact_paths,
                        matched_fact_paths=derived.trace.input_fact_paths,
                        match_status=QuantitativeMatchStatus.DERIVED_SUPPORTED,
                        derivation=derived.trace,
                    )
        reason = "NO_AUTHORIZED_SLOT_FACT"
        if candidates and any(_values_equivalent(claim, item.claim) for item in candidates):
            if not any(_operator_compatible(item.claim.operator, claim.operator) for item in candidates):
                reason = "OPERATOR_OR_BOUND_MISMATCH"
            elif not any(_authority_compatible(item.claim.authority_interpretation, claim.authority_interpretation) for item in candidates):
                reason = "FACTUAL_AUTHORITY_UPGRADE"
            else:
                reason = "SEMANTIC_CONTEXT_MISMATCH"
        return QuantitativeClaimEvidence(
            claim=claim,
            candidate_fact_paths=tuple(item.fact_path for item in candidates),
            match_status=QuantitativeMatchStatus.UNSUPPORTED,
            rejection_reason=reason,
        )


def _flatten_selected_facts(
    selected_facts: Mapping[str, Any],
) -> tuple[tuple[str, Any], ...]:
    flattened: list[tuple[str, Any]] = []

    def visit(path: str, value: Any) -> None:
        if isinstance(value, Mapping):
            for key, child in value.items():
                visit(f"{path}.{key}" if path else str(key), child)
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            for index, child in enumerate(value):
                visit(f"{path}[{index}]", child)
        elif value is not None and not isinstance(value, bool):
            flattened.append((path, value))

    for key, value in selected_facts.items():
        visit(str(key), value)
    return tuple(flattened)


def _fact_text(value: Any) -> str:
    if isinstance(value, Decimal):
        return _decimal_text(value)
    return str(value)


def _declared_unit_contexts(selected_facts: Mapping[str, Any]) -> Mapping[str, str]:
    contexts: dict[str, str] = {}

    def visit(path: str, value: Any) -> None:
        if isinstance(value, Mapping):
            declared = value.get("unit")
            if isinstance(declared, str) and _physical_normalization(Decimal(1), declared):
                contexts[path] = declared
            for key, child in value.items():
                visit(f"{path}.{key}" if path else str(key), child)
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            for index, child in enumerate(value):
                visit(f"{path}[{index}]", child)

    visit("", selected_facts)
    return contexts


def _inferred_fact_unit(
    path: str,
    value: Any,
    declared_units: Mapping[str, str],
) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    parents = sorted(
        (
            (prefix, unit)
            for prefix, unit in declared_units.items()
            if prefix and (path == prefix or path.startswith(prefix + ".") or path.startswith(prefix + "["))
        ),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    if parents:
        return parents[0][1]
    leaf = re.sub(r"\[\d+\]", "", path.rsplit(".", 1)[-1]).casefold()
    suffix = leaf.rsplit("_", 1)[-1]
    return _PATH_UNIT_SUFFIXES.get(suffix)


def _parse_number(value: str) -> tuple[Decimal, Fraction | None]:
    compact = value.replace(",", "").strip()
    multiplication = re.fullmatch(
        r"([+-]?\d+(?:\.\d+)?)\s*[×x]\s*10\s*\^\s*([+-]?\d+)",
        compact,
    )
    if multiplication:
        return Decimal(multiplication.group(1)) * (Decimal(10) ** int(multiplication.group(2))), None
    fraction = re.fullmatch(r"([+-]?\d+)\s*/\s*(\d+)", compact)
    if fraction:
        rational = Fraction(int(fraction.group(1)), int(fraction.group(2)))
        return Decimal(rational.numerator) / Decimal(rational.denominator), rational
    try:
        return Decimal(compact), None
    except InvalidOperation as error:
        raise ValueError("invalid deterministic numeric representation") from error


def _decimal_text(value: Decimal) -> str:
    normalized = value.normalize()
    if normalized == normalized.to_integral():
        return format(normalized, "f").split(".", 1)[0]
    return format(normalized, "f").rstrip("0").rstrip(".")


def _decimal_from_normalized(value: str | None) -> Decimal | None:
    try:
        return Decimal(value) if value is not None else None
    except InvalidOperation:
        return None


def _canonical_unit_text(unit: str) -> str:
    compact = re.sub(r"\s+", "", unit.strip())
    compact = compact.replace("²", "**2").replace("³", "**3")
    compact = re.sub(r"(?<=[A-Za-z])([23])(?=$|/)", r"**\1", compact)
    if compact == "Nm":
        return "newton*meter"
    if compact.casefold() in {"°c", "degc"}:
        return "degC"
    return compact


def _physical_normalization(value: Decimal, unit: str) -> tuple[str, str] | None:
    try:
        quantity = _UREG.Quantity(value, _UREG.parse_units(_canonical_unit_text(unit)))
        base = quantity.to_base_units()
    except (UndefinedUnitError, DimensionalityError, ValueError, TypeError):
        return None
    magnitude = base.magnitude
    converted = magnitude if isinstance(magnitude, Decimal) else Decimal(str(magnitude))
    return _decimal_text(converted), str(base.units)


_OPERATOR_SUFFIXES = (
    (QuantitativeOperator.TARGET, re.compile(r"^\s*targets?\b", re.IGNORECASE)),
    (QuantitativeOperator.APPROXIMATE, re.compile(r"^\s*(?:approximately|approx\.?)\b", re.IGNORECASE)),
)


def _operator_and_start(
    text: str, start: int, end: int | None = None
) -> tuple[QuantitativeOperator, int]:
    prefix_start = max(0, start - 40)
    prefix = text[prefix_start:start]
    for operator, pattern in _OPERATOR_PREFIXES:
        match = pattern.search(prefix)
        if match:
            return operator, prefix_start + match.start()
    # ``95 kg target`` / ``4-hour target`` place the operator after the quantity.
    if end is not None:
        suffix = text[end:end + 24]
        for operator, pattern in _OPERATOR_SUFFIXES:
            if pattern.search(suffix):
                return operator, start
    return QuantitativeOperator.EQ, start


def _authority(text: str, *, source_is_fact: bool) -> QuantitativeAuthority:
    folded = text.casefold()
    if re.search(r"\b(?:proposed|proposal|intended|candidate)\b", folded):
        return QuantitativeAuthority.PROPOSED
    if re.search(r"\btarget(?:s|ed|ing)?\b", folded):
        return QuantitativeAuthority.TARGET
    if re.search(r"\b(?:planned|scheduled)\b", folded):
        return QuantitativeAuthority.PLANNED
    if re.search(r"\b(?:estimated|approximately|about|around)\b", folded):
        return QuantitativeAuthority.ESTIMATED
    if re.search(r"\b(?:maximum|max(?:imum)?|up to|at most)\b", folded):
        return QuantitativeAuthority.MAXIMUM
    if re.search(r"\b(?:minimum|min(?:imum)?|at least)\b", folded):
        return QuantitativeAuthority.MINIMUM
    if re.search(r"\b(?:observed|measured|achieved|achieves|demonstrated|actual)\b", folded):
        return QuantitativeAuthority.OBSERVED
    if re.search(r"\bverified\b", folded):
        return QuantitativeAuthority.VERIFIED
    return QuantitativeAuthority.VERIFIED if source_is_fact else QuantitativeAuthority.UNSPECIFIED


_AUTHORITY_MARKERS = (
    (QuantitativeAuthority.PROPOSED, re.compile(r"\b(?:proposed|proposal|intended|candidate)\b", re.I)),
    (QuantitativeAuthority.TARGET, re.compile(r"\btarget(?:s|ed|ing)?\b", re.I)),
    (QuantitativeAuthority.PLANNED, re.compile(r"\b(?:planned|scheduled)\b", re.I)),
    (QuantitativeAuthority.ESTIMATED, re.compile(r"\b(?:estimated|approximately|about|around)\b", re.I)),
    (QuantitativeAuthority.MAXIMUM, re.compile(r"\b(?:maximum|max(?:imum)?|up to|at most)\b", re.I)),
    (QuantitativeAuthority.MINIMUM, re.compile(r"\b(?:minimum|min(?:imum)?|at least)\b", re.I)),
    (QuantitativeAuthority.OBSERVED, re.compile(r"\b(?:observed|measured|achieved|achieves|demonstrated|actual)\b", re.I)),
    (QuantitativeAuthority.VERIFIED, re.compile(r"\bverified\b", re.I)),
)


def _authority_for_claim(
    text: str, start: int, end: int, *, source_is_fact: bool
) -> QuantitativeAuthority:
    clause, clause_start = _claim_clause(text, start, end)
    local_start = start - clause_start
    local_end = end - clause_start
    matches: list[tuple[int, int, QuantitativeAuthority]] = []
    for priority, (authority, pattern) in enumerate(_AUTHORITY_MARKERS):
        for match in pattern.finditer(clause):
            if match.end() <= local_start:
                distance = local_start - match.end()
            elif match.start() >= local_end:
                # A preposed status normally owns the following claim. Keep
                # postposed forms (``95 kg target``) valid, but do not let an
                # explanatory word after a claim displace its nearby prefix.
                distance = match.start() - local_end + 24
            else:
                distance = 0
            matches.append((distance, priority, authority))
    if matches:
        return min(matches, key=lambda item: (item[0], item[1]))[2]
    return QuantitativeAuthority.VERIFIED if source_is_fact else QuantitativeAuthority.UNSPECIFIED


_SENTENCE_ABBREVIATIONS = frozenset({
    "vs", "etc", "approx", "fig", "eq", "vol", "cf", "mr", "mrs", "ms", "dr", "st", "no",
})


def _is_sentence_period(text: str, pos: int) -> bool:
    """True for sentence-ending periods; false for abbreviations such as ``vs.``."""
    if pos < 0 or pos >= len(text) or text[pos] != ".":
        return False
    token_start = pos - 1
    while token_start >= 0 and text[token_start].isalpha():
        token_start -= 1
    if text[token_start + 1:pos].casefold() in _SENTENCE_ABBREVIATIONS:
        return False
    return bool(re.match(r"\.\s+[A-Z]", text[pos:pos + 3]))


def _sentence(text: str, start: int, end: int) -> str:
    left = 0
    for pos, char in enumerate(text[:start]):
        if char == "\n":
            left = pos + 1
        elif char == "." and _is_sentence_period(text, pos):
            left = pos + 1
    right = len(text)
    for pos in range(end, len(text)):
        char = text[pos]
        if char == "\n":
            right = pos + 1
            break
        if char == "." and _is_sentence_period(text, pos):
            right = pos + 1
            break
    return " ".join(text[left:right].strip().split())


def _context(text: str, start: int, end: int, semantic_hint: str | None) -> tuple[str, str]:
    sentence = _sentence(text, start, end)
    # Keep local claim neighborhood when the evidence sentence is long and dense.
    if len(sentence) <= 180:
        short = sentence
    else:
        local_start = max(0, start - 80)
        local_end = min(len(text), end + 80)
        short = " ".join(text[local_start:local_end].strip().split())
        if len(short) > 180:
            short = short[:177].rstrip() + "..."
    if semantic_hint:
        short = f"{short} [{semantic_hint}]"
    return short, sentence


def _base_claim_fields(
    text: str,
    start: int,
    end: int,
    *,
    source_is_fact: bool,
    semantic_hint: str | None,
    operator: QuantitativeOperator | None = None,
) -> dict[str, Any]:
    resolved_operator, expanded_start = _operator_and_start(text, start, end)
    if operator is not None:
        resolved_operator = operator
        expanded_start = start
    semantic_context, source_sentence = _context(text, expanded_start, end, semantic_hint)
    return {
        "surface_text": text[expanded_start:end],
        "start_offset": expanded_start,
        "end_offset": end,
        "operator": resolved_operator,
        "semantic_context": semantic_context,
        "source_sentence": source_sentence,
        "authority_interpretation": _authority_for_claim(
            text, expanded_start, end, source_is_fact=source_is_fact,
        ),
    }


def _claim_clause(text: str, start: int, end: int) -> tuple[str, int]:
    """Keep status/authority words scoped to the clause owning the claim."""

    left = 0
    for pos, char in enumerate(text[:start]):
        if char in {";", "\n"} or (char == "." and _is_sentence_period(text, pos)):
            left = pos + 1
    right = len(text)
    for pos in range(end, len(text)):
        char = text[pos]
        if char in {";", "\n"} or (char == "." and _is_sentence_period(text, pos)):
            right = pos + 1
            break
    # Preserve offsets within the clause; authority matching does not need the
    # display normalization used by semantic context.
    return text[left:right], left


def _date_claim(text: str, match: re.Match[str], source_is_fact: bool, hint: str | None) -> QuantitativeClaim | None:
    try:
        month = int(match.group("month")) if match.re is _ISO_DATE else _MONTHS[match.group("month").casefold()]
        parsed = date(int(match.group("year")), month, int(match.group("day")))
    except (ValueError, KeyError):
        return None
    return QuantitativeClaim(
        **_base_claim_fields(text, *match.span(), source_is_fact=source_is_fact, semantic_hint=hint),
        claim_type=QuantitativeClaimType.DATE,
        date_value=parsed,
        normalized_value=parsed.isoformat(),
    )


def _period_claim(text: str, match: re.Match[str], source_is_fact: bool, hint: str | None) -> QuantitativeClaim:
    if "quarter" in match.groupdict():
        period = f"Q{match.group('quarter')} {match.group('year')}"
    else:
        period = f"MONTH:{int(match.group('first'))}"
        if match.group("second"):
            period += f"-{int(match.group('second'))}"
    return QuantitativeClaim(
        **_base_claim_fields(text, *match.span(), source_is_fact=source_is_fact, semantic_hint=hint),
        claim_type=QuantitativeClaimType.PERIOD,
        period_value=period,
        normalized_value=period,
    )


def _identifier_claim(
    text: str,
    match: re.Match[str],
    claim_type: QuantitativeClaimType,
    source_is_fact: bool,
    hint: str | None,
) -> QuantitativeClaim:
    identifier = match.group(0)
    return QuantitativeClaim(
        **_base_claim_fields(text, *match.span(), source_is_fact=source_is_fact, semantic_hint=hint),
        claim_type=claim_type,
        identifier_value=identifier,
        normalized_value=_normalize_identifier(identifier),
    )


def _trl_claim(text: str, match: re.Match[str], source_is_fact: bool, hint: str | None) -> QuantitativeClaim:
    level = Decimal(match.group("level"))
    return QuantitativeClaim(
        **_base_claim_fields(text, *match.span(), source_is_fact=source_is_fact, semantic_hint=hint),
        claim_type=QuantitativeClaimType.TRL,
        numeric_value=level,
        normalized_value=_decimal_text(level),
        identifier_value=f"TRL{_decimal_text(level)}",
    )


def _structural_claim(text: str, match: re.Match[str], source_is_fact: bool, hint: str | None) -> QuantitativeClaim:
    surface = match.group(0)
    number = match.group("number")
    numeric = Decimal(number) if number and number.count(".") <= 1 else None
    return QuantitativeClaim(
        **_base_claim_fields(text, *match.span(), source_is_fact=source_is_fact, semantic_hint=hint),
        claim_type=QuantitativeClaimType.STRUCTURAL_NUMBER,
        numeric_value=numeric,
        normalized_value=_normalize_identifier(surface),
        identifier_value=surface,
    )


def _currency_claim(text: str, match: re.Match[str], source_is_fact: bool, hint: str | None) -> QuantitativeClaim:
    value, rational = _parse_number(match.group("value"))
    scale = (match.group("scale") or "").casefold()
    normalized = value * _CURRENCY_SCALES[scale]
    code = _CURRENCY_CODES.get(match.group("currency"), match.group("currency").upper())
    fields = _base_claim_fields(text, *match.span(), source_is_fact=source_is_fact, semantic_hint=hint)
    return QuantitativeClaim(
        **fields,
        claim_type=QuantitativeClaimType.CURRENCY,
        numeric_value=value,
        normalized_value=_decimal_text(normalized),
        normalized_unit=code,
        currency=code,
        numerator=rational.numerator if rational else None,
        denominator=rational.denominator if rational else None,
    )


def _bounded_claim(
    text: str,
    match: re.Match[str],
    claim_type: QuantitativeClaimType,
    source_is_fact: bool,
    hint: str | None,
) -> QuantitativeClaim:
    first_name, second_name, operator = (
        ("value", "tolerance", QuantitativeOperator.PLUS_MINUS)
        if claim_type is QuantitativeClaimType.TOLERANCE
        else ("low", "high", QuantitativeOperator.RANGE)
    )
    first, _ = _parse_number(match.group(first_name))
    second, _ = _parse_number(match.group(second_name))
    unit = match.group("unit")
    normalized_first = _physical_normalization(first, unit)
    normalized_second = _physical_normalization(second, unit)
    normalized_value = normalized_first[0] if normalized_first else None
    normalized_unit = normalized_first[1] if normalized_first else None
    secondary_value = Decimal(normalized_second[0]) if normalized_second else None
    return QuantitativeClaim(
        **_base_claim_fields(
            text, *match.span(), source_is_fact=source_is_fact,
            semantic_hint=hint, operator=operator,
        ),
        claim_type=claim_type,
        numeric_value=first,
        secondary_value=second,
        unit=unit,
        normalized_value=normalized_value,
        normalized_unit=normalized_unit,
        period_value=(
            f"{normalized_value}:{_decimal_text(secondary_value)}"
            if normalized_value is not None and secondary_value is not None else None
        ),
    )


def _ratio_claim(text: str, match: re.Match[str], source_is_fact: bool, hint: str | None) -> QuantitativeClaim:
    numerator_value, _ = _parse_number(match.group("numerator"))
    denominator_value, _ = _parse_number(match.group("denominator"))
    if numerator_value != numerator_value.to_integral() or denominator_value != denominator_value.to_integral():
        normalized = numerator_value / denominator_value
        numerator = denominator = None
    else:
        ratio = Fraction(int(numerator_value), int(denominator_value))
        numerator, denominator = ratio.numerator, ratio.denominator
        normalized = Decimal(numerator) / Decimal(denominator)
    return QuantitativeClaim(
        **_base_claim_fields(text, *match.span(), source_is_fact=source_is_fact, semantic_hint=hint),
        claim_type=QuantitativeClaimType.RATIO,
        numeric_value=numerator_value,
        secondary_value=denominator_value,
        normalized_value=_decimal_text(normalized),
        numerator=numerator,
        denominator=denominator,
    )


def _count_phrase_claim(
    text: str,
    match: re.Match[str],
    source_is_fact: bool,
    hint: str | None,
) -> QuantitativeClaim:
    value, rational = _parse_number(match.group("number"))
    phrase = match.group("unit")
    noun = phrase.split()[-1]
    return QuantitativeClaim(
        **_base_claim_fields(
            text,
            *match.span(),
            source_is_fact=source_is_fact,
            semantic_hint=hint,
        ),
        claim_type=QuantitativeClaimType.COUNT,
        numeric_value=value,
        normalized_value=_decimal_text(value),
        normalized_unit=_stem_noun(noun),
        unit=phrase,
        numerator=rational.numerator if rational else None,
        denominator=rational.denominator if rational else None,
    )


def _percentage_claim(text: str, match: re.Match[str], source_is_fact: bool, hint: str | None) -> QuantitativeClaim:
    value, rational = _parse_number(match.group("value"))
    return QuantitativeClaim(
        **_base_claim_fields(text, *match.span(), source_is_fact=source_is_fact, semantic_hint=hint),
        claim_type=QuantitativeClaimType.PERCENTAGE,
        numeric_value=value,
        normalized_value=_decimal_text(value),
        normalized_unit="percent",
        unit="%",
        numerator=rational.numerator if rational else None,
        denominator=rational.denominator if rational else None,
    )


def _year_claim(text: str, match: re.Match[str], source_is_fact: bool, hint: str | None) -> QuantitativeClaim:
    value = Decimal(match.group(0))
    return QuantitativeClaim(
        **_base_claim_fields(text, *match.span(), source_is_fact=source_is_fact, semantic_hint=hint),
        claim_type=QuantitativeClaimType.YEAR,
        numeric_value=value,
        normalized_value=_decimal_text(value),
    )


def _ordinal_claim(text: str, match: re.Match[str], source_is_fact: bool, hint: str | None) -> QuantitativeClaim:
    surface = match.group(0)
    words = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}
    value = words.get(surface.casefold())
    if value is None:
        value = int(re.match(r"\d+", surface).group(0))  # type: ignore[union-attr]
    return QuantitativeClaim(
        **_base_claim_fields(text, *match.span(), source_is_fact=source_is_fact, semantic_hint=hint),
        claim_type=QuantitativeClaimType.ORDINAL,
        numeric_value=Decimal(value),
        normalized_value=str(value),
    )


def _general_claim(text: str, match: re.Match[str], source_is_fact: bool, hint: str | None) -> QuantitativeClaim:
    value, rational = _parse_number(match.group("number"))
    unit = match.group("unit")
    claim_type = QuantitativeClaimType.OTHER
    normalized_value = _decimal_text(value)
    normalized_unit: str | None = None
    if unit:
        folded_unit = unit.casefold().replace(" ", "")
        if folded_unit in _CALENDAR_UNITS:
            claim_type = QuantitativeClaimType.DURATION
            normalized_unit = _CALENDAR_UNITS[folded_unit]
        elif folded_unit in _EXPLICIT_COUNT_NOUNS:
            claim_type = QuantitativeClaimType.COUNT
            normalized_unit = _stem_noun(unit)
        else:
            physical = _physical_normalization(value, unit)
            if physical is not None:
                normalized_value, normalized_unit = physical
                claim_type = (
                    QuantitativeClaimType.DURATION
                    if normalized_unit == "second"
                    else QuantitativeClaimType.MEASUREMENT
                )
            elif _is_count_noun(unit):
                claim_type = QuantitativeClaimType.COUNT
                normalized_unit = _stem_noun(unit)
            else:
                normalized_value = None
    elif hint and re.search(r"(?:count|quantity|number|units?|prototypes?|facilit(?:y|ies))", hint, re.IGNORECASE):
        claim_type = QuantitativeClaimType.COUNT
        normalized_unit = _count_unit_from_hint(hint)
    return QuantitativeClaim(
        **_base_claim_fields(text, *match.span(), source_is_fact=source_is_fact, semantic_hint=hint),
        claim_type=claim_type,
        numeric_value=value,
        normalized_value=normalized_value,
        normalized_unit=normalized_unit,
        unit=unit,
        numerator=rational.numerator if rational else None,
        denominator=rational.denominator if rational else None,
    )


def _is_count_noun(value: str) -> bool:
    folded = value.casefold().strip()
    if folded in _COUNT_STOPWORDS:
        return False
    return bool(re.fullmatch(r"[a-z]+", folded)) and (
        folded.endswith("s")
        or folded in _EXPLICIT_COUNT_NOUNS
    )


def _stem_noun(value: str) -> str:
    folded = value.casefold().strip()
    if folded.endswith("ies") and len(folded) > 4:
        return folded[:-3] + "y"
    if folded.endswith("s") and len(folded) > 3:
        return folded[:-1]
    return folded


def _count_unit_from_hint(hint: str) -> str:
    tokens = re.findall(r"[a-z]+", hint.casefold())
    for token in reversed(tokens):
        if token not in {"count", "quantity", "number", "value"}:
            return _stem_noun(token)
    return "count"


def _normalize_identifier(value: str) -> str:
    folded = value.upper().replace("–", "-").replace("—", "-")
    # Canonicalize resolution separators so × / x / by match across evidence and prose.
    folded = re.sub(r"(\d)\s*(?:×|X|BY)\s*(\d)", r"\1X\2", folded)
    return re.sub(r"[^A-Z0-9]", "", folded)


def _matching_facts(
    claim: QuantitativeClaim,
    candidates: Sequence[QuantitativeFactEvidence],
) -> tuple[QuantitativeFactEvidence, ...]:
    return tuple(
        item
        for item in candidates
        if _values_equivalent(claim, item.claim)
        and _operator_compatible(item.claim.operator, claim.operator)
        and _authority_compatible(
            item.claim.authority_interpretation,
            claim.authority_interpretation,
        )
        and _semantic_compatible(claim, item.claim)
    )


def _values_equivalent(left: QuantitativeClaim, right: QuantitativeClaim) -> bool:
    if left.claim_type is not right.claim_type:
        return False
    if left.identifier_value is not None or right.identifier_value is not None:
        return (
            left.identifier_value is not None
            and right.identifier_value is not None
            and _normalize_identifier(left.identifier_value) == _normalize_identifier(right.identifier_value)
        )
    if left.claim_type is QuantitativeClaimType.DATE:
        return left.date_value == right.date_value
    if left.claim_type is QuantitativeClaimType.PERIOD:
        return left.period_value == right.period_value
    if left.claim_type is QuantitativeClaimType.CURRENCY:
        return left.currency == right.currency and left.normalized_value == right.normalized_value
    if left.claim_type is QuantitativeClaimType.COUNT:
        return (
            left.normalized_value == right.normalized_value
            and left.normalized_unit == right.normalized_unit
        )
    if left.claim_type in {QuantitativeClaimType.RANGE, QuantitativeClaimType.TOLERANCE}:
        return (
            left.normalized_unit == right.normalized_unit
            and left.normalized_value == right.normalized_value
            and left.period_value == right.period_value
        )
    return (
        left.normalized_value is not None
        and left.normalized_value == right.normalized_value
        and left.normalized_unit == right.normalized_unit
    )


def _operator_compatible(fact: QuantitativeOperator, claim: QuantitativeOperator) -> bool:
    if fact is claim:
        return True
    # A verified/exact fact value may be restated as a target without changing
    # the numeric bound (e.g. evidence "6-month window" → "6-month target").
    if fact is QuantitativeOperator.EQ and claim is QuantitativeOperator.TARGET:
        return True
    return False


def _authority_compatible(
    fact: QuantitativeAuthority,
    claim: QuantitativeAuthority,
) -> bool:
    allowed = {
        QuantitativeAuthority.VERIFIED: {
            QuantitativeAuthority.VERIFIED,
            QuantitativeAuthority.OBSERVED,
            QuantitativeAuthority.UNSPECIFIED,
            QuantitativeAuthority.PROPOSED,
            QuantitativeAuthority.TARGET,
            QuantitativeAuthority.PLANNED,
            # Idiomatic softeners ("around", "approximately") are weaker than a
            # verified fact, not an authority upgrade.
            QuantitativeAuthority.ESTIMATED,
        },
        QuantitativeAuthority.OBSERVED: {
            QuantitativeAuthority.OBSERVED,
            QuantitativeAuthority.UNSPECIFIED,
        },
        QuantitativeAuthority.PROPOSED: {
            QuantitativeAuthority.PROPOSED,
            QuantitativeAuthority.TARGET,
            QuantitativeAuthority.PLANNED,
        },
        QuantitativeAuthority.TARGET: {
            QuantitativeAuthority.TARGET,
            QuantitativeAuthority.PROPOSED,
        },
        QuantitativeAuthority.PLANNED: {
            QuantitativeAuthority.PLANNED,
            QuantitativeAuthority.PROPOSED,
        },
        QuantitativeAuthority.ESTIMATED: {
            QuantitativeAuthority.ESTIMATED,
        },
        QuantitativeAuthority.MAXIMUM: {
            QuantitativeAuthority.MAXIMUM,
            QuantitativeAuthority.UNSPECIFIED,
        },
        QuantitativeAuthority.MINIMUM: {
            QuantitativeAuthority.MINIMUM,
            QuantitativeAuthority.UNSPECIFIED,
        },
        QuantitativeAuthority.UNSPECIFIED: {
            QuantitativeAuthority.UNSPECIFIED,
        },
    }
    return claim in allowed[fact]


def _semantic_terms(claim: QuantitativeClaim) -> set[str]:
    surface_terms = set(re.findall(r"[a-z]+", claim.surface_text.casefold()))
    return {
        _stem_noun(token)
        for token in re.findall(r"[a-z]+", claim.semantic_context.casefold())
        if token not in _SEMANTIC_STOPWORDS
        and token not in surface_terms
        and len(token) > 2
        and token not in {"fact", "path"}
    }


def _semantic_compatible(left: QuantitativeClaim, right: QuantitativeClaim) -> bool:
    if left.claim_type is QuantitativeClaimType.COUNT:
        return left.normalized_unit == right.normalized_unit
    if left.claim_type in {
        QuantitativeClaimType.MEASUREMENT,
        QuantitativeClaimType.DURATION,
        QuantitativeClaimType.PERCENTAGE,
        QuantitativeClaimType.CURRENCY,
        QuantitativeClaimType.RANGE,
        QuantitativeClaimType.TOLERANCE,
    }:
        left_terms = _semantic_terms(left)
        right_terms = _semantic_terms(right)
        attributes = {
            "length", "width", "height", "depth", "diameter", "radius",
            "mass", "weight", "speed", "range", "runtime", "duration",
            "capacity", "power", "voltage", "current", "frequency",
        }
        left_attributes = left_terms & attributes
        right_attributes = right_terms & attributes
        if left_attributes and right_attributes:
            return bool(left_attributes & right_attributes)
        return not left_terms or not right_terms or bool(left_terms & right_terms)
    return True


def _surface_key(value: str) -> str:
    normalized = value.casefold().replace("–", "-").replace("—", "-")
    normalized = re.sub(r"(?<=\d)-(?=[a-z°])", " ", normalized)
    return " ".join(normalized.split())


def _supported_evidence(
    claim: QuantitativeClaim,
    matches: Sequence[QuantitativeFactEvidence],
) -> QuantitativeClaimEvidence:
    exact = any(item.claim.surface_text.casefold() == claim.surface_text.casefold() for item in matches)
    normalized_surface = any(_surface_key(item.claim.surface_text) == _surface_key(claim.surface_text) for item in matches)
    same_unit = any(
        _canonical_unit_text(item.claim.unit or "") == _canonical_unit_text(claim.unit or "")
        for item in matches
    )
    if exact:
        status = QuantitativeMatchStatus.EXACT
    elif normalized_surface or same_unit:
        status = QuantitativeMatchStatus.NORMALIZED_EQUIVALENT
    else:
        status = QuantitativeMatchStatus.UNIT_EQUIVALENT
    return QuantitativeClaimEvidence(
        claim=claim,
        candidate_fact_paths=tuple(item.fact_path for item in matches),
        matched_fact_paths=tuple(item.fact_path for item in matches),
        matched_fact_surfaces=tuple(item.claim.surface_text for item in matches),
        match_status=status,
    )


def _structure_allowed(
    claim: QuantitativeClaim,
    slot: SlotContract,
    *,
    index: QuantitativeEvidenceIndex | None = None,
) -> bool:
    semantic = " ".join((
        slot.slot_id.replace("_", " "),
        slot.display_name,
        slot.semantic_role.replace("_", " "),
        slot.purpose,
        *slot.coverage_requirements,
    ))
    if _normalize_identifier(claim.surface_text) in _normalize_identifier(semantic):
        return True
    # Module/Subsystem N is authorized when selected evidence paths name that module
    # (e.g. module_facts.module_5.*), preventing false COUNTs like "5 supports".
    label = (claim.surface_text or "").casefold()
    if (
        index is not None
        and claim.numeric_value is not None
        and (label.startswith("module ") or label.startswith("subsystem "))
    ):
        needle = f"module_{_decimal_text(claim.numeric_value)}"
        paths = index.selected_fact_paths or tuple(item.fact_path for item in index.facts)
        return any(needle in path.replace("-", "_").casefold() for path in paths)
    return False


def _evaluate_derivation(
    rule: ApprovedDerivationRule,
    index: QuantitativeEvidenceIndex,
) -> _DerivedResult | None:
    values: dict[str, Any] = {}
    normalized_inputs: list[str] = []
    input_paths: list[str] = []
    for name, fact_path in rule.input_fact_paths.items():
        candidates = [
            item for item in index.facts
            if item.fact_path == fact_path
            and item.claim.claim_type in {QuantitativeClaimType.MEASUREMENT, QuantitativeClaimType.DURATION}
            and item.claim.normalized_value is not None
            and item.claim.normalized_unit is not None
        ]
        if len(candidates) != 1:
            return None
        claim = candidates[0].claim
        values[name] = _UREG.Quantity(
            Decimal(claim.normalized_value), _UREG.parse_units(claim.normalized_unit)
        )
        normalized_inputs.append(f"{claim.normalized_value} {claim.normalized_unit}")
        input_paths.append(fact_path)
    try:
        tree = ast.parse(rule.expression, mode="eval")
        result = _safe_arithmetic(tree, values)
        if not hasattr(result, "to"):
            result = _UREG.Quantity(result, _UREG.parse_units(rule.output_unit))
        converted = result.to(_UREG.parse_units(rule.output_unit)).to_base_units()
    except (SyntaxError, ValueError, TypeError, ZeroDivisionError, DimensionalityError, UndefinedUnitError):
        return None
    magnitude = converted.magnitude
    numeric = magnitude if isinstance(magnitude, Decimal) else Decimal(str(magnitude))
    normalized_unit = str(converted.units)
    operation = type(tree.body.op).__name__.upper() if isinstance(tree.body, ast.BinOp) else type(tree.body).__name__.upper()
    trace = DerivedClaimEvidence(
        formula_id=rule.formula_id,
        input_fact_paths=tuple(input_paths),
        normalized_inputs=tuple(normalized_inputs),
        operation=operation,
        calculated_result=f"{_decimal_text(numeric)} {normalized_unit}",
    )
    return _DerivedResult(numeric, normalized_unit, trace)


def _safe_arithmetic(node: ast.AST, names: Mapping[str, Any]) -> Any:
    if sum(1 for _ in ast.walk(node)) > 64:
        raise ValueError("approved derivation is too complex")
    if isinstance(node, ast.Expression):
        return _safe_arithmetic(node.body, names)
    if isinstance(node, ast.Name):
        if node.id not in names:
            raise ValueError("derivation uses an unapproved fact reference")
        return names[node.id]
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError("derivation constants must be numeric")
        return Decimal(str(node.value))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _safe_arithmetic(node.operand, names)
        return value if isinstance(node.op, ast.UAdd) else -value
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)):
        left = _safe_arithmetic(node.left, names)
        right = _safe_arithmetic(node.right, names)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if hasattr(right, "dimensionless") and not right.dimensionless:
            raise ValueError("derivation exponent must be dimensionless")
        exponent = right.magnitude if hasattr(right, "magnitude") else right
        if exponent != exponent.to_integral() or abs(exponent) > 8:
            raise ValueError("derivation exponent is outside the approved bound")
        return left ** int(exponent)
    raise ValueError("derivation contains a forbidden AST node")


__all__ = [
    "ApprovedDerivationRule",
    "DerivedClaimEvidence",
    "QuantitativeAuthority",
    "QuantitativeClaim",
    "QuantitativeClaimEvidence",
    "QuantitativeClaimProvenanceEngine",
    "QuantitativeClaimType",
    "QuantitativeEvidenceIndex",
    "QuantitativeMatchStatus",
    "QuantitativeOperator",
    "QuantitativeValidationResult",
]
