"""Production-graph batch acceptance; every provider is deterministic and offline."""
import json
import re
import socket
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree as ET

import pytest

from proposal_ai_agent.template_architecture.checkpoint import CheckpointStore, ResumeConfigurationMismatch
from proposal_ai_agent.template_architecture.benchmark import NarrativeValidationResult
from proposal_ai_agent.template_architecture.e0_offline_fixtures import build_complete_facts, application_metadata
from proposal_ai_agent.template_architecture.fingerprints import canonical_hash
from proposal_ai_agent.template_architecture.generation_blocks import GenerationBlockPlan, parse_block_response
from proposal_ai_agent.template_architecture.generation_block_planner import (
    plan_experimental_physical_region_blocks,
)
from proposal_ai_agent.template_architecture.generation_job import CheckpointedGenerationJob
from proposal_ai_agent.template_architecture.placeholder_audit import audit_residual_placeholders
from proposal_ai_agent.template_architecture.registry import TemplateRegistry, digest_file
from proposal_ai_agent.template_architecture.runtime import TemplateRuntime, FactSelector
from proposal_ai_agent.project_facts import load_project_facts
from proposal_ai_agent.template_architecture.validated_generation import ValidatedTemplateGenerationService
from tests.test_c2_e0_offline import OfflineProvider as SingleOfflineProvider

ROOT = Path(__file__).resolve().parents[1]
PLAN_PATH = ROOT / "runtime_plans/project_pru_2.0.0_generation_blocks_v1.json"


class OfflineProvider(SingleOfflineProvider):
    """One structured response per real request, with controllable fault injection."""
    def __init__(self, mutate=None, before_request=None):
        super().__init__()
        self.mutate = mutate
        self.before_request = before_request

    def generate(self, request):
        if self.before_request:
            self.before_request(request)
        if getattr(request, "response_schema", None) is None:
            self.requests.append(request)
            return self._grounded_response(request)
        self.requests.append(request)
        results = []
        response = None
        for destination in json.loads(request.user_prompt)["destinations"]:
            individual = request.model_copy(update={
                "user_prompt": destination["narrative_contract"],
                "system_prompt": destination["system_contract"], "response_schema": None})
            response = self._grounded_response(individual)
            results.append({"destination_ref": destination["destination_ref"], "content": response.text})
        if self.mutate:
            results = self.mutate(results, request)
        return response.model_copy(update={"text": json.dumps({"results": results}),
            "input_tokens": 123, "visible_output_tokens": 45,
            "reasoning_or_thinking_tokens": 6, "request_duration_seconds": .25,
            "metrics": {"cached_token_count": 7}})

    @staticmethod
    def _grounded_response(request):
        # The previous double appended bare coverage words. That is precisely
        # the loophole under test; provide selected field/value propositions.
        prompt = request.user_prompt
        match = re.search(r"VERIFIED (?:FACTS ONLY|RELEVANT FACTS):\s*\n(.*?)(?:\n(?:AUTHORING CRAFT|DELIVERY REQUIREMENTS|EXISTING FULL NARRATIVE):|\Z)", prompt, re.S)
        statements = []
        for _label, value in re.findall(r"^- ([^\n:]+): (.+)$", match.group(1) if match else "", re.M):
            text = value.strip().rstrip(".")
            if text:
                statements.append(text + ".")
        from proposal_ai_agent.template_architecture.provider_contracts import CompletionStatus, ProviderResponse
        return ProviderResponse(text=" ".join(statements), completion_status=CompletionStatus.COMPLETE,
            stop_reason=CompletionStatus.COMPLETE, provider_attempts=1, provider="offline", model="test")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("network forbidden in block acceptance")
    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)


@pytest.fixture(scope="module")
def package():
    return TemplateRegistry(ROOT / "template_registry").load("project_pru", "2.0.3")


