"""Canonical content and request fingerprints for incremental generation."""

from __future__ import annotations

from enum import Enum
from typing import Any, Mapping, Sequence

from .models import ContentType, SlotContract, TemplatePackage
from .registry import canonical_json, digest_bytes
from .runtime import TemplateRuntime, prompt_craft_profile_for_slot, VERIFIED_FACT_FORMAT_VERSION


SLOT_FINGERPRINT_SCHEMA = "slot_generation_fingerprint_v1"
REQUEST_FINGERPRINT_SCHEMA = "generation_request_fingerprint_v1"


class RegenerationMode(str, Enum):
    AUTO_CHANGED_SLOTS = "AUTO_CHANGED_SLOTS"
    FORCE_SLOT = "FORCE_SLOT"
    FORCE_ALL = "FORCE_ALL"


class SlotFingerprintStatus(str, Enum):
    CLEAN_REUSABLE = "CLEAN_REUSABLE"
    DIRTY = "DIRTY"


class SlotValueOrigin(str, Enum):
    USER_FACT = "USER_FACT"
    GENERATED = "GENERATED"
    REPAIRED = "REPAIRED"
    REUSED_VALIDATED = "REUSED_VALIDATED"


def canonical_hash(value: Any) -> str:
    """Use the registry's canonical JSON bytes as the single hashing format."""

    return digest_bytes(canonical_json(value))


def canonical_input_hash(facts: Mapping[str, Any]) -> str:
    return canonical_hash(facts)


def prompt_policy_fingerprint(runtime: TemplateRuntime, slot: SlotContract) -> str:
    policy = runtime.prompt_engine._policies[slot.content_type]
    from .prompt_engine.renderer import ENVIRONMENT
    from .benchmark import NarrativeValidator
    from .length_flexibility import LENGTH_FLEXIBILITY_POLICY_VERSION
    from .severity_policy import POLICY_VERSION as severity_policy_version
    from .evidence_richness import SPARSE_LENGTH_POLICY, SPARSE_EVIDENCE_WORD_THRESHOLD
    sources = {name: ENVIRONMENT.loader.get_source(ENVIRONMENT, name)[0]
               for name in (policy.system_template, policy.user_template, "repair_v1.j2")}
    return canonical_hash({"policy": policy.model_dump(mode="json"), "templates": sources,
                           "verified_fact_format": VERIFIED_FACT_FORMAT_VERSION,
                           "severity_policy_version": severity_policy_version,
                           "length_flexibility_policy_version": LENGTH_FLEXIBILITY_POLICY_VERSION,
                           "craft_profile": (
                               prompt_craft_profile_for_slot(slot).model_dump(mode="json")
                               if slot.content_type is ContentType.NARRATIVE else None
                           ),
                           "validator": NarrativeValidator.policy_version,
                           "sparse_length": [SPARSE_LENGTH_POLICY, SPARSE_EVIDENCE_WORD_THRESHOLD],
                           "effective_safety": getattr(runtime, "effective_safety_identity", {}),
                           "style": getattr(runtime, "resolved_style_identities", {}).get(slot.slot_id)})


def aggregate_prompt_policy_fingerprint(
    runtime: TemplateRuntime,
    package: TemplatePackage,
) -> str:
    policies = [prompt_policy_fingerprint(runtime, slot) for slot in package.slot_contracts]
    return canonical_hash(policies)


def provider_execution_identity(provider: Any) -> dict[str, Any]:
    """Return only adapter-owned settings that can alter generated content."""

    provider_id = str(getattr(provider, "provider_id", "provider"))
    version = str(
        getattr(
            provider,
            "execution_policy_version",
            f"{provider_id}_execution_policy_legacy_v1",
        )
    )
    settings_builder = getattr(provider, "generation_fingerprint_settings", None)
    settings = settings_builder() if callable(settings_builder) else {}
    if not isinstance(settings, Mapping):
        raise TypeError("provider generation fingerprint settings must be a mapping")
    # Canonicalizing here validates that adapters did not expose an unstable or
    # secret-bearing non-JSON object into generation identity.
    canonical_hash(dict(settings))
    return {"policy_version": version, "settings": dict(settings)}


