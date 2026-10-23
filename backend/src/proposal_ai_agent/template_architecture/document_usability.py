"""Deterministic whole-document usability assessment over logical destinations.

Assesses semantic destinations — not every physical Word mirror independently.
No LLM judge. No arbitrary minimum-word-count rules.
"""

from __future__ import annotations

import re
from collections import defaultdict
from enum import Enum
from typing import Any, Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from .destination_readiness import is_identity_destination
from .evidence_provenance import (
    EvidenceOrigin,
    RESTRICTED_ORIGINS,
    diagnostic_fixture_phrase_match,
    resolve_path_envelope,
)
from .models import ContentType, SlotContract, TemplatePackage

USABILITY_POLICY_VERSION = "document_usability_v2"

# Versioned duplication thresholds (narrow / defensible).
EXACT_DUP_UNRELATED_MIN_CLUSTER = 3
NORMALIZED_DUP_UNRELATED_MIN_CLUSTER = 3
NEAR_DUP_UNRELATED_MIN_CLUSTER = 5
NEAR_DUP_JACCARD = 0.92
# Same semantic section / shared fact-path candidate family (optional capacity).
SAME_ROLE_EXACT_MIN_CLUSTER = 2
SAME_ROLE_NORMALIZED_MIN_CLUSTER = 2
SAME_ROLE_NEAR_MIN_CLUSTER = 2
SAME_ROLE_NEAR_JACCARD = 0.55

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)?", re.I)
_NEGATIONS = frozenset({"not", "no", "never", "neither", "nor", "without"})
_MODALITY = frozenset(
    {
        "must",
        "shall",
        "may",
        "might",
        "should",
        "could",
        "would",
        "will",
        "can",
        "cannot",
        "planned",
        "estimated",
        "proposed",
        "required",
        "optional",
    }
)


class UsabilityVerdict(str, Enum):
    PASS = "PASS"
    REVIEW = "REVIEW"
    HARD_FAIL = "HARD_FAIL"


