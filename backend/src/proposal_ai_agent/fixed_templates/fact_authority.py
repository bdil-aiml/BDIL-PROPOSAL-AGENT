"""Closed, property-aware factual authority contracts for Phase 4C.4.

This dormant module defines what may be treated as true by later generation
validation. Historical retrieval, model output, and style contracts have no
authority type or adapter here.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from enum import Enum
from hashlib import sha256
import json
from math import isfinite
import re
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from .generation_contracts import ApplicationSlotValue, StructuredUserFact


_PROPERTY_PATTERN = r"^[a-z][a-z0-9_]{0,127}$"
_SLOT_PATTERN = r"^[a-z][a-z0-9_]{0,127}$"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_AUTHORITY_ID_PATTERN = r"^fa_[0-9a-f]{32}$"
_INPUT_ID_PATTERN = r"^fi_[0-9a-f]{32}$"
_LEDGER_ID_PATTERN = r"^fal_[0-9a-f]{32}$"
_RULE_ID_PATTERN = r"^[A-Z][A-Z0-9_]*(?::[a-z][a-z0-9_]*)?$"


class _FrozenContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FactAuthorityType(str, Enum):
    USER_FACT = "USER_FACT"
    APPLICATION_OWNED = "APPLICATION_OWNED"
    DETERMINISTIC_CALCULATION = "DETERMINISTIC_CALCULATION"
    APPROVED_STRUCTURED_FACT = "APPROVED_STRUCTURED_FACT"


class FactSourceKind(str, Enum):
    USER_INPUT = "USER_INPUT"
    APPLICATION_STATE = "APPLICATION_STATE"
    DETERMINISTIC_RULE = "DETERMINISTIC_RULE"
    APPROVED_STRUCTURED_SOURCE = "APPROVED_STRUCTURED_SOURCE"


class FactValueKind(str, Enum):
    STRING = "STRING"
    INTEGER = "INTEGER"
    DECIMAL = "DECIMAL"


class FactUnit(str, Enum):
    NONE = "NONE"
    HOUR = "h"
    MINUTE = "min"
    WATT = "W"
    KILOWATT = "kW"
    KILOGRAM = "kg"
    GRAM = "g"
    MILLIMETRE = "mm"
    CENTIMETRE = "cm"
    METRE = "m"
    VOLT = "V"
    AMPERE = "A"
    PERCENT = "%"


class SlotScopeMode(str, Enum):
    GLOBAL = "GLOBAL"
    SPECIFIC = "SPECIFIC"


class DeterministicRoundingRule(str, Enum):
    EXACT_NO_ROUNDING = "EXACT_NO_ROUNDING"


class FactAuthorityError(ValueError):
    """A factual authority contract or ledger invariant failed closed."""


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def _normalized_decimal(value: Decimal) -> Decimal:
    if not value.is_finite():
        raise ValueError("decimal fact value must be finite")
    if value == 0:
        return Decimal(0)
    return value.normalize()


class FactValue(_FrozenContract):
    """Closed representation of the primitive factual values currently needed."""

    kind: FactValueKind
    string_value: StrictStr | None = Field(default=None, min_length=1)
    integer_value: StrictInt | None = None
    decimal_value: Decimal | None = None

    @field_validator("decimal_value", mode="before")
    @classmethod
    def require_decimal(cls, value: object) -> object:
        if value is not None and type(value) is not Decimal:
            raise ValueError("decimal_value must be a Decimal")
        return value

    @field_validator("decimal_value")
    @classmethod
    def normalize_decimal(cls, value: Decimal | None) -> Decimal | None:
        return None if value is None else _normalized_decimal(value)

    @model_validator(mode="after")
    def validate_shape(self) -> "FactValue":
        present = {
            FactValueKind.STRING: self.string_value is not None,
            FactValueKind.INTEGER: self.integer_value is not None,
            FactValueKind.DECIMAL: self.decimal_value is not None,
        }
        if sum(present.values()) != 1 or not present[self.kind]:
            raise ValueError("exactly the value field selected by kind must be present")
        if self.string_value is not None and self.string_value != self.string_value.strip():
            raise ValueError("string fact values must be normalized without surrounding whitespace")
        return self

    @classmethod
    def string(cls, value: str) -> "FactValue":
        return cls(kind=FactValueKind.STRING, string_value=value)

    @classmethod
    def integer(cls, value: int) -> "FactValue":
        return cls(kind=FactValueKind.INTEGER, integer_value=value)

    @classmethod
    def decimal(cls, value: Decimal | float | str) -> "FactValue":
        if isinstance(value, bool):
            raise ValueError("decimal fact value cannot be boolean")
        if isinstance(value, float) and not isfinite(value):
            raise ValueError("decimal fact value must be finite")
        try:
            converted = value if type(value) is Decimal else Decimal(str(value))
        except (InvalidOperation, ValueError) as error:
            raise ValueError("decimal fact value is invalid") from error
        return cls(kind=FactValueKind.DECIMAL, decimal_value=converted)

    def primitive(self) -> str | int | Decimal:
        if self.kind is FactValueKind.STRING:
            return self.string_value  # type: ignore[return-value]
        if self.kind is FactValueKind.INTEGER:
            return self.integer_value  # type: ignore[return-value]
        return self.decimal_value  # type: ignore[return-value]


class FactSourceProvenance(_FrozenContract):
    """Hashed approved source identity; raw source IDs cannot cross the boundary."""

    source_kind: FactSourceKind
    source_reference_sha256: str = Field(pattern=_SHA256_PATTERN)

    @classmethod
    def from_identifier(
        cls, source_kind: FactSourceKind, source_identifier: str
    ) -> "FactSourceProvenance":
        if not isinstance(source_identifier, str) or not source_identifier.strip():
            raise ValueError("approved source identifier must be non-empty text")
        return cls(
            source_kind=source_kind,
            source_reference_sha256=_digest(source_identifier),
        )


class FactSlotScope(_FrozenContract):
    mode: SlotScopeMode
    slot_ids: tuple[str, ...] = ()

    @field_validator("slot_ids")
    @classmethod
    def canonicalize_slot_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(re.fullmatch(_SLOT_PATTERN, slot_id) is None for slot_id in value):
            raise ValueError("slot scope contains an invalid stable slot ID")
        ordered = tuple(sorted(value))
        if len(ordered) != len(set(ordered)):
            raise ValueError("slot scope contains duplicate slot IDs")
        return ordered

    @model_validator(mode="after")
    def validate_mode(self) -> "FactSlotScope":
        if self.mode is SlotScopeMode.GLOBAL and self.slot_ids:
            raise ValueError("global scope cannot contain slot IDs")
        if self.mode is SlotScopeMode.SPECIFIC and not self.slot_ids:
            raise ValueError("specific scope requires at least one slot ID")
        return self

    @classmethod
    def global_scope(cls) -> "FactSlotScope":
        return cls(mode=SlotScopeMode.GLOBAL)

    @classmethod
    def specific(cls, *slot_ids: str) -> "FactSlotScope":
        return cls(mode=SlotScopeMode.SPECIFIC, slot_ids=slot_ids)

    def permits(self, slot_id: str) -> bool:
        if re.fullmatch(_SLOT_PATTERN, slot_id) is None:
            raise ValueError("slot_id must be a stable slot ID")
        return self.mode is SlotScopeMode.GLOBAL or slot_id in self.slot_ids


class DeterministicDerivation(_FrozenContract):
    rule_id: str = Field(pattern=_RULE_ID_PATTERN)
    input_authority_ids: tuple[str, ...] = Field(min_length=1)
    evidence_sha256: str = Field(pattern=_SHA256_PATTERN)
    rounding_rule: DeterministicRoundingRule = (
        DeterministicRoundingRule.EXACT_NO_ROUNDING
    )

    @field_validator("input_authority_ids")
    @classmethod
    def canonicalize_inputs(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(
            re.fullmatch(f"(?:{_AUTHORITY_ID_PATTERN[1:-1]}|{_INPUT_ID_PATTERN[1:-1]})", item)
            is None
            for item in value
        ):
            raise ValueError("deterministic derivation contains an invalid input ID")
        ordered = tuple(sorted(value))
        if len(ordered) != len(set(ordered)):
            raise ValueError("deterministic derivation input IDs must be unique")
        return ordered


_AUTHORITY_SOURCE_RULES = {
    FactAuthorityType.USER_FACT: FactSourceKind.USER_INPUT,
    FactAuthorityType.APPLICATION_OWNED: FactSourceKind.APPLICATION_STATE,
    FactAuthorityType.DETERMINISTIC_CALCULATION: FactSourceKind.DETERMINISTIC_RULE,
    FactAuthorityType.APPROVED_STRUCTURED_FACT: FactSourceKind.APPROVED_STRUCTURED_SOURCE,
}


class _FactAuthorityPayload(_FrozenContract):
    authority_type: FactAuthorityType
    semantic_property: str = Field(pattern=_PROPERTY_PATTERN)
    source_provenance: FactSourceProvenance
    value: FactValue
    unit: FactUnit = FactUnit.NONE
    exact_preservation: bool = False
    slot_scope: FactSlotScope
    derivation: DeterministicDerivation | None = None

    @model_validator(mode="after")
    def validate_semantics(self) -> "_FactAuthorityPayload":
        expected_source = _AUTHORITY_SOURCE_RULES[self.authority_type]
        if self.source_provenance.source_kind is not expected_source:
            raise ValueError("authority type does not match approved source provenance")
        is_calculation = self.authority_type is FactAuthorityType.DETERMINISTIC_CALCULATION
        if is_calculation != (self.derivation is not None):
            raise ValueError("only deterministic calculations require derivation provenance")
        if self.value.kind is FactValueKind.STRING and self.unit is not FactUnit.NONE:
            raise ValueError("string facts cannot carry measurement units")
        return self

    def canonical_payload_json(self) -> str:
        return _canonical_json(self.model_dump(mode="json"))


class FactAuthorityEntry(_FactAuthorityPayload):
    authority_id: str = Field(pattern=_AUTHORITY_ID_PATTERN)
    authority_sha256: str = Field(pattern=_SHA256_PATTERN)

    @model_validator(mode="after")
    def validate_identity(self) -> "FactAuthorityEntry":
        expected_hash = _digest(self.canonical_payload_json())
        if self.authority_sha256 != expected_hash:
            raise ValueError("authority_sha256 does not match canonical entry contents")
        if self.authority_id != f"fa_{expected_hash[:32]}":
            raise ValueError("authority_id does not correspond to authority_sha256")
        return self

    def canonical_payload_json(self) -> str:
        payload = self.model_dump(
            mode="json", exclude={"authority_id", "authority_sha256"}
        )
        return _canonical_json(payload)

    @classmethod
    def create(cls, **fields: Any) -> "FactAuthorityEntry":
        if "authority_id" in fields or "authority_sha256" in fields:
            raise ValueError("entry identity is derived and cannot be supplied")
        payload = _FactAuthorityPayload.model_validate(fields)
        authority_hash = _digest(payload.canonical_payload_json())
        return cls(
            **payload.model_dump(),
            authority_id=f"fa_{authority_hash[:32]}",
            authority_sha256=authority_hash,
        )


_UNIT_DIMENSIONS: dict[FactUnit, tuple[str, Decimal]] = {
    FactUnit.NONE: ("unitless", Decimal(1)),
    FactUnit.HOUR: ("time", Decimal(60)),
    FactUnit.MINUTE: ("time", Decimal(1)),
    FactUnit.WATT: ("power", Decimal(1)),
    FactUnit.KILOWATT: ("power", Decimal(1000)),
    FactUnit.KILOGRAM: ("mass", Decimal(1000)),
    FactUnit.GRAM: ("mass", Decimal(1)),
    FactUnit.MILLIMETRE: ("length", Decimal(1)),
    FactUnit.CENTIMETRE: ("length", Decimal(10)),
    FactUnit.METRE: ("length", Decimal(1000)),
    FactUnit.VOLT: ("voltage", Decimal(1)),
    FactUnit.AMPERE: ("current", Decimal(1)),
    FactUnit.PERCENT: ("percent", Decimal(1)),
}


def _numeric_value(value: FactValue) -> Decimal | None:
    if value.kind is FactValueKind.INTEGER:
        return Decimal(value.integer_value)  # type: ignore[arg-type]
    if value.kind is FactValueKind.DECIMAL:
        return value.decimal_value
    return None


def _equivalent(
    left_value: FactValue,
    left_unit: FactUnit,
    right_value: FactValue,
    right_unit: FactUnit,
) -> bool:
    if left_value.kind is FactValueKind.STRING or right_value.kind is FactValueKind.STRING:
        return (
            left_value.kind is right_value.kind is FactValueKind.STRING
            and left_unit is right_unit is FactUnit.NONE
            and left_value.string_value == right_value.string_value
        )
    left_dimension, left_factor = _UNIT_DIMENSIONS[left_unit]
    right_dimension, right_factor = _UNIT_DIMENSIONS[right_unit]
    if left_dimension != right_dimension:
        return False
    left_number = _numeric_value(left_value)
    right_number = _numeric_value(right_value)
    if left_number is None or right_number is None:
        return False
    return left_number * left_factor == right_number * right_factor


def _scopes_overlap(left: FactSlotScope, right: FactSlotScope) -> bool:
    if left.mode is SlotScopeMode.GLOBAL or right.mode is SlotScopeMode.GLOBAL:
        return True
    return bool(set(left.slot_ids) & set(right.slot_ids))


def _revalidate_entry(entry: FactAuthorityEntry) -> FactAuthorityEntry:
    if type(entry) is not FactAuthorityEntry:
        raise FactAuthorityError("ledger accepts only FactAuthorityEntry values")
    if set(entry.__dict__) != set(FactAuthorityEntry.model_fields):
        raise FactAuthorityError("authority entry runtime fields do not match its contract")
    try:
        return FactAuthorityEntry.model_validate(entry.model_dump(mode="python"))
    except (TypeError, ValueError) as error:
        raise FactAuthorityError("authority entry failed boundary revalidation") from error


class FactAuthorityLedger(_FrozenContract):
    ledger_id: str = Field(pattern=_LEDGER_ID_PATTERN)
    ledger_sha256: str = Field(pattern=_SHA256_PATTERN)
    entries: tuple[FactAuthorityEntry, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_ledger(self) -> "FactAuthorityLedger":
        rebuilt_entries = tuple(_revalidate_entry(entry) for entry in self.entries)
        if rebuilt_entries != self.entries:
            raise ValueError("ledger entries changed during boundary revalidation")
        if self.entries != tuple(sorted(self.entries, key=lambda entry: entry.authority_id)):
            raise ValueError("ledger entries must be canonically ordered")
        if len(self.entries) != len({entry.authority_id for entry in self.entries}):
            raise ValueError("ledger entries must have unique authority IDs")
        self._validate_conflicts(self.entries)
        expected_hash = _digest(self.canonical_payload_json())
        if self.ledger_sha256 != expected_hash:
            raise ValueError("ledger_sha256 does not match canonical ledger contents")
        if self.ledger_id != f"fal_{expected_hash[:32]}":
            raise ValueError("ledger_id does not correspond to ledger_sha256")
        return self

    def canonical_payload_json(self) -> str:
        payload = self.model_dump(mode="json", exclude={"ledger_id", "ledger_sha256"})
        payload["entries"] = sorted(
            payload["entries"], key=lambda entry: entry["authority_id"]
        )
        return _canonical_json(payload)

    @classmethod
    def create(cls, entries: Sequence[FactAuthorityEntry]) -> "FactAuthorityLedger":
        if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes, bytearray)):
            raise FactAuthorityError("entries must be a sequence of FactAuthorityEntry values")
        supplied = tuple(entries)
        if not supplied:
            raise FactAuthorityError("ledger requires at least one authority entry")
        rebuilt = tuple(_revalidate_entry(entry) for entry in supplied)
        unique = {entry.authority_id: entry for entry in rebuilt}
        ordered = tuple(unique[identifier] for identifier in sorted(unique))
        cls._validate_conflicts(ordered)
        payload = {"entries": [entry.model_dump(mode="json") for entry in ordered]}
        ledger_hash = _digest(_canonical_json(payload))
        return cls(
            ledger_id=f"fal_{ledger_hash[:32]}",
            ledger_sha256=ledger_hash,
            entries=ordered,
        )

    @staticmethod
    def _validate_conflicts(entries: Sequence[FactAuthorityEntry]) -> None:
        for index, left in enumerate(entries):
            for right in entries[index + 1 :]:
                if (
                    left.semantic_property == right.semantic_property
                    and _scopes_overlap(left.slot_scope, right.slot_scope)
                    and not _equivalent(left.value, left.unit, right.value, right.unit)
                ):
                    raise FactAuthorityError(
                        "conflicting authority for the same semantic property and scope"
                    )

    def by_property(self, semantic_property: str) -> tuple[FactAuthorityEntry, ...]:
        if re.fullmatch(_PROPERTY_PATTERN, semantic_property) is None:
            raise ValueError("semantic_property is invalid")
        return tuple(
            entry for entry in self.entries if entry.semantic_property == semantic_property
        )

    def for_slot(self, slot_id: str) -> tuple[FactAuthorityEntry, ...]:
        if re.fullmatch(_SLOT_PATTERN, slot_id) is None:
            raise ValueError("slot_id must be a stable slot ID")
        return tuple(entry for entry in self.entries if entry.slot_scope.permits(slot_id))

    def exact_preservation_facts(self) -> tuple[FactAuthorityEntry, ...]:
        return tuple(entry for entry in self.entries if entry.exact_preservation)

    def deterministic_calculations(self) -> tuple[FactAuthorityEntry, ...]:
        return tuple(
            entry
            for entry in self.entries
            if entry.authority_type is FactAuthorityType.DETERMINISTIC_CALCULATION
        )

    def is_authorized(
        self,
        semantic_property: str,
        value: FactValue | str | int | Decimal | float,
        unit: FactUnit = FactUnit.NONE,
        *,
        slot_id: str | None = None,
    ) -> bool:
        query_value = _fact_value_from_python(value)
        candidates = self.by_property(semantic_property)
        if slot_id is not None:
            candidates = tuple(
                entry for entry in candidates if entry.slot_scope.permits(slot_id)
            )
        return any(
            _equivalent(entry.value, entry.unit, query_value, unit)
            for entry in candidates
        )


def _fact_value_from_python(
    value: FactValue | str | int | Decimal | float,
) -> FactValue:
    if type(value) is FactValue:
        return value
    if type(value) is str:
        return FactValue.string(value)
    if type(value) is int:
        return FactValue.integer(value)
    if type(value) in {Decimal, float}:
        return FactValue.decimal(value)
    raise TypeError("authority values must use an approved primitive type")


def adapt_structured_user_fact(
    fact: StructuredUserFact,
    *,
    semantic_property: str | None = None,
) -> FactAuthorityEntry:
    if type(fact) is not StructuredUserFact:
        raise TypeError("fact must be a StructuredUserFact")
    return FactAuthorityEntry.create(
        authority_type=FactAuthorityType.USER_FACT,
        semantic_property=semantic_property or fact.target_slot_id,
        source_provenance=FactSourceProvenance.from_identifier(
            FactSourceKind.USER_INPUT, fact.fact_id
        ),
        value=FactValue.string(fact.value),
        unit=FactUnit.NONE,
        exact_preservation=fact.preserve_exact,
        slot_scope=FactSlotScope.specific(fact.target_slot_id),
    )


def adapt_application_slot_value(
    value: ApplicationSlotValue,
    *,
    semantic_property: str | None = None,
) -> FactAuthorityEntry:
    if type(value) is not ApplicationSlotValue:
        raise TypeError("value must be an ApplicationSlotValue")
    return FactAuthorityEntry.create(
        authority_type=FactAuthorityType.APPLICATION_OWNED,
        semantic_property=semantic_property or value.slot_id,
        source_provenance=FactSourceProvenance.from_identifier(
            FactSourceKind.APPLICATION_STATE, value.slot_id
        ),
        value=FactValue.string(value.value),
        unit=FactUnit.NONE,
        exact_preservation=True,
        slot_scope=FactSlotScope.specific(value.slot_id),
    )


def adapt_calculation_evidence(
    evidence: object,
    *,
    semantic_property: str,
    allowed_slot_ids: Sequence[str],
) -> FactAuthorityEntry:
    """Adapt existing validated Phase-2D calculation evidence without a cycle."""

    from proposal_ai_agent.phase2d import CalculationEvidence

    if type(evidence) is not CalculationEvidence:
        raise TypeError("evidence must be validated CalculationEvidence")
    if evidence.validation_status != "VALIDATED":
        raise FactAuthorityError("calculation evidence must be VALIDATED")
    if evidence.rounding_rule != "integer watts; no rounding applied":
        raise FactAuthorityError("calculation evidence uses an unapproved rounding rule")
    try:
        unit = FactUnit(evidence.unit)
    except ValueError as error:
        raise FactAuthorityError("calculation evidence uses an unsupported unit") from error
    evidence_payload = {
        "calculation_id": evidence.calculation_id,
        "formula": evidence.formula,
        "operands": dict(evidence.operands),
        "result": evidence.result,
        "rounding_rule": evidence.rounding_rule,
        "unit": evidence.unit,
        "validation_status": evidence.validation_status,
    }
    input_ids = tuple(
        "fi_"
        + _digest(
            _canonical_json(
                {
                    "calculation_id": evidence.calculation_id,
                    "operand": operand,
                    "unit": evidence.unit,
                    "value": operand_value,
                }
            )
        )[:32]
        for operand, operand_value in sorted(evidence.operands.items())
    )
    return FactAuthorityEntry.create(
        authority_type=FactAuthorityType.DETERMINISTIC_CALCULATION,
        semantic_property=semantic_property,
        source_provenance=FactSourceProvenance.from_identifier(
            FactSourceKind.DETERMINISTIC_RULE, evidence.calculation_id
        ),
        value=FactValue.integer(evidence.result),
        unit=unit,
        exact_preservation=True,
        slot_scope=FactSlotScope.specific(*allowed_slot_ids),
        derivation=DeterministicDerivation(
            rule_id=evidence.calculation_id,
            input_authority_ids=input_ids,
            evidence_sha256=_digest(_canonical_json(evidence_payload)),
        ),
    )


__all__ = [
    "DeterministicDerivation",
    "DeterministicRoundingRule",
    "FactAuthorityEntry",
    "FactAuthorityError",
    "FactAuthorityLedger",
    "FactAuthorityType",
    "FactSlotScope",
    "FactSourceKind",
    "FactSourceProvenance",
    "FactUnit",
    "FactValue",
    "FactValueKind",
    "SlotScopeMode",
    "adapt_application_slot_value",
    "adapt_calculation_evidence",
    "adapt_structured_user_fact",
]
