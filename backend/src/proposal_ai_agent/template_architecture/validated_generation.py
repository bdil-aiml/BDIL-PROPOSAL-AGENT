"""Provider-independent validated generation over compiled slot contracts."""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping, Protocol, Sequence
from uuid import uuid4

from .benchmark import (
    NarrativeValidationResult,
    NarrativeValidator,
    classify_failures,
    render_repair_prompt,
)
from .generation import (
    GenerationValidationError,
    LocalGenerationResponse,
    TemplateGenerationService,
    derive_output_token_budget,
)
from .models import ContentType
from .provider_contracts import CompletionStatus, ProviderRequest, ProviderResponse, StructuredProviderRequest
from .request_governor import ProviderRequestBudgetGuard
from .quantitative_provenance import QuantitativeEvidenceIndex
from .runtime import TemplateRuntime
from .severity_policy import (
    FindingDisposition,
    evaluate_findings,
    severity_fields,
)


def _generation_validation_failure_code(error: GenerationValidationError) -> str:
    """Map deterministic generation-gate errors onto existing failure codes."""

    message = str(error).casefold()
    if "unsupported quantity" in message:
        return "UNSUPPORTED_QUANTITY"
    if "unsupported assurance" in message:
        return "UNSUPPORTED_ASSURANCE"
    if "word contract" in message:
        return "WORD_COUNT_BELOW_MINIMUM"
    if "paragraph contract" in message:
        return "PARAGRAPH_COUNT_MISMATCH"
    if "forbidden presentation" in message:
        return "FORBIDDEN_PRESENTATION_SYNTAX"
    if "empty" in message:
        return "EMPTY_OUTPUT"
    return "GENERATION_VALIDATION_FAILURE"


def _content_failure_from_generation_validation(
    base: Mapping[str, Any],
    error: GenerationValidationError,
) -> dict[str, Any]:
    """Fail closed for one destination; never escape to crash the job loop."""

    code = _generation_validation_failure_code(error)
    decision = evaluate_findings((code,))
    return {
        **dict(base),
        "status": "FAILED",
        "failure_domain": "CONTENT_FAILURE",
        "value": None,
        "initial_validation": "FAIL",
        "initial_failures": [code],
        "repair_used": False,
        "final_validation": "FAIL",
        "final_failures": [code],
        "model_call_count": 0,
        "provider_attempt_count": 0,
        "provider_retry_count": 0,
        "content_repair_count": 0,
        "word_count": 0,
        "paragraph_count": 0,
        **severity_fields(decision),
    }


def _apply_runtime_severity(
    *,
    findings: Sequence[str],
    normalized_output: str,
    provider_failure: Any | None,
) -> tuple[bool, dict[str, Any]]:
    """Map findings to accept/block using SeverityPolicy without changing detection."""

    codes = list(findings)
    if provider_failure is not None and "PROVIDER_FAILURE" not in codes:
        codes.append("PROVIDER_FAILURE")
    decision = evaluate_findings(codes)
    fields = severity_fields(decision)
    if decision.disposition is FindingDisposition.HARD_FAIL:
        return False, fields
    if decision.disposition is FindingDisposition.REVIEW:
        if not (normalized_output or "").strip():
            blocked = evaluate_findings((*codes, "EMPTY_OUTPUT"))
            return False, severity_fields(blocked)
        return True, fields
    return True, fields


class TextResponseProvider(Protocol):
    model: str
    provider_id: str

    def generate(self, provider_request: ProviderRequest) -> ProviderResponse: ...


