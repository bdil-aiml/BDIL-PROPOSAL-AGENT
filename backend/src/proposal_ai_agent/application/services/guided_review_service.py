"""Guided TemplateReview authoring (application layer).

Seeds a draft TemplateReview from existing public named-token helpers
(``scan_docx_tokens`` / ``propose_destinations`` / ``draft_template_review``).

TemplateRegistrationInspector inventory is shown as candidate context only —
it does not invent BindingIR locators. DOCXs without named tokens cannot be
UI-authored into TemplateReview without inventing bindings (blocked; use
manual JSON attach).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from proposal_ai_agent.template_architecture.models import (
    BindingIR,
    ContentType,
    ReviewedSlot,
    TemplateReview,
)
from proposal_ai_agent.template_architecture.named_token import scan_docx_tokens
from proposal_ai_agent.template_architecture.named_token_rebaseline import (
    draft_template_review,
    propose_destinations,
    sanitize_slot_id,
)
from proposal_ai_agent.template_architecture.registration_inspector import (
    CandidateRegistrationInventory,
)
from proposal_ai_agent.template_architecture.registry import digest_file

from ..auth.users import UserRecord
from ..persistence.db import transaction
from .audit_service import record_audit_event
from .exceptions import raise_app_error
from .template_admin_service import (
    ensure_template_admin_schema,
    get_template_record,
    _workspace,
)

logger = logging.getLogger(__name__)

_SLOT_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_OWNERS = frozenset({"USER_FACT", "APPLICATION_OWNED", "LLM_WORDING"})
_CONTENT_TYPES = frozenset({"narrative", "scalar", "table"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _guided_dir(template_id: str, version: str) -> Path:
    path = _workspace(template_id, version) / "guided_review"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _draft_path(template_id: str, version: str) -> Path:
    return _guided_dir(template_id, version) / "draft_template_review.json"


def _meta_path(template_id: str, version: str) -> Path:
    return _guided_dir(template_id, version) / "ui_meta.json"


def _load_meta(template_id: str, version: str) -> dict[str, Any]:
    path = _meta_path(template_id, version)
    if not path.is_file():
        return {"confirmed": [], "rejected": [], "started_at": None}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"confirmed": [], "rejected": [], "started_at": None}


def _save_meta(template_id: str, version: str, meta: dict[str, Any]) -> None:
    _meta_path(template_id, version).write_text(
        json.dumps(meta, indent=2, sort_keys=True),
        encoding="utf-8",
    )


@dataclass(frozen=True)
class GuidedReviewRow:
    slot_id: str
    display_name: str
    semantic_role: str
    content_type: str
    purpose: str
    required_facts: str
    coverage_requirements: str
    value_owner: str
    package_part: str
    locator_type: str
    token_id: str | None
    binding_summary: str
    required: bool
    confirmed: bool
    min_words: int
    max_words: int
    min_paragraphs: int
    max_paragraphs: int


@dataclass(frozen=True)
class GuidedReviewPage:
    template_id: str
    version: str
    source_hash: str
    current_docx_hash: str
    hash_mismatch: bool
    rows: tuple[GuidedReviewRow, ...]
    inspector_summary: dict[str, Any]
    validation: dict[str, Any] | None
    has_named_tokens: bool
    review_path: str | None
    status: str


def _slot_to_row(slot: ReviewedSlot, *, confirmed: set[str]) -> GuidedReviewRow:
    locator = slot.binding.locator or {}
    token_id = locator.get("token_id")
    return GuidedReviewRow(
        slot_id=slot.slot_id,
        display_name=slot.display_name,
        semantic_role=slot.semantic_role,
        content_type=slot.content_type.value,
        purpose=slot.purpose,
        required_facts=", ".join(slot.required_facts),
        coverage_requirements=", ".join(slot.coverage_requirements),
        value_owner=slot.binding.value_owner,
        package_part=slot.binding.package_part,
        locator_type=slot.binding.locator_type,
        token_id=str(token_id) if token_id else None,
        binding_summary=(
            f"{slot.binding.locator_type} · {slot.binding.operation} · "
            f"{slot.binding.binding_id}"
        ),
        required=slot.required,
        confirmed=slot.slot_id in confirmed,
        min_words=slot.length.min_words,
        max_words=slot.length.max_words,
        min_paragraphs=slot.paragraphs.min,
        max_paragraphs=slot.paragraphs.max,
    )


def _inspector_summary(record_findings: str | None, inventory_path: str | None) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    if record_findings:
        try:
            summary = json.loads(record_findings)
        except json.JSONDecodeError:
            summary = {"raw": record_findings[:400]}
    if inventory_path and Path(inventory_path).is_file():
        try:
            inventory = CandidateRegistrationInventory.model_validate_json(
                Path(inventory_path).read_text(encoding="utf-8")
            )
            summary["candidate_regions"] = [
                {
                    "region_id": region.region_id,
                    "type": region.region_type.value,
                    "classification": region.proposed_classification.value,
                    "status": region.review_status.value,
                    "anchor": region.physical_anchor,
                    "context": region.visible_context[:160],
                    "part": region.package_part,
                }
                for region in inventory.candidate_regions[:200]
            ]
            summary["headings"] = [
                {"text": h.text, "level": h.level, "page_hint": h.page_hint}
                for h in inventory.headings[:80]
            ]
            summary["note"] = (
                "Inspector candidates are contextual only. Named-token bindings "
                "are required to author TemplateReview through this UI."
            )
        except Exception as error:  # noqa: BLE001
            summary["inventory_error"] = str(error)[:200]
    return summary


def seed_guided_review_from_named_tokens(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
    force: bool = False,
) -> TemplateReview:
    """Create/overwrite draft TemplateReview from named tokens in the uploaded DOCX."""
    ensure_template_admin_schema()
    record = get_template_record(template_id, version)
    if record is None or record.source_docx is None or not record.source_docx.is_file():
        raise_app_error(
            "TEMPLATE_NOT_FOUND",
            details={"template_id": template_id, "version": version},
        )
    draft = _draft_path(template_id, version)
    if draft.is_file() and not force:
        return TemplateReview.model_validate_json(draft.read_text(encoding="utf-8"))

    source = record.source_docx
    source_hash = digest_file(source)
    matches = scan_docx_tokens(source)
    if not matches:
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message=(
                "This DOCX has no named tokens ([[TOKEN]] / {{token}}). "
                "Guided review cannot invent BindingIR locators from inspector "
                "regions alone. Attach a manual TemplateReview JSON, or use a "
                "source that contains named tokens."
            ),
            details={"reason": "no_named_tokens", "source_hash": source_hash},
        )

    destinations = propose_destinations(template_id, matches, source_hash)
    seeded = draft_template_review(template_id, source_hash, destinations)
    # Override hardcoded package version from rebaseline helper.
    review = TemplateReview(
        template_id=template_id,
        template_version=version,
        source_template_hash=source_hash,
        reviewed_slots=seeded.reviewed_slots,
        input_contract=seeded.input_contract,
        contract_version=seeded.contract_version,
        generation_blocks=seeded.generation_blocks,
        toc_human_update_required=seeded.toc_human_update_required,
    )
    draft.write_text(
        json.dumps(review.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )
    meta = {
        "confirmed": [],
        "rejected": [],
        "started_at": _utc_now(),
        "source_hash": source_hash,
        "seed": "named_token_rebaseline.propose_destinations",
    }
    _save_meta(template_id, version, meta)
    record_audit_event(
        action="TEMPLATE_REVIEW_STARTED",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"slots": len(review.reviewed_slots), "source_hash": source_hash},
    )
    return review


def load_guided_review_page(*, template_id: str, version: str) -> GuidedReviewPage:
    ensure_template_admin_schema()
    record = get_template_record(template_id, version)
    if record is None or record.source_docx is None:
        raise_app_error(
            "TEMPLATE_NOT_FOUND",
            details={"template_id": template_id, "version": version},
        )
    current_hash = digest_file(record.source_docx)
    draft = _draft_path(template_id, version)
    meta = _load_meta(template_id, version)
    confirmed = set(meta.get("confirmed") or [])
    validation = meta.get("last_validation")

    if not draft.is_file():
        matches = scan_docx_tokens(record.source_docx)
        return GuidedReviewPage(
            template_id=template_id,
            version=version,
            source_hash="",
            current_docx_hash=current_hash,
            hash_mismatch=False,
            rows=(),
            inspector_summary=_inspector_summary(record.findings_json, record.inspection_path),
            validation=None,
            has_named_tokens=bool(matches),
            review_path=record.review_path,
            status=record.status,
        )

    review = TemplateReview.model_validate_json(draft.read_text(encoding="utf-8"))
    hash_mismatch = review.source_template_hash.lower() != current_hash.lower()
    rows = tuple(_slot_to_row(slot, confirmed=confirmed) for slot in review.reviewed_slots)
    return GuidedReviewPage(
        template_id=template_id,
        version=version,
        source_hash=review.source_template_hash,
        current_docx_hash=current_hash,
        hash_mismatch=hash_mismatch,
        rows=rows,
        inspector_summary=_inspector_summary(record.findings_json, record.inspection_path),
        validation=validation if isinstance(validation, dict) else None,
        has_named_tokens=True,
        review_path=record.review_path,
        status=record.status,
    )


def _load_draft(template_id: str, version: str) -> TemplateReview:
    path = _draft_path(template_id, version)
    if not path.is_file():
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Start guided review before editing slots.",
        )
    return TemplateReview.model_validate_json(path.read_text(encoding="utf-8"))


def _write_draft(template_id: str, version: str, review: TemplateReview) -> None:
    _draft_path(template_id, version).write_text(
        json.dumps(review.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )


def update_guided_slot(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
    slot_id: str,
    display_name: str | None = None,
    new_slot_id: str | None = None,
    semantic_role: str | None = None,
    content_type: str | None = None,
    purpose: str | None = None,
    required_facts: str | None = None,
    coverage_requirements: str | None = None,
    value_owner: str | None = None,
    required: bool | None = None,
    table_decision: str | None = None,
    confirm: bool = False,
) -> TemplateReview:
    """Correct supported TemplateReview fields for one destination."""
    record = get_template_record(template_id, version)
    if record is None or record.source_docx is None:
        raise_app_error("TEMPLATE_NOT_FOUND")
    current_hash = digest_file(record.source_docx)
    review = _load_draft(template_id, version)
    if review.source_template_hash.lower() != current_hash.lower():
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Source DOCX hash changed; re-seed guided review before editing.",
            details={"reason": "hash_mismatch"},
        )

    target = next((s for s in review.reviewed_slots if s.slot_id == slot_id), None)
    if target is None:
        raise_app_error("TEMPLATE_REVIEW_REQUIRED", message=f"Unknown slot_id: {slot_id}")

    final_slot_id = (new_slot_id or target.slot_id).strip()
    if not _SLOT_ID_RE.fullmatch(final_slot_id):
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="slot_id must be lowercase snake_case.",
        )
    if final_slot_id != target.slot_id and any(
        s.slot_id == final_slot_id for s in review.reviewed_slots
    ):
        raise_app_error("TEMPLATE_REVIEW_REQUIRED", message="Duplicate slot_id.")

    owner = (value_owner or target.binding.value_owner).strip()
    if owner not in _OWNERS:
        raise_app_error("TEMPLATE_REVIEW_REQUIRED", message="Unsupported value_owner.")

    ctype_raw = (content_type or target.content_type.value).strip().casefold()
    if ctype_raw not in _CONTENT_TYPES:
        raise_app_error("TEMPLATE_REVIEW_REQUIRED", message="Unsupported content_type.")
    ctype = ContentType(ctype_raw)

    facts = tuple(
        part.strip()
        for part in (
            required_facts
            if required_facts is not None
            else ",".join(target.required_facts)
        ).split(",")
        if part.strip()
    )
    # An empty caller string must not discard a reviewer-declared USER_FACT path.
    # Optional slots keep that path so FactSelector can publish a supplied value
    # and omit the paragraph when the value is absent.
    if (
        not facts
        and required_facts is not None
        and owner == "USER_FACT"
        and target.required_facts
    ):
        facts = tuple(target.required_facts)
    coverage = tuple(
        part.strip()
        for part in (
            coverage_requirements
            if coverage_requirements is not None
            else ",".join(target.coverage_requirements)
        ).split(",")
        if part.strip()
    )

    if table_decision is not None and table_decision not in {"SCALAR", "REPEAT"}:
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="table_decision must be SCALAR or REPEAT.",
        )
    loc = dict(target.binding.locator)
    if "source_template_sha256" in loc:
        loc["source_template_sha256"] = review.source_template_hash
    if table_decision is not None:
        if "table_decision" not in loc:
            raise_app_error(
                "TEMPLATE_REVIEW_REQUIRED",
                message="table_decision applies only to a table-resident token.",
            )
        if loc.get("table_decision") == "REPEAT" and table_decision == "SCALAR":
            raise_app_error(
                "TEMPLATE_REVIEW_REQUIRED",
                message="A recognized repeat marker cannot be mapped as a scalar.",
            )
        loc["table_decision"] = table_decision
    classified = target.requirement_classified
    required_value = target.required
    omission = target.omission_policy
    if required is not None:
        classified = True
        required_value = bool(required)
        omission = "NEEDS_INPUT" if required_value else "BLANK_IF_MISSING"
        if "fallback_behavior" in loc:
            loc["fallback_behavior"] = "FAIL" if required_value else "BLANK"
    binding = target.binding.model_copy(
        update={"slot_id": final_slot_id, "value_owner": owner, "locator": loc}
    )
    extras = tuple(
        item.model_copy(
            update={
                "slot_id": final_slot_id,
                "value_owner": owner,
                "locator": {
                    **dict(item.locator),
                    **(
                        {"source_template_sha256": review.source_template_hash}
                        if "source_template_sha256" in item.locator
                        else {}
                    ),
                    **(
                        {"table_decision": table_decision}
                        if table_decision is not None and "table_decision" in item.locator
                        else {}
                    ),
                    **(
                        {"fallback_behavior": "FAIL" if required_value else "BLANK"}
                        if required is not None and "fallback_behavior" in item.locator
                        else {}
                    ),
                },
            }
        )
        for item in target.additional_bindings
    )

    updated = target.model_copy(
        update={
            "slot_id": final_slot_id,
            "display_name": (display_name or target.display_name).strip() or target.display_name,
            "semantic_role": (semantic_role or target.semantic_role).strip() or target.semantic_role,
            "content_type": ctype,
            "purpose": (purpose or target.purpose).strip() or target.purpose,
            "required_facts": facts,
            "coverage_requirements": coverage,
            "binding": binding,
            "additional_bindings": extras,
            "required": required_value,
            "requirement_classified": classified,
            "omission_policy": omission,
        }
    )

    slots = tuple(updated if s.slot_id == slot_id else s for s in review.reviewed_slots)
    review = TemplateReview(
        template_id=review.template_id,
        template_version=review.template_version,
        source_template_hash=review.source_template_hash,
        reviewed_slots=slots,
        input_contract=review.input_contract,
        contract_version=review.contract_version,
        generation_blocks=review.generation_blocks,
        toc_human_update_required=review.toc_human_update_required,
    )
    _write_draft(template_id, version, review)
    meta = _load_meta(template_id, version)
    confirmed = set(meta.get("confirmed") or [])
    if confirm:
        confirmed.discard(slot_id)
        confirmed.add(final_slot_id)
    elif final_slot_id != slot_id and slot_id in confirmed:
        confirmed.discard(slot_id)
        confirmed.add(final_slot_id)
    meta["confirmed"] = sorted(confirmed)
    _save_meta(template_id, version, meta)
    record_audit_event(
        action="TEMPLATE_REVIEW_UPDATED",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"slot_id": final_slot_id, "confirmed": confirm},
    )
    return review


def reject_guided_slot(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
    slot_id: str,
) -> TemplateReview:
    """Remove a false-positive destination from the draft TemplateReview."""
    review = _load_draft(template_id, version)
    remaining = tuple(s for s in review.reviewed_slots if s.slot_id != slot_id)
    if len(remaining) == len(review.reviewed_slots):
        raise_app_error("TEMPLATE_REVIEW_REQUIRED", message="Slot not found.")
    if not remaining:
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Cannot reject the last destination; TemplateReview requires ≥1 slot.",
        )
    updated = TemplateReview(
        template_id=review.template_id,
        template_version=review.template_version,
        source_template_hash=review.source_template_hash,
        reviewed_slots=remaining,
        input_contract=review.input_contract,
        contract_version=review.contract_version,
        generation_blocks=review.generation_blocks,
        toc_human_update_required=review.toc_human_update_required,
    )
    _write_draft(template_id, version, updated)
    meta = _load_meta(template_id, version)
    rejected = list(meta.get("rejected") or [])
    if slot_id not in rejected:
        rejected.append(slot_id)
    confirmed = [c for c in (meta.get("confirmed") or []) if c != slot_id]
    meta["rejected"] = rejected
    meta["confirmed"] = confirmed
    _save_meta(template_id, version, meta)
    record_audit_event(
        action="TEMPLATE_REVIEW_UPDATED",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"rejected_slot_id": slot_id},
    )
    return updated


def add_guided_slot_from_token(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
    token_id: str,
    value_owner: str = "USER_FACT",
) -> TemplateReview:
    """Add a missing destination for a named token still present in the DOCX."""
    record = get_template_record(template_id, version)
    if record is None or record.source_docx is None:
        raise_app_error("TEMPLATE_NOT_FOUND")
    token_id = (token_id or "").strip()
    if not token_id:
        raise_app_error("TEMPLATE_REVIEW_REQUIRED", message="token_id is required.")
    if value_owner not in _OWNERS:
        raise_app_error("TEMPLATE_REVIEW_REQUIRED", message="Unsupported value_owner.")

    source_hash = digest_file(record.source_docx)
    review = _load_draft(template_id, version)
    if review.source_template_hash.lower() != source_hash.lower():
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Source DOCX hash changed; re-seed guided review.",
            details={"reason": "hash_mismatch"},
        )

    matches = scan_docx_tokens(record.source_docx)
    token_matches = tuple(m for m in matches if m.token_id == token_id)
    if not token_matches:
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Named token not found in the uploaded DOCX.",
            details={"token_id": token_id},
        )

    # Re-propose only this token group via full propose then pick new slots.
    destinations = propose_destinations(template_id, token_matches, source_hash)
    if not destinations:
        raise_app_error("TEMPLATE_REVIEW_REQUIRED", message="Could not propose destination for token.")

    existing_ids = {s.slot_id for s in review.reviewed_slots}
    existing_binding_ids = {
        s.binding.binding_id for s in review.reviewed_slots
    }
    for s in review.reviewed_slots:
        existing_binding_ids.update(b.binding_id for b in s.additional_bindings)

    # Use highest binding number to avoid collisions.
    next_num = 1
    for bid in existing_binding_ids:
        try:
            next_num = max(next_num, int(bid.split("_", 1)[1]) + 1)
        except (IndexError, ValueError):
            continue

    new_slots: list[ReviewedSlot] = []
    seeded = draft_template_review(template_id, source_hash, destinations)
    for slot in seeded.reviewed_slots:
        slot_id = slot.slot_id
        if slot_id in existing_ids:
            slot_id = sanitize_slot_id(f"{slot_id}_added")
            while slot_id in existing_ids:
                slot_id = sanitize_slot_id(f"{slot_id}_x")
        # Remap binding ids
        binding_dump = slot.binding.model_dump(mode="python")
        binding_dump["binding_id"] = f"binding_{next_num:03d}"
        binding_dump["slot_id"] = slot_id
        binding_dump["value_owner"] = value_owner
        loc = dict(binding_dump["locator"])
        loc["source_template_sha256"] = source_hash
        binding_dump["locator"] = loc
        next_num += 1
        extras = []
        for extra in slot.additional_bindings:
            ed = extra.model_dump(mode="python")
            ed["binding_id"] = f"binding_{next_num:03d}"
            ed["slot_id"] = slot_id
            ed["value_owner"] = value_owner
            el = dict(ed["locator"])
            el["source_template_sha256"] = source_hash
            ed["locator"] = el
            extras.append(BindingIR(**ed))
            next_num += 1
        new_slots.append(
            ReviewedSlot(
                **{
                    **slot.model_dump(mode="python"),
                    "slot_id": slot_id,
                    "binding": BindingIR(**binding_dump),
                    "additional_bindings": extras,
                }
            )
        )
        existing_ids.add(slot_id)

    updated = TemplateReview(
        template_id=review.template_id,
        template_version=review.template_version,
        source_template_hash=review.source_template_hash,
        reviewed_slots=tuple(list(review.reviewed_slots) + new_slots),
        input_contract=review.input_contract,
        contract_version=review.contract_version,
        generation_blocks=review.generation_blocks,
        toc_human_update_required=review.toc_human_update_required,
    )
    _write_draft(template_id, version, updated)
    record_audit_event(
        action="TEMPLATE_REVIEW_UPDATED",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"added_token_id": token_id, "added_slots": len(new_slots)},
    )
    return updated


def attach_reviewed_repeat_row(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
    destination_id: str,
    table_index: int,
    table_label: str,
    prototype_row_index: int,
    collection_path: str,
    cells: list[dict[str, Any]],
    empty_policy: str,
    header_row_indexes: list[int],
    replace_row_count: int = 1,
    max_items: int | None = None,
    confirm: bool = False,
) -> TemplateReview:
    """Attach one reviewer-owned RepeatRowV1. Token presence alone is not repeat intent."""
    if not confirm:
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Repeat prototype attachment requires explicit confirmation.",
        )
    record = get_template_record(template_id, version)
    if record is None or record.source_docx is None:
        raise_app_error("TEMPLATE_NOT_FOUND")
    review = _load_draft(template_id, version)
    if review.source_template_hash.lower() != digest_file(record.source_docx).lower():
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Source DOCX hash changed; re-seed guided review before editing.",
        )
    if not _SLOT_ID_RE.fullmatch(destination_id):
        raise_app_error("TEMPLATE_REVIEW_REQUIRED", message="destination_id must be lowercase snake_case.")
    if any(slot.slot_id == destination_id for slot in review.reviewed_slots):
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Repeat destination IDs must be separate from prose slots.",
        )
    from zipfile import ZipFile

    from proposal_ai_agent.template_architecture.repeat_rows import (
        AssemblyError,
        build_reviewed_repeat_binding,
    )

    used_ids = [
        item.binding_id
        for slot in review.reviewed_slots
        for item in (slot.binding, *slot.additional_bindings)
    ]
    used_ids.extend(item.binding_id for item in review.assembly_bindings)
    number = 1
    while f"binding_{number:03d}" in used_ids:
        number += 1
    try:
        binding = build_reviewed_repeat_binding(
            document_xml=ZipFile(record.source_docx).read("word/document.xml"),
            destination_id=destination_id,
            binding_id=f"binding_{number:03d}",
            table_index=table_index,
            table_label=table_label,
            prototype_row_index=prototype_row_index,
            replace_row_count=replace_row_count,
            collection_path=collection_path,
            cells=tuple(cells),
            empty_policy=empty_policy,
            header_row_indexes=tuple(header_row_indexes),
            max_items=max_items,
        )
    except (AssemblyError, ValueError) as error:
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message=str(error),
            details={"destination_id": destination_id},
        )
    token_ids = {cell["token"] for cell in cells if cell.get("token")}
    removed: list[str] = []
    kept: list[ReviewedSlot] = []
    for slot in review.reviewed_slots:
        owned = {
            item.locator.get("token_id")
            for item in (slot.binding, *slot.additional_bindings)
            if item.locator_type == "NAMED_TOKEN"
        }
        if not owned & token_ids:
            kept.append(slot)
            continue
        if owned - token_ids:
            raise_app_error(
                "TEMPLATE_REVIEW_REQUIRED",
                message=f"Slot {slot.slot_id} mixes repeat tokens with other destinations.",
            )
        decisions = {
            item.locator.get("table_decision")
            for item in (slot.binding, *slot.additional_bindings)
        }
        if "SCALAR" in decisions:
            raise_app_error(
                "TEMPLATE_REVIEW_REQUIRED",
                message=f"Scalar decision on {slot.slot_id} cannot be replaced by a repeat prototype.",
            )
        removed.append(slot.slot_id)
    if token_ids and set(removed) == set():
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Repeat prototype tokens are not present in the guided mapping.",
        )
    if not kept:
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Repeat prototype cannot be the only reviewed destination.",
        )
    review = TemplateReview(
        template_id=review.template_id,
        template_version=review.template_version,
        source_template_hash=review.source_template_hash,
        reviewed_slots=tuple(kept),
        input_contract=review.input_contract,
        contract_version=review.contract_version,
        generation_blocks=review.generation_blocks,
        toc_human_update_required=review.toc_human_update_required,
        assembly_bindings=review.assembly_bindings + (binding,),
    )
    _write_draft(template_id, version, review)
    meta = _load_meta(template_id, version)
    confirmed = set(meta.get("confirmed") or [])
    for slot_id in removed:
        confirmed.discard(slot_id)
    meta["confirmed"] = sorted(confirmed)
    prototypes = list(meta.get("repeat_prototypes") or [])
    prototypes.append({
        "destination_id": destination_id,
        "header_row_indexes": list(header_row_indexes),
        "empty_policy": empty_policy,
        "collection_path": collection_path,
        "max_items": max_items,
        "removed_slots": removed,
    })
    meta["repeat_prototypes"] = prototypes
    _save_meta(template_id, version, meta)
    record_audit_event(
        action="TEMPLATE_REVIEW_UPDATED",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"repeat_destination": destination_id, "removed_slots": removed},
    )
    return review


def validate_guided_review(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
) -> dict[str, Any]:
    """Validate draft against TemplateReview schema + hash binding + confirmation gate."""
    record = get_template_record(template_id, version)
    if record is None or record.source_docx is None:
        raise_app_error("TEMPLATE_NOT_FOUND")
    current_hash = digest_file(record.source_docx)
    findings: list[str] = []
    draft = _draft_path(template_id, version)
    if not draft.is_file():
        findings.append("guided draft missing — start review first")
        result = {"ok": False, "status": "REVIEW_REQUIRED", "findings": findings}
        meta = _load_meta(template_id, version)
        meta["last_validation"] = result
        _save_meta(template_id, version, meta)
        record_audit_event(
            action="TEMPLATE_REVIEW_VALIDATED",
            actor_user_id=actor.id,
            entity_type="template",
            entity_id=f"{template_id}/{version}",
            metadata={"ok": False},
        )
        return result

    try:
        review = TemplateReview.model_validate_json(draft.read_text(encoding="utf-8"))
    except Exception as error:  # noqa: BLE001
        findings.append(f"schema:{error}")
        result = {"ok": False, "status": "REVIEW_REQUIRED", "findings": findings}
        meta = _load_meta(template_id, version)
        meta["last_validation"] = result
        _save_meta(template_id, version, meta)
        record_audit_event(
            action="TEMPLATE_REVIEW_VALIDATED",
            actor_user_id=actor.id,
            entity_type="template",
            entity_id=f"{template_id}/{version}",
            metadata={"ok": False},
        )
        return result

    if review.template_id != template_id or review.template_version != version:
        findings.append("review identity does not match draft coordinates")
    if review.source_template_hash.lower() != current_hash.lower():
        findings.append("source/hash mismatch — re-seed review against current DOCX")
    if not review.reviewed_slots:
        findings.append("no destinations in review")
    from proposal_ai_agent.template_architecture.named_token import scan_docx_token_diagnostics

    for _part, _kind, message in scan_docx_token_diagnostics(record.source_docx):
        findings.append(message)

    slot_ids = [s.slot_id for s in review.reviewed_slots]
    if len(slot_ids) != len(set(slot_ids)):
        findings.append("duplicate destination IDs")

    binding_ids: list[str] = []
    for slot in review.reviewed_slots:
        binding_ids.append(slot.binding.binding_id)
        binding_ids.extend(b.binding_id for b in slot.additional_bindings)
        if slot.binding.value_owner not in _OWNERS:
            findings.append(f"unsupported owner on {slot.slot_id}")
        frozen = slot.binding.locator.get("source_template_sha256")
        if frozen and str(frozen).lower() != review.source_template_hash.lower():
            findings.append(f"binding hash mismatch on {slot.slot_id}")
        if slot.required and not slot.required_facts and slot.binding.value_owner == "USER_FACT":
            findings.append(f"missing required fact on {slot.slot_id}")
        if not slot.requirement_classified:
            findings.append(f"requirement classification missing on {slot.slot_id}")
        elif slot.binding.locator_type == "NAMED_TOKEN":
            expected_fallback = "FAIL" if slot.required else "BLANK"
            for binding in (slot.binding, *slot.additional_bindings):
                if binding.locator.get("fallback_behavior") != expected_fallback:
                    findings.append(
                        f"omission fallback does not match classification on {slot.slot_id}"
                    )
                    break
        for binding in (slot.binding, *slot.additional_bindings):
            decision = (binding.locator or {}).get("table_decision")
            if decision == "UNDECIDED":
                findings.append(f"table binding decision missing on {slot.slot_id}")
            elif decision == "REPEAT" and binding.operation == "REPLACE_NAMED_TOKEN":
                findings.append(
                    f"reviewed row prototype required on {slot.slot_id}"
                )
    if len(binding_ids) != len(set(binding_ids)):
        findings.append("duplicate binding IDs")

    meta = _load_meta(template_id, version)
    confirmed = set(meta.get("confirmed") or [])
    unconfirmed = [s.slot_id for s in review.reviewed_slots if s.slot_id not in confirmed]
    if unconfirmed:
        findings.append(
            f"{len(unconfirmed)} destination(s) not confirmed by admin: "
            + ", ".join(unconfirmed[:8])
            + ("…" if len(unconfirmed) > 8 else "")
        )

    ok = not findings
    result = {
        "ok": ok,
        "status": "VALID" if ok else "REVIEW_REQUIRED",
        "findings": findings,
        "slot_count": len(review.reviewed_slots),
        "source_hash": review.source_template_hash,
    }
    meta["last_validation"] = result
    _save_meta(template_id, version, meta)
    record_audit_event(
        action="TEMPLATE_REVIEW_VALIDATED",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"ok": ok, "findings_count": len(findings)},
    )
    return result


def save_guided_review(
    *,
    actor: UserRecord,
    template_id: str,
    version: str,
) -> TemplateReview:
    """Persist draft as the official TemplateReview used by compile_review."""
    record = get_template_record(template_id, version)
    if record is None or record.source_docx is None:
        raise_app_error("TEMPLATE_NOT_FOUND")
    validation = validate_guided_review(
        actor=actor, template_id=template_id, version=version
    )
    if not validation.get("ok"):
        raise_app_error(
            "TEMPLATE_VALIDATION_FAILED",
            message="Guided review is not VALID yet.",
            details=validation,
        )
    review = _load_draft(template_id, version)
    current_hash = digest_file(record.source_docx)
    if review.source_template_hash.lower() != current_hash.lower():
        raise_app_error(
            "TEMPLATE_REVIEW_REQUIRED",
            message="Source/hash mismatch.",
            details={"reason": "hash_mismatch"},
        )

    workspace_review = _workspace(template_id, version) / "review" / "template_review.json"
    workspace_review.parent.mkdir(parents=True, exist_ok=True)
    payload = review.model_dump(mode="json")
    workspace_review.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    now = _utc_now()
    with transaction() as conn:
        conn.execute(
            """
            UPDATE template_records
            SET review_path = ?, status = 'REVIEW_REQUIRED', updated_at = ?
            WHERE id = ?
            """,
            (str(workspace_review), now, record.id),
        )
    record_audit_event(
        action="TEMPLATE_REVIEW_SAVED",
        actor_user_id=actor.id,
        entity_type="template",
        entity_id=f"{template_id}/{version}",
        metadata={"slots": len(review.reviewed_slots), "path": str(workspace_review)},
    )
    return review


def guided_review_blocks_compile(template_id: str, version: str) -> str | None:
    """Return a human reason if compile/approve should stay disabled."""
    meta = _load_meta(template_id, version)
    validation = meta.get("last_validation")
    if not isinstance(validation, dict) or not validation.get("ok"):
        return "Guided review is not VALID."
    record = get_template_record(template_id, version)
    if record is None or not record.review_path:
        return "Save guided review before compile."
    if record.source_docx is None:
        return "Source DOCX missing."
    draft = _draft_path(template_id, version)
    if draft.is_file():
        review = TemplateReview.model_validate_json(draft.read_text(encoding="utf-8"))
        if review.source_template_hash.lower() != digest_file(record.source_docx).lower():
            return "Source/hash mismatch."
    return None
