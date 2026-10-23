"""Mechanical production-authority freeze (Phase 0).

These tests prove the CLI/job import graph uses one publisher, one validator,
one prompt engine, and one orchestrator. They do not call providers.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from proposal_ai_agent.fixed_templates.runtime_authority import (
    FORBIDDEN_CLI_IMPORT_PREFIXES,
    PRODUCTION_PROMPT_POLICY,
    PRODUCTION_TEMPLATE_INTELLIGENCE_FLOW,
)
from proposal_ai_agent.template_architecture.generation_job import CheckpointedGenerationJob
from proposal_ai_agent.template_architecture.models import ContentType
from proposal_ai_agent.template_architecture.prompt_engine import JinjaPromptRenderer
from proposal_ai_agent.template_architecture.publisher import TemplatePublisher as ProductionPublisher
from proposal_ai_agent.template_architecture.runtime import DEFAULT_POLICIES, PromptEngine
from proposal_ai_agent.template_architecture.validated_generation import (
    ValidatedTemplateGenerationService,
)


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def _module_path(qualname: str) -> Path | None:
    relative = Path(*qualname.split("."))
    py_file = SRC / relative.with_suffix(".py")
    package = SRC / relative / "__init__.py"
    if py_file.is_file():
        return py_file
    if package.is_file():
        return package
    return None


def _package_parts(qualname: str, path: Path) -> list[str]:
    parts = qualname.split(".")
    if path.name == "__init__.py":
        return parts
    return parts[:-1]


def _imported_qualnames(qualname: str, path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = _package_parts(qualname, path)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parent = package[: len(package) - (node.level - 1)] if node.level else package
                prefix = ".".join(parent)
                if node.module:
                    found.add(f"{prefix}.{node.module}" if prefix else node.module)
                elif prefix:
                    found.add(prefix)
            elif node.module:
                found.add(node.module)
    return found


def _reachable_from(start: str) -> set[str]:
    seen: set[str] = set()
    queue = [start]
    while queue:
        current = queue.pop()
        if current in seen:
            continue
        seen.add(current)
        path = _module_path(current)
        if path is None:
            continue
        for imported in _imported_qualnames(current, path):
            if imported == current or not imported.startswith("proposal_ai_agent"):
                continue
            if imported not in seen:
                queue.append(imported)
    return seen


def test_production_call_graph_constant_matches_cli_spine() -> None:
    assert PRODUCTION_TEMPLATE_INTELLIGENCE_FLOW == (
        "proposal_ai_agent.__main__",
        "TemplateRegistry",
        "CheckpointedGenerationJob",
        "ValidatedTemplateGenerationService",
        "PromptEngine/narrative_v3",
        "NarrativeValidator",
        "template_architecture.publisher.TemplatePublisher",
        "ooxml_binding",
    )
    assert PRODUCTION_PROMPT_POLICY == {
        "policy_id": "narrative_prompt_policy_v3",
        "user_template": "narrative_v3.j2",
        "renderer": "JinjaPromptRenderer",
    }


def test_cli_import_graph_uses_production_publisher_validator_prompt_and_job() -> None:
    graph = _reachable_from("proposal_ai_agent.__main__")
    assert "proposal_ai_agent.template_architecture.generation_job" in graph
    assert "proposal_ai_agent.template_architecture.validated_generation" in graph
    assert "proposal_ai_agent.template_architecture.runtime" in graph
    assert "proposal_ai_agent.template_architecture.prompt_engine.renderer" in graph
    assert "proposal_ai_agent.template_architecture.benchmark" in graph
    assert "proposal_ai_agent.template_architecture.publisher" in graph
    assert "proposal_ai_agent.template_architecture.ooxml_binding" in graph
    assert "proposal_ai_agent.template_architecture.package_runtime_policy" in graph
    assert "proposal_ai_agent.project_facts" in graph


def test_cli_import_graph_excludes_legacy_publisher_validator_and_orchestrator() -> None:
    graph = _reachable_from("proposal_ai_agent.__main__")
    for forbidden in FORBIDDEN_CLI_IMPORT_PREFIXES:
        leaked = [module for module in graph if module == forbidden or module.startswith(forbidden + ".")]
        assert leaked == [], f"{forbidden} reachable from CLI: {leaked}"
    assert "proposal_ai_agent.phase2d" not in graph
    assert "proposal_ai_agent.proposal_generation.publishing.template_publisher" not in graph
    assert "proposal_ai_agent.proposal_generation.publishing.openxml_editor" not in graph
    assert "proposal_ai_agent.fixed_templates.generation_service" not in graph
    assert "proposal_ai_agent.template_architecture.document_authoring" not in graph
    assert "proposal_ai_agent.template_architecture.development_preview_publisher" not in graph


def test_job_defaults_to_architecture_publisher_and_validated_service() -> None:
    source = inspect.getsource(CheckpointedGenerationJob.__init__)
    assert "TemplatePublisher(runtime.registry)" in source
    assert "ValidatedTemplateGenerationService" in source
    assert inspect.getmodule(CheckpointedGenerationJob).__name__ == (
        "proposal_ai_agent.template_architecture.generation_job"
    )
    job_module = inspect.getsource(inspect.getmodule(CheckpointedGenerationJob))
    assert "from .publisher import TemplatePublisher" in job_module
    assert "proposal_generation.publishing" not in job_module
    assert "assert_runtime_package_allowed" in job_module
    assert "assert_active_for_new_job" in job_module
    assert "allow_historical_package" in inspect.getsource(CheckpointedGenerationJob.__init__)


def test_validated_generation_defaults_to_narrative_validator() -> None:
    source = inspect.getsource(ValidatedTemplateGenerationService.__init__)
    assert "self.validator = validator or NarrativeValidator()" in source
    module_source = inspect.getsource(inspect.getmodule(ValidatedTemplateGenerationService))
    assert "from .benchmark import" in module_source
    assert "NarrativeValidator" in module_source
    assert "FixedTemplateGenerationService" not in module_source
    assert "slot_validation" not in module_source


def test_production_prompt_path_is_prompt_engine_narrative_v3() -> None:
    narrative = DEFAULT_POLICIES[ContentType.NARRATIVE]
    assert narrative.policy_id == "narrative_prompt_policy_v3"
    assert narrative.user_template == "narrative_v3.j2"
    engine_source = inspect.getsource(PromptEngine)
    assert "JinjaPromptRenderer" in engine_source
    renderer_path = (
        SRC
        / "proposal_ai_agent"
        / "template_architecture"
        / "prompt_engine"
        / "policies"
        / "narrative_v3.j2"
    )
    assert renderer_path.is_file()
    assert inspect.getmodule(JinjaPromptRenderer).__name__.endswith("prompt_engine.renderer")


def test_legacy_template_publisher_is_a_different_class() -> None:
    from proposal_ai_agent.proposal_generation.publishing.template_publisher import (
        TemplatePublisher as LegacyPublisher,
    )

    assert ProductionPublisher is not LegacyPublisher
    assert ProductionPublisher.__module__ == "proposal_ai_agent.template_architecture.publisher"
    assert LegacyPublisher.__module__ == (
        "proposal_ai_agent.proposal_generation.publishing.template_publisher"
    )
    assert inspect.getmodule(LegacyPublisher).PRODUCTION_RUNTIME_AUTHORITY is False


def test_cli_source_does_not_name_legacy_orchestrator_or_publisher() -> None:
    cli = (SRC / "proposal_ai_agent" / "__main__.py").read_text(encoding="utf-8")
    for forbidden in (
        "ProposalGenerationOrchestrator",
        "FixedTemplateGenerationService",
        "proposal_generation.publishing",
        "document_authoring",
        "DevelopmentPreviewPublisher",
        "phase2d",
    ):
        assert forbidden not in cli
    assert "CheckpointedGenerationJob" in cli
    assert "ValidatedTemplateGenerationService" in cli
    assert "from .project_facts import load_project_facts" in cli


def test_phase2d_reexports_extracted_fact_loader() -> None:
    from proposal_ai_agent.phase2d import load_project_facts as legacy_loader
    from proposal_ai_agent.project_facts import load_project_facts as extracted_loader

    assert legacy_loader is extracted_loader


def test_confirmed_dead_placeholder_packages_removed() -> None:
    for name in ("retrieval", "export", "utils", "generation", "prompts"):
        assert _module_path(f"proposal_ai_agent.{name}") is None
