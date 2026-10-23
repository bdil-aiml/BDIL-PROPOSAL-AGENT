"""C2 register 2.0.0 packages and E0 four-template offline production-graph E2E."""

from __future__ import annotations

import inspect
import json
import socket
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from proposal_ai_agent.proposal_generation.prompt_composer import RetrievedReference
from proposal_ai_agent.proposal_generation.style_retrieval import StyleRetriever
from proposal_ai_agent.template_architecture.benchmark import NarrativeValidator
from proposal_ai_agent.template_architecture.c2_register_final_packages import (
    HISTORICAL_HASHES,
    REVIEW_VERSION,
    SOURCE_HASHES,
    historical_hash_check,
    register_all,
    source_hash_check,
)
from proposal_ai_agent.template_architecture.checkpoint import CheckpointStore, ResumeConfigurationMismatch
from proposal_ai_agent.template_architecture.e0_offline_fixtures import (
    application_metadata,
    build_complete_facts,
    drop_required_path,
    with_collection_len,
)
from proposal_ai_agent.template_architecture.generation_job import CheckpointedGenerationJob
from proposal_ai_agent.template_architecture.models import ContentType
from proposal_ai_agent.template_architecture.named_token_rebaseline import FINAL_TEMPLATE_IDS, final_source_path
from proposal_ai_agent.template_architecture.package_runtime_policy import HistoricalPackageBlocked
from proposal_ai_agent.template_architecture.placeholder_audit import audit_residual_placeholders
from proposal_ai_agent.template_architecture.provider_contracts import CompletionStatus, ProviderResponse
from proposal_ai_agent.template_architecture.publisher import TemplatePublisher as ProductionPublisher
from proposal_ai_agent.template_architecture.registry import TemplateRegistry, digest_file
from proposal_ai_agent.template_architecture.runtime import DEFAULT_POLICIES, FactSelector, TemplateRuntime
from proposal_ai_agent.template_architecture.validated_generation import ValidatedTemplateGenerationService

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = ROOT / "output" / "e0_offline"
TEMPLATES = tuple(FINAL_TEMPLATE_IDS)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("live provider/network calls forbidden")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)


@pytest.fixture(scope="module")
def registered():
    return register_all()