def style_authoring_fingerprint_identity(bundle: Any) -> dict[str, Any]:
    """Return style inputs that can affect generation or validation semantics.

    ``diagnostic`` and ``retrieval_provenance`` are local observability fields.
    Adding either field to ``StyleAuthoringBundle`` must not invalidate an
    otherwise equivalent resume.  Keep the established pre-observability
    identity shape so existing checkpoints remain compatible while changes to
    the provider contract or local STYLE_LEAK references still invalidate it.
    """

    payload = bundle.model_dump(mode="json")
    semantic_fields = (
        "style_contract",
        "style_reference_texts",
        "style_reference_used",
        "retrieval_status",
        "fallback_tier_used",
        "template_family",
        "semantic_role",
    )
    return {key: payload[key] for key in semantic_fields}


def slot_contract_generation_semantics(slot: SlotContract) -> dict[str, Any]:
    """Exclude binding/publication metadata that cannot change slot wording."""

    data = slot.model_dump(mode="json")
    return {
        key: data[key]
        for key in (
            "slot_id",
            "display_name",
            "semantic_role",
            "content_type",
            "purpose",
            "required_facts",
            "coverage_requirements",
            "coverage_evidence_paths",
            "coverage_provenance",
            "length",
            "paragraphs",
        )
    }


def slot_generation_fingerprint(
    *,
    runtime: TemplateRuntime,
    package: TemplatePackage,
    slot: SlotContract,
    selected_facts: Mapping[str, Any],
    provider: Any,
) -> str:
    return canonical_hash({
        "schema": SLOT_FINGERPRINT_SCHEMA,
        "template_package_hash": package.manifest.package_hash,
        "slot": slot_contract_generation_semantics(slot),
        "selected_facts": dict(selected_facts),
        "prompt_policy_fingerprint": prompt_policy_fingerprint(runtime, slot),
        "provider": str(getattr(provider, "provider_id", "provider")),
        "model": str(getattr(provider, "model", "unknown")),
        "provider_execution": provider_execution_identity(provider),
    })


def generation_request_fingerprint(
    *,
    runtime: TemplateRuntime,
    package: TemplatePackage,
    facts: Mapping[str, Any],
    provider: Any,
    regeneration_mode: RegenerationMode,
    forced_slot_ids: Sequence[str] = (),
    base_generation_id: str | None = None,
) -> str:
    if not isinstance(regeneration_mode, RegenerationMode):
        raise TypeError("regeneration_mode must be a RegenerationMode")
    return canonical_hash({
        "schema": REQUEST_FINGERPRINT_SCHEMA,
        "template_id": package.manifest.identity.template_id,
        "template_version": package.manifest.identity.template_version,
        "template_package_hash": package.manifest.package_hash,
        "input_hash": canonical_input_hash(facts),
        "prompt_policy_fingerprint": aggregate_prompt_policy_fingerprint(
            runtime, package
        ),
        "provider": str(getattr(provider, "provider_id", "provider")),
        "model": str(getattr(provider, "model", "unknown")),
        "provider_execution": provider_execution_identity(provider),
        "regeneration_mode": regeneration_mode.value,
        "forced_slot_ids": sorted(set(forced_slot_ids)),
        "base_generation_id": base_generation_id,
    })


def classify_slot_fingerprint(
    *,
    previous_status: str | None,
    previous_fingerprint: str | None,
    current_fingerprint: str,
    forced: bool = False,
) -> SlotFingerprintStatus:
    if (
        not forced
        and previous_status == "VALIDATED"
        and previous_fingerprint == current_fingerprint
    ):
        return SlotFingerprintStatus.CLEAN_REUSABLE
    return SlotFingerprintStatus.DIRTY


__all__ = [
    "REQUEST_FINGERPRINT_SCHEMA", "SLOT_FINGERPRINT_SCHEMA",
    "RegenerationMode", "SlotFingerprintStatus", "SlotValueOrigin",
    "aggregate_prompt_policy_fingerprint", "canonical_hash",
    "canonical_input_hash", "classify_slot_fingerprint",
    "generation_request_fingerprint", "prompt_policy_fingerprint",
    "provider_execution_identity", "slot_contract_generation_semantics",
    "style_authoring_fingerprint_identity",
    "slot_generation_fingerprint",
]
