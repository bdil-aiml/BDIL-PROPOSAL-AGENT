"""Production authority declaration after compiled-package migration."""

from __future__ import annotations

from types import MappingProxyType


PRODUCTION_TEMPLATE_INTELLIGENCE_FLOW = (
    "proposal_ai_agent.__main__",
    "TemplateRegistry",
    "CheckpointedGenerationJob",
    "ValidatedTemplateGenerationService",
    "PromptEngine/narrative_v3",
    "NarrativeValidator",
    "template_architecture.publisher.TemplatePublisher",
    "ooxml_binding",
)

PRODUCTION_PROMPT_POLICY = MappingProxyType({
    "policy_id": "narrative_prompt_policy_v3",
    "user_template": "narrative_v3.j2",
    "renderer": "JinjaPromptRenderer",
})

RUNTIME_WRITABLE_AUTHORITY = "TemplatePackage.bindings"

# Modules that must not appear in the CLI/job import graph.
# `fixed_templates.slot_prompt` is still AST-reachable via
# `proposal_generation.prompt_composer` (RetrievedReference + unused slot branch).
# That is remaining coupling, not a second publisher/validator/orchestrator.
FORBIDDEN_CLI_IMPORT_PREFIXES = (
    "proposal_ai_agent.phase2d",
    "proposal_ai_agent.proposal_generation.publishing",
    "proposal_ai_agent.fixed_templates.generation_service",
    "proposal_ai_agent.fixed_templates.publishing",
    "proposal_ai_agent.template_architecture.document_authoring",
    "proposal_ai_agent.template_architecture.development_preview_publisher",
    "proposal_ai_agent.template_architecture.development_population",
)

NON_PRODUCTION_TEMPLATE_COMPONENTS = MappingProxyType({
    "proposal_ai_agent.fixed_templates.registration_compiler": "ONBOARDING_ONLY",
    "proposal_ai_agent.fixed_templates.company_destination_completeness": "AUDIT_ONLY",
    "proposal_ai_agent.fixed_templates.empty_destination_audit": "AUDIT_ONLY",
    "proposal_ai_agent.fixed_templates.project_pru_completeness": "LEGACY_DORMANT_ONLY",
    "proposal_ai_agent.fixed_templates.registry": "MIGRATION_EVIDENCE_ONLY",
    "proposal_ai_agent.fixed_templates.template_intelligence": "REGISTRATION_ANALYZER_ONLY",
    "proposal_ai_agent.fixed_templates.effective_content_planner": "LEGACY_COMPATIBILITY_ONLY",
    "proposal_ai_agent.fixed_templates.slot_prompt": "LEGACY_COMPATIBILITY_ONLY",
    "proposal_ai_agent.fixed_templates.generation_service": "LEGACY_COMPATIBILITY_ONLY",
    "proposal_ai_agent.fixed_templates.publishing": "LEGACY_COMPATIBILITY_ONLY",
    "proposal_ai_agent.phase2d": "LEGACY_COMPATIBILITY_ONLY",
    "proposal_ai_agent.proposal_generation.docx_compiler": "LEGACY_GENERIC_RENDERER",
    "proposal_ai_agent.proposal_generation.publishing.template_publisher": "LEGACY_GENERIC_PUBLISHER",
    "proposal_ai_agent.proposal_generation.publishing.openxml_editor": "LEGACY_PRIMITIVE_LIBRARY",
    "proposal_ai_agent.template_architecture.document_authoring": "EXPERIMENTAL",
    "proposal_ai_agent.template_architecture.development_preview_publisher": "EXPERIMENTAL",
    "proposal_ai_agent.template_architecture.prompt_engine.policies.narrative_v1.j2": "LEGACY_PROMPT_POLICY",
    "proposal_ai_agent.template_architecture.prompt_engine.policies.narrative_v2.j2": "LEGACY_PROMPT_POLICY",
    "proposal_ai_agent.template_architecture.prompt_engine.policies.generation_block_v1.j2": "EXPERIMENTAL",
})

_NON_PRODUCTION_ARCHITECTURE_MARKERS = (
    ".document_authoring",
    ".development_preview_publisher",
    ".development_population",
)


def is_production_runtime_authority(module_name: str) -> bool:
    if not module_name.startswith("proposal_ai_agent.template_architecture"):
        return False
    return not any(token in module_name for token in _NON_PRODUCTION_ARCHITECTURE_MARKERS)


__all__ = [
    "FORBIDDEN_CLI_IMPORT_PREFIXES",
    "NON_PRODUCTION_TEMPLATE_COMPONENTS",
    "PRODUCTION_PROMPT_POLICY",
    "PRODUCTION_TEMPLATE_INTELLIGENCE_FLOW",
    "RUNTIME_WRITABLE_AUTHORITY",
    "is_production_runtime_authority",
]