@pytest.fixture
def setup(package):
    runtime = TemplateRuntime(TemplateRegistry(ROOT / "template_registry"))
    runtime.fact_selector = FactSelector(application_metadata=application_metadata())
    provider = OfflineProvider()
    service = ValidatedTemplateGenerationService(runtime, provider, enable_style_rag=False)
    # Preserve the block partition under the approved schema/coverage successor.
    # The production 2.0.0 plan remains immutable; this is an experimental test plan.
    plan = rehash(GenerationBlockPlan.load(PLAN_PATH),
                  template_version="2.0.3", package_hash=runtime.load_package("project_pru", "2.0.3").manifest.package_hash)
    plan.validate_package(package)
    return runtime, provider, service, plan, build_complete_facts(package.slot_contracts)


def rehash(plan, **updates):
    data = plan.model_dump(mode="json", exclude={"block_plan_hash"})
    data.update(updates)
    return GenerationBlockPlan.model_validate({**data, "block_plan_hash": canonical_hash(data)})


def introduction(plan, count=None):
    block = plan.blocks[0]
    return block if count is None else block.model_copy(update={"destination_ids": block.destination_ids[:count]})


def run_block(setup, block=None):
    runtime, provider, service, plan, facts = setup
    return dict(service.generate_block("project_pru", "2.0.3", block or introduction(plan, 3), facts, plan=plan))


