"""Repository-owned certified package registrations for current templates."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from types import MappingProxyType

from .catalog import (
    CertifiedTemplatePackage,
    TemplateCapability,
    TemplateCatalog,
    TemplateCertificationStatus,
    TemplateKey,
    TemplateManifest,
    TemplateVersion,
    artifact,
)
from .registry import (
    COMPANY_PROPOSAL_DESCRIPTOR,
    COMPANY_PROPOSAL_SLOT_REGISTRY,
    PROJECT_PRU_DESCRIPTOR,
    PROJECT_PRU_SLOT_REGISTRY,
)
from .contracts import template_identity_value


_CERTIFIED_AT = datetime(2026, 8, 13, tzinfo=timezone.utc)


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _payloads(descriptor, registry, *, outline_id: str, policies: dict[str, object]):
    slot_rows = [
        {
            "slot_id": slot.slot_id,
            "locator_type": slot.locator_type.value,
            "operation": slot.allowed_operation.value,
            "overflow": slot.visual_overflow_policy.value,
            "owner": slot.value_owner.value,
        }
        for slot in registry.slots
    ]
    payloads = {
        "outline": _json_bytes({"artifact": outline_id, "source": descriptor.sha256}),
        "template_schema": _json_bytes({"document_type": template_identity_value(descriptor.template_id)}),
        "slot_registry": _json_bytes(slot_rows),
        "destination_map": _json_bytes({row["slot_id"]: row["locator_type"] for row in slot_rows}),
        "mutation_policy": _json_bytes(policies["mutation"]),
        "authoring_reference_policy": _json_bytes(policies["authoring"]),
        "validation_policy": _json_bytes(policies["validation"]),
    }
    return MappingProxyType(payloads)


def _package(
    descriptor, registry, *, capabilities, outline_id, policies,
    outline_policy: dict[str, str] | None = None,
):
    payloads = _payloads(
        descriptor, registry, outline_id=outline_id, policies=policies
    )
    manifest = TemplateManifest(
        template_key=TemplateKey(template_identity_value(descriptor.template_id)),
        template_version=TemplateVersion(descriptor.version),
        document_type=template_identity_value(descriptor.template_id),
        source_path=descriptor.source_path,
        source_sha256=descriptor.sha256,
        manifest_schema_version="1.0",
        artifacts=tuple(artifact(name, payload) for name, payload in payloads.items()),
        capabilities=frozenset(capabilities),
        certification_status=TemplateCertificationStatus.CERTIFIED,
        certification_timestamp=_CERTIFIED_AT,
    )
    return CertifiedTemplatePackage(
        manifest, descriptor, registry, payloads,
        MappingProxyType(dict(outline_policy or {})),
    )


_COMMON_POLICIES = {
    "authoring": {
        "document_role": "REFERENCE_KNOWLEDGE",
        "fact_authority": False,
        "priority": [
            "EXACT_TEMPLATE_HEADING_PATH", "SEMANTIC_ROLE_AND_LEVEL",
            "PARENT_SEMANTIC_CONTEXT", "GENERAL_DOCUMENT_TYPE",
            "GENERAL_AUTHORING_GUIDANCE", "NONE",
        ],
    },
    "validation": {
        "source_hash_bound": True,
        "package_parts_preserved": True,
        "unplanned_mutations_rejected": True,
    },
}


PROJECT_PRU_PACKAGE = _package(
    PROJECT_PRU_DESCRIPTOR,
    PROJECT_PRU_SLOT_REGISTRY,
    outline_id="project_pru_outline_v2c2",
    capabilities={
        TemplateCapability.REPLACE_EXISTING_TEXT,
        TemplateCapability.FILL_EXISTING_EMPTY_PARAGRAPH,
        TemplateCapability.FILL_TABLE_CELL,
        TemplateCapability.CLONE_CERTIFIED_COMPONENT,
        TemplateCapability.PRESERVE_STATIC_VISUAL,
        TemplateCapability.JUSTIFY_NARRATIVE,
        TemplateCapability.ALLOW_NATURAL_REFLOW,
        TemplateCapability.FAIL_ON_VISUAL_OVERFLOW,
        TemplateCapability.STATIC_ASSET_ONLY,
        TemplateCapability.MANUAL_DIAGRAM_ONLY,
    },
    policies={
        **_COMMON_POLICIES,
        "mutation": {
            "operations": [
                "REPLACE_EXISTING_TEXT", "FILL_EXISTING_EMPTY_PARAGRAPH",
                "FILL_EXISTING_EMPTY_TABLE_CELL", "CLONE_CERTIFIED_COMPONENT",
            ],
            "active_source_prototypes": [
                "HEADING1_PARAGRAPH", "HEADING2_PARAGRAPH",
                "NARRATIVE_PARAGRAPH", "PAGE_BREAK_PARAGRAPH",
            ],
            "module_banner": "UNUSABLE_VISUAL_STYLE:WHITE_TEXT_ON_WHITE_BACKGROUND",
        },
    },
    outline_policy={
        "system modules": "STATIC_SECTION",
        "reference material required": "STATIC_SECTION",
    },
)


COMPANY_PROPOSAL_PACKAGE = _package(
    COMPANY_PROPOSAL_DESCRIPTOR,
    COMPANY_PROPOSAL_SLOT_REGISTRY,
    outline_id="company_proposal_outline_v2c2",
    capabilities={
        TemplateCapability.REPLACE_EXISTING_TEXT,
        TemplateCapability.FILL_INLINE_PLACEHOLDER,
        TemplateCapability.FILL_EXISTING_EMPTY_PARAGRAPH,
        TemplateCapability.PRESERVE_STATIC_VISUAL,
        TemplateCapability.JUSTIFY_NARRATIVE,
        TemplateCapability.ALLOW_NATURAL_REFLOW,
        TemplateCapability.FAIL_ON_VISUAL_OVERFLOW,
        TemplateCapability.STATIC_ASSET_ONLY,
        TemplateCapability.MANUAL_DIAGRAM_ONLY,
    },
    policies={
        **_COMMON_POLICIES,
        "mutation": {
            "operations": [
                "REPLACE_EXISTING_TEXT", "FILL_INLINE_PLACEHOLDER",
                "FILL_EXISTING_EMPTY_PARAGRAPH",
            ],
            "diagram_policy": "MANUAL_DIAGRAM_ONLY",
            "repeatability": "NO_CERTIFIED_PROTOTYPE",
        },
    },
    outline_policy={
        "table of contents": "STATIC_SECTION",
        "executive summary": "STATIC_WITH_CONTENT",
        "bharati defence infrastructure limited": "STATIC_WITH_CONTENT",
        "exicom technologies india pvt ltd": "STATIC_WITH_CONTENT",
        "core technology capabilities": "STATIC_WITH_CONTENT",
        "platform integration": "STATIC_WITH_CONTENT",
        "proven deployments": "STATIC_WITH_CONTENT",
        "recognition awards": "STATIC_WITH_CONTENT",
        "defence aerospace": "STATIC_WITH_CONTENT",
        "unmanned systems uxv": "STATIC_WITH_CONTENT",
        "space near space": "STATIC_WITH_CONTENT",
        "maritime systems": "STATIC_WITH_CONTENT",
        "application areas": "STATIC_WITH_CONTENT",
        "operational footprint": "VISUAL_ONLY",
        "customer segments": "VISUAL_ONLY",
        "manufacturing capability scale": "VISUAL_ONLY",
        "strategic value": "VISUAL_ONLY",
        "conclusion": "STATIC_WITH_CONTENT",
    },
)


def default_template_catalog() -> TemplateCatalog:
    return TemplateCatalog((PROJECT_PRU_PACKAGE, COMPANY_PROPOSAL_PACKAGE))


__all__ = [
    "COMPANY_PROPOSAL_PACKAGE", "PROJECT_PRU_PACKAGE", "default_template_catalog",
]