class DuplicateCluster(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str  # exact | normalized | near
    representative: str
    slot_ids: tuple[str, ...]
    size: int
    allowed: bool = False
    allowance_reason: str | None = None


class DocumentUsabilityReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_version: str = USABILITY_POLICY_VERSION
    verdict: UsabilityVerdict
    hard_findings: tuple[str, ...] = ()
    review_findings: tuple[str, ...] = ()
    exact_clusters: tuple[DuplicateCluster, ...] = ()
    normalized_clusters: tuple[DuplicateCluster, ...] = ()
    near_clusters: tuple[DuplicateCluster, ...] = ()
    fixture_lineage_slots: tuple[str, ...] = ()
    identity_contamination_slots: tuple[str, ...] = ()
    affected_semantic_destinations: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def _logical_destination_id(slot_id: str) -> str:
    """Collapse physical occurrence mirrors into one logical destination."""
    text = slot_id
    text = re.sub(r"_occ\d+$", "", text)
    text = re.sub(r"_copy\d+$", "", text)
    text = re.sub(r"_physical_\d+$", "", text)
    return text


def _is_repetition_allowed_slot(slot: SlotContract) -> tuple[bool, str | None]:
    role = (slot.semantic_role or "").casefold()
    purpose = (slot.purpose or "").casefold()
    display = (slot.display_name or "").casefold()
    blob = f"{role} {purpose} {display} {slot.slot_id.casefold()}"
    if any(
        marker in blob
        for marker in (
            "header",
            "footer",
            "branding",
            "watermark",
            "letterhead",
            "confidential",
            "legal_boilerplate",
            "copyright",
            "disclaimer",
        )
    ):
        return True, "PACKAGE_OWNED_OR_BRANDING"
    if "_occ" in slot.slot_id and slot.slot_id.rsplit("_occ", 1)[-1].isdigit():
        return True, "PHYSICAL_MIRROR"
    return False, None


def normalize_for_similarity(text: str) -> str:
    """Normalize while preserving numbers, negations, and modality."""
    tokens = _TOKEN_RE.findall(text.casefold())
    kept: list[str] = []
    for token in tokens:
        if token.isdecimal() or any(ch.isdigit() for ch in token):
            kept.append(token)
            continue
        if token in _NEGATIONS or token in _MODALITY:
            kept.append(token)
            continue
        # Drop ultra-common function words only.
        if token in {"a", "an", "the", "of", "to", "in", "on", "for", "and", "or", "as", "by", "with"}:
            continue
        kept.append(token)
    return " ".join(kept)


def _token_set(text: str) -> frozenset[str]:
    return frozenset(normalize_for_similarity(text).split())


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _same_role_family_key(slot: SlotContract) -> tuple[str, ...] | None:
    """Group key for candidates that share one semantic fact family.

    Optional capacity destinations that bind the same required fact path(s)
    (e.g. purpose_1/purpose_2, scope_1..scope_9) are one family. Distinct
    technical sections with different fact paths remain separate so ordinary
    cross-section overlap is not hard-failed.
    """
    if slot.content_type is not ContentType.NARRATIVE:
        return None
    facts = tuple(sorted(str(path) for path in (slot.required_facts or ()) if path))
    if not facts:
        return None
    role = (slot.semantic_role or "").strip().casefold() or "narrative"
    return (role, *facts)


def saturated_optional_slot_ids(
    package: TemplatePackage,
    slot_texts: Mapping[str, str],
    *,
    near_jaccard: float = SAME_ROLE_NEAR_JACCARD,
) -> tuple[str, ...]:
    """Optional BLANK-capacity slots that near-duplicate a kept family member.

    Required primaries are never returned. Used at publish time to blank
    saturated optional candidates without rewriting checkpoint values.
    """
    slot_by_id = {slot.slot_id: slot for slot in package.slot_contracts}
    families: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for slot_id, text in slot_texts.items():
        if not str(text or "").strip():
            continue
        slot = slot_by_id.get(slot_id)
        if slot is None:
            continue
        key = _same_role_family_key(slot)
        if key is None:
            continue
        families[key].append(slot_id)

    suppressed: list[str] = []
    for members in families.values():
        ordered = sorted(
            members,
            key=lambda sid: (0 if slot_by_id[sid].required else 1, sid),
        )
        kept: list[str] = []
        for slot_id in ordered:
            slot = slot_by_id[slot_id]
            raw = str(slot_texts[slot_id])
            token_set = _token_set(raw)
            norm = normalize_for_similarity(raw)
            is_dup = False
            for prior in kept:
                prior_raw = str(slot_texts[prior])
                if raw == prior_raw or norm == normalize_for_similarity(prior_raw):
                    is_dup = True
                    break
                if _jaccard(token_set, _token_set(prior_raw)) >= near_jaccard:
                    is_dup = True
                    break
            if not kept:
                kept.append(slot_id)
                continue
            if is_dup and not slot.required:
                suppressed.append(slot_id)
                continue
            if is_dup and slot.required:
                # Keep required text visible; usability hard-fails the family.
                kept.append(slot_id)
                continue
            kept.append(slot_id)
    return tuple(sorted(dict.fromkeys(suppressed)))


def _cluster_by_key(
    items: Sequence[tuple[str, str, bool, str | None]],
    *,
    kind: str,
    min_size: int,
) -> list[DuplicateCluster]:
    buckets: dict[str, list[tuple[str, bool, str | None]]] = defaultdict(list)
    for slot_id, key, allowed, reason in items:
        if not key:
            continue
        buckets[key].append((slot_id, allowed, reason))
    clusters: list[DuplicateCluster] = []
    for key, members in buckets.items():
        # Deduplicate by logical destination for saturation counting.
        logical = {}
        for slot_id, allowed, reason in members:
            lid = _logical_destination_id(slot_id)
            logical.setdefault(lid, (slot_id, allowed, reason))
        if len(logical) < min_size:
            continue
        all_allowed = all(item[1] for item in logical.values())
        reason = next((item[2] for item in logical.values() if item[2]), None)
        # If every member is an allowed physical mirror of ONE logical id, skip.
        unique_logical = set(logical)
        if len(unique_logical) == 1 and all_allowed:
            continue
        slot_ids = tuple(sorted(item[0] for item in logical.values()))
        clusters.append(
            DuplicateCluster(
                kind=kind,
                representative=key[:180],
                slot_ids=slot_ids,
                size=len(slot_ids),
                allowed=all_allowed and len(unique_logical) <= 1,
                allowance_reason=reason if all_allowed else None,
            )
        )
    return clusters


def assess_document_usability(
    package: TemplatePackage,
    slot_texts: Mapping[str, str],
    *,
    facts: Mapping[str, Any] | None = None,
    production_mode: bool = True,
    slot_fact_paths: Mapping[str, Sequence[str]] | None = None,
) -> DocumentUsabilityReport:
    """Assess generated/reused logical destination texts."""
    facts = facts or {}
    slot_by_id = {slot.slot_id: slot for slot in package.slot_contracts}
    hard: list[str] = []
    review: list[str] = []
    fixture_slots: list[str] = []
    identity_contam: list[str] = []
    affected: list[str] = []

    exact_items: list[tuple[str, str, bool, str | None]] = []
    normalized_items: list[tuple[str, str, bool, str | None]] = []
    texts_for_near: list[tuple[str, str, frozenset[str], bool, str | None]] = []

    for slot_id, text in slot_texts.items():
        if text is None:
            continue
        raw = str(text).strip()
        if not raw:
            continue
        slot = slot_by_id.get(slot_id)
        allowed, allowance = (False, None)
        if slot is not None:
            allowed, allowance = _is_repetition_allowed_slot(slot)
        exact_items.append((slot_id, raw, allowed, allowance))
        normalized_items.append(
            (slot_id, normalize_for_similarity(raw), allowed, allowance)
        )
        texts_for_near.append(
            (slot_id, raw, _token_set(raw), allowed, allowance)
        )

        # Fixture / restricted lineage in production-required content.
        paths = list(slot_fact_paths.get(slot_id, ()) if slot_fact_paths else ())
        if slot is not None:
            paths = paths or list(slot.required_facts)
        restricted_hit = False
        for path in paths:
            env = resolve_path_envelope(facts, path)
            if env.origin in RESTRICTED_ORIGINS:
                restricted_hit = True
                break
        if restricted_hit or diagnostic_fixture_phrase_match(raw):
            fixture_slots.append(slot_id)
            if production_mode and slot is not None and slot.required and not allowed:
                hard.append(f"FORBIDDEN_FIXTURE_LINEAGE:{slot_id}")
                affected.append(slot_id)

        if slot is not None and is_identity_destination(slot):
            if slot.content_type is ContentType.SCALAR and (
                diagnostic_fixture_phrase_match(raw)
                or (raw.count(".") >= 2 and len(raw.split()) >= 18)
            ):
                identity_contam.append(slot_id)
                hard.append(f"IDENTITY_CONTAMINATION:{slot_id}")
                affected.append(slot_id)

    exact_clusters = _cluster_by_key(
        exact_items, kind="exact", min_size=EXACT_DUP_UNRELATED_MIN_CLUSTER
    )
    normalized_clusters = _cluster_by_key(
        normalized_items,
        kind="normalized",
        min_size=NORMALIZED_DUP_UNRELATED_MIN_CLUSTER,
    )

    # Near-duplicate: pairwise high Jaccard among logical destinations.
    near_groups: list[DuplicateCluster] = []
    used: set[str] = set()
    for i, (sid_a, _raw_a, set_a, allow_a, reason_a) in enumerate(texts_for_near):
        if sid_a in used:
            continue
        group = [sid_a]
        allows = [allow_a]
        reasons = [reason_a]
        for sid_b, _raw_b, set_b, allow_b, reason_b in texts_for_near[i + 1 :]:
            if sid_b in used:
                continue
            if _logical_destination_id(sid_a) == _logical_destination_id(sid_b):
                continue
            if _jaccard(set_a, set_b) >= NEAR_DUP_JACCARD:
                group.append(sid_b)
                allows.append(allow_b)
                reasons.append(reason_b)
        logical = {_logical_destination_id(s) for s in group}
        if len(logical) >= NEAR_DUP_UNRELATED_MIN_CLUSTER:
            all_allowed = all(allows)
            near_groups.append(
                DuplicateCluster(
                    kind="near",
                    representative=normalize_for_similarity(texts_for_near[i][1])[:180],
                    slot_ids=tuple(sorted(group)),
                    size=len(logical),
                    allowed=all_allowed,
                    allowance_reason=reasons[0] if all_allowed else None,
                )
            )
            used.update(group)

    for cluster in exact_clusters:
        if cluster.allowed:
            continue
        hard.append(f"EXACT_DUPLICATE_SATURATION:{cluster.size}:{cluster.representative[:60]}")
        affected.extend(cluster.slot_ids)
    for cluster in normalized_clusters:
        if cluster.allowed:
            continue
        # Avoid double-counting when exact already flagged same set.
        hard.append(
            f"NORMALIZED_DUPLICATE_SATURATION:{cluster.size}:{cluster.representative[:60]}"
        )
        affected.extend(cluster.slot_ids)
    for cluster in near_groups:
        if cluster.allowed:
            continue
        if cluster.size >= NEAR_DUP_UNRELATED_MIN_CLUSTER:
            hard.append(
                f"NEAR_DUPLICATE_SATURATION:{cluster.size}:{cluster.representative[:60]}"
            )
            affected.extend(cluster.slot_ids)
        else:
            review.append(
                f"NEAR_DUPLICATE_REVIEW:{cluster.size}:{cluster.representative[:60]}"
            )

    # Same semantic section / shared fact-path candidate saturation (capacity families).
    families: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for slot_id, text in slot_texts.items():
        if not str(text or "").strip():
            continue
        slot = slot_by_id.get(slot_id)
        if slot is None:
            continue
        allowed, _allowance = _is_repetition_allowed_slot(slot)
        if allowed:
            continue
        key = _same_role_family_key(slot)
        if key is None:
            continue
        families[key].append(slot_id)
    for key, members in families.items():
        if len(members) < SAME_ROLE_EXACT_MIN_CLUSTER:
            continue
        exact_buckets: dict[str, list[str]] = defaultdict(list)
        norm_buckets: dict[str, list[str]] = defaultdict(list)
        for slot_id in members:
            raw = str(slot_texts[slot_id]).strip()
            exact_buckets[raw].append(slot_id)
            norm_buckets[normalize_for_similarity(raw)].append(slot_id)
        for bucket in exact_buckets.values():
            if len(bucket) >= SAME_ROLE_EXACT_MIN_CLUSTER:
                hard.append(
                    f"SAME_ROLE_EXACT_DUPLICATE_SATURATION:{len(bucket)}:{key[0]}:{','.join(sorted(bucket)[:4])}"
                )
                affected.extend(bucket)
        for bucket in norm_buckets.values():
            if len(bucket) >= SAME_ROLE_NORMALIZED_MIN_CLUSTER:
                hard.append(
                    f"SAME_ROLE_NORMALIZED_DUPLICATE_SATURATION:{len(bucket)}:{key[0]}:{','.join(sorted(bucket)[:4])}"
                )
                affected.extend(bucket)
        # Near-duplicate saturation inside the family (paraphrase capacity fill).
        unused = set(members)
        for slot_id in members:
            if slot_id not in unused:
                continue
            group = [slot_id]
            set_a = _token_set(str(slot_texts[slot_id]))
            for other in members:
                if other == slot_id or other not in unused:
                    continue
                if _jaccard(set_a, _token_set(str(slot_texts[other]))) >= SAME_ROLE_NEAR_JACCARD:
                    group.append(other)
            if len(group) >= SAME_ROLE_NEAR_MIN_CLUSTER:
                hard.append(
                    f"SAME_ROLE_NEAR_DUPLICATE_SATURATION:{len(group)}:{key[0]}:{','.join(sorted(group)[:4])}"
                )
                affected.extend(group)
                unused.difference_update(group)

    # Small ambiguous clusters → review only.
    for cluster in exact_clusters + normalized_clusters:
        if cluster.allowed:
            continue
        if cluster.size < EXACT_DUP_UNRELATED_MIN_CLUSTER:
            review.append(f"SMALL_DUP_CLUSTER:{cluster.kind}:{cluster.size}")

    hard_u = tuple(dict.fromkeys(hard))
    review_u = tuple(dict.fromkeys(review))
    if hard_u:
        verdict = UsabilityVerdict.HARD_FAIL
    elif review_u:
        verdict = UsabilityVerdict.REVIEW
    else:
        verdict = UsabilityVerdict.PASS

    return DocumentUsabilityReport(
        verdict=verdict,
        hard_findings=hard_u,
        review_findings=review_u,
        exact_clusters=tuple(c for c in exact_clusters if not c.allowed),
        normalized_clusters=tuple(c for c in normalized_clusters if not c.allowed),
        near_clusters=tuple(c for c in near_groups if not c.allowed),
        fixture_lineage_slots=tuple(dict.fromkeys(fixture_slots)),
        identity_contamination_slots=tuple(dict.fromkeys(identity_contam)),
        affected_semantic_destinations=tuple(dict.fromkeys(affected)),
    )


__all__ = [
    "DocumentUsabilityReport",
    "DuplicateCluster",
    "SAME_ROLE_NEAR_JACCARD",
    "USABILITY_POLICY_VERSION",
    "UsabilityVerdict",
    "assess_document_usability",
    "normalize_for_similarity",
    "saturated_optional_slot_ids",
]
