"""Compile and register C1-certified 2.0.0 packages. Never overwrites 1.0.0."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from .c1_apply_human_decisions import REVIEW_VERSION
from .certification_materializer import candidate_artifacts
from .compiler import TemplateCompiler
from .models import BindingIR, SlotContract, TemplateReview
from .named_token import scan_docx_tokens
from .named_token_rebaseline import FINAL_TEMPLATE_IDS, final_source_path
from .registry import TemplateRegistry, digest_file

ROOT = Path(__file__).resolve().parents[3]
REGISTRY_ROOT = ROOT / "template_registry"
C1_ROOT = ROOT / "docs" / "stabilization" / "phase_c1_certification"
APPLIED = C1_ROOT / "HUMAN_DECISIONS_APPLIED.json"
PROTECTED = {("project_pru", "1.0.0"), ("company_proposal", "1.0.0")}
SOURCE_HASHES = {
    "project_pru": "df2329905c6ff69a9ef3e1b5b81019401463945af1abc751302bfc247d2de534",
    "technical_proposal": "f758083d6532b0ea6ffc39cb556cf20f31566b469c91fb31b19685105236fe99",
    "shipping_policy_central": "8073ff795677940de01b0ee110966bc2f01120acb40932822a4b0bcd9f2fb5fa",
    "shipping_policy_state": "5e13f42020354b8d5cd2305cc757bc3cf11fd8d993482e34381b8be088459398",
}
HISTORICAL_HASHES = {
    ("project_pru", "1.0.0"): "cd66cd0d1ecbf28a635cba41b4d1d3f788e80faad14097052f62bfcb28bfc89a",
    ("company_proposal", "1.0.0"): "92c91389a46234e45b5b6643e9499da732177a393b65ba4510217ab4cbfadeaf",
}


def candidate_dir(template_id: str) -> Path:
    return C1_ROOT / template_id / "candidate"


def _locator_key(binding: BindingIR) -> tuple:
    loc = binding.locator
    return (
        loc.get("package_part"),
        loc.get("token_id"),
        loc.get("occurrence_index"),
        loc.get("story"),
        loc.get("textbox_index"),
    )


def _owned_physical_keys(bindings: tuple[BindingIR, ...]) -> Counter:
    owned: Counter = Counter()
    for binding in bindings:
        loc = binding.locator
        if loc.get("replace_scope") == "CERTIFIED_GROUP":
            for occurrence in range(int(loc["occurrence_count"])):
                owned[(
                    loc.get("package_part"),
                    loc.get("token_id"),
                    occurrence,
                    loc.get("story"),
                    loc.get("textbox_index"),
                )] += 1
        else:
            owned[_locator_key(binding)] += 1
    return owned


def _match_key(match) -> tuple:
    return (
        match.package_part,
        match.token_id,
        match.occurrence_index,
        match.story,
        match.textbox_index,
    )


def verify_candidate(template_id: str) -> dict[str, Any]:
    directory = candidate_dir(template_id)
    review = TemplateReview.model_validate_json(
        (directory / "template_review.json").read_text(encoding="utf-8")
    )
    if review.template_id != template_id or review.template_version != "2.0.0":
        raise ValueError(f"candidate identity mismatch: {template_id}")
    if review.source_template_hash.lower() != SOURCE_HASHES[template_id]:
        raise ValueError(f"candidate source hash mismatch: {template_id}")
    source = final_source_path(template_id)
    source_hash = digest_file(source)
    if source_hash != SOURCE_HASHES[template_id] or source_hash != review.source_template_hash.lower():
        raise ValueError(f"final source.docx hash changed: {template_id}")
    artifacts = candidate_artifacts(review)
    disk_slots = tuple(
        SlotContract.model_validate(item)
        for item in json.loads((directory / "slots.json").read_text(encoding="utf-8"))
    )
    disk_bindings = tuple(
        BindingIR.model_validate(item)
        for item in json.loads((directory / "bindings.json").read_text(encoding="utf-8"))
    )
    if artifacts["slots"] != disk_slots or artifacts["bindings"] != disk_bindings:
        raise ValueError(f"candidate artifacts drifted from template_review: {template_id}")
    binding_ids = [item.binding_id for item in artifacts["bindings"]]
    if len(binding_ids) != len(set(binding_ids)):
        raise ValueError(f"duplicate binding IDs: {template_id}")
    matches = scan_docx_tokens(source)
    owned = _owned_physical_keys(artifacts["bindings"])
    physical = Counter(_match_key(item) for item in matches)
    unresolved = [key for key in physical if owned.get(key, 0) == 0]
    over_owned = [key for key, count in owned.items() if count != 1]
    extra = [key for key in owned if key not in physical]
    if unresolved or over_owned or extra:
        raise ValueError(
            f"physical locator ownership failed for {template_id}: "
            f"unresolved={len(unresolved)} over_owned={len(over_owned)} extra={len(extra)}"
        )
    same_value = [
        slot.slot_id for slot in artifacts["slots"] if slot.additional_binding_ids
    ]
    for slot in artifacts["slots"]:
        if slot.authoring_family is None or not slot.semantic_role:
            raise ValueError(f"authoring metadata dropped: {template_id}/{slot.slot_id}")
        if slot.omission_policy not in {"NEEDS_INPUT", "BLANK_UNUSED_ROW", "BLANK_IF_MISSING"}:
            raise ValueError(f"omission policy lost: {template_id}/{slot.slot_id}")
    req = artifacts["requirements"]
    return {
        "template_id": template_id,
        "review": review,
        "artifacts": artifacts,
        "source": source,
        "source_hash": source_hash,
        "slot_count": len(artifacts["slots"]),
        "binding_count": len(artifacts["bindings"]),
        "required_count": len(req.required_slot_ids),
        "optional_count": len(req.optional_slot_ids),
        "same_value_group_slots": same_value,
        "physical_tokens": len(matches),
    }


def _applied_ledger_hash(template_id: str) -> str:
    payload = json.loads(APPLIED.read_text(encoding="utf-8"))
    if payload.get("review_version") != REVIEW_VERSION:
        raise ValueError("applied decisions review_version mismatch")
    digest = payload["templates"][template_id]["snapshot_hash"]
    if not digest:
        raise ValueError(f"missing snapshot hash: {template_id}")
    return digest


def register_template(
    template_id: str,
    *,
    registry_root: Path | None = None,
    approve: bool = True,
) -> dict[str, Any]:
    if (template_id, "2.0.0") in PROTECTED:
        raise RuntimeError("refusing historical package overwrite")
    registry_root = Path(registry_root or REGISTRY_ROOT)
    destination = registry_root / template_id / "2.0.0"
    verified = verify_candidate(template_id)
    if (template_id, verified["review"].template_version) in PROTECTED:
        raise RuntimeError("refusing historical package overwrite")
    if destination.exists():
        package = TemplateRegistry(registry_root).load(template_id, "2.0.0")
        identity = package.manifest.identity
        if identity.template_hash != verified["source_hash"]:
            raise FileExistsError(f"existing 2.0.0 hash disagrees; refusing overwrite: {template_id}")
        if identity.review_version != REVIEW_VERSION:
            raise FileExistsError(f"existing 2.0.0 review_version disagrees: {template_id}")
        return _package_report(package, verified, status="ALREADY_REGISTERED")
    result = TemplateCompiler().compile_review(
        source=verified["source"],
        registry_root=registry_root,
        review=verified["review"],
        approve=approve,
        review_version=REVIEW_VERSION,
        certification_ledger_hash=_applied_ledger_hash(template_id),
        certified_at=datetime.now(timezone.utc).isoformat(),
        reviewer="c1_human_certification",
    )
    package = TemplateRegistry(registry_root).load(template_id, "2.0.0")
    _assert_materialization_survived(package, verified)
    return _package_report(package, verified, status="REGISTERED", compile_dir=result.package_directory)


def _assert_materialization_survived(package, verified: dict[str, Any]) -> None:
    compiled = {slot.slot_id: slot for slot in package.slot_contracts}
    for slot in verified["artifacts"]["slots"]:
        got = compiled[slot.slot_id]
        for name in (
            "omission_policy", "capacity_items", "application_value",
            "authoring_family", "semantic_role", "required", "required_facts",
            "collection_path", "row_index",
        ):
            if getattr(got, name) != getattr(slot, name):
                raise ValueError(f"certified field dropped: {slot.slot_id}.{name}")
    compiled_bindings = {item.binding_id: item for item in package.bindings}
    if set(compiled_bindings) != {item.binding_id for item in verified["artifacts"]["bindings"]}:
        raise ValueError("binding set changed during compile")


def _package_report(package, verified: dict[str, Any], *, status: str, compile_dir=None) -> dict[str, Any]:
    identity = package.manifest.identity
    req = package.requirements
    return {
        "template_id": identity.template_id,
        "template_version": identity.template_version,
        "status": status,
        "package_hash": package.manifest.package_hash,
        "source_hash": identity.template_hash,
        "slots": len(package.slot_contracts),
        "bindings": len(package.bindings),
        "required_count": len(req.required_slot_ids),
        "optional_count": len(req.optional_slot_ids),
        "review_version": identity.review_version,
        "certification_ledger_hash": identity.certification_ledger_hash,
        "registration_status": identity.registration_status.value,
        "package_directory": str(compile_dir or package.package_directory),
        "same_value_group_slots": verified["same_value_group_slots"],
    }


def historical_hash_check() -> dict[str, str]:
    registry = TemplateRegistry(REGISTRY_ROOT)
    result = {}
    for (template_id, version), expected in HISTORICAL_HASHES.items():
        package = registry.load(template_id, version)
        digest = digest_file(Path(package.package_directory) / "template.docx")
        if digest != expected or package.manifest.identity.template_hash != expected:
            raise ValueError(f"historical package hash changed: {template_id}/{version}")
        result[f"{template_id}/{version}"] = digest
    return result


def source_hash_check() -> dict[str, str]:
    result = {}
    for template_id, expected in SOURCE_HASHES.items():
        digest = digest_file(final_source_path(template_id))
        if digest != expected:
            raise ValueError(f"source.docx hash changed: {template_id}")
        result[template_id] = digest
    return result


def register_all(*, registry_root: Path | None = None) -> dict[str, Any]:
    historical = historical_hash_check()
    sources = source_hash_check()
    packages = [register_template(template_id, registry_root=registry_root) for template_id in FINAL_TEMPLATE_IDS]
    if historical_hash_check() != historical or source_hash_check() != sources:
        raise RuntimeError("hashes changed during registration")
    return {
        "review_version": REVIEW_VERSION,
        "packages": packages,
        "source_hashes": sources,
        "historical_hashes": historical,
    }


__all__ = [
    "HISTORICAL_HASHES",
    "PROTECTED",
    "REVIEW_VERSION",
    "SOURCE_HASHES",
    "historical_hash_check",
    "register_all",
    "register_template",
    "source_hash_check",
    "verify_candidate",
]
