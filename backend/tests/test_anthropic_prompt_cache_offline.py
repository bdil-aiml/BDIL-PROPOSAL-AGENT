"""Offline Anthropic prompt-cache request construction and prefix metrics."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from proposal_ai_agent.application.review_policy import application_prompt_cache_enabled
from proposal_ai_agent.template_architecture.anthropic import AnthropicTextProvider
from proposal_ai_agent.template_architecture.anthropic_prompt_cache import (
    extract_prompt_text_from_system_field,
    longest_common_prefix,
    measure_execution_chunk_prefix_metrics,
    project_sonnet5_cached_cost_reduction,
)
from proposal_ai_agent.template_architecture.generation_blocks import BLOCK_RULES
from proposal_ai_agent.template_architecture.models import ContentType
from proposal_ai_agent.template_architecture.provider_contracts import ProviderRequest


def _sample_request() -> ProviderRequest:
    return ProviderRequest(
        system_prompt="Stable system instructions for all chunks.",
        user_prompt='{"destinations":[{"destination_ref":"a","narrative_contract":"facts"}]}',
        visible_output_budget=512,
        content_type=ContentType.NARRATIVE,
        template_id="project_pru",
        template_version="2.0.0",
        slot_id="purpose_body",
    )


def test_prompt_cache_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APPLICATION_ENABLE_PROMPT_CACHE", raising=False)
    assert application_prompt_cache_enabled() is False


def test_cache_off_preserves_legacy_messages_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-offline")
    provider = AnthropicTextProvider(prompt_cache_enabled=False)
    body = provider.build_messages_body(_sample_request())
    assert isinstance(body["system"], str)
    assert body["system"] == _sample_request().system_prompt
    assert body["messages"][0]["content"] == _sample_request().user_prompt


def test_cache_on_keeps_factual_prompt_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-offline")
    provider = AnthropicTextProvider(prompt_cache_enabled=True)
    body = provider.build_messages_body(_sample_request())
    assert isinstance(body["system"], list)
    assert extract_prompt_text_from_system_field(body["system"]) == _sample_request().system_prompt
    assert body["messages"][0]["content"] == _sample_request().user_prompt
    assert body["messages"][0]["content"].count("facts") == 1


def test_cache_boundary_is_deterministic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-offline")
    provider = AnthropicTextProvider(prompt_cache_enabled=True)
    first = provider.build_messages_body(_sample_request())
    second = provider.build_messages_body(_sample_request())
    assert first == second


def test_execution_chunk_prefix_measurement_and_cost_projection() -> None:
    systems = [BLOCK_RULES, BLOCK_RULES, BLOCK_RULES]
    users = [
        '{"destinations":[{"destination_ref":"milestone_1_body","narrative_contract":"A"}]}',
        '{"destinations":[{"destination_ref":"milestone_2_body","narrative_contract":"B"}]}',
        '{"destinations":[{"destination_ref":"milestone_3_body","narrative_contract":"C"}]}',
    ]
    lcp = longest_common_prefix(users)
    assert lcp.startswith('{"destinations":[{"destination_ref":"')
    metrics = measure_execution_chunk_prefix_metrics(
        system_prompts=systems,
        user_prompts=users,
    )
    assert metrics["chunk_count"] == 3
    assert metrics["shared_system_bytes"] == len(BLOCK_RULES)
    assert metrics["estimated_cacheable_percent"] > 0.0
    cacheable_per_chunk = metrics["estimated_cacheable_input_tokens"] // len(users)
    variable_per_chunk = (
        metrics["estimated_total_input_tokens"] - metrics["estimated_cacheable_input_tokens"]
    ) // len(users)
    savings = project_sonnet5_cached_cost_reduction(
        chunk_count=len(users),
        cacheable_input_tokens_per_chunk=cacheable_per_chunk,
        variable_input_tokens_per_chunk=max(1, variable_per_chunk),
        output_tokens_per_chunk=400,
    )
    assert savings["estimated_cost_reduction_percent"] > 0.0


def test_offline_chunk_plan_fixture_prefix_overlap() -> None:
    root = Path(__file__).resolve().parents[1]
    plan_path = root / "runtime_plans/project_pru_2.0.0_generation_blocks_v1.json"
    if not plan_path.is_file():
        pytest.skip("block plan fixture absent")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    assert plan["template_id"] == "project_pru"
    # Structural proof only: block batching reuses BLOCK_RULES system across chunks.
    metrics = measure_execution_chunk_prefix_metrics(
        system_prompts=[BLOCK_RULES] * 4,
        user_prompts=[f'{{"chunk":{index}}}' for index in range(4)],
    )
    assert metrics["estimated_cacheable_percent"] >= 50.0
