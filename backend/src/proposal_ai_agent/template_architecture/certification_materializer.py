"""C1 human decisions -> candidate existing review contracts. No registry writes.

The ledger is a review transport, not a template/runtime schema. Every replacement
names its source slots; frozen physical bindings are copied from that snapshot.
"""
from collections import Counter
from typing import Any, Mapping

from .models import BindingIR, ReviewedSlot, SlotContract, TemplateReview, TemplateRequirements
from .registry import canonical_json, digest_bytes


def snapshot_identity(review: TemplateReview, groups: list[dict], review_version: str) -> str:
    return digest_bytes(canonical_json({
        "review": review.model_dump(mode="json"), "review_version": review_version,
        "groups": [{k: v for k, v in g.items() if k != "human_decision"} for g in groups],
    }))


def candidate_artifacts(review: TemplateReview) -> dict[str, Any]:
    slots, bindings = [], []
    for item in review.reviewed_slots:
        data = item.model_dump(mode="json", include=set(SlotContract.model_fields))
        data["binding_id"] = item.binding.binding_id
        data["additional_binding_ids"] = [b.binding_id for b in item.additional_bindings]
        slots.append(SlotContract.model_validate(data))
        bindings.extend((item.binding, *item.additional_bindings))
    return {"template_review": review, "slots": tuple(slots), "bindings": tuple(bindings),
            "requirements": TemplateRequirements(
                required_slot_ids=tuple(s.slot_id for s in slots if s.required),
                optional_slot_ids=tuple(s.slot_id for s in slots if not s.required))}


def materialize_decisions(review: TemplateReview, ledger: Mapping[str, Any], *, expected_snapshot: str, review_version: str) -> dict[str, Any]:
    if (ledger.get("template_id"), ledger.get("source_template_hash"), ledger.get("review_version")) != (
        review.template_id, review.source_template_hash, review_version
    ):
        raise ValueError("C1 identity/version mismatch")
    groups = ledger["groups"]
    actual = snapshot_identity(review, groups, review_version)
    if actual != expected_snapshot or ledger.get("snapshot_hash") != actual:
        raise ValueError("C1 snapshot changed")
    originals = {s.slot_id: s for s in review.reviewed_slots}
    consumed: list[str] = []
    produced = []
    for group in groups:
        source_ids = group["source_slot_ids"]
        decision = group.get("human_decision")
        if not isinstance(decision, Mapping) or decision.get("decision") not in {"APPROVE", "CHANGE", "REJECT"}:
            raise ValueError("unset or invalid human decision")
        replacements = decision.get("replacements")
        if not replacements:
            if decision["decision"] != "APPROVE":
                raise ValueError("CHANGE/REJECT requires explicit corrected replacements")
            replacements = group.get("proposed_slots")
        if not replacements:
            raise ValueError("approval has no concrete proposed slots")
        group_used = []
        for replacement in replacements:
            ids = replacement["source_slot_ids"]
            if not ids or not set(ids) <= set(source_ids) or not set(ids) <= set(originals):
                raise ValueError("unresolved physical destinations")
            group_used.extend(ids)
            fields = dict(replacement["fields"])
            # Require reviewable explicit policy rather than Python bool coercion.
            for required in ("slot_id", "semantic_role", "authoring_family", "required", "omission_policy", "required_facts", "value_owner"):
                if required not in fields:
                    raise ValueError(f"unset executable decision: {required}")
            if type(fields["required"]) is not bool:
                raise ValueError("required must be a per-slot boolean")
            if len(ids) > 1 and replacement.get("repeat_behavior") != "SAME_VALUE_GROUP":
                raise ValueError("context-distinct destinations require separate replacements")
            owner = fields.pop("value_owner")
            if (owner == "APPLICATION_OWNED") != (fields.get("application_value") is not None):
                raise ValueError("application ownership requires a controlled resolver")
            if not fields["required_facts"] and not fields.get("application_value"):
                raise ValueError("unresolved fact authority")
            if owner == "LLM_WORDING" and fields.get("content_type", originals[ids[0]].content_type) != "narrative":
                raise ValueError("LLM ownership requires narrative content")
            slot_id = fields["slot_id"]
            copied = []
            for source_id in ids:
                old = originals[source_id]
                for binding in (old.binding, *old.additional_bindings):
                    data = binding.model_dump(mode="json")
                    data.update(slot_id=slot_id, value_owner=owner)
                    if binding.locator_type == "NAMED_TOKEN":
                        data["locator"]["fallback_behavior"] = "BLANK" if fields["omission_policy"] != "NEEDS_INPUT" else "FAIL"
                    copied.append(BindingIR.model_validate(data))
            data = originals[ids[0]].model_dump(mode="json")
            data.update(fields, binding=copied[0], additional_bindings=copied[1:])
            produced.append(ReviewedSlot.model_validate(data))
        if Counter(group_used) != Counter(source_ids) or len(set(source_ids)) != len(source_ids):
            raise ValueError("physical destinations omitted or multiply owned")
        consumed.extend(group_used)
    if Counter(consumed) != Counter(originals.keys()):
        raise ValueError("snapshot destinations omitted or multiply owned")
    candidate = TemplateReview(
        template_id=review.template_id, template_version=review.template_version,
        source_template_hash=review.source_template_hash, reviewed_slots=tuple(produced))
    return candidate_artifacts(candidate)
