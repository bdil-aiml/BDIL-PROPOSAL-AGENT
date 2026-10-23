"""Shared destination-evidence readiness assessment.

Reusable by application preflight, production generation, resume, FORCE_SLOT
rewrite, and fact correction. Policy lives here once — callers do not duplicate.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Iterable, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from .evidence_provenance import (
    EvidenceOrigin,
    RESTRICTED_ORIGINS,
    diagnostic_fixture_phrase_match,
    production_origin_acceptable,
    resolve_path_envelope,
)
from .models import ContentType, SlotContract, TemplatePackage
from .runtime import FactSelection, FactSelector

READINESS_POLICY_VERSION = "destination_readiness_v1"

GenerationMode = Literal["PRODUCTION", "ARCHITECTURE_CERTIFICATION"]


class DestinationReadinessStatus(str, Enum):
    READY = "READY"
    READY_WITH_ADVISORIES = "READY_WITH_ADVISORIES"
    NEEDS_INPUT = "NEEDS_INPUT"
    ARCHITECTURE_TEST_ONLY = "ARCHITECTURE_TEST_ONLY"
    OMIT_ALLOWED = "OMIT_ALLOWED"


# Generic identity signals — template-agnostic role/path/purpose vocabulary.
_IDENTITY_ROLE_MARKERS = frozenset(
    {
        "document_identity",
        "identity",
        "cover_identity",
        "title_identity",
        "recipient_identity",
        "company_identity",
    }
)
_IDENTITY_PATH_MARKERS = frozenset(
    {
        "project_title",
        "proposal_title",
        "proposal_subtitle",
        "project_name",
        "project_name_short",
        "document_number",
        "programme",
        "programme_code_line",
        "reference",
        "recipient",
        "recipient_channel",
        "recipient_name_title",
        "recipient_jurisdiction",
        "company_name",
        "prepared_by",
        "submission_reference",
        "cin",
        "pan",
        "gstin",
    }
)
_IDENTITY_PURPOSE_MARKERS = frozenset(
    {
        "identity",
        "document identity",
        "cover identity",
        "title",
        "recipient",
        "company identity",
    }
)


class DestinationReadiness(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slot_id: str
    status: DestinationReadinessStatus
    required: bool
    is_identity: bool = False
    human_label: str = ""
    reasons: tuple[str, ...] = ()
    missing_paths: tuple[str, ...] = ()
    restricted_paths: tuple[str, ...] = ()
    advisories: tuple[str, ...] = ()
    origins: Mapping[str, str] = Field(default_factory=dict)


class ReadinessAssessment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_version: str = READINESS_POLICY_VERSION
    generation_mode: GenerationMode
    destinations: tuple[DestinationReadiness, ...]
    structural_complete: bool
    evidence_ready: bool
    can_execute_provider: bool
    blocking: tuple[DestinationReadiness, ...] = ()
    actionable_missing: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def is_identity_destination(slot: SlotContract) -> bool:
    """Generic identity/direct-fact purpose detection.

    Combines binding-owned content type, semantic role, required fact paths,
    and purpose text. Does not rely on a single inconsistent field.
    """
    if slot.application_value is not None:
        # Application-owned metadata (issue/revision/date/document_id) is
        # identity-shaped but system-authored — still protect from narrative
        # contamination of user identity fields below.
        meta_key = getattr(slot.application_value, "metadata_key", None)
        if meta_key in {
            "document_id",
            "document_number",
            "version_number",
            "issue",
            "revision",
            "date",
        }:
            return True
    role = (slot.semantic_role or "").strip().casefold()
    purpose = (slot.purpose or "").strip().casefold()
    if role in _IDENTITY_ROLE_MARKERS or role.endswith("_identity"):
        return True
    if any(marker in purpose for marker in _IDENTITY_PURPOSE_MARKERS):
        # Avoid classifying every "title line inside a module" as document identity
        # unless content is scalar / direct.
        if slot.content_type is ContentType.SCALAR:
            return True
    for path in slot.required_facts:
        leaf = path.split(".")[-1].casefold()
        if leaf in _IDENTITY_PATH_MARKERS or path.casefold() in _IDENTITY_PATH_MARKERS:
            return True
        # Nested identity under shipping/company roots.
        if any(marker in path.casefold() for marker in _IDENTITY_PATH_MARKERS):
            if slot.content_type is ContentType.SCALAR:
                return True
    return False


def human_label_for_slot(slot: SlotContract) -> str:
    name = (slot.display_name or slot.slot_id or "").strip()
    if name:
        return name
    if slot.required_facts:
        leaf = slot.required_facts[0].split(".")[-1].replace("_", " ")
        return leaf[:1].upper() + leaf[1:]
    return slot.slot_id


def _value_looks_narrative_contamination(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if len(text) < 40:
        return False
    # Multi-sentence narrative dumped into an identity scalar.
    sentence_ends = text.count(".") + text.count("!") + text.count("?")
    return sentence_ends >= 2 or len(text.split()) >= 18


def assess_destination(
    slot: SlotContract,
    selection: FactSelection,
    facts: Mapping[str, Any],
    *,
    generation_mode: GenerationMode,
) -> DestinationReadiness:
    label = human_label_for_slot(slot)
    identity = is_identity_destination(slot)
    origins: dict[str, str] = {}
    restricted: list[str] = []
    advisories: list[str] = []
    reasons: list[str] = []

    if selection.action == "BLANK":
        return DestinationReadiness(
            slot_id=slot.slot_id,
            status=DestinationReadinessStatus.OMIT_ALLOWED,
            required=bool(slot.required),
            is_identity=identity,
            human_label=label,
            reasons=("OMISSION_POLICY_BLANK",),
            origins=origins,
        )

    # Application-owned metadata (document number/issue/date) is system-authored.
    if (selection.provenance or {}).get("authority") == "APPLICATION_OWNED":
        return DestinationReadiness(
            slot_id=slot.slot_id,
            status=DestinationReadinessStatus.READY,
            required=bool(slot.required),
            is_identity=identity,
            human_label=label,
            reasons=("APPLICATION_OWNED_METADATA",),
            origins={"authority": "APPLICATION_OWNED"},
        )

    missing = tuple(selection.missing or ())
    if missing:
        status = DestinationReadinessStatus.NEEDS_INPUT
        if not slot.required and slot.omission_policy in {
            "BLANK_IF_MISSING",
            "BLANK_UNUSED_ROW",
        }:
            status = DestinationReadinessStatus.OMIT_ALLOWED
        return DestinationReadiness(
            slot_id=slot.slot_id,
            status=status,
            required=bool(slot.required),
            is_identity=identity,
            human_label=label,
            reasons=("MISSING_REQUIRED_FACTS",),
            missing_paths=missing,
            origins=origins,
        )

    for path, value in (selection.selected or {}).items():
        envelope = resolve_path_envelope(facts, path)
        origins[path] = envelope.origin.value
        # Migration diagnostic: phrase match without stamp → advisory / architecture-only.
        if (
            envelope.origin is EvidenceOrigin.LEGACY_UNKNOWN
            and diagnostic_fixture_phrase_match(value)
        ):
            advisories.append(f"DIAGNOSTIC_FIXTURE_PHRASE:{path}")
            restricted.append(path)
            continue
        if envelope.origin in RESTRICTED_ORIGINS:
            restricted.append(path)
        if identity and _value_looks_narrative_contamination(value):
            reasons.append(f"IDENTITY_NARRATIVE_CONTAMINATION:{path}")
        if identity and diagnostic_fixture_phrase_match(value):
            reasons.append(f"IDENTITY_FIXTURE_CONTAMINATION:{path}")

    if reasons and any(r.startswith("IDENTITY_") for r in reasons):
        if generation_mode == "ARCHITECTURE_CERTIFICATION":
            return DestinationReadiness(
                slot_id=slot.slot_id,
                status=DestinationReadinessStatus.ARCHITECTURE_TEST_ONLY,
                required=bool(slot.required),
                is_identity=identity,
                human_label=label,
                reasons=tuple(dict.fromkeys((*reasons, "RESTRICTED_ORIGIN_ARCHITECTURE_ONLY"))),
                restricted_paths=tuple(dict.fromkeys(restricted)),
                advisories=tuple(advisories),
                origins=origins,
            )
        return DestinationReadiness(
            slot_id=slot.slot_id,
            status=DestinationReadinessStatus.NEEDS_INPUT,
            required=bool(slot.required),
            is_identity=identity,
            human_label=label,
            reasons=tuple(dict.fromkeys(reasons)),
            restricted_paths=tuple(dict.fromkeys(restricted)),
            advisories=tuple(advisories),
            origins=origins,
        )

    if restricted:
        if generation_mode == "ARCHITECTURE_CERTIFICATION":
            return DestinationReadiness(
                slot_id=slot.slot_id,
                status=DestinationReadinessStatus.ARCHITECTURE_TEST_ONLY,
                required=bool(slot.required),
                is_identity=identity,
                human_label=label,
                reasons=("RESTRICTED_ORIGIN_ARCHITECTURE_ONLY",),
                restricted_paths=tuple(dict.fromkeys(restricted)),
                advisories=tuple(advisories),
                origins=origins,
            )
        # Production: restricted origin cannot authorize required content.
        if slot.required:
            return DestinationReadiness(
                slot_id=slot.slot_id,
                status=DestinationReadinessStatus.NEEDS_INPUT,
                required=True,
                is_identity=identity,
                human_label=label,
                reasons=("RESTRICTED_ORIGIN_NOT_PRODUCTION_EVIDENCE",),
                restricted_paths=tuple(dict.fromkeys(restricted)),
                advisories=tuple(advisories),
                origins=origins,
            )
        if slot.omission_policy in {"BLANK_IF_MISSING", "BLANK_UNUSED_ROW"}:
            return DestinationReadiness(
                slot_id=slot.slot_id,
                status=DestinationReadinessStatus.OMIT_ALLOWED,
                required=False,
                is_identity=identity,
                human_label=label,
                reasons=("RESTRICTED_ORIGIN_OPTIONAL_OMIT",),
                restricted_paths=tuple(dict.fromkeys(restricted)),
                advisories=tuple(advisories),
                origins=origins,
            )
        return DestinationReadiness(
            slot_id=slot.slot_id,
            status=DestinationReadinessStatus.NEEDS_INPUT,
            required=False,
            is_identity=identity,
            human_label=label,
            reasons=("RESTRICTED_ORIGIN_NOT_PRODUCTION_EVIDENCE",),
            restricted_paths=tuple(dict.fromkeys(restricted)),
            advisories=tuple(advisories),
            origins=origins,
        )

    # LEGACY_UNKNOWN in production: allow with advisory unless identity.
    legacy_paths = [
        path
        for path, origin in origins.items()
        if origin == EvidenceOrigin.LEGACY_UNKNOWN.value
    ]
    if legacy_paths and generation_mode == "PRODUCTION":
        if identity and slot.required:
            return DestinationReadiness(
                slot_id=slot.slot_id,
                status=DestinationReadinessStatus.NEEDS_INPUT,
                required=True,
                is_identity=True,
                human_label=label,
                reasons=("LEGACY_UNKNOWN_IDENTITY_REQUIRES_USER_EVIDENCE",),
                missing_paths=tuple(legacy_paths),
                advisories=tuple(advisories),
                origins=origins,
            )
        advisories = tuple(
            dict.fromkeys(
                (*advisories, *(f"LEGACY_UNKNOWN_ORIGIN:{p}" for p in legacy_paths))
            )
        )
        return DestinationReadiness(
            slot_id=slot.slot_id,
            status=DestinationReadinessStatus.READY_WITH_ADVISORIES,
            required=bool(slot.required),
            is_identity=identity,
            human_label=label,
            advisories=advisories,
            origins=origins,
        )

    if advisories:
        return DestinationReadiness(
            slot_id=slot.slot_id,
            status=DestinationReadinessStatus.READY_WITH_ADVISORIES,
            required=bool(slot.required),
            is_identity=identity,
            human_label=label,
            advisories=tuple(advisories),
            origins=origins,
        )
    return DestinationReadiness(
        slot_id=slot.slot_id,
        status=DestinationReadinessStatus.READY,
        required=bool(slot.required),
        is_identity=identity,
        human_label=label,
        origins=origins,
    )


def assess_package_readiness(
    package: TemplatePackage,
    facts: Mapping[str, Any],
    *,
    generation_mode: GenerationMode = "PRODUCTION",
    fact_selector: FactSelector | None = None,
    active_slot_ids: Sequence[str] | None = None,
    selections: Mapping[str, FactSelection] | None = None,
) -> ReadinessAssessment:
    """Assess retained destinations after FactSelector selection."""
    selector = fact_selector or FactSelector()
    active = set(active_slot_ids) if active_slot_ids is not None else None
    destinations: list[DestinationReadiness] = []
    structural_missing = False

    for slot in package.slot_contracts:
        if active is not None and slot.slot_id not in active:
            continue
        if selections is not None and slot.slot_id in selections:
            selection = selections[slot.slot_id]
        else:
            selection = selector.select(slot, facts)
        result = assess_destination(
            slot, selection, facts, generation_mode=generation_mode
        )
        destinations.append(result)
        if result.status is DestinationReadinessStatus.NEEDS_INPUT and (
            result.missing_paths and "RESTRICTED" not in " ".join(result.reasons)
        ):
            # Structural absence of required facts.
            if result.required or result.missing_paths:
                if any(
                    r == "MISSING_REQUIRED_FACTS" for r in result.reasons
                ) and result.required:
                    structural_missing = True

    blocking = tuple(
        d
        for d in destinations
        if d.status is DestinationReadinessStatus.NEEDS_INPUT
        and (d.required or d.is_identity)
    )
    # Architecture mode: ARCHITECTURE_TEST_ONLY is executable.
    if generation_mode == "ARCHITECTURE_CERTIFICATION":
        can_execute = not any(
            d.status is DestinationReadinessStatus.NEEDS_INPUT and d.required
            for d in destinations
        )
        evidence_ready = can_execute
    else:
        # Production cannot execute when required destinations need input,
        # including restricted-origin and identity contamination.
        can_execute = not blocking
        evidence_ready = can_execute

    # Structural completeness: no required MISSING_REQUIRED_FACTS.
    structural_complete = not any(
        d.required
        and d.status is DestinationReadinessStatus.NEEDS_INPUT
        and "MISSING_REQUIRED_FACTS" in d.reasons
        for d in destinations
    )
    if structural_missing:
        structural_complete = False

    actionable = tuple(
        dict.fromkeys(
            d.human_label or d.slot_id
            for d in blocking
        )
    )
    return ReadinessAssessment(
        generation_mode=generation_mode,
        destinations=tuple(destinations),
        structural_complete=structural_complete,
        evidence_ready=evidence_ready,
        can_execute_provider=can_execute,
        blocking=blocking,
        actionable_missing=actionable,
    )


def readiness_fingerprint_material(assessment: ReadinessAssessment) -> dict[str, Any]:
    """Material folded into request fingerprints so policy changes bust reuse."""
    return {
        "readiness_policy_version": assessment.policy_version,
        "generation_mode": assessment.generation_mode,
        "blocking_slot_ids": [d.slot_id for d in assessment.blocking],
        "can_execute_provider": assessment.can_execute_provider,
    }


__all__ = [
    "DestinationReadiness",
    "DestinationReadinessStatus",
    "GenerationMode",
    "READINESS_POLICY_VERSION",
    "ReadinessAssessment",
    "assess_destination",
    "assess_package_readiness",
    "human_label_for_slot",
    "is_identity_destination",
    "readiness_fingerprint_material",
]