def overlong_purpose(rows, setup):
    """Inject only a length failure; keep the destination's selected evidence.

    A generic unrelated sentence also triggers non-repairable grounding under
    the current policy. Corrupt exactly one destination across execution chunks.
    """
    target = setup[2]._destination_ref("purpose_1")
    maximum = setup[0].load_package("project_pru", "2.0.3").slot("purpose_1").length.max_words
    for row in rows:
        if row["destination_ref"] == target:
            seed = row["content"]
            assert seed.strip()
            row["content"] = " ".join([seed] * (maximum // len(seed.split()) + 1))
            assert len(row["content"].split()) > maximum
    return rows


def assert_two_intro_chunks(provider, service):
    """Current 4800-token execution contract splits this logical block in two."""
    assert len(provider.requests) == 2
    refs = [d["destination_ref"] for r in provider.requests for d in json.loads(r.user_prompt)["destinations"]]
    assert len(refs) == len(set(refs)) == 13
    assert service._destination_ref("purpose_1") in refs


def test_plan_exact_coverage_hash_and_ownership(package, setup):
    plan = setup[3]
    plan.validate_package(package)
    ids = [s for b in plan.blocks for s in b.destination_ids]
    assert len(ids) == len(set(ids)) == 77
    assert len(plan.blocks) == 14
    assert len(package.bindings) == 641
    for changed in [plan.model_copy(update={"package_hash": "0" * 64}),
                    rehash(plan, blocks=plan.model_dump(mode="json")["blocks"][:-1]),
                    rehash(plan, package_hash="0" * 64)]:
        with pytest.raises(ValueError):
            changed.validate_package(package)
    blocks = plan.model_dump(mode="json")["blocks"]
    blocks[0]["destination_ids"].append("t19_endurance")
    with pytest.raises(ValueError):
        rehash(plan, blocks=blocks).validate_package(package)


def test_three_destinations_one_call_and_separate_envelopes(setup):
    runtime, provider, service, plan, facts = setup
    facts.update(
        purpose="The purpose is proposed for survey.",
        objective="The project objective is planned for testing.",
    )
    result = run_block(setup)
    assert len(provider.requests) == 1
    assert sum(x["model_call_count"] for x in result.values()) == 1
    assert all(x["status"] == "VALIDATED" for x in result.values()), result
    request = provider.requests[0]
    for dest, slot_id in zip(json.loads(request.user_prompt)["destinations"], introduction(plan, 3).destination_ids):
        evidence = dest["narrative_contract"].split("VERIFIED FACTS ONLY:")[1].split("DELIVERY REQUIREMENTS:")[0]
        selected = runtime.fact_selector.select(runtime.load_package("project_pru", "2.0.3").slot(slot_id), facts).selected
        assert all(str(v) in evidence for v in selected.values())
        assert (facts["objective"] in evidence) == ("objective" in selected)
        assert (facts["purpose"] in evidence) == ("purpose" in selected)
        assert slot_id not in dest["narrative_contract"]
    assert "CLOSED EVIDENCE WORLD" in request.system_prompt


@pytest.mark.parametrize("bad", [
    "The platform range is 900 km.",
    "The platform is operational and deployed.",
    "The platform uses satellite communications and redundant navigation.",
    "Project Objective 2 is the planned platform programme role.",
    "purpose_1 is the proposed platform.",
])
def test_destination_grounding_and_metadata_rejections(setup, bad):
    setup[1].mutate = lambda rows, request: [{**r, "content": bad} if i == 0 else r for i, r in enumerate(rows)]
    result = run_block(setup)
    first, *siblings = result.values()
    if bad == "The platform uses satellite communications and redundant navigation.":
        # Severity policy v2 requires review for unsupported elaboration.
        assert first["status"] == "VALIDATED"
        assert first["severity_requires_review"] is True
        assert "GROUNDING_FAILURE:UNSUPPORTED_ELABORATION" in first["review_findings"]
        assert first["hard_fail_findings"] == []
    else:
        assert first["status"] == "FAILED"
    assert all(x["status"] == "VALIDATED" for x in siblings)
    assert len(setup[1].requests) == 1


def test_conflicting_sibling_quantity_cannot_bleed(setup):
    setup[4].update(purpose="The project objective range is 10 km.", objective="The project objective range is 900 km.")
    setup[1].mutate = lambda rows, request: [{**r, "content": "The project objective range is 900 km."} for r in rows]
    result = run_block(setup)
    assert "UNSUPPORTED_QUANTITY" in result["purpose_1"]["final_failures"]
    assert result["project_objective_1"]["status"] == "VALIDATED"


def test_sparse_one_sentence(setup):
    setup[4]["purpose"] = "The purpose is platform development."
    setup[1].mutate = lambda rows, request: [{**r, "content": "The purpose is platform development."} for r in rows]
    result = run_block(setup, introduction(setup[3], 2))
    assert all(x["status"] == "VALIDATED" for x in result.values())


@pytest.mark.parametrize("mode", ["missing", "extra", "duplicate", "opaque_leak"])
def test_response_routing(setup, mode):
    def mutate(rows, request):
        if mode == "missing": return rows[1:]
        if mode == "extra": return rows + [{"destination_ref": "unexpected", "content": "prose"}]
        if mode == "duplicate": return rows + [rows[0]]
        rows[0]["content"] = rows[0]["destination_ref"] + " The platform is proposed."
        return rows
    setup[1].mutate = mutate
    result = list(run_block(setup).values())
    assert result[0]["status"] == "FAILED"
    if mode in {"missing", "opaque_leak"}:
        assert all(x["status"] == "VALIDATED" for x in result[1:])
    else:
        assert all(x["status"] == "FAILED" for x in result)


def test_duplicate_json_fields_rejected():
    with pytest.raises(ValueError):
        parse_block_response('{"results": [], "results": []}', {"a"})


def make_job(tmp_path, setup, plan=None):
    runtime, provider, service, current, facts = setup
    return CheckpointedGenerationJob(runtime, provider, checkpoint_store=CheckpointStore(tmp_path / "cp"),
        generation_service=service, execution_strategy="GENERATION_BLOCK", block_plan=plan or current)


def test_complete_offline_docx_accounting_resume_and_fingerprint(tmp_path, setup, package):
    before = {p.name: digest_file(p) for p in Path(package.package_directory).iterdir() if p.is_file()}
    job = make_job(tmp_path, setup)
    args = dict(template_id="project_pru", version="2.0.3", facts=setup[4], output_path=tmp_path / "out.docx", generation_id="complete")
    result = job.run(**args)
    assert result["published"] is True, result
    # Oversized logical blocks partition into multiple provider execution chunks.
    expected_calls = 17
    assert result["model_call_count"] == expected_calls
    assert result["delivery_ready"] is False
    assert len(setup[1].requests) == expected_calls
    assert all(r.response_schema is not None for r in setup[1].requests)
    with ZipFile(args["output_path"]) as archive:
        for name in archive.namelist():
            if name.endswith(".xml"): ET.fromstring(archive.read(name))
    audit = audit_residual_placeholders(args["output_path"], [b.locator["token_id"] for b in package.bindings])
    assert audit["counts"]["CERTIFIED"] == 0
    assert before == {p.name: digest_file(p) for p in Path(package.package_directory).iterdir() if p.is_file()}
    state = job.checkpoint_store.load("complete")
    assert all(s.status.value == "VALIDATED" for s in state.slots.values())
    metrics = [m for s in state.slots.values() for m in s.provider_diagnostics]
    assert len(metrics) == expected_calls
    assert sum(m.prompt_token_count for m in metrics) == expected_calls * 123
    assert sum(m.provider_metrics["cached_token_count"] for m in metrics) == expected_calls * 7
    job.run(**args, resume=True)
    assert len(setup[1].requests) == expected_calls
    changed = rehash(setup[3], block_plan_version="1.0.1")
    with pytest.raises(ResumeConfigurationMismatch):
        make_job(tmp_path, setup, changed).run(**args, resume=True)
    Path(ROOT / "artifacts/GENERATION_BLOCK_OFFLINE_ACCOUNTING.json").write_text(json.dumps({
        "destinations": 77, "before_calls": 77, "after_calls": expected_calls,
        "maximum_calls_with_repairs": 77 + expected_calls, "package_unchanged": True,
        "bindings": 641, "certified_residuals": 0, "xml_valid": True,
        "input_tokens": expected_calls*123, "output_tokens": expected_calls*45, "thinking_tokens": expected_calls*6,
        "cached_tokens": expected_calls*7, "usage_source": "synthetic offline counters, not cost estimates",
        "execution_chunking": True,
    }, indent=2))


def test_partial_acceptance_checkpoint_before_repair_and_narrow_evidence(tmp_path, setup):
    # Make exactly five pending Introduction outputs by limiting the full plan's
    # first block and moving its other members to another valid block.
    blocks = setup[3].model_dump(mode="json")["blocks"]
    extra = blocks[0]["destination_ids"][5:]
    blocks[0]["destination_ids"] = blocks[0]["destination_ids"][:5]
    blocks.insert(1, {"block_id": "INTRODUCTION_REMAINDER", "destination_ids": extra})
    plan = rehash(setup[3], blocks=blocks)
    job = make_job(tmp_path, setup, plan)
    first_ids = plan.blocks[0].destination_ids
    setup[4].update(
        purpose="The purpose is coastal bathymetric mapping.",
        objective="The project objective is planned for survey.",
        scope="The scope testing is planned.",
    )
    def mutate(rows, request):
        if str(request.slot_id).startswith("block_introduction"):
            overlong_purpose(rows, setup)
        return rows
    setup[1].mutate = mutate
    saw_repair = []
    def before(request):
        if getattr(request, "response_schema", None) is None:
            cp = job.checkpoint_store.load("partial")
            assert all(cp.slots[s].status.value == "VALIDATED" for s in first_ids[1:])
            assert cp.slots[first_ids[0]].block_repair_started is True
            assert setup[4]["objective"] not in request.user_prompt
            assert setup[4]["scope"] not in request.user_prompt
            saw_repair.append(request.slot_id)
    setup[1].before_request = before
    result = job.run(template_id="project_pru", version="2.0.3", facts=setup[4], output_path=tmp_path / "partial.docx", generation_id="partial", only_block_ids=("INTRODUCTION",))
    assert saw_repair == [first_ids[0]]
    # INTRODUCTION with 5 destinations may still be one execution chunk; repair adds one call.
    assert result["model_call_count"] >= 2
    cp = job.checkpoint_store.load("partial")
    assert cp.slots[first_ids[0]].content_repair_count == 1


def test_missing_result_resume_only_unresolved(tmp_path, setup):
    setup[1].mutate = (
        lambda rows, request: rows[1:]
        if str(request.slot_id).startswith("block_introduction")
        else rows
    )
    job = make_job(tmp_path, setup)
    args = dict(template_id="project_pru", version="2.0.3", facts=setup[4], output_path=tmp_path / "resume.docx", generation_id="missing", only_block_ids=("INTRODUCTION",))
    job.run(**args)
    first_pass_calls = len(setup[1].requests)
    assert first_pass_calls >= 1
    setup[1].mutate = None
    result = job.run(**args, resume=True)
    assert result["status"] == "BLOCK_CANARY_PASS"
    assert len(setup[1].requests) > first_pass_calls
    destinations = json.loads(setup[1].requests[-1].user_prompt)["destinations"]
    assert len(destinations) >= 1
    assert destinations[0]["destination_ref"] == setup[2]._destination_ref("purpose_1")


def test_oversize_fails_before_provider(setup):
    setup[4]["purpose"] = "planned platform " * 20000
    with pytest.raises(ValueError, match="budget"):
        run_block(setup)
    assert setup[1].requests == []


def test_partial_canary_never_publishes_and_scope_is_fingerprinted(tmp_path, setup):
    job = make_job(tmp_path, setup)
    args = dict(template_id="project_pru", version="2.0.3", facts=setup[4],
                output_path=tmp_path / "never.docx", generation_id="canary")
    result = job.run(**args, only_block_ids=("INTRODUCTION",))
    assert result["status"] == "BLOCK_CANARY_PASS"
    assert result["published"] is False and result["delivery_ready"] is False
    assert_two_intro_chunks(setup[1], setup[2])
    assert len(result["completed_slots"]) == 13
    assert not args["output_path"].exists()
    with pytest.raises(ResumeConfigurationMismatch):
        job.run(**args, resume=True)


def test_style_rag_cannot_authorize_sibling_or_style_facts(setup):
    from proposal_ai_agent.proposal_generation.prompt_composer import RetrievedReference
    from proposal_ai_agent.proposal_generation.style_retrieval import StyleRetriever
    class Inner:
        def retrieve(self, query):
            return (RetrievedReference(reference_id="style", reference_type="authoring", chunk_id="p1",
                source_document="synthetic", score=.9, content="CORPUS_SECRET_PHRASE range is 999 km.",
                metadata={**dict(query.metadata_filters), "logical_source_id": "l1", "source_version_id": "v1",
                          "style_status": "APPROVED_STYLE_REFERENCE"}),)
    setup[2].enable_style_rag = True
    setup[2].style_retriever = StyleRetriever(Inner())
    setup[1].mutate = lambda rows, req: [{**r, "content": "The purpose range is 999 km."} for r in rows]
    result = run_block(setup)
    assert all(x["status"] == "FAILED" for x in result.values())
    assert all(x["style_reference_used"] for x in result.values())
    assert "999 km" not in setup[1].requests[0].user_prompt
    assert "CORPUS_SECRET_PHRASE" not in setup[1].requests[0].user_prompt


def test_pru_202_experimental_candidate_keeps_partial_acceptance_and_narrow_repair(
    tmp_path,
):
    registry = TemplateRegistry(ROOT / "template_registry")
    package = registry.load("project_pru", "2.0.2")
    facts_model, _facts_hash = load_project_facts(
        ROOT / "output/canonical_facts/project_pru_2.0.2_DEMO_FACTS.json"
    )
    facts = facts_model.model_dump(mode="json")
    representatives = facts["survey_facts"]["user_representatives"]
    facts["survey_facts"]["user_representatives"] = "; ".join(representatives)
    runtime = TemplateRuntime(registry)
    runtime.fact_selector = FactSelector(
        application_metadata={
            "document_id": "offline-candidate",
            "document_number": "offline-candidate",
            "version_number": "2.0.2",
            "issue": "1",
            "revision": "0",
            "date": "2026-09-10",
        }
    )
    class CheckpointSemanticsValidator:
        def validate(self, *, raw_output, **_kwargs):
            failures = (
                ("MISSING_REQUIRED_COVERAGE:offline_probe",)
                if raw_output == "The programme is planned."
                else ()
            )
            return NarrativeValidationResult(
                failures=failures,
                normalized_output=raw_output,
                word_count=len(raw_output.split()),
                paragraph_count=1,
                missing_coverage=("offline_probe",) if failures else (),
            )

    provider = OfflineProvider()
    service = ValidatedTemplateGenerationService(
        runtime,
        provider,
        validator=CheckpointSemanticsValidator(),
        enable_style_rag=False,
    )
    plan = plan_experimental_physical_region_blocks(package).plan
    block = plan.blocks[0]
    first, *siblings = block.destination_ids

    def mutate(rows, request):
        if request.slot_id == f"block_{block.block_id.lower()}":
            rows[0]["content"] = "The programme is planned."
        return rows

    repair_observed = []

    def before_request(request):
        if getattr(request, "response_schema", None) is not None:
            return
        checkpoint = job.checkpoint_store.load("candidate-partial")
        assert all(
            checkpoint.slots[slot_id].status.value == "VALIDATED"
            for slot_id in siblings
        )
        assert checkpoint.slots[first].block_repair_started is True
        target_selection = runtime.fact_selector.select(package.slot(first), facts)
        sibling_only_values = {
            str(value)
            for sibling in siblings
            for key, value in runtime.fact_selector.select(
                package.slot(sibling), facts
            ).selected.items()
            if key not in target_selection.selected
        }
        assert all(value not in request.user_prompt for value in sibling_only_values)
        repair_observed.append(request.slot_id)

    provider.mutate = mutate
    provider.before_request = before_request
    job = CheckpointedGenerationJob(
        runtime,
        provider,
        checkpoint_store=CheckpointStore(tmp_path / "checkpoints"),
        generation_service=service,
        execution_strategy="GENERATION_BLOCK",
        block_plan=plan,
    )
    result = job.run(
        template_id="project_pru",
        version="2.0.2",
        facts=facts,
        output_path=tmp_path / "candidate.docx",
        generation_id="candidate-partial",
        only_block_ids=(block.block_id,),
    )
    assert repair_observed == [first]
    assert result["published"] is False
    checkpoint = job.checkpoint_store.load("candidate-partial")
    assert all(
        checkpoint.slots[slot_id].status.value == "VALIDATED"
        for slot_id in siblings
    )
    assert checkpoint.slots[first].content_repair_count == 1


def test_gemini_structured_transport_and_cached_usage(setup, monkeypatch):
    from proposal_ai_agent.template_architecture.gemini import GeminiTextProvider
    from tests.test_compiled_gemini_provider import Response, _envelope
    run_block(setup)
    request = setup[1].requests[0]
    seen = []
    def fake_urlopen(req, timeout):
        seen.append(json.loads(req.data))
        data = _envelope('{"results": []}')
        data["usageMetadata"]["cachedContentTokenCount"] = 17
        return Response(data)
    monkeypatch.setattr("proposal_ai_agent.template_architecture.gemini.urlopen", fake_urlopen)
    response = GeminiTextProvider(api_key="offline-test-key").generate(request)
    assert seen[0]["generationConfig"]["responseMimeType"] == "application/json"
    assert seen[0]["generationConfig"]["responseSchema"] == request.response_schema
    assert response.metrics["cached_token_count"] == 17


def test_repair_reservation_survives_interruption(tmp_path, setup):
    job = make_job(tmp_path, setup)
    def mutate(rows, req):
        overlong_purpose(rows, setup)
        return rows
    setup[1].mutate = mutate
    def interrupt(req):
        if getattr(req, "response_schema", None) is None:
            raise InterruptedError("simulated interruption during repair")
    setup[1].before_request = interrupt
    args = dict(template_id="project_pru", version="2.0.3", facts=setup[4], output_path=tmp_path / "never.docx",
                generation_id="repair-crash", only_block_ids=("INTRODUCTION",))
    with pytest.raises(InterruptedError):
        job.run(**args)
    cp = job.checkpoint_store.load("repair-crash")
    assert cp.slots["purpose_1"].block_repair_started
    assert sum(s.status.value == "VALIDATED" for s in cp.slots.values()) == 12
    setup[1].before_request = None
    job.run(**args, resume=True)
    assert_two_intro_chunks(setup[1], setup[2])  # No additional repair after an ambiguous send.


def _win_permission(winerror=5):
    error = PermissionError("Access is denied")
    error.winerror = winerror
    return error


def test_atomic_replace_winerror5_succeeds_on_second_attempt(tmp_path, monkeypatch):
    import proposal_ai_agent.template_architecture.checkpoint as checkpoint
    target = tmp_path / "atomic.json"
    target.write_bytes(b"old durable value")
    original = checkpoint.os.replace
    calls = []
    delays = []

    def flaky(source, destination):
        calls.append(str(source))
        if len(calls) == 1:
            raise _win_permission(5)
        original(source, destination)

    monkeypatch.setattr(checkpoint.os, "replace", flaky)
    monkeypatch.setattr(checkpoint, "sleep", delays.append)
    checkpoint._atomic_write_bytes(target, b"new durable value", replace=True)
    assert target.read_bytes() == b"new durable value"
    assert len(calls) == 2
    assert len(set(calls)) == 1
    assert delays == [checkpoint._REPLACE_RETRY_BASE_SECONDS]
    assert not list(target.parent.glob(".atomic.json.*.tmp"))


def test_atomic_replace_persistent_permission_error_fails_closed(tmp_path, monkeypatch):
    import proposal_ai_agent.template_architecture.checkpoint as checkpoint
    target = tmp_path / "atomic.json"
    target.write_bytes(b"old durable value")
    calls = []
    delays = []

    def locked(source, destination):
        calls.append(1)
        raise _win_permission(5)

    monkeypatch.setattr(checkpoint.os, "replace", locked)
    monkeypatch.setattr(checkpoint, "sleep", delays.append)
    with pytest.raises(PermissionError) as raised:
        checkpoint._atomic_write_bytes(target, b"new durable value", replace=True)
    assert getattr(raised.value, "winerror", None) == 5
    assert target.read_bytes() == b"old durable value"
    assert len(calls) == checkpoint._REPLACE_RETRY_ATTEMPTS == 7
    assert delays == [
        checkpoint._replace_retry_delay_seconds(attempt)
        for attempt in range(checkpoint._REPLACE_RETRY_ATTEMPTS - 1)
    ]
    assert delays == [0.1, 0.2, 0.4, 0.8, 0.8, 0.8]
    assert sum(delays) <= 3.1
    assert not list(target.parent.glob(".atomic.json.*.tmp"))


def test_atomic_replace_does_not_retry_generic_oserror(tmp_path, monkeypatch):
    import proposal_ai_agent.template_architecture.checkpoint as checkpoint
    target = tmp_path / "atomic.json"
    target.write_bytes(b"old durable value")
    calls = []

    def boom(source, destination):
        calls.append(1)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(checkpoint.os, "replace", boom)
    with pytest.raises(OSError):
        checkpoint._atomic_write_bytes(target, b"new durable value", replace=True)
    assert len(calls) == 1
    assert target.read_bytes() == b"old durable value"
    assert not list(target.parent.glob(".atomic.json.*.tmp"))


@pytest.mark.parametrize("winerror", [None, 32, 33])
def test_atomic_replace_does_not_retry_non_winerror5_permission(tmp_path, monkeypatch, winerror):
    import proposal_ai_agent.template_architecture.checkpoint as checkpoint
    target = tmp_path / "atomic.json"
    target.write_bytes(b"old durable value")
    calls = []
    error = PermissionError("Access is denied")
    if winerror is not None:
        error.winerror = winerror

    def boom(source, destination):
        calls.append(1)
        raise error

    monkeypatch.setattr(checkpoint.os, "replace", boom)
    monkeypatch.setattr(checkpoint, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        checkpoint._atomic_write_bytes(target, b"new durable value", replace=True)
    assert len(calls) == 1
    assert target.read_bytes() == b"old durable value"
    assert not list(target.parent.glob(".atomic.json.*.tmp"))


def test_checkpoint_retry_adds_zero_provider_calls_and_keeps_siblings(tmp_path, setup, monkeypatch):
    import proposal_ai_agent.template_architecture.checkpoint as checkpoint
    original = checkpoint.os.replace
    state = {"fails": 0, "calls": 0}

    def flaky(source, destination):
        state["calls"] += 1
        if state["fails"] == 0:
            state["fails"] += 1
            raise _win_permission(5)
        original(source, destination)

    monkeypatch.setattr(checkpoint.os, "replace", flaky)
    monkeypatch.setattr(checkpoint, "sleep", lambda _: None)
    job = make_job(tmp_path, setup)
    result = job.run(
        template_id="project_pru", version="2.0.3", facts=setup[4],
        output_path=tmp_path / "retry.docx", generation_id="retry-sib",
        only_block_ids=("INTRODUCTION",),
    )
    assert result["status"] == "BLOCK_CANARY_PASS", result
    assert_two_intro_chunks(setup[1], setup[2])
    assert result["model_call_count"] == 2
    assert state["fails"] == 1
    cp = job.checkpoint_store.load("retry-sib")
    intro = setup[3].blocks[0].destination_ids
    assert all(cp.slots[slot_id].status.value == "VALIDATED" for slot_id in intro)
    fingerprint = cp.fingerprint
    job.run(
        template_id="project_pru", version="2.0.3", facts=setup[4],
        output_path=tmp_path / "retry.docx", generation_id="retry-sib",
        only_block_ids=("INTRODUCTION",), resume=True,
    )
    assert_two_intro_chunks(setup[1], setup[2])
    assert job.checkpoint_store.load("retry-sib").fingerprint == fingerprint


def test_repair_reservation_durable_across_checkpoint_retry(tmp_path, setup, monkeypatch):
    import proposal_ai_agent.template_architecture.checkpoint as checkpoint
    original = checkpoint.os.replace
    inject = {"armed": False, "fired": False}

    def flaky(source, destination):
        if inject["armed"] and not inject["fired"]:
            inject["fired"] = True
            raise _win_permission(5)
        original(source, destination)

    monkeypatch.setattr(checkpoint.os, "replace", flaky)
    monkeypatch.setattr(checkpoint, "sleep", lambda _: None)
    job = make_job(tmp_path, setup)
    real_save = job.checkpoint_store.save_atomic

    def save(checkpoint_obj, **kwargs):
        if any(slot.block_repair_started and slot.content_repair_count == 0
               for slot in checkpoint_obj.slots.values()):
            inject["armed"] = True
        return real_save(checkpoint_obj, **kwargs)

    job.checkpoint_store.save_atomic = save
    def mutate(rows, req):
        overlong_purpose(rows, setup)
        return rows
    setup[1].mutate = mutate

    def interrupt(req):
        if getattr(req, "response_schema", None) is None:
            raise InterruptedError("simulated interruption during repair")

    setup[1].before_request = interrupt
    args = dict(
        template_id="project_pru", version="2.0.3", facts=setup[4],
        output_path=tmp_path / "never.docx", generation_id="repair-retry",
        only_block_ids=("INTRODUCTION",),
    )
    with pytest.raises(InterruptedError):
        job.run(**args)
    assert inject["fired"] is True
    cp = job.checkpoint_store.load("repair-retry")
    assert cp.slots["purpose_1"].block_repair_started is True
    siblings = [s for s in setup[3].blocks[0].destination_ids if s != "purpose_1"]
    assert all(cp.slots[s].status.value == "VALIDATED" for s in siblings)
    setup[1].before_request = None
    job.run(**args, resume=True)
    assert_two_intro_chunks(setup[1], setup[2])
