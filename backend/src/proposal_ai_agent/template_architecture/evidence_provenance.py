"""Versioned evidence origin / transform provenance for ProjectFacts values.

Trust decisions use stamped provenance — never string matching as the trust
model. Known historical phrase matching exists only as a migration diagnostic.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Mapping, MutableMapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, model_validator


PROVENANCE_SCHEMA_VERSION = "evidence_provenance_v1"

# Historical certification-fixture phrase (migration diagnostic only).
KNOWN_CERTIFICATION_FIXTURE_PHRASES = frozenset(
    {
        "the platform is proposed.",
        "the platform is proposed",
        "work remains a planned activity pending destination-approved evidence.",
        "work remains a planned activity pending destination-approved evidence",
    }
)


class EvidenceOrigin(str, Enum):
    USER_SUPPLIED = "USER_SUPPLIED"
    CERTIFICATION_FIXTURE = "CERTIFICATION_FIXTURE"
    DEMO_PLACEHOLDER = "DEMO_PLACEHOLDER"
    SYSTEM_FALLBACK = "SYSTEM_FALLBACK"
    LEGACY_UNKNOWN = "LEGACY_UNKNOWN"


class EvidenceTransform(str, Enum):
    ORIGINAL = "ORIGINAL"
    NORMALIZED = "NORMALIZED"
    DERIVED = "DERIVED"


# Origins that must never authorize production-required content.
RESTRICTED_ORIGINS = frozenset(
    {
        EvidenceOrigin.CERTIFICATION_FIXTURE,
        EvidenceOrigin.DEMO_PLACEHOLDER,
        EvidenceOrigin.SYSTEM_FALLBACK,
    }
)

# Origins allowed for architecture/certification mode only.
ARCHITECTURE_ALLOWED_ORIGINS = frozenset(
    {
        EvidenceOrigin.USER_SUPPLIED,
        EvidenceOrigin.CERTIFICATION_FIXTURE,
        EvidenceOrigin.DEMO_PLACEHOLDER,
        EvidenceOrigin.SYSTEM_FALLBACK,
        EvidenceOrigin.LEGACY_UNKNOWN,
    }
)


class EvidenceEnvelope(BaseModel):
    """One path's evidence provenance envelope."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = PROVENANCE_SCHEMA_VERSION
    path: str = Field(min_length=1)
    origin: EvidenceOrigin
    transform: EvidenceTransform = EvidenceTransform.ORIGINAL
    parent_paths: tuple[str, ...] = ()
    builder_id: str | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def _derived_requires_parents(self) -> "EvidenceEnvelope":
        if self.transform is EvidenceTransform.DERIVED and not self.parent_paths:
            raise ValueError("DERIVED evidence requires parent_paths")
        return self

    @property
    def is_restricted(self) -> bool:
        return self.origin in RESTRICTED_ORIGINS

    def as_legacy_label(self) -> str:
        """Compact label compatible with historical Mapping[str, str] provenance."""
        if self.transform is EvidenceTransform.ORIGINAL:
            return self.origin.value
        return f"{self.origin.value}:{self.transform.value}"


def stamp_envelope(
    path: str,
    *,
    origin: EvidenceOrigin,
    transform: EvidenceTransform = EvidenceTransform.ORIGINAL,
    parent_paths: Sequence[str] = (),
    builder_id: str | None = None,
    notes: str | None = None,
) -> EvidenceEnvelope:
    return EvidenceEnvelope(
        path=path,
        origin=origin,
        transform=transform,
        parent_paths=tuple(parent_paths),
        builder_id=builder_id,
        notes=notes,
    )


