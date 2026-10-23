"""Offline CASE A–N for generic provider execution chunking.

No live provider calls. Partitioning is template-agnostic.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from proposal_ai_agent.template_architecture.e0_offline_fixtures import (
    application_metadata,
    build_complete_facts,
)
from proposal_ai_agent.template_architecture.generation import (
    derive_block_visible_output_budget,
)
from proposal_ai_agent.template_architecture.generation_blocks import GenerationBlockPlan
from proposal_ai_agent.template_architecture.models import (
    ContentType,
    LengthContract,
    ParagraphContract,
    SlotContract,
)
from proposal_ai_agent.template_architecture.provider_contracts import (
    CompletionStatus,
    ProviderResponse,
)
from proposal_ai_agent.template_architecture.provider_execution_chunking import (
    JSON_HEADROOM_POLICY,
    MAX_DESTINATIONS_PER_CHUNK,
    SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT,
    SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED,
    SingleDestinationOutputBudgetExceeded,
    destination_needs_block_provider_redrive,
    estimate_structured_chunk_output_tokens,
    partition_destinations_for_provider_execution,
)
from proposal_ai_agent.template_architecture.quantitative_provenance import (
    QuantitativeClaimProvenanceEngine,
)
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.runtime import FactSelector, TemplateRuntime
from proposal_ai_agent.template_architecture.validated_generation import (
    ValidatedTemplateGenerationService,
)
from tests.test_generation_blocks import OfflineProvider


ROOT = Path(__file__).resolve().parents[1]
PLAN_PATH = ROOT / "runtime_plans/project_pru_2.0.0_generation_blocks_v1.json"
ENGINE = QuantitativeClaimProvenanceEngine()


def _slot(slot_id: str, *, max_words: int = 200) -> SlotContract:
    return SlotContract(
        slot_id=slot_id,
        display_name=slot_id,
        semantic_role="body",
        content_type=ContentType.NARRATIVE,
        purpose="Narrative body.",
        required_facts=(),
        coverage_requirements=(),
        length=LengthContract(min_words=0, preferred_words=min(20, max_words), max_words=max_words),
        paragraphs=ParagraphContract(min=1, preferred=1, max=3),
        binding_id="binding_" + slot_id,
    )


def _partition(ids_and_words: list[tuple[str, int]], *, block_id: str = "LOGICAL_A", limit: int | None = None):
    slots = {_id: _slot(_id, max_words=words) for _id, words in ids_and_words}
    return partition_destinations_for_provider_execution(
        logical_block_id=block_id,
        destination_ids=tuple(_id for _id, _ in ids_and_words),
        slot_contracts_by_id=slots,
        safe_limit=limit,
    ), slots


def test_case_a_small_block_fits_one_chunk() -> None:
    chunks, _ = _partition([("a", 40), ("b", 40), ("c", 40)])
    assert len(chunks) == 1
    assert chunks[0].destination_ids == ("a", "b", "c")
    assert chunks[0].estimated_output_tokens <= SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT


def test_case_b_large_block_splits_and_covers_each_destination_once() -> None:
    items = [(f"d{i}", 220) for i in range(12)]
    chunks, slots = _partition(items)
    assert len(chunks) > 1
    seen = [dest for chunk in chunks for dest in chunk.destination_ids]
    assert seen == [i[0] for i in items]
    assert len(seen) == len(set(seen))
    assert all(c.estimated_output_tokens <= SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT for c in chunks)
    for chunk in chunks:
        budget = derive_block_visible_output_budget(
            [slots[d] for d in chunk.destination_ids],
            max_output_tokens=7200,
        )
        assert budget == chunk.estimated_output_tokens


def test_case_c_destination_order_preserved() -> None:
    chunks, _ = _partition(
        [("a", 180), ("b", 180), ("c", 400), ("d", 200), ("e", 350)],
        limit=2500,
    )
    assert [d for c in chunks for d in c.destination_ids] == ["a", "b", "c", "d", "e"]


def test_case_f_single_destination_oversize_is_explicit() -> None:
    with pytest.raises(SingleDestinationOutputBudgetExceeded) as caught:
        _partition([("huge", 5000)], limit=1000)
    assert caught.value.code == SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED
    assert caught.value.destination_id == "huge"


def test_case_n_unknown_template_id_uses_same_policy() -> None:
    chunks, _ = _partition(
        [(f"x{i}", 220) for i in range(10)],
        block_id="FUTURE_UNKNOWN_TEMPLATE_BLOCK",
    )
    assert all(c.logical_block_id == "FUTURE_UNKNOWN_TEMPLATE_BLOCK" for c in chunks)
    assert "template_id" not in JSON_HEADROOM_POLICY
    assert MAX_DESTINATIONS_PER_CHUNK is None
    assert SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT == JSON_HEADROOM_POLICY["safe_provider_visible_output_limit"]


def test_case_k_technical_proposal_sized_synthetic_partitions_below_safe_budget() -> None:
    items = [(f"tech_{i}", 200) for i in range(11)]
    chunks, _ = _partition(items, block_id="TECH_SYNTH_BLOCK")
    assert len(chunks) >= 2
    assert all(c.estimated_output_tokens <= SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT for c in chunks)
    assert sum(len(c.destination_ids) for c in chunks) == 11


def test_case_l_project_pru_small_blocks_do_not_split_unnecessarily() -> None:
    package = TemplateRegistry(ROOT / "template_registry").load("project_pru", "2.0.0")
    plan = GenerationBlockPlan.load(PLAN_PATH)
    small = next(b for b in plan.blocks if b.block_id == "PLATFORM_SURVEY")
    slots = {sid: package.slot(sid) for sid in small.destination_ids}
    est = estimate_structured_chunk_output_tokens([slots[s] for s in small.destination_ids])
    assert est <= SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT
    chunks = partition_destinations_for_provider_execution(
        logical_block_id=small.block_id,
        destination_ids=small.destination_ids,
        slot_contracts_by_id=slots,
    )
    assert len(chunks) == 1


def test_case_l_project_pru_oversized_introduction_does_split() -> None:
    package = TemplateRegistry(ROOT / "template_registry").load("project_pru", "2.0.0")
    plan = GenerationBlockPlan.load(PLAN_PATH)
    intro = next(b for b in plan.blocks if b.block_id == "INTRODUCTION")
    slots = {sid: package.slot(sid) for sid in intro.destination_ids}
    est = estimate_structured_chunk_output_tokens([slots[s] for s in intro.destination_ids])
    assert est > SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT
    chunks = partition_destinations_for_provider_execution(
        logical_block_id=intro.block_id,
        destination_ids=intro.destination_ids,
        slot_contracts_by_id=slots,
    )
    assert len(chunks) > 1
    assert all(c.estimated_output_tokens <= SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT for c in chunks)


def test_case_m_shipping_representative_greedy_policy_is_generic() -> None:
    # Shipping packages are immutable here; use representative length profiles.
    items = [(f"ship_{i}", 160) for i in range(8)]
    chunks, _ = _partition(items, block_id="SHIPPING_REP")
    assert [d for c in chunks for d in c.destination_ids] == [i[0] for i in items]
    assert all(c.estimated_output_tokens <= SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT for c in chunks)


def test_redrive_helper_reuses_validated_and_retries_truncated() -> None:
    assert not destination_needs_block_provider_redrive(
        status_name="VALIDATED",
        block_initial_received=True,
        pending_block_output=None,
        block_repair_started=False,
        hard_fail_findings=(),
        failure_codes=(),
    )
    assert destination_needs_block_provider_redrive(
        status_name="FAILED_CONTENT",
        block_initial_received=True,
        pending_block_output=None,
        block_repair_started=False,
        hard_fail_findings=("TRUNCATED_OUTPUT",),
        failure_codes=("TRUNCATED_OUTPUT",),
    )
    assert not destination_needs_block_provider_redrive(
        status_name="FAILED_CONTENT",
        block_initial_received=True,
        pending_block_output="pending prose",
        block_repair_started=False,
        hard_fail_findings=("WORD_COUNT_ABOVE_MAXIMUM",),
        failure_codes=("WORD_COUNT_ABOVE_MAXIMUM",),
    )


@pytest.fixture
def block_setup(tmp_path):
    runtime = TemplateRuntime(TemplateRegistry(ROOT / "template_registry"))
    runtime.fact_selector = FactSelector(application_metadata=application_metadata())
    provider = OfflineProvider()
    service = ValidatedTemplateGenerationService(runtime, provider, enable_style_rag=False)
    plan = GenerationBlockPlan.load(PLAN_PATH)
    package = TemplateRegistry(ROOT / "template_registry").load("project_pru", "2.0.0")
    facts = build_complete_facts(package.slot_contracts)
    return runtime, provider, service, plan, facts, package


def test_case_a_generate_block_single_chunk_unchanged_semantics(block_setup) -> None:
    _runtime, provider, service, plan, facts, _package = block_setup
    block = next(b for b in plan.blocks if b.block_id == "PLATFORM_SURVEY")
    results = dict(service.generate_block("project_pru", "2.0.0", block, facts, plan=plan))
    assert set(results) == set(block.destination_ids)
    assert len(provider.requests) == 1
    assert all(r.get("execution_chunk_id", "").endswith("__c00") for r in results.values())
    assert all(r.get("logical_block_id") == "PLATFORM_SURVEY" for r in results.values())


def test_case_b_generate_block_splits_introduction(block_setup) -> None:
    _runtime, provider, service, plan, facts, _package = block_setup
    block = next(b for b in plan.blocks if b.block_id == "INTRODUCTION")
    results = dict(service.generate_block("project_pru", "2.0.0", block, facts, plan=plan))
    assert set(results) == set(block.destination_ids)
    assert len(provider.requests) > 1
    assert sum(1 for r in results.values() if r.get("model_call_count")) == len(provider.requests)
    order = list(results)
    assert order == list(block.destination_ids) or set(order) == set(block.destination_ids)


def test_cases_d_e_middle_chunk_truncation_isolated_and_resume(block_setup) -> None:
    runtime, _provider, _service, plan, facts, _package = block_setup
    intro = next(b for b in plan.blocks if b.block_id == "INTRODUCTION")

    class TruncatingProvider(OfflineProvider):
        def generate(self, request):
            response = super().generate(request)
            if "__c01" in str(request.slot_id):
                return response.model_copy(
                    update={
                        "completion_status": CompletionStatus.TRUNCATED_OUTPUT,
                        "stop_reason": CompletionStatus.TRUNCATED_OUTPUT,
                        "raw_finish_reason": "max_tokens",
                        "visible_output_tokens": request.visible_output_budget,
                    }
                )
            return response

    truncating = TruncatingProvider()
    service = ValidatedTemplateGenerationService(runtime, truncating, enable_style_rag=False)
    first = dict(service.generate_block("project_pru", "2.0.0", intro, facts, plan=plan))
    truncated = [
        sid
        for sid, row in first.items()
        if "TRUNCATED_OUTPUT" in (row.get("final_failures") or ())
        or "TRUNCATED_OUTPUT" in (row.get("hard_fail_findings") or ())
    ]
    validated = [sid for sid, row in first.items() if row.get("status") == "VALIDATED"]
    assert truncated
    assert validated
    assert not set(truncated) & set(validated)
    assert all(first[sid]["execution_chunk_id"].endswith("__c01") for sid in truncated)
    assert all(not first[sid]["execution_chunk_id"].endswith("__c01") for sid in validated)

    # Resume decision: validated siblings skipped; truncated chunk redriven.
    for sid in validated:
        assert not destination_needs_block_provider_redrive(
            status_name="VALIDATED",
            block_initial_received=bool(first[sid].get("block_initial_received")),
            pending_block_output=first[sid].get("pending_block_output"),
            block_repair_started=False,
            hard_fail_findings=tuple(first[sid].get("hard_fail_findings") or ()),
            failure_codes=tuple(first[sid].get("final_failures") or ()),
        )
    for sid in truncated:
        assert destination_needs_block_provider_redrive(
            status_name="FAILED_CONTENT",
            block_initial_received=bool(first[sid].get("block_initial_received")),
            pending_block_output=first[sid].get("pending_block_output"),
            block_repair_started=False,
            hard_fail_findings=tuple(first[sid].get("hard_fail_findings") or ()),
            failure_codes=tuple(first[sid].get("final_failures") or ()),
        )

    offline = OfflineProvider()
    service2 = ValidatedTemplateGenerationService(runtime, offline, enable_style_rag=False)
    retry_block = intro.model_copy(update={"destination_ids": tuple(truncated)})
    retried = dict(service2.generate_block("project_pru", "2.0.0", retry_block, facts, plan=plan))
    assert set(retried) == set(truncated)
    assert all(row.get("status") == "VALIDATED" for row in retried.values())
    assert len(offline.requests) >= 1
    resumed_dests = [
        dest["destination_ref"]
        for req in offline.requests
        if getattr(req, "response_schema", None) is not None
        for dest in json.loads(req.user_prompt)["destinations"]
    ]
    assert len(resumed_dests) == len(truncated)


def test_case_g_schema_failure_isolated_to_chunk(block_setup) -> None:
    _runtime, provider, service, plan, facts, _package = block_setup
    intro = next(b for b in plan.blocks if b.block_id == "INTRODUCTION")

    class SchemaFailSecond(OfflineProvider):
        def generate(self, request):
            if "__c01" in request.slot_id:
                return ProviderResponse(
                    text="{not-json",
                    completion_status=CompletionStatus.COMPLETE,
                    stop_reason=CompletionStatus.COMPLETE,
                    provider_attempts=1,
                    provider=self.provider_id,
                    model=self.model,
                )
            return super().generate(request)

    runtime = block_setup[0]
    bad = SchemaFailSecond()
    service = ValidatedTemplateGenerationService(runtime, bad, enable_style_rag=False)
    results = dict(service.generate_block("project_pru", "2.0.0", intro, facts, plan=plan))
    failed = [sid for sid, row in results.items() if row["status"] != "VALIDATED"]
    passed = [sid for sid, row in results.items() if row["status"] == "VALIDATED"]
    assert failed and passed
    assert all(results[sid]["execution_chunk_id"].endswith("__c01") for sid in failed)
    assert all(not results[sid]["execution_chunk_id"].endswith("__c01") for sid in passed)


def test_case_h_grounding_failure_remains_hard(block_setup) -> None:
    _runtime, provider, service, plan, facts, _package = block_setup
    block = next(b for b in plan.blocks if b.block_id == "PLATFORM_SURVEY")

    def mutate(rows, _request):
        rows[0]["content"] = "We will deliver 999 secret widgets without evidence."
        return rows

    provider.mutate = mutate
    results = dict(service.generate_block("project_pru", "2.0.0", block, facts, plan=plan))
    first = block.destination_ids[0]
    assert results[first]["status"] == "FAILED"
    assert any("UNSUPPORTED_QUANTITY" in str(c) for c in results[first]["final_failures"])


def test_case_i_style_rag_off_same_chunking(block_setup) -> None:
    _runtime, provider, service, plan, facts, _package = block_setup
    assert service.enable_style_rag is False
    intro = next(b for b in plan.blocks if b.block_id == "INTRODUCTION")
    results = dict(service.generate_block("project_pru", "2.0.0", intro, facts, plan=plan))
    assert len({r["execution_chunk_id"] for r in results.values()}) > 1


def test_case_j_style_rag_on_fixture_same_chunking_firewall(block_setup) -> None:
    runtime, _provider, _service, plan, facts, _package = block_setup
    provider = OfflineProvider()
    service = ValidatedTemplateGenerationService(runtime, provider, enable_style_rag=True)
    intro = next(b for b in plan.blocks if b.block_id == "INTRODUCTION")
    results = dict(service.generate_block("project_pru", "2.0.0", intro, facts, plan=plan))
    assert len({r["execution_chunk_id"] for r in results.values()}) > 1
    # Style remains non-factual authority: quantitative firewall still applies.
    narrative = "Secret budget is exactly 424242 dollars."
    result = ENGINE.validate(
        narrative=narrative,
        selected_facts={"evidence": "Platform survey for coastal mapping."},
        slot=_slot("style_firewall"),
    )
    assert not result.passed


def test_quantitative_validator_regression_still_hard_fails_true_hallucination() -> None:
    result = ENGINE.validate(
        narrative="Delivery includes 777 undocumented sensors.",
        selected_facts={"evidence": "Platform survey for coastal mapping."},
        slot=_slot("qty"),
    )
    assert not result.passed


def test_policy_constants_centralized() -> None:
    assert JSON_HEADROOM_POLICY["fixed_overhead_tokens"] == 96
    assert JSON_HEADROOM_POLICY["per_destination_overhead_tokens"] == 48
    assert JSON_HEADROOM_POLICY["serialization_variance_tokens"] == 128
    assert SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT == 4800
    assert MAX_DESTINATIONS_PER_CHUNK is None