class OfflineProvider:
    provider_id = "offline_e0"
    model = "offline_e0"

    def __init__(self):
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        facts = []
        coverage = []
        capture = False
        capture_cov = False
        max_words = 80
        prompt = request.user_prompt or ""
        for line in prompt.splitlines():
            if line.startswith("MANDATORY COVERAGE:"):
                capture_cov = True
                capture = False
                continue
            if line.startswith("VERIFIED FACTS ONLY:"):
                capture = True
                capture_cov = False
                continue
            if capture and (line.startswith("AUTHORING CRAFT:") or line.startswith("DELIVERY REQUIREMENTS:")):
                capture = False
            if capture_cov and (line.startswith("VERIFIED FACTS") or line.startswith("AUTHORING")):
                capture_cov = False
            if capture and line.startswith("- ") and ": " in line:
                facts.append(line[2:].split(": ", 1)[1].strip())
            if capture_cov and line.startswith("- "):
                words = [token for token in line[2:].replace("_", " ").split() if token.isalpha() and len(token) >= 4]
                coverage.extend(words)
            if "never more than" in line:
                for token in line.replace(".", " ").split():
                    if token.isdigit() and int(token) >= 8:
                        max_words = int(token)
        body = " ".join(item for item in facts if item and item != "None supplied")
        if coverage:
            body = (body + " " + " ".join(dict.fromkeys(coverage))).strip()
        if not body:
            body = "The platform is proposed as a planned activity."
        words = [token for token in body.split() if not any(ch.isdigit() for ch in token)]
        first = " ".join(words[: max(8, min(len(words), max_words // 2))] ) or "The platform is proposed."
        second = "Work remains a planned activity using only verified destination evidence."
        text = first + "\n\n" + second
        if len(text.split()) > max_words:
            text = first if len(first.split()) <= max_words else "The platform is proposed as a planned activity."
        return ProviderResponse(
            text=text,
            completion_status=CompletionStatus.COMPLETE,
            stop_reason="COMPLETE",
            provider_attempts=1,
            provider=self.provider_id,
            model=self.model,
        )


def _runtime(registry: TemplateRegistry | None = None) -> TemplateRuntime:
    runtime = TemplateRuntime(registry or TemplateRegistry(ROOT / "template_registry"))
    runtime.fact_selector = FactSelector(application_metadata=application_metadata())
    return runtime


def _job(tmp_path: Path, runtime: TemplateRuntime, provider=None, style_retriever=None, enable_style_rag=False):
    provider = provider or OfflineProvider()
    service = ValidatedTemplateGenerationService(
        runtime, provider, style_retriever=style_retriever, enable_style_rag=enable_style_rag,
    )
    return CheckpointedGenerationJob(
        runtime,
        provider,
        checkpoint_store=CheckpointStore(tmp_path / "checkpoints"),
        generation_service=service,
        style_retriever=style_retriever,
    ), provider


def _capacity_target(package):
    """Use the strictest certified capacity on a real collection path."""
    from proposal_ai_agent.template_architecture.e0_offline_fixtures import _capacity_caps

    caps = _capacity_caps(package.slot_contracts)
    for slot in package.slot_contracts:
        path = slot.collection_path
        if path and path in caps and caps[path] > 1:
            return path, caps[path]
    for path, capacity in caps.items():
        if capacity > 1:
            return path, capacity
    raise AssertionError("no capacity collection")


def _required_user_path(package):
    for slot in package.slot_contracts:
        if slot.required and slot.application_value is None and slot.required_facts and slot.omission_policy == "NEEDS_INPUT":
            return slot.required_facts[0]
    raise AssertionError("no required user-fact path")


def _narrative_slot(package):
    for slot in package.slot_contracts:
        if slot.content_type is ContentType.NARRATIVE and package.binding(slot.binding_id).value_owner == "LLM_WORDING":
            return slot
    return next(slot for slot in package.slot_contracts if slot.content_type is ContentType.NARRATIVE)


def _xml_well_formed(path: Path) -> None:
    with ZipFile(path) as archive:
        for name in archive.namelist():
            if name.startswith("word/") and name.endswith(".xml"):
                ET.fromstring(archive.read(name))


def _assert_production_graph(job: CheckpointedGenerationJob) -> None:
    assert inspect.getmodule(job.publisher).__name__ == "proposal_ai_agent.template_architecture.publisher"
    assert type(job.publisher) is ProductionPublisher
    assert inspect.getmodule(job.generation_service).__name__.endswith("validated_generation")
    assert type(job.generation_service.validator) is NarrativeValidator
    assert DEFAULT_POLICIES[ContentType.NARRATIVE].user_template == "narrative_v3.j2"
    module = inspect.getmodule(job)
    assert "proposal_generation.publishing" not in inspect.getsource(module)
    assert "phase2d" not in inspect.getsource(module)


def test_c2_registers_four_approved_packages(registered) -> None:
    assert source_hash_check() == SOURCE_HASHES
    historical = historical_hash_check()
    assert historical == {f"{k[0]}/{k[1]}": v for k, v in HISTORICAL_HASHES.items()}
    registry = TemplateRegistry(ROOT / "template_registry")
    assert ("project_pru", "1.0.0") in registry.list()
    assert ("company_proposal", "1.0.0") in registry.list()
    by_id = {item["template_id"]: item for item in registered["packages"]}
    assert set(by_id) == set(TEMPLATES)
    for template_id in TEMPLATES:
        row = by_id[template_id]
        package = registry.load(template_id, "2.0.0")
        assert row["status"] in {"REGISTERED", "ALREADY_REGISTERED"}
        assert row["review_version"] == REVIEW_VERSION
        assert package.manifest.identity.registration_status.value == "APPROVED"
        assert package.manifest.identity.template_hash == SOURCE_HASHES[template_id]
        assert digest_file(Path(package.package_directory) / "template.docx") == SOURCE_HASHES[template_id]
        assert digest_file(final_source_path(template_id)) == SOURCE_HASHES[template_id]
        assert len(package.slot_contracts) == row["slots"]
        assert len(package.bindings) == row["bindings"]
        assert len({item.binding_id for item in package.bindings}) == row["bindings"]
        stories = {item.locator["story"] for item in package.bindings}
        assert stories <= {"BODY", "HEADER", "FOOTER", "TEXTBOX"}
    with pytest.raises(HistoricalPackageBlocked):
        CheckpointedGenerationJob(
            TemplateRuntime(registry), OfflineProvider(),
            checkpoint_store=CheckpointStore(ROOT / "output" / "e0_offline" / "hist"),
        ).run(
            template_id="project_pru", version="1.0.0", facts={},
            output_path=ROOT / "output" / "e0_offline" / "blocked.docx",
            generation_id="hist-block",
        )


@pytest.mark.parametrize("template_id", TEMPLATES)
def test_e0_complete_offline_generation(registered, tmp_path, template_id):
    registry = TemplateRegistry(ROOT / "template_registry")
    package = registry.load(template_id, "2.0.0")
    facts = build_complete_facts(package.slot_contracts)
    runtime = _runtime(registry)
    selector = runtime.fact_selector
    missing = {
        slot.slot_id: list(selector.select(slot, facts).missing)
        for slot in package.slot_contracts
        if selector.select(slot, facts).missing and (slot.required or slot.application_value)
    }
    assert missing == {}, missing
    job, provider = _job(tmp_path, runtime)
    _assert_production_graph(job)
    output = OUTPUT_ROOT / f"{template_id}_2.0.0.docx"
    output.parent.mkdir(parents=True, exist_ok=True)
    result = job.run(
        template_id=template_id, version="2.0.0", facts=facts,
        output_path=output, generation_id=f"e0-{template_id}",
    )
    assert result["status"] in {"SUCCESS", "GENERATION_COMPLETE", "REVIEW_REQUIRED"}, result
    assert result["published"] is True
    assert result["delivery_ready"] is False
    assert result["document_state"] != "DELIVERY_READY"
    assert not result.get("capacity_failures")
    certified = [item.locator["token_id"] for item in package.bindings]
    audit = audit_residual_placeholders(output, certified)
    assert audit["counts"]["CERTIFIED"] == 0, audit
    assert audit["counts"]["UNKNOWN"] == 0, audit
    _xml_well_formed(output)
    mutated = set(result.get("mutated_package_parts") or ())
    with ZipFile(Path(package.package_directory) / "template.docx") as src, ZipFile(output) as out:
        for name in src.namelist():
            if name in mutated:
                continue
            assert src.read(name) == out.read(name)


@pytest.mark.parametrize("template_id", TEMPLATES)
def test_e0_capacity_omission_and_missing(registered, tmp_path, template_id):
    registry = TemplateRegistry(ROOT / "template_registry")
    package = registry.load(template_id, "2.0.0")
    facts = build_complete_facts(package.slot_contracts)
    path, capacity = _capacity_target(package)
    runtime = _runtime(registry)
    exact = with_collection_len(facts, path, capacity)
    below = with_collection_len(facts, path, max(0, capacity - 1))
    above = with_collection_len(facts, path, capacity + 1)
    assert not CheckpointedGenerationJob._capacity_failures(package, exact)
    assert not CheckpointedGenerationJob._capacity_failures(package, below)
    overflow_failures = CheckpointedGenerationJob._capacity_failures(package, above)
    assert overflow_failures
    job, _ = _job(tmp_path, runtime)
    if template_id == "project_pru":
        overflow = job.run(
            template_id=template_id, version="2.0.0", facts=above,
            output_path=tmp_path / "above.docx", generation_id=f"{template_id}-above",
        )
        assert overflow["status"] == "REVIEW_REQUIRED"
        assert overflow["failure_code"] == "TEMPLATE_CAPACITY_EXCEEDED"
        assert overflow["delivery_ready"] is False
        duplicate = job.run(
            template_id=template_id, version="2.0.0", facts=above,
            output_path=tmp_path / "above-dup.docx",
        )
        assert duplicate.get("delivery_ready") is False
        assert duplicate["status"] in {"REVIEW_REQUIRED", "DUPLICATE_FAILED"} or duplicate.get("duplicate_suppressed")
    missing_facts = drop_required_path(facts, _required_user_path(package))
    missing = job.run(
        template_id=template_id, version="2.0.0", facts=missing_facts,
        output_path=tmp_path / "missing.docx", generation_id=f"{template_id}-missing",
    )
    assert missing["status"] == "MISSING_REQUIRED_FACTS"
    assert missing["document_state"] == "REVIEW_REQUIRED"
    assert missing["delivery_ready"] is False
    assert missing["published"] is False


@pytest.mark.parametrize("template_id", TEMPLATES)
def test_e0_fact_projection_application_owned_and_units(registered, template_id):
    package = TemplateRegistry(ROOT / "template_registry").load(template_id, "2.0.0")
    selector = FactSelector(application_metadata=application_metadata())
    facts = build_complete_facts(package.slot_contracts)
    list_slot = next(
        (s for s in package.slot_contracts if s.row_index == 0 and s.required_facts),
        None,
    )
    if list_slot:
        selected = selector.select(list_slot, facts)
        assert not selected.missing, (list_slot.slot_id, selected.missing)
        assert len(selected.selected) == 1
    meta = next((s for s in package.slot_contracts if s.application_value and s.application_value.strategy == "METADATA"), None)
    if meta:
        assert selector.select(meta, facts).selected[meta.slot_id] == application_metadata()[meta.application_value.metadata_key]
        forged = dict(facts)
        forged[meta.application_value.metadata_key] = "forged"
        assert selector.select(meta, forged).missing
    total = next((s for s in package.slot_contracts if s.application_value and s.application_value.strategy == "SUM"), None)
    if total:
        ok = selector.select(total, facts)
        assert not ok.missing, ok
        from copy import deepcopy
        from proposal_ai_agent.template_architecture.e0_offline_fixtures import _assign, _list_paths
        mixed = deepcopy(facts)
        path = total.application_value.operand_paths[0]
        found, current = selector._resolve(mixed, path)
        current_unit = current.get("unit") if found and isinstance(current, dict) else "W"
        _assign(
            mixed, path,
            {"value": "1", "unit": "INR" if current_unit == "W" else "W", "modality": "planned"},
            list_paths=_list_paths(package.slot_contracts),
        )
        assert selector.select(total, mixed).missing


@pytest.mark.parametrize("template_id", TEMPLATES)
def test_e0_narrative_grounding_and_style_rag(registered, tmp_path, template_id):
    registry = TemplateRegistry(ROOT / "template_registry")
    package = registry.load(template_id, "2.0.0")
    slot = _narrative_slot(package)
    facts = build_complete_facts(package.slot_contracts)
    runtime = _runtime(registry)
    calls = []

    class Inner:
        def retrieve(self, query):
            calls.append(query)
            filters = dict(getattr(query, "metadata_filters", {}) or {})
            return (
                RetrievedReference(
                    reference_id="approved_fixture",
                    reference_type="authoring",
                    chunk_id="p1",
                    source_document="fixture",
                    score=0.9,
                    content="CORPUS_SECRET_PHRASE 999 km",
                    metadata={
                        **filters,
                        "logical_source_id": "l1",
                        "source_version_id": "v1",
                        "style_status": "APPROVED_STYLE_REFERENCE",
                    },
                ),
            )

    retriever = StyleRetriever(Inner())
    off_provider = OfflineProvider()
    off_job, _ = _job(tmp_path / "off", runtime, provider=off_provider, enable_style_rag=False)
    off = off_job.generation_service.generate_slot(template_id, "2.0.0", slot.slot_id, facts)
    assert off["status"] == "VALIDATED", off
    on_provider = OfflineProvider()
    on_job, _ = _job(tmp_path / "on", runtime, provider=on_provider, style_retriever=retriever, enable_style_rag=True)
    on = on_job.generation_service.generate_slot(template_id, "2.0.0", slot.slot_id, facts)
    assert on["status"] == "VALIDATED", on
    selected = json.dumps(runtime.fact_selector.select(slot, facts).selected)
    assert "CORPUS_SECRET_PHRASE" not in selected
    if on_provider.requests:
        prompt = on_provider.requests[-1].user_prompt
        assert "CORPUS_SECRET_PHRASE" not in prompt
        assert "999 km" not in prompt
    validator = NarrativeValidator()
    preview = runtime.preview_prompt(template_id, "2.0.0", slot.slot_id, facts)
    bad_quantity = validator.validate(
        slot=slot, selected_facts=preview.selected_facts,
        raw_output="The platform is proposed with 777 secret tonnes.",
        completion_status=CompletionStatus.COMPLETE,
    )
    assert bad_quantity.failures
    bad_claim = validator.validate(
        slot=slot, selected_facts=preview.selected_facts,
        raw_output="The platform is certified and fully compliant.",
        completion_status=CompletionStatus.COMPLETE,
    )
    assert bad_claim.failures
    planned = validator.validate(
        slot=slot, selected_facts=preview.selected_facts,
        raw_output="The platform is proposed. Work remains a planned activity.",
        completion_status=CompletionStatus.COMPLETE,
    )
    assert "UNSUPPORTED_ASSURANCE" not in planned.failures
    sparse = validator.validate(
        slot=slot, selected_facts={"note": "planned"},
        raw_output="The work is proposed.",
        completion_status=CompletionStatus.COMPLETE,
    )
    assert "WORD_COUNT_BELOW_MINIMUM" not in sparse.failures


def test_e0_checkpoint_resume_and_policy_fingerprint(registered, tmp_path, monkeypatch):
    registry = TemplateRegistry(ROOT / "template_registry")
    package = registry.load("project_pru", "2.0.0")
    facts = build_complete_facts(package.slot_contracts)
    runtime = _runtime(registry)
    job, _ = _job(tmp_path, runtime)
    first = job.run(
        template_id="project_pru", version="2.0.0", facts=facts,
        output_path=tmp_path / "first.docx", generation_id="e0-resume",
    )
    resumed = job.run(
        template_id="project_pru", version="2.0.0", facts=facts,
        output_path=tmp_path / "resume.docx", generation_id="e0-resume", resume=True,
    )
    assert first["status"] == resumed["status"] or resumed["published"]
    monkeypatch.setattr(NarrativeValidator, "policy_version", "mutated-policy")
    with pytest.raises(ResumeConfigurationMismatch):
        job.run(
            template_id="project_pru", version="2.0.0", facts=facts,
            output_path=tmp_path / "stale.docx", generation_id="e0-resume", resume=True,
        )


def test_e0_cli_style_factory_uses_production_generate(registered, tmp_path, monkeypatch):
    from proposal_ai_agent import __main__ as cli

    registry = TemplateRegistry(ROOT / "template_registry")
    package = registry.load("project_pru", "2.0.0")
    facts = build_complete_facts(package.slot_contracts)
    provider = OfflineProvider()
    factory = []

    class Inner:
        def retrieve(self, query):
            filters = dict(getattr(query, "metadata_filters", {}) or {})
            return (
                RetrievedReference(
                    reference_id="approved_fixture", reference_type="authoring",
                    chunk_id="p1", source_document="fixture", score=0.9,
                    content="CORPUS_SECRET_PHRASE 999 km",
                    metadata={**filters, "logical_source_id": "l1", "source_version_id": "v1",
                              "style_status": "APPROVED_STYLE_REFERENCE"},
                ),
            )

    def create():
        factory.append(True)
        return StyleRetriever(Inner())

    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "REGISTRY_ROOT", ROOT / "template_registry")
    monkeypatch.setattr(cli, "TemplateRegistry", lambda *a, **k: registry)
    monkeypatch.setattr(cli, "LocalOllamaTextProvider", lambda **k: provider)
    monkeypatch.setattr(cli, "create_approved_style_retriever", create)
    monkeypatch.setattr(cli, "_load_cli_facts", lambda *a, **k: facts)
    input_path = tmp_path / "facts.json"
    input_path.write_text("{}")
    args = [
        "generate", "--template", "project_pru", "--version", "2.0.0",
        "--input", str(input_path), "--output", str(tmp_path / "cli.docx"),
        "--generation-id", "e0-cli",
        "--execution-strategy", "SINGLE_DESTINATION",
    ]
    assert cli.main(args + ["--enable-style-rag"]) == 0
    assert factory == [True]
    if provider.requests:
        assert "CORPUS_SECRET_PHRASE" not in provider.requests[-1].user_prompt
    assert cli.main(args + ["--generation-id", "e0-cli-off"]) == 0
    assert factory == [True]