class ValidatedTemplateGenerationService:
    """Author compiled destinations singly or in transport batches; validate singly."""

    def __init__(
        self,
        runtime: TemplateRuntime,
        provider: TextResponseProvider,
        *,
        validator: NarrativeValidator | None = None,
        style_retriever: Any | None = None,
        enable_style_rag: bool = True,
    ):
        self.runtime = runtime
        self.provider = provider
        self.validator = validator or NarrativeValidator()
        self.enable_style_rag = enable_style_rag
        self.style_retriever = (
            None
            if not enable_style_rag
            else (
                style_retriever
                if style_retriever is not None
                else getattr(runtime, "style_retriever", None)
            )
        )
        self._attempt_sink: Callable[[Mapping[str, Any]], None] | None = None
        self._attempt_package_hash: str | None = None
        self._attempt_plan_hash: str | None = None
        self._provider_budget_guard: ProviderRequestBudgetGuard | None = None

    def _style_rag_observability(
        self,
        slot,
        style_bundle: Any | None,
    ) -> str:
        from proposal_ai_agent.proposal_generation.style_rag_runtime import (
            style_rag_status_from_bundle,
        )

        return style_rag_status_from_bundle(
            enable_style_rag=self.enable_style_rag,
            content_type=slot.content_type,
            style_retriever_present=self.style_retriever is not None,
            bundle=style_bundle,
        )

    def configure_attempt_persistence(
        self,
        sink: Callable[[Mapping[str, Any]], None],
        *,
        package_hash: str,
        plan_hash: str | None,
    ) -> None:
        """Attach one run-owned durable sink without changing provider contracts."""

        self._attempt_sink = sink
        self._attempt_package_hash = package_hash
        self._attempt_plan_hash = plan_hash

    def configure_provider_budget(
        self, guard: ProviderRequestBudgetGuard | None
    ) -> None:
        """Attach the run-owned provider budget without changing prompt logic."""

        self._provider_budget_guard = guard

    def _attempt_context(
        self,
        *,
        destination_ids: Sequence[str],
        selected_evidence: Mapping[str, Mapping[str, Any]],
        destination_refs: Mapping[str, str] | None = None,
        style_reference_texts: Mapping[str, Sequence[str]] | None = None,
        forbidden_refs: Sequence[str] = (),
        logical_block_id: str | None = None,
        execution_chunk_id: str | None = None,
    ) -> dict[str, Any]:
        context = {
            "destination_ids": list(destination_ids),
            "selected_evidence": {
                key: dict(value) for key, value in selected_evidence.items()
            },
            "destination_refs": dict(destination_refs or {}),
            "style_reference_texts": {
                key: list(value)
                for key, value in (style_reference_texts or {}).items()
            },
            "forbidden_refs": list(forbidden_refs),
            "package_hash": self._attempt_package_hash,
            "plan_hash": self._attempt_plan_hash,
        }
        if logical_block_id is not None:
            context["logical_block_id"] = logical_block_id
        if execution_chunk_id is not None:
            context["execution_chunk_id"] = execution_chunk_id
        return context

    def _emit_attempt(self, record: Mapping[str, Any]) -> None:
        if self._attempt_sink is not None:
            self._attempt_sink(dict(record))

    def generate_slot(
        self,
        template_id: str,
        version: str,
        slot_id: str,
        facts: Mapping[str, Any],
        *,
        style_reference_texts: Sequence[str] | None = None,
        _initial_response: ProviderResponse | None = None,
        _allow_repair: bool = True,
        _account_initial: bool = True,
        _forbidden_refs: Sequence[str] = (),
        _style_bundle: Any | None = None,
    ) -> dict[str, Any]:
        from .style_authoring import resolve_style_authoring_bundle

        package = self.runtime.load_package(template_id, version)
        slot = package.slot(slot_id)
        semantic = package.semantic_section(slot_id)
        destination_target_words = getattr(semantic, "target_words", None)
        destination_soft_length = bool(getattr(semantic, "soft_length_guidance", False))
        binding = package.binding(slot.binding_id)
        selection = self.runtime.fact_selector.select(slot, facts) if hasattr(self.runtime, "fact_selector") else None
        if selection is not None and selection.action == "BLANK":
            return {"status": "VALIDATED", "value": "", "omission_action": "BLANK",
                    "initial_validation": "PASS", "final_validation": "PASS",
                    "model_call_count": 0, "provider_attempt_count": 0}

        # APPLICATION_OWNED power budget: derive from validated ``power`` facts.
        # Package v1 slots still declare required_facts=("total_power_consumption",),
        # which incorrectly skips derivation when only ``power`` is present.
        if (
            binding.value_owner == "APPLICATION_OWNED"
            and slot.slot_id == "total_power_consumption"
        ):
            derived_value = self._derive_total_power_text(facts)
            if derived_value is not None:
                return {
                    "template_id": template_id,
                    "template_version": version,
                    "slot_id": slot_id,
                    "selected_fact_keys": ["power"],
                    "prompt_policy_version": "application_owned_power_budget_w_v1",
                    "style_reference_used": False,
                    "style_retrieval_status": self._style_rag_observability(
                        package.slot(slot_id), None
                    ),
                    "status": "VALIDATED",
                    "value": derived_value,
                    "origin": "APPLICATION_OWNED",
                    "initial_validation": "PASS",
                    "initial_failures": [],
                    "repair_used": False,
                    "final_validation": "PASS",
                    "final_failures": [],
                    "model_call_count": 0,
                    "provider_attempt_count": 0,
                    "provider_retry_count": 0,
                    "content_repair_count": 0,
                    "word_count": len(derived_value.split()),
                    "paragraph_count": 1,
                }

        style_bundle = None
        resolved_style_texts = style_reference_texts
        style_contract = None
        if slot.content_type is ContentType.NARRATIVE:
            style_bundle = _style_bundle or getattr(self.runtime, "resolved_style_bundles", {}).get(slot_id) or resolve_style_authoring_bundle(
                slot=slot,
                template_id=template_id,
                style_retriever=self.style_retriever,
            )
            style_contract = style_bundle.style_contract
            if resolved_style_texts is None and style_bundle.style_reference_texts:
                # Local corpus bodies for STYLE_LEAK only — never provider-bound.
                resolved_style_texts = style_bundle.style_reference_texts
        preview = self.runtime.preview_prompt(
            template_id,
            version,
            slot_id,
            facts,
            style_contract=style_contract,
            resolve_style=False,
        )
        base = {
            "template_id": template_id,
            "template_version": version,
            "slot_id": slot_id,
            "selected_fact_keys": list(preview.selected_facts),
            "prompt_policy_version": preview.prompt_policy_id,
            "style_reference_used": bool(
                (style_bundle and style_bundle.style_reference_used)
                or resolved_style_texts
            ),
            "style_retrieval_status": self._style_rag_observability(slot, style_bundle),
            "style_fallback_tier_used": (
                style_bundle.fallback_tier_used if style_bundle is not None else None
            ),
            "style_provider_contract_version": (
                (style_bundle.style_contract or {}).get("style_provider_contract_version")
                if style_bundle is not None
                else None
            ),
            "style_rag_diagnostic": (
                style_bundle.diagnostic if style_bundle is not None else None
            ),
            "style_retrieval_provenance": (
                style_bundle.retrieval_provenance if style_bundle is not None else None
            ),
        }
        if preview.status != "READY":
            decision = evaluate_findings(("MISSING_REQUIRED_FACTS",))
            return {
                **base,
                "status": "FAILED",
                "failure_domain": "INPUT_FAILURE",
                "initial_validation": "FAIL",
                "initial_failures": ["MISSING_REQUIRED_FACTS"],
                "repair_used": False,
                "final_validation": "FAIL",
                "final_failures": ["MISSING_REQUIRED_FACTS"],
                "model_call_count": 0,
                "provider_attempt_count": 0,
                "provider_retry_count": 0,
                "content_repair_count": 0,
                "word_count": 0,
                "paragraph_count": 0,
                "missing": list(preview.missing_facts),
                **severity_fields(decision),
            }

        try:
            if binding.value_owner in {"USER_FACT", "APPLICATION_OWNED"}:
                if len(preview.selected_facts) != 1:
                    raise ValueError("non-LLM slots require one exact selected fact")
                raw = next(iter(preview.selected_facts.values()))
                value = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
                value = TemplateGenerationService._validate(
                    slot,
                    preview,
                    value,
                    value_owner=binding.value_owner,
                )
                return {
                    **base,
                    "status": "VALIDATED",
                    "value": value,
                    "origin": binding.value_owner,
                    "initial_validation": "PASS",
                    "initial_failures": [],
                    "repair_used": False,
                    "final_validation": "PASS",
                    "final_failures": [],
                    "model_call_count": 0,
                    "provider_attempt_count": 0,
                    "provider_retry_count": 0,
                    "content_repair_count": 0,
                    "word_count": len(value.split()),
                    "paragraph_count": 1,
                    **severity_fields(evaluate_findings(())),
                }

            budget = derive_output_token_budget(slot)
            system_prompt = preview.system_prompt or ""
            user_prompt = preview.user_prompt or ""
            model_call_count = int(_account_initial)
            provider_attempt_count = 0
            responses: list[ProviderResponse] = []
            index_builder = getattr(self.validator, "build_quantitative_evidence_index", None)
            quantitative_evidence_index = (
                index_builder(slot=slot, selected_facts=preview.selected_facts)
                if callable(index_builder)
                else None
            )

            initial_call_id: str | None = None
            if _initial_response is not None:
                initial = _initial_response
            else:
                initial, initial_call_id = self._generate_traced(
                    ProviderRequest(
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        visible_output_budget=budget,
                        content_type=slot.content_type,
                        template_id=template_id,
                        template_version=version,
                        slot_id=slot_id,
                    ),
                    self._attempt_context(
                        destination_ids=(slot_id,),
                        selected_evidence={slot_id: preview.selected_facts},
                        style_reference_texts={
                            slot_id: tuple(resolved_style_texts or ())
                        },
                        forbidden_refs=_forbidden_refs,
                    ),
                )
            if _account_initial:
                responses.append(initial)
                provider_attempt_count += initial.provider_attempts
                if initial.provider_attempts == 0:
                    model_call_count = 0
            initial_raw = initial.text
            initial_result = self._validate_response(
                slot=slot,
                selected_facts=preview.selected_facts,
                response=initial,
                quantitative_evidence_index=quantitative_evidence_index,
                style_reference_texts=resolved_style_texts,
                forbidden_refs=_forbidden_refs,
                target_words=destination_target_words,
                soft_length_guidance=destination_soft_length,
            )
            if initial_call_id is not None:
                initial_severity = severity_fields(
                    evaluate_findings(initial_result.failures)
                )
                self._emit_attempt({
                    "stage": "VALIDATION",
                    "logical_call_id": initial_call_id,
                    "destination_outputs": {slot_id: initial_raw},
                    "validation_findings": {slot_id: list(initial_result.failures)},
                    "severity_by_destination": {slot_id: initial_severity},
                    **initial_severity,
                })

            classification = classify_failures(initial_result.failures)
            repair_eligible = bool(classification["repairable"]) and not classification["non_repairable"]
            repair_used = _allow_repair and repair_eligible
            final_raw = initial_raw
            final_result = initial_result
            repair_prompt: str | None = None
            repair_call_id: str | None = None
            if repair_used:
                repair_prompt = render_repair_prompt(
                    slot=slot,
                    selected_facts=preview.selected_facts,
                    existing_narrative=initial_raw,
                    failures=initial_result.failures,
                )
                if _initial_response is not None:
                    # Keep the current narrative_v3 craft/status and approved style
                    # contract for this destination in narrow batch repairs too.
                    repair_prompt = "CURRENT DESTINATION AUTHORING CONTRACT:\n" + user_prompt + "\nTARGETED REPAIR:\n" + repair_prompt
                model_call_count += 1
                repaired, repair_call_id = self._generate_traced(
                    ProviderRequest(
                        system_prompt=system_prompt,
                        user_prompt=repair_prompt,
                        visible_output_budget=budget,
                        content_type=slot.content_type,
                        template_id=template_id,
                        template_version=version,
                        slot_id=slot_id,
                    ),
                    self._attempt_context(
                        destination_ids=(slot_id,),
                        selected_evidence={slot_id: preview.selected_facts},
                        style_reference_texts={
                            slot_id: tuple(resolved_style_texts or ())
                        },
                        forbidden_refs=_forbidden_refs,
                    ),
                )
                responses.append(repaired)
                provider_attempt_count += repaired.provider_attempts
                final_raw = repaired.text
                final_result = self._validate_response(
                    slot=slot,
                    selected_facts=preview.selected_facts,
                    response=repaired,
                    quantitative_evidence_index=quantitative_evidence_index,
                    style_reference_texts=resolved_style_texts,
                    forbidden_refs=_forbidden_refs,
                    target_words=destination_target_words,
                    soft_length_guidance=destination_soft_length,
                )
                repair_severity = severity_fields(
                    evaluate_findings(final_result.failures)
                )
                self._emit_attempt({
                    "stage": "VALIDATION",
                    "logical_call_id": repair_call_id,
                    "destination_outputs": {slot_id: final_raw},
                    "validation_findings": {slot_id: list(final_result.failures)},
                    "severity_by_destination": {slot_id: repair_severity},
                    **repair_severity,
                })
            if model_call_count > 2:
                raise AssertionError("maximum two model calls per slot")

            all_failures = list(final_result.failures)
            provider_failure = next(
                (response.provider_failure for response in reversed(responses or [initial]) if response.provider_failure),
                None,
            )

            quality_diagnostics = None
            quality_codes: list[str] = []
            if slot.content_type is ContentType.NARRATIVE and final_raw.strip():
                from .quality_diagnostics import (
                    assess_narrative_quality,
                    quality_report_as_dict,
                )

                quality_diagnostics = quality_report_as_dict(
                    assess_narrative_quality(
                        slot=slot,
                        narrative=final_raw,
                        target_words=destination_target_words,
                    )
                )
                quality_codes = [
                    str(item.get("code"))
                    for item in (quality_diagnostics.get("warnings") or ())
                    if item.get("code")
                ]

            severity_findings = list(dict.fromkeys([*all_failures, *quality_codes]))
            accepted, severity_payload = _apply_runtime_severity(
                findings=severity_findings,
                normalized_output=final_result.normalized_output,
                provider_failure=provider_failure,
            )

            if provider_failure is not None:
                failure_domain = "PROVIDER_FAILURE"
            elif not accepted and any(code in {
                "TRUNCATED_OUTPUT", "EMPTY_OUTPUT", "MALFORMED_PROVIDER_RESPONSE",
                "PROVIDER_REFUSAL", "CONTENT_FILTERED", "CONTEXT_LIMIT",
            } for code in severity_findings):
                failure_domain = "GENERATION_FAILURE"
            elif not accepted:
                failure_domain = "CONTENT_FAILURE"
            else:
                failure_domain = None

            result: dict[str, Any] = {
                **base,
                "status": "VALIDATED" if accepted else "FAILED",
                "value": final_result.normalized_output if accepted else None,
                "origin": getattr(self.provider, "provider_id", "provider"),
                "initial_raw_output": initial_raw,
                "initial_validation": "PASS" if initial_result.passed else "FAIL",
                "initial_failures": list(initial_result.failures),
                "initial_quantitative_evidence": [
                    item.model_dump(mode="json")
                    for item in initial_result.quantitative_evidence
                ],
                "initial_completion_status": initial.completion_status.value,
                "repair_used": repair_used,
                "final_raw_output": final_raw,
                "final_validation": "PASS" if accepted else "FAIL",
                "final_failures": severity_findings,
                "final_quantitative_evidence": [
                    item.model_dump(mode="json")
                    for item in final_result.quantitative_evidence
                ],
                "final_completion_status": (responses[-1] if responses else initial).completion_status.value,
                "model_call_count": model_call_count,
                "provider_attempt_count": provider_attempt_count,
                "provider_retry_count": provider_attempt_count - model_call_count,
                "content_repair_count": int(repair_used),
                "word_count": final_result.word_count,
                "paragraph_count": final_result.paragraph_count,
                "metrics": [self._response_metrics(item) for item in responses],
                "visible_output_budget": budget,
                # Kept temporarily for compatibility with prior manifests.
                "output_token_budget": budget,
                "quality_diagnostics": quality_diagnostics,
                "pending_block_output": initial_raw if repair_eligible and not _allow_repair else None,
                **severity_payload,
            }
            disposition_call_id = repair_call_id if repair_used else initial_call_id
            if disposition_call_id is not None:
                self._emit_attempt({
                    "stage": "VALIDATION",
                    "logical_call_id": disposition_call_id,
                    "destination_outputs": {slot_id: final_raw},
                    "validation_findings": {slot_id: severity_findings},
                    "severity_by_destination": {slot_id: severity_payload},
                    **severity_payload,
                })
            if failure_domain is not None:
                result["failure_domain"] = failure_domain
            if provider_failure is not None:
                result["provider_error"] = provider_failure.code
            if repair_prompt is not None:
                result["repair_prompt"] = repair_prompt
            return result
        except GenerationValidationError as error:
            # Deterministic quantity/assurance/format gates must fail the destination
            # only. Escaping here previously aborted the full GenerationBlock job.
            return _content_failure_from_generation_validation(base, error)

    @staticmethod
    def _destination_ref(slot_id: str) -> str:
        from .fingerprints import canonical_hash
        return "dest_" + canonical_hash(slot_id)[:20]

    @classmethod
    def _routing_refs(cls, slot_ids: Sequence[str]) -> tuple[str, ...]:
        """Only identifiers belonging to this request; ordinary words are prose.

        Raw internal IDs are included for the current destinations even though
        narrative_v3 normally projects them away. Opaque transport refs are
        always included. Never derive a prose blacklist from the whole package.
        """
        return tuple(cls._destination_ref(sid) for sid in slot_ids) + tuple(
            sid for sid in slot_ids if "_" in sid or any(c.isdigit() for c in sid))

    def generate_block(self, template_id, version, block, facts, *, plan,
                       style_reference_texts=None):
        """Yield independently validated first-pass outputs, without repairing siblings.

        A logical GenerationBlock may be partitioned into ProviderExecutionChunks
        when the estimated structured response exceeds the safe provider budget.
        Each chunk is one provider call; validated destination results merge back
        into the original logical block order. The job persists every yield before
        commencing any repair.
        """
        from .generation_blocks import BLOCK_RULES, BLOCK_RESPONSE_SCHEMA, parse_block_response
        from .provider_execution_chunking import (
            SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT,
            SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED,
            estimate_structured_chunk_output_tokens,
            partition_destinations_for_provider_execution,
        )
        from .style_authoring import resolve_style_authoring_bundle

        package = self.runtime.load_package(template_id, version)
        plan.validate_package(package)
        owner = next((b for b in plan.blocks if b.block_id == block.block_id), None)
        if owner is None or not set(block.destination_ids) <= set(owner.destination_ids):
            raise ValueError("block subset is not owned by the validated plan")
        if len(set(block.destination_ids)) != len(block.destination_ids):
            raise ValueError("duplicate block destination")
        prepared = []
        immediate = []
        for slot_id in block.destination_ids:
            slot = package.slot(slot_id)
            selection = self.runtime.fact_selector.select(slot, facts)
            if selection.missing or selection.action == "BLANK":
                immediate.append((slot_id, self.generate_slot(template_id, version, slot_id, facts,
                                  style_reference_texts=style_reference_texts)))
                continue
            bundle = getattr(self.runtime, "resolved_style_bundles", {}).get(slot_id) or resolve_style_authoring_bundle(
                slot=slot, template_id=template_id, style_retriever=self.style_retriever)
            preview = self.runtime.preview_prompt(template_id, version, slot_id, facts,
                        style_contract=bundle.style_contract, resolve_style=False)
            prepared.append((slot, bundle, preview, self._destination_ref(slot_id)))
        yield from immediate
        if not prepared:
            return

        prepared_by_id = {slot.slot_id: item for item, slot in (
            (entry, entry[0]) for entry in prepared
        )}
        safe_limit = min(SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT, int(plan.max_output_tokens))

        runnable: list = []
        for item in prepared:
            slot, bundle, preview, _ref = item
            solo = estimate_structured_chunk_output_tokens((slot,))
            if solo > safe_limit:
                decision = evaluate_findings((SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED,))
                yield slot.slot_id, {
                    "template_id": template_id,
                    "template_version": version,
                    "slot_id": slot.slot_id,
                    "selected_fact_keys": list(preview.selected_facts),
                    "prompt_policy_version": preview.prompt_policy_id,
                    "style_reference_used": bool(
                        (bundle and bundle.style_reference_used)
                        or style_reference_texts
                    ),
                    "status": "FAILED",
                    "failure_domain": "GENERATION_FAILURE",
                    "initial_validation": "FAIL",
                    "initial_failures": [SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED],
                    "repair_used": False,
                    "final_validation": "FAIL",
                    "final_failures": [SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED],
                    "model_call_count": 0,
                    "provider_attempt_count": 0,
                    "provider_retry_count": 0,
                    "content_repair_count": 0,
                    "word_count": 0,
                    "paragraph_count": 0,
                    "block_initial_received": False,
                    "logical_block_id": block.block_id,
                    "execution_chunk_id": None,
                    "estimated_output_tokens": solo,
                    "safe_provider_visible_output_limit": safe_limit,
                    **severity_fields(decision),
                }
                continue
            runnable.append(item)
        if not runnable:
            return
        prepared = runnable
        prepared_by_id = {slot.slot_id: item for item, slot in (
            (entry, entry[0]) for entry in prepared
        )}
        chunks = partition_destinations_for_provider_execution(
            logical_block_id=block.block_id,
            destination_ids=tuple(slot.slot_id for slot, _, _, _ in prepared),
            slot_contracts_by_id={slot.slot_id: slot for slot, _, _, _ in prepared},
            safe_limit=safe_limit,
        )

        self.last_block_response = None
        self.last_block_request = None
        from .generation import derive_block_visible_output_budget

        for chunk in chunks:
            chunk_prepared = [prepared_by_id[dest_id] for dest_id in chunk.destination_ids]
            destinations = [{"destination_ref": ref, "system_contract": preview.system_prompt,
                             "narrative_contract": preview.user_prompt}
                            for slot, bundle, preview, ref in chunk_prepared]
            prompt = json.dumps({"destinations": destinations}, ensure_ascii=False)
            content_budget = sum(derive_output_token_budget(s) + 32 for s, _, _, _ in chunk_prepared)
            if len(prompt) + len(BLOCK_RULES) > plan.max_prompt_chars or content_budget > plan.max_output_tokens:
                raise ValueError("block exceeds certified runtime prompt/output budget")
            budget = derive_block_visible_output_budget(
                (slot for slot, _, _, _ in chunk_prepared),
                max_output_tokens=plan.max_output_tokens,
            )
            response, block_call_id = self._generate_traced(
                StructuredProviderRequest(
                    system_prompt=BLOCK_RULES, user_prompt=prompt, visible_output_budget=budget,
                    content_type=ContentType.NARRATIVE, template_id=template_id,
                    template_version=version, slot_id="block_" + chunk.execution_chunk_id.lower(),
                    response_schema=BLOCK_RESPONSE_SCHEMA,
                ),
                self._attempt_context(
                    destination_ids=tuple(slot.slot_id for slot, _, _, _ in chunk_prepared),
                    selected_evidence={
                        slot.slot_id: preview.selected_facts
                        for slot, _, preview, _ in chunk_prepared
                    },
                    destination_refs={slot.slot_id: ref for slot, _, _, ref in chunk_prepared},
                    style_reference_texts={
                        slot.slot_id: tuple(
                            style_reference_texts
                            if style_reference_texts is not None
                            else bundle.style_reference_texts
                        )
                        for slot, bundle, _, _ in chunk_prepared
                    },
                    forbidden_refs=self._routing_refs(
                        tuple(slot.slot_id for slot, _, _, _ in chunk_prepared)
                    ),
                    logical_block_id=chunk.logical_block_id,
                    execution_chunk_id=chunk.execution_chunk_id,
                ),
            )
            self.last_block_response = response
            self.last_block_request = destinations
            outputs = {}
            malformed = False
            if response.completion_status is CompletionStatus.COMPLETE:
                try:
                    outputs = parse_block_response(response.text, {p[3] for p in chunk_prepared})
                except (ValueError, TypeError):
                    malformed = True
            self._emit_attempt({
                "stage": "DESTINATION_PARSE",
                "logical_call_id": block_call_id,
                "logical_block_id": chunk.logical_block_id,
                "execution_chunk_id": chunk.execution_chunk_id,
                "parsed_response": outputs if not malformed else None,
                "destination_outputs": {
                    slot.slot_id: outputs[ref]
                    for slot, _, _, ref in chunk_prepared
                    if ref in outputs
                },
                "parse_error": "MALFORMED_BLOCK_RESPONSE" if malformed else None,
            })
            forbidden = self._routing_refs(tuple(s.slot_id for s, _, _, _ in chunk_prepared))
            for index, (slot, bundle, preview, ref) in enumerate(chunk_prepared):
                completion = response.completion_status
                if completion is CompletionStatus.COMPLETE and (malformed or ref not in outputs):
                    completion = CompletionStatus.MALFORMED_RESPONSE
                individual = response.model_copy(update={
                    "text": outputs.get(ref, ""), "completion_status": completion,
                    "stop_reason": completion})
                result = self.generate_slot(template_id, version, slot.slot_id, facts,
                    style_reference_texts=style_reference_texts, _initial_response=individual,
                    _allow_repair=False, _account_initial=False, _forbidden_refs=forbidden,
                    _style_bundle=bundle)
                result["block_initial_received"] = ref in outputs
                result["logical_block_id"] = chunk.logical_block_id
                result["execution_chunk_id"] = chunk.execution_chunk_id
                result["execution_chunk_destination_ids"] = list(chunk.destination_ids)
                result["estimated_chunk_output_tokens"] = chunk.estimated_output_tokens
                destination_severity = {
                    key: result.get(key)
                    for key in (
                        "severity_policy_id",
                        "severity_policy_version",
                        "severity_disposition",
                        "review_findings",
                        "hard_fail_findings",
                        "unmapped_findings",
                        "severity_blocking",
                        "severity_requires_review",
                    )
                    if key in result
                }
                self._emit_attempt({
                    "stage": "VALIDATION",
                    "logical_call_id": block_call_id,
                    "logical_block_id": chunk.logical_block_id,
                    "execution_chunk_id": chunk.execution_chunk_id,
                    "destination_outputs": {slot.slot_id: individual.text},
                    "validation_findings": {
                        slot.slot_id: list(result.get("final_failures") or ())
                    },
                    "severity_by_destination": {slot.slot_id: destination_severity},
                    **destination_severity,
                })
                if index == 0:
                    metrics = {
                        **self._response_metrics(response),
                        "visible_output_budget": budget,
                        "logical_block_id": chunk.logical_block_id,
                        "execution_chunk_id": chunk.execution_chunk_id,
                        "destination_ids": list(chunk.destination_ids),
                        "estimated_chunk_output_tokens": chunk.estimated_output_tokens,
                    }
                    result.update(
                        model_call_count=1 if response.provider_attempts else 0,
                        provider_attempt_count=response.provider_attempts,
                        provider_retry_count=max(response.provider_attempts - 1, 0),
                        metrics=[metrics],
                    )
                else:
                    # Sibling destinations share the chunk call; do not double-count.
                    result.update(
                        model_call_count=0,
                        provider_attempt_count=0,
                        provider_retry_count=0,
                        metrics=[],
                    )
                yield slot.slot_id, result

    def repair_block_destination(self, template_id, version, slot_id, facts, raw_output,
                                 *, style_reference_texts=None):
        refs = self._routing_refs((slot_id,))
        response = ProviderResponse(text=raw_output, completion_status=CompletionStatus.COMPLETE,
            stop_reason=CompletionStatus.COMPLETE, provider_attempts=1,
            provider=self.provider.provider_id, model=self.provider.model)
        result = self.generate_slot(template_id, version, slot_id, facts,
            style_reference_texts=style_reference_texts, _initial_response=response,
            _account_initial=False, _forbidden_refs=refs)
        result["block_initial_received"] = True
        return result

    def _generate(self, request: ProviderRequest) -> ProviderResponse:
        response, _ = self._generate_traced(request, {})
        return response

    def _generate_traced(
        self,
        request: ProviderRequest,
        trace_context: Mapping[str, Any],
    ) -> tuple[ProviderResponse, str]:
        logical_call_id = uuid4().hex
        budget_decision = None
        if self._provider_budget_guard is not None:
            prepared, budget_decision = self._provider_budget_guard.prepare(request)
            if prepared is not None:
                request = prepared
        common = {
            "logical_call_id": logical_call_id,
            "request": request.model_dump(mode="json"),
            "provider": str(getattr(self.provider, "provider_id", "provider")),
            "model": str(getattr(self.provider, "model", "unknown")),
            **dict(trace_context),
        }
        if budget_decision is not None:
            self._emit_attempt({
                **common,
                "stage": "PROVIDER_BUDGET",
                "budget_decision": budget_decision,
            })

        if self._provider_budget_guard is not None and prepared is None:
            normalized = self._provider_budget_guard.blocked_response()
            self._emit_attempt({
                **common,
                "stage": "PROVIDER_RESPONSE",
                "raw_provider_response": "",
                "parsed_provider_response": normalized.model_dump(mode="json"),
                "provider_attempt_count": 0,
                "retry_outcome": normalized.provider_failure.model_dump(mode="json"),
                "provider_call_skipped": True,
            })
            return normalized, logical_call_id

        adapter = self.provider
        while hasattr(adapter, "_inner"):
            adapter = getattr(adapter, "_inner")
        supports_transport_observer = hasattr(adapter, "attempt_observer")
        prior_observer = getattr(adapter, "attempt_observer", None)

        def observe_transport(item: Mapping[str, Any]) -> None:
            if self._provider_budget_guard is not None:
                self._provider_budget_guard.observe_transport_attempt(dict(item))
            self._emit_attempt({
                **common,
                "stage": "TRANSPORT_ATTEMPT",
                **dict(item),
            })

        if supports_transport_observer:
            adapter.attempt_observer = observe_transport
        generate = getattr(self.provider, "generate", None)
        try:
            if callable(generate):
                normalized = generate(request)
                if not isinstance(normalized, ProviderResponse):
                    raise TypeError("provider.generate must return ProviderResponse")
            else:
                # Compatibility for deterministic legacy doubles.
                legacy = getattr(self.provider, "generate_response", None)
                if not callable(legacy):
                    raise TypeError("provider must implement generate(ProviderRequest)")
                try:
                    response = legacy(
                        system_prompt=request.system_prompt,
                        user_prompt=request.user_prompt,
                        output_token_budget=request.visible_output_budget,
                    )
                except Exception as error:
                    normalized = ProviderResponse(
                        text="",
                        completion_status=CompletionStatus.PROVIDER_FAILURE,
                        stop_reason=CompletionStatus.PROVIDER_FAILURE,
                        provider_attempts=1,
                        provider=getattr(self.provider, "provider_id", "legacy"),
                        model=getattr(self.provider, "model", "legacy"),
                        provider_failure={
                            "category": "NON_RETRYABLE_PROVIDER_ERROR",
                            "code": getattr(error, "code", "PROVIDER_FAILURE"),
                            "retryable": False,
                            "attempts": 1,
                        },
                    )
                else:
                    if not isinstance(response, LocalGenerationResponse):
                        raise TypeError("legacy provider returned an invalid response")
                    completion = _legacy_completion_status(
                        response.metrics.get("done_reason"), response.raw_output
                    )
                    normalized = ProviderResponse(
                        text=response.raw_output,
                        completion_status=completion,
                        stop_reason=completion,
                        provider_attempts=int(response.metrics.get("provider_attempts") or 1),
                        provider=getattr(self.provider, "provider_id", "legacy"),
                        model=getattr(self.provider, "model", "legacy"),
                        raw_finish_reason=response.metrics.get("done_reason"),
                        metrics=dict(response.metrics),
                    )
        finally:
            if supports_transport_observer:
                adapter.attempt_observer = prior_observer

        if self._provider_budget_guard is not None:
            completion_decision = self._provider_budget_guard.complete(normalized)
            self._emit_attempt({
                **common,
                "stage": "PROVIDER_BUDGET",
                "budget_decision": completion_decision,
            })

        # This append happens before block parsing or narrative validation.
        self._emit_attempt({
            **common,
            "stage": "PROVIDER_RESPONSE",
            "raw_provider_response": normalized.text,
            "parsed_provider_response": normalized.model_dump(mode="json"),
            "provider_attempt_count": normalized.provider_attempts,
            "retry_outcome": (
                normalized.provider_failure.model_dump(mode="json")
                if normalized.provider_failure is not None
                else {"outcome": "RESPONSE_RECEIVED"}
            ),
        })
        return normalized, logical_call_id

    @staticmethod
    def _derive_total_power_text(facts: Mapping[str, Any]) -> str | None:
        """Derive APPLICATION_OWNED power prose from ``power`` facts, else None."""
        from .deterministic import DeterministicInputError, PowerBudgetWv1

        power = facts.get("power")
        if power is None or power == "" or power == {} or power == []:
            return None
        try:
            return PowerBudgetWv1().calculate(power).text
        except DeterministicInputError:
            return None

    def _validate_response(
        self,
        *,
        slot: Any,
        selected_facts: Mapping[str, Any],
        response: ProviderResponse,
        quantitative_evidence_index: QuantitativeEvidenceIndex | None = None,
        style_reference_texts: Sequence[str] | None = None,
        forbidden_refs: Sequence[str] = (),
        target_words: int | None = None,
        soft_length_guidance: bool = False,
    ) -> NarrativeValidationResult:
        if response.completion_status is CompletionStatus.PROVIDER_FAILURE:
            assert response.provider_failure is not None
            return NarrativeValidationResult(
                failures=(response.provider_failure.code,),
                normalized_output=response.text,
                word_count=len(response.text.split()),
                paragraph_count=len(tuple(
                    item for item in response.text.split("\n\n") if item.strip()
                )),
                missing_coverage=(),
            )
        arguments = {
            "slot": slot,
            "selected_facts": selected_facts,
            "raw_output": response.text,
            "completion_status": response.completion_status,
            "target_words": target_words,
            "soft_length_guidance": soft_length_guidance,
        }
        if quantitative_evidence_index is not None:
            arguments["quantitative_evidence_index"] = quantitative_evidence_index
        if style_reference_texts is not None:
            arguments["style_reference_texts"] = style_reference_texts
        result = self.validator.validate(**arguments)
        if any(re.search(r"(?<!\w)" + re.escape(ref) + r"(?!\w)", response.text, re.I)
               for ref in forbidden_refs if ref):
            from dataclasses import replace
            result = replace(result, failures=(*result.failures, "BLOCK_ROUTING_METADATA_LEAK"))
        return result

    @staticmethod
    def _response_metrics(response: ProviderResponse) -> dict[str, Any]:
        metrics = dict(response.metrics)
        provider_failure = response.provider_failure
        metrics.update({
            "provider": response.provider,
            "model": response.model,
            "completion_status": response.completion_status.value,
            "raw_finish_reason": response.raw_finish_reason,
            "request_duration_seconds": response.request_duration_seconds,
            "provider_attempt_count": response.provider_attempts,
            "provider_attempts": response.provider_attempts,
            "prompt_token_count": response.input_tokens,
            "candidate_token_count": response.visible_output_tokens,
            "thoughts_token_count": response.reasoning_or_thinking_tokens,
            "input_tokens": response.input_tokens,
            "visible_output_tokens": response.visible_output_tokens,
            "reasoning_or_thinking_tokens": response.reasoning_or_thinking_tokens,
            "provider_failure_category": (
                provider_failure.category.value if provider_failure is not None else None
            ),
            "provider_failure_code": (
                provider_failure.code if provider_failure is not None else None
            ),
            "provider_status_code": (
                provider_failure.status_code if provider_failure is not None else None
            ),
        })
        return metrics


def _legacy_completion_status(reason: Any, text: str) -> CompletionStatus:
    normalized = str(reason or "").casefold().strip()
    if normalized in {"length", "max_tokens", "token_limit", "num_predict"}:
        return CompletionStatus.TRUNCATED_OUTPUT
    if not text.strip():
        return CompletionStatus.EMPTY_OUTPUT
    return CompletionStatus.COMPLETE


__all__ = ["TextResponseProvider", "ValidatedTemplateGenerationService"]
