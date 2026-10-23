"""Offline Style-RAG runtime: factory, statuses, non-blocking skips."""

from __future__ import annotations

import pytest

from proposal_ai_agent.application.review_policy import application_style_rag_enabled
from proposal_ai_agent.proposal_generation.style_rag_runtime import (
    NON_BLOCKING_STYLE_RAG_STATUSES,
    STYLE_RAG_SKIPPED_DISABLED,
    STYLE_RAG_SKIPPED_NO_APPROVED_MATCH,
    STYLE_RAG_SKIPPED_NO_CORPUS,
    STYLE_RAG_USED,
    style_rag_runtime_status,
)
from proposal_ai_agent.proposal_generation.style_retrieval import StyleRetriever
from proposal_ai_agent.proposal_generation.style_retriever_factory import (
    build_approved_style_retriever,
)
from proposal_ai_agent.template_architecture.models import (
    ContentType,
    LengthContract,
    ParagraphContract,
    SlotContract,
)
from proposal_ai_agent.template_architecture.style_authoring import (
    resolve_style_authoring_bundle,
)
from tests.test_generation_blocks import OfflineProvider


def narrative_slot() -> SlotContract:
    return SlotContract(
        slot_id="purpose_body",
        display_name="Purpose",
        semantic_role="purpose_body",
        content_type=ContentType.NARRATIVE,
        purpose="Describe purpose using only project facts.",
        required_facts=("customer", "operating_range"),
        coverage_requirements=("purpose",),
        length=LengthContract(min_words=5, preferred_words=20, max_words=120),
        paragraphs=ParagraphContract(min=1, preferred=1, max=2),
        binding_id="binding_purpose_body",
    )


class _FakeInner:
    def retrieve(self, query):
        return ()


def test_style_retriever_factory_missing_env_is_non_blocking(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "STYLE_QDRANT_COLLECTION",
        "STYLE_EMBEDDING_MODEL",
        "STYLE_EMBEDDING_DIMENSION",
        "STYLE_OLLAMA_URL",
        "STYLE_QDRANT_URL",
        "STYLE_QDRANT_PATH",
    ):
        monkeypatch.delenv(key, raising=False)
    built = build_approved_style_retriever()
    assert built.retriever is None
    assert built.diagnostic and "missing_env" in built.diagnostic


def test_runtime_status_skipped_when_disabled() -> None:
    status = style_rag_runtime_status(
        enable_style_rag=False,
        content_type=ContentType.NARRATIVE,
        style_retriever_present=True,
        retrieval_status="STYLE_MATCHED",
        style_reference_used=True,
    )
    assert status == STYLE_RAG_SKIPPED_DISABLED
    assert status in NON_BLOCKING_STYLE_RAG_STATUSES


def test_runtime_status_used_on_approved_match() -> None:
    status = style_rag_runtime_status(
        enable_style_rag=True,
        content_type=ContentType.NARRATIVE,
        style_retriever_present=True,
        retrieval_status="STYLE_MATCHED",
        style_reference_used=True,
    )
    assert status == STYLE_RAG_USED


def test_runtime_status_no_match_non_blocking() -> None:
    status = style_rag_runtime_status(
        enable_style_rag=True,
        content_type=ContentType.NARRATIVE,
        style_retriever_present=True,
        retrieval_status="NO_APPROVED_STYLE_MATCH",
    )
    assert status == STYLE_RAG_SKIPPED_NO_APPROVED_MATCH
    assert status in NON_BLOCKING_STYLE_RAG_STATUSES


def test_resolve_style_bundle_without_retriever_continues_facts_only() -> None:
    slot = narrative_slot()
    bundle = resolve_style_authoring_bundle(
        slot=slot,
        template_id="project_pru",
        style_retriever=None,
    )
    assert bundle.style_reference_used is False
    assert bundle.style_contract.get("style_reference_used") is False


def test_empty_corpus_maps_to_skipped_no_approved_match_observability() -> None:
    from proposal_ai_agent.template_architecture.runtime import TemplateRuntime
    from proposal_ai_agent.template_architecture.registry import TemplateRegistry
    from proposal_ai_agent.template_architecture.validated_generation import (
        ValidatedTemplateGenerationService,
    )
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    runtime = TemplateRuntime(TemplateRegistry(root / "template_registry"))
    service = ValidatedTemplateGenerationService(
        runtime,
        OfflineProvider(),
        enable_style_rag=True,
        style_retriever=StyleRetriever(_FakeInner()),
    )
    slot = narrative_slot()
    bundle = resolve_style_authoring_bundle(
        slot=slot,
        template_id="project_pru",
        style_retriever=service.style_retriever,
    )
    status = service._style_rag_observability(slot, bundle)
    assert status == STYLE_RAG_SKIPPED_NO_APPROVED_MATCH


def test_default_rag_env_off() -> None:
    assert application_style_rag_enabled() is False