def parse_legacy_label(path: str, label: Any) -> EvidenceEnvelope:
    """Parse historical provenance map values into an envelope.

    Unknown / missing labels become LEGACY_UNKNOWN — never verified USER_SUPPLIED.
    Caller-supplied text cannot self-declare trusted authority beyond the
    known origin enum vocabulary.
    """
    if label is None:
        return stamp_envelope(path, origin=EvidenceOrigin.LEGACY_UNKNOWN)
    if isinstance(label, Mapping):
        origin_raw = str(label.get("origin") or label.get("source") or "").strip()
        transform_raw = str(label.get("transform") or "ORIGINAL").strip()
        parents = label.get("parent_paths") or label.get("parents") or ()
        try:
            origin = EvidenceOrigin(origin_raw)
        except ValueError:
            origin = EvidenceOrigin.LEGACY_UNKNOWN
        try:
            transform = EvidenceTransform(transform_raw)
        except ValueError:
            transform = EvidenceTransform.ORIGINAL
        parent_tuple = tuple(str(p) for p in parents) if isinstance(parents, (list, tuple)) else ()
        if transform is EvidenceTransform.DERIVED and not parent_tuple:
            transform = EvidenceTransform.ORIGINAL
        return stamp_envelope(
            path,
            origin=origin,
            transform=transform,
            parent_paths=parent_tuple,
            builder_id=str(label.get("builder_id")) if label.get("builder_id") else None,
            notes=str(label.get("notes")) if label.get("notes") else None,
        )
    text = str(label).strip()
    if not text:
        return stamp_envelope(path, origin=EvidenceOrigin.LEGACY_UNKNOWN)
    if ":" in text:
        origin_part, transform_part = text.split(":", 1)
    else:
        origin_part, transform_part = text, "ORIGINAL"
    # Map historical aliases.
    aliases = {
        "USER_INPUT": EvidenceOrigin.USER_SUPPLIED.value,
        "USER": EvidenceOrigin.USER_SUPPLIED.value,
        "FIXTURE": EvidenceOrigin.CERTIFICATION_FIXTURE.value,
        "CERTIFICATION": EvidenceOrigin.CERTIFICATION_FIXTURE.value,
        "DEMO": EvidenceOrigin.DEMO_PLACEHOLDER.value,
        "FALLBACK": EvidenceOrigin.SYSTEM_FALLBACK.value,
        "SYSTEM": EvidenceOrigin.SYSTEM_FALLBACK.value,
        "UNKNOWN": EvidenceOrigin.LEGACY_UNKNOWN.value,
    }
    origin_part = aliases.get(origin_part.upper(), origin_part.upper())
    try:
        origin = EvidenceOrigin(origin_part)
    except ValueError:
        origin = EvidenceOrigin.LEGACY_UNKNOWN
    try:
        transform = EvidenceTransform(transform_part.upper())
    except ValueError:
        transform = EvidenceTransform.ORIGINAL
    return stamp_envelope(path, origin=origin, transform=transform)


def resolve_path_envelope(
    facts: Mapping[str, Any],
    path: str,
    *,
    default_missing: EvidenceOrigin = EvidenceOrigin.LEGACY_UNKNOWN,
) -> EvidenceEnvelope:
    """Resolve provenance for one fact path from a facts mapping.

    Missing historical provenance → LEGACY_UNKNOWN (not USER_SUPPLIED).
    """
    provenance = facts.get("provenance")
    if not isinstance(provenance, Mapping):
        return stamp_envelope(path, origin=default_missing)
    if path in provenance:
        return parse_legacy_label(path, provenance[path])
    # Walk parent path prefixes for collection-level stamps.
    parts = path.split(".")
    for i in range(len(parts) - 1, 0, -1):
        prefix = ".".join(parts[:i])
        if prefix in provenance:
            parent = parse_legacy_label(prefix, provenance[prefix])
            if parent.transform is EvidenceTransform.DERIVED:
                return stamp_envelope(
                    path,
                    origin=parent.origin,
                    transform=EvidenceTransform.DERIVED,
                    parent_paths=parent.parent_paths or (prefix,),
                    builder_id=parent.builder_id,
                    notes=parent.notes,
                )
            # Child inherits origin restrictions from parent stamp.
            return stamp_envelope(
                path,
                origin=parent.origin,
                transform=EvidenceTransform.NORMALIZED
                if parent.transform is EvidenceTransform.NORMALIZED
                else EvidenceTransform.ORIGINAL,
                parent_paths=(prefix,),
                builder_id=parent.builder_id,
                notes=parent.notes,
            )
    return stamp_envelope(path, origin=default_missing)


def inherit_restricted_origin(
    parent: EvidenceEnvelope,
    *,
    path: str,
    transform: EvidenceTransform = EvidenceTransform.DERIVED,
) -> EvidenceEnvelope:
    """Derived facts inherit restrictions from their parents."""
    return stamp_envelope(
        path,
        origin=parent.origin,
        transform=transform,
        parent_paths=(parent.path, *parent.parent_paths),
        builder_id=parent.builder_id,
        notes=parent.notes,
    )


