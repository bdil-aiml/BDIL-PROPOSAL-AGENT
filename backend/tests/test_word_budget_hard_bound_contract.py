"""Regression coverage for certified hard word-bound vs severity disposition.

Intended publishability invariant:
A narrative that violates a certified hard publication maximum must never be
treated as finally publishable. Preferred-depth warnings remain non-blocking.

POLICY_VERSION=2 maps WORD_COUNT_ABOVE_MAXIMUM to HARD_FAIL so overlength is
not left VALIDATED. Block first-pass retains pending output for one repair;
exhausted repair fails closed before Publisher. Preserved historical
checkpoints may still show the pre-fix VALIDATED+REVIEW shape.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

from proposal_ai_agent.template_architecture import fingerprints as fingerprints_mod
from proposal_ai_agent.template_architecture.benchmark import (
    REPAIRABLE_FAILURE_CODES,
    NarrativeValidator,
    classify_failures,
)
from proposal_ai_agent.template_architecture.provider_contracts import (
    CompletionStatus,
    ProviderResponse,
)
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.runtime import TemplateRuntime
from proposal_ai_agent.template_architecture.severity_policy import (
    POLICY_VERSION,
    FindingDisposition,
    classify_finding,
    evaluate_findings,
)
from proposal_ai_agent.template_architecture.validated_generation import (
    ValidatedTemplateGenerationService,
    _apply_runtime_severity,
)

ROOT = Path(__file__).resolve().parents[1]
CENTRAL_OVERLENGTH_JOB = (
    ROOT
    / "output/uq14/7a1fc8e9/jobs/d1da9b952d444179bfe6a68e3188bfe6"
)


def _words(n: int) -> str:
    return " ".join(f"w{i}" for i in range(n))


@pytest.fixture(scope="module")
def overlength_bundle():
    """Preserved Central overlength job facts + grounded 840-word narrative."""
    checkpoint = json.loads(
        (
            CENTRAL_OVERLENGTH_JOB
            / "checkpoints/d1da9b952d444179bfe6a68e3188bfe6.json"
        ).read_text(encoding="utf-8")
    )
    facts = json.loads((CENTRAL_OVERLENGTH_JOB / "facts.json").read_text(encoding="utf-8"))
    facts.pop("provenance", None)
    long_text = checkpoint["slots"]["execution_team_leadership_1"]["accepted_value"]
    assert len(long_text.split()) == 840
    short_text = " ".join(long_text.split()[:100])
    return {
        "facts": facts,
        "long_text": long_text,
        "short_text": short_text,
        "checkpoint": checkpoint,
    }


@pytest.fixture(scope="module")
def etl_slot():
    package = TemplateRegistry(ROOT / "template_registry").load(
        "shipping_policy_central", "2.0.1"
    )
    return package.slot("execution_team_leadership_1")


@pytest.fixture(scope="module")
def runtime() -> TemplateRuntime:
    return TemplateRuntime(TemplateRegistry(ROOT / "template_registry"))


class _ScriptedProvider:
    """Deterministic TEST provider. Call index 0 = first repair/generate response."""

    provider_id = "test_word_budget_scripted"
    model = "test-scripted-v1"

    def __init__(self, texts: list[str]) -> None:
        self._texts = list(texts)
        self.calls = 0

    def generate(self, request):  # noqa: ANN001
        del request
        text = self._texts[min(self.calls, len(self._texts) - 1)]
        self.calls += 1
        return ProviderResponse(
            text=text,
            completion_status=CompletionStatus.COMPLETE,
            stop_reason=CompletionStatus.COMPLETE,
            provider_attempts=1,
            provider=self.provider_id,
            model=self.model,
        )


def _response(text: str, provider: _ScriptedProvider) -> ProviderResponse:
    return ProviderResponse(
        text=text,
        completion_status=CompletionStatus.COMPLETE,
        stop_reason=CompletionStatus.COMPLETE,
        provider_attempts=1,
        provider=provider.provider_id,
        model=provider.model,
    )


def test_certified_slot_declares_hard_max_250(etl_slot) -> None:
    assert etl_slot.length.min_words == 0
    assert etl_slot.length.preferred_words == 80
    assert etl_slot.length.max_words == 250


def test_below_maximum_narrative_passes_word_gate(etl_slot) -> None:
    result = NarrativeValidator().validate(
        slot=etl_slot,
        selected_facts={},
        raw_output=_words(200),
    )
    assert "WORD_COUNT_ABOVE_MAXIMUM" not in result.failures
    assert result.word_count == 200


def test_exactly_at_maximum_narrative_passes_word_gate(etl_slot) -> None:
    result = NarrativeValidator().validate(
        slot=etl_slot,
        selected_facts={},
        raw_output=_words(250),
    )
    assert "WORD_COUNT_ABOVE_MAXIMUM" not in result.failures
    assert result.word_count == 250


def test_over_maximum_emits_word_count_above_maximum(etl_slot, overlength_bundle) -> None:
    result = NarrativeValidator().validate(
        slot=etl_slot,
        selected_facts={},
        raw_output=overlength_bundle["long_text"],
    )
    assert "WORD_COUNT_ABOVE_MAXIMUM" in result.failures
    assert result.word_count == 840


def test_above_maximum_is_classified_repairable() -> None:
    assert "WORD_COUNT_ABOVE_MAXIMUM" in REPAIRABLE_FAILURE_CODES
    classified = classify_failures(["WORD_COUNT_ABOVE_MAXIMUM"])
    assert classified["repairable"] == ["WORD_COUNT_ABOVE_MAXIMUM"]
    assert classified["non_repairable"] == []


def test_below_preferred_depth_remains_review_not_hard_fail() -> None:
    finding = classify_finding("BELOW_PREFERRED_DEPTH")
    assert finding.disposition is FindingDisposition.REVIEW
    decision = evaluate_findings(["BELOW_PREFERRED_DEPTH"])
    assert decision.disposition is FindingDisposition.REVIEW
    assert decision.blocking is False


def test_overlength_is_hard_fail_not_validated_review() -> None:
    """POLICY_VERSION=2: over-max narratives are not accepted as VALIDATED/REVIEW."""
    accepted, payload = _apply_runtime_severity(
        findings=["WORD_COUNT_ABOVE_MAXIMUM"],
        normalized_output=_words(840),
        provider_failure=None,
    )
    assert POLICY_VERSION == "2"
    assert accepted is False
    assert payload["severity_disposition"] == "HARD_FAIL"
    assert "WORD_COUNT_ABOVE_MAXIMUM" in payload["hard_fail_findings"]
    assert "WORD_COUNT_ABOVE_MAXIMUM" not in (payload.get("review_findings") or [])


def test_preserved_checkpoint_overlength_was_validated_without_repair(
    overlength_bundle,
) -> None:
    """Historical evidence retained the pre-fix VALIDATED+REVIEW shape."""
    slot = overlength_bundle["checkpoint"]["slots"]["execution_team_leadership_1"]
    assert slot["status"] == "VALIDATED"
    assert slot["word_count"] == 840
    assert slot["severity_disposition"] == "REVIEW"
    assert "WORD_COUNT_ABOVE_MAXIMUM" in slot["review_findings"]
    assert slot["content_repair_count"] == 0
    assert slot["block_repair_started"] is False
    assert slot["pending_block_output"]


def test_block_first_pass_hard_fails_and_retains_pending_for_repair(
    runtime, overlength_bundle
) -> None:
    """Block path ``_allow_repair=False``: HARD_FAIL, not VALIDATED; pending retained."""
    provider = _ScriptedProvider([overlength_bundle["long_text"]])
    service = ValidatedTemplateGenerationService(runtime, provider, enable_style_rag=False)
    result = service.generate_slot(
        "shipping_policy_central",
        "2.0.1",
        "execution_team_leadership_1",
        overlength_bundle["facts"],
        _initial_response=_response(overlength_bundle["long_text"], provider),
        _allow_repair=False,
        _account_initial=False,
    )
    assert result["status"] == "FAILED"
    assert result["word_count"] == 840
    assert result.get("content_repair_count") == 0
    assert result.get("repair_used") is False
    assert result.get("pending_block_output")
    assert result.get("severity_disposition") == "HARD_FAIL"
    assert "WORD_COUNT_ABOVE_MAXIMUM" in (result.get("hard_fail_findings") or [])
    assert provider.calls == 0


def test_successful_repair_shortens_and_revalidates(runtime, overlength_bundle) -> None:
    """Deterministic shortening repair yields grounded VALIDATED content under max."""
    provider = _ScriptedProvider([overlength_bundle["short_text"]])
    service = ValidatedTemplateGenerationService(runtime, provider, enable_style_rag=False)
    result = service.generate_slot(
        "shipping_policy_central",
        "2.0.1",
        "execution_team_leadership_1",
        overlength_bundle["facts"],
        _initial_response=_response(overlength_bundle["long_text"], provider),
        _allow_repair=True,
        _account_initial=False,
    )
    assert provider.calls == 1
    assert result["repair_used"] is True
    assert result["content_repair_count"] == 1
    assert result["word_count"] == 100
    assert result["word_count"] <= 250
    assert "WORD_COUNT_ABOVE_MAXIMUM" not in (result.get("final_failures") or [])
    assert "WORD_COUNT_ABOVE_MAXIMUM" not in (result.get("hard_fail_findings") or [])
    assert "WORD_COUNT_ABOVE_MAXIMUM" not in (result.get("review_findings") or [])
    assert result["status"] == "VALIDATED"
    assert isinstance(result.get("value"), str)
    assert len(result["value"].split()) == 100
    # Grounded shortening: repaired text is the evidence-backed prefix used by the TEST provider.
    assert result["value"] == overlength_bundle["short_text"]


def test_exhausted_repair_fails_closed_before_publisher(
    runtime, overlength_bundle
) -> None:
    """Exhausted overlength repair remains non-publishable FAILED (not VALIDATED)."""
    provider = _ScriptedProvider([overlength_bundle["long_text"]])
    service = ValidatedTemplateGenerationService(runtime, provider, enable_style_rag=False)
    result = service.generate_slot(
        "shipping_policy_central",
        "2.0.1",
        "execution_team_leadership_1",
        overlength_bundle["facts"],
        _initial_response=_response(overlength_bundle["long_text"], provider),
        _allow_repair=True,
        _account_initial=False,
    )
    assert result["repair_used"] is True
    assert provider.calls == 1
    assert result["word_count"] == 840
    assert result["status"] == "FAILED"
    assert result.get("value") in (None, "")
    assert "WORD_COUNT_ABOVE_MAXIMUM" in (
        result.get("hard_fail_findings") or result.get("final_failures") or []
    )


def test_over_maximum_must_not_remain_runtime_publishable() -> None:
    accepted, payload = _apply_runtime_severity(
        findings=["WORD_COUNT_ABOVE_MAXIMUM"],
        normalized_output=_words(840),
        provider_failure=None,
    )
    assert payload["severity_policy_version"] == POLICY_VERSION
    assert accepted is False
    assert payload["severity_disposition"] == "HARD_FAIL"
    assert "WORD_COUNT_ABOVE_MAXIMUM" in payload["hard_fail_findings"]


def test_severity_policy_versions_above_maximum_as_hard_fail() -> None:
    finding = classify_finding("WORD_COUNT_ABOVE_MAXIMUM")
    assert finding.disposition is FindingDisposition.HARD_FAIL


def test_policy_fingerprint_includes_severity_policy_version() -> None:
    """Severity policy version participates in prompt/checkpoint compatibility identity."""
    source = inspect.getsource(fingerprints_mod.prompt_policy_fingerprint)
    assert "severity_policy_version" in source
    assert "verified_fact_format" in source


def test_severity_policy_version_change_invalidates_prompt_policy_fingerprint(
    runtime, etl_slot
) -> None:
    """Old checkpoints tied to a prior severity policy identity cannot match current fingerprints."""
    import proposal_ai_agent.template_architecture.severity_policy as severity_mod

    before = fingerprints_mod.prompt_policy_fingerprint(runtime, etl_slot)
    original = severity_mod.POLICY_VERSION
    try:
        severity_mod.POLICY_VERSION = f"{original}_incompatible_historical"
        after = fingerprints_mod.prompt_policy_fingerprint(runtime, etl_slot)
    finally:
        severity_mod.POLICY_VERSION = original
    assert before != after
    assert fingerprints_mod.prompt_policy_fingerprint(runtime, etl_slot) == before