def merge_provenance_maps(
    base: Mapping[str, Any] | None,
    updates: Mapping[str, EvidenceEnvelope | str | Mapping[str, Any]],
) -> dict[str, str]:
    """Merge into legacy Mapping[str, str] form (ProjectFacts compatible)."""
    out: dict[str, str] = {}
    if isinstance(base, Mapping):
        for key, value in base.items():
            env = parse_legacy_label(str(key), value)
            out[str(key)] = env.as_legacy_label()
    for key, value in updates.items():
        if isinstance(value, EvidenceEnvelope):
            out[str(key)] = value.as_legacy_label()
        else:
            out[str(key)] = parse_legacy_label(str(key), value).as_legacy_label()
    return out


def stamp_facts_provenance(
    facts: MutableMapping[str, Any],
    paths: Sequence[str],
    *,
    origin: EvidenceOrigin,
    builder_id: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Stamp origin onto listed paths. Never upgrades existing restricted stamps
    to USER_SUPPLIED. Normalization never upgrades fixture → user."""
    existing = facts.get("provenance")
    current: dict[str, str] = {}
    if isinstance(existing, Mapping):
        for key, value in existing.items():
            current[str(key)] = parse_legacy_label(str(key), value).as_legacy_label()
    for path in paths:
        if path in current and not overwrite:
            prior = parse_legacy_label(path, current[path])
            # Never upgrade restricted → user.
            if prior.origin in RESTRICTED_ORIGINS and origin is EvidenceOrigin.USER_SUPPLIED:
                continue
            if prior.origin is EvidenceOrigin.USER_SUPPLIED and origin in RESTRICTED_ORIGINS:
                # Explicit restricted stamp may replace unverified user claim from caller.
                pass
            elif not overwrite:
                continue
        current[path] = stamp_envelope(
            path, origin=origin, builder_id=builder_id
        ).as_legacy_label()
    facts["provenance"] = current
    return dict(facts)


def collect_leaf_paths(value: Any, prefix: str = "") -> tuple[str, ...]:
    """Collect dotted leaf paths present under a facts subtree."""
    if isinstance(value, Mapping):
        if not value:
            return (prefix,) if prefix else ()
        # Quantity-shaped leaves stay as one path.
        if {"value", "unit", "modality"} <= set(value.keys()):
            return (prefix,) if prefix else ()
        out: list[str] = []
        for key, child in value.items():
            if key == "provenance":
                continue
            child_prefix = f"{prefix}.{key}" if prefix else str(key)
            out.extend(collect_leaf_paths(child, child_prefix))
        return tuple(out)
    if isinstance(value, (list, tuple)):
        if not value:
            return (prefix,) if prefix else ()
        out = []
        for index, child in enumerate(value):
            child_prefix = f"{prefix}.{index}" if prefix else str(index)
            out.extend(collect_leaf_paths(child, child_prefix))
        return tuple(out)
    return (prefix,) if prefix else ()


def diagnostic_fixture_phrase_match(text: Any) -> bool:
    """Migration/diagnostic only — not the trust model."""
    if not isinstance(text, str):
        return False
    normalized = " ".join(text.strip().casefold().split())
    if normalized in KNOWN_CERTIFICATION_FIXTURE_PHRASES:
        return True
    # Soft match for the known certification narrative stem.
    return normalized.startswith("the platform is proposed")


def production_origin_acceptable(origin: EvidenceOrigin) -> bool:
    return origin is EvidenceOrigin.USER_SUPPLIED


def architecture_origin_acceptable(origin: EvidenceOrigin) -> bool:
    return origin in ARCHITECTURE_ALLOWED_ORIGINS


__all__ = [
    "ARCHITECTURE_ALLOWED_ORIGINS",
    "EvidenceEnvelope",
    "EvidenceOrigin",
    "EvidenceTransform",
    "KNOWN_CERTIFICATION_FIXTURE_PHRASES",
    "PROVENANCE_SCHEMA_VERSION",
    "RESTRICTED_ORIGINS",
    "architecture_origin_acceptable",
    "collect_leaf_paths",
    "diagnostic_fixture_phrase_match",
    "inherit_restricted_origin",
    "merge_provenance_maps",
    "parse_legacy_label",
    "production_origin_acceptable",
    "resolve_path_envelope",
    "stamp_envelope",
    "stamp_facts_provenance",
]
