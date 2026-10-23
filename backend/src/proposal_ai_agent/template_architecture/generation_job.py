"""Resume-safe and change-aware orchestration over compiled template slots."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import uuid4

from .checkpoint import (
    BaseGenerationConfigurationMismatch,
    CheckpointStore,
    GenerationCheckpoint,
    GenerationJobStatus,
    ProviderCallDiagnostics,
    ResumeConfigurationMismatch,
    SlotCheckpoint,
    SlotCheckpointStatus,
    build_resume_fingerprint,
    replace_job_status,
    replace_slot,
)
from .fingerprints import (
    RegenerationMode,
    SlotFingerprintStatus,
    SlotValueOrigin,
    canonical_hash,
    classify_slot_fingerprint,
    generation_request_fingerprint,
    provider_execution_identity,
    slot_generation_fingerprint,
    style_authoring_fingerprint_identity,
)
from .models import ContentType, SlotContract, TemplatePackage
from .package_runtime_policy import assert_runtime_package_allowed
from .certification_gates import control_metadata_registry_for_package
from .provenance import fact_value_control_metadata_leak
from .publisher import TemplatePublisher
from .runtime import FactSelector, TemplateRuntime
from .validated_generation import ValidatedTemplateGenerationService
from .generation_blocks import ExecutionStrategy, GenerationBlockPlan, block_policy_fingerprint
from .request_governor import ProviderBudgetState, ProviderRequestBudgetGuard


_DEFAULT_GLOBAL_RETRY_RESERVE = 4


class CheckpointedGenerationJob:
    def __init__(
        self,
        runtime: TemplateRuntime,
        provider: Any,
        *,
        checkpoint_store: CheckpointStore,
        generation_service: Any | None = None,
        publisher: Any | None = None,
        style_retriever: Any | None = None,
        allow_historical_package: bool = False,
        execution_strategy: ExecutionStrategy = ExecutionStrategy.SINGLE_DESTINATION,
        block_plan: GenerationBlockPlan | None = None,
        max_attempts_per_job: int | None = None,
        provider_availability_failure_threshold: int = 3,
        architecture_certification: bool = False,
    ):
        self.runtime = runtime
        self.provider = provider
        self.checkpoint_store = checkpoint_store
        self.allow_historical_package = allow_historical_package
        self.architecture_certification = architecture_certification
        self.execution_strategy = ExecutionStrategy(execution_strategy)
        self.block_plan = block_plan
        if max_attempts_per_job is not None and max_attempts_per_job < 1:
            raise ValueError("max_attempts_per_job must be positive")
        if provider_availability_failure_threshold < 2:
            raise ValueError("provider availability threshold must be at least two")
        self.max_attempts_per_job = max_attempts_per_job
        self.provider_availability_failure_threshold = provider_availability_failure_threshold
        if self.execution_strategy is ExecutionStrategy.GENERATION_BLOCK and block_plan is None:
            raise ValueError("GENERATION_BLOCK requires an explicit hash-bound plan")
        if self.execution_strategy is ExecutionStrategy.SINGLE_DESTINATION and block_plan is not None:
            raise ValueError("block plan requires GENERATION_BLOCK execution")
        if style_retriever is not None and getattr(runtime, "style_retriever", None) is None:
            runtime.style_retriever = style_retriever
        self.style_retriever = style_retriever if style_retriever is not None else getattr(
            runtime, "style_retriever", None
        )
        self.generation_service = generation_service or ValidatedTemplateGenerationService(
            runtime, provider, style_retriever=self.style_retriever
        )
        self.publisher = publisher or TemplatePublisher(runtime.registry)

    def run(
        self,
        *,
        template_id: str,
        version: str,
        facts: Mapping[str, Any],
        output_path: Path,
        generation_id: str | None = None,
        resume: bool = False,
        base_generation_id: str | None = None,
        regeneration_mode: RegenerationMode = RegenerationMode.AUTO_CHANGED_SLOTS,
        force_slot_ids: Sequence[str] = (),
        style_reference_texts: Sequence[str] | None = None,
        toc_human_attestation: Mapping[str, Any] | None = None,
        approved_na_exceptions: Mapping[str, Any] | None = None,
        only_block_ids: Sequence[str] = (),
        assembly_facts: Mapping[str, Any] | None = None,
        generation_mode: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(regeneration_mode, RegenerationMode):
            raise TypeError("regeneration_mode must be a RegenerationMode")
        from .certification_mode import resolve_generation_mode
        from .destination_readiness import (
            assess_package_readiness,
            readiness_fingerprint_material,
        )

        resolved_mode = resolve_generation_mode(
            explicit=generation_mode,  # type: ignore[arg-type]
            architecture_certification=self.architecture_certification,
            facts=facts,
        )
        architecture_mode = resolved_mode == "ARCHITECTURE_CERTIFICATION"
        # Capture mode for finalize/usability (architecture auto-detect included).
        self._active_generation_mode = resolved_mode
        publish_assembly_facts = facts if assembly_facts is None else assembly_facts
        assert_runtime_package_allowed(
            template_id,
            version,
            allow_historical_package=self.allow_historical_package,
        )
        # Retired packages remain loadable for history/replay/audit, but NEW jobs
        # are blocked unless explicit regression access is granted.
        self.runtime.registry.assert_active_for_new_job(
            template_id,
            version,
            allow_retired_package=self.allow_historical_package,
        )
        generation_id = generation_id or uuid4().hex
        if resume and base_generation_id is not None:
            raise ValueError("resume cannot select a new base generation")
        # Style texts are optional. When provided they must reach NarrativeValidator
        # via ValidatedTemplateGenerationService (STYLE_LEAK / factual-authority gate).
        # Default None keeps USER_FACTS_ONLY production behavior and FakeService tests.
        package = self.runtime.load_package(template_id, version)
        configure_attempts = getattr(
            self.generation_service, "configure_attempt_persistence", None
        )
        if callable(configure_attempts):
            configure_attempts(
                lambda record: self.checkpoint_store.append_attempt_event(
                    generation_id, record
                ),
                package_hash=package.manifest.package_hash,
                plan_hash=(
                    self.block_plan.block_plan_hash
                    if self.block_plan is not None
                    else None
                ),
            )
        # The structure seam is intentionally inert until an explicit structural
        # input is wired by a separately certified milestone.  No override returns
        # the exact package object, preserving every downstream input and hash.
        from .resolved_structure import resolve_template_structure

        package = resolve_template_structure(package).package
        from .certification_gates import assess_package_schema

        gate_1 = assess_package_schema(package)
        if not gate_1.schema_satisfiable:
            from .production_acceptance import evaluate_production_acceptance

            acceptance = evaluate_production_acceptance(
                package=package,
                three_gate_certification={
                    "certification_policy_version": gate_1.policy_version,
                    "gate_1": gate_1.as_dict(),
                    "gate_2": {"gate": "INPUT_FACT_COMPLETENESS", "status": "NOT_EVALUATED"},
                    "gate_3": {"gate": "GENERATION_GROUNDING", "status": "NOT_EVALUATED"},
                },
                slot_states={},
                published=False,
                document_path_exists=False,
                document_acceptance_pass=False,
            )
            return {
                "status": "PACKAGE_SCHEMA_UNSATISFIABLE",
                "failure_code": "PACKAGE_SCHEMA_UNSATISFIABLE",
                "failure_domain": "PACKAGE_CERTIFICATION_FAILURE",
                "template_id": template_id,
                "template_version": version,
                "template_hash": package.manifest.package_hash,
                "generation_id": generation_id,
                "provider": str(getattr(self.provider, "provider_id", "provider")),
                "model": str(getattr(self.provider, "model", "unknown")),
                "provider_calls": 0,
                "provider_attempts": 0,
                "published": False,
                "checkpoint_path": None,
                "delivery_ready": False,
                "document_state": "REVIEW_REQUIRED",
                "three_gate_certification": {
                    "certification_policy_version": gate_1.policy_version,
                    "gate_1": gate_1.as_dict(),
                    "gate_2": {"gate": "INPUT_FACT_COMPLETENESS", "status": "NOT_EVALUATED"},
                    "gate_3": {"gate": "GENERATION_GROUNDING", "status": "NOT_EVALUATED"},
                    "highest_priority_unresolved_gate": "PACKAGE_SCHEMA_SATISFIABILITY",
                    "mixed_gate_findings_allowed": False,
                },
                "production_acceptance": acceptance,
                "READY_FOR_INTERNAL_DEMO": acceptance["READY_FOR_INTERNAL_DEMO"],
                "FULL_E2E_PROVEN": acceptance["FULL_E2E_PROVEN"],
            }
        from .certification_gates import assess_coverage_contract

        coverage_gate = assess_coverage_contract(package)
        if not coverage_gate.coverage_satisfiable:
            from .production_acceptance import evaluate_production_acceptance

            acceptance = evaluate_production_acceptance(
                package=package,
                three_gate_certification={
                    "certification_policy_version": coverage_gate.policy_version,
                    "gate_1": coverage_gate.as_dict(),
                    "gate_2": {"gate": "INPUT_FACT_COMPLETENESS", "status": "NOT_EVALUATED"},
                    "gate_3": {"gate": "GENERATION_GROUNDING", "status": "NOT_EVALUATED"},
                },
                slot_states={},
                published=False,
                document_path_exists=False,
                document_acceptance_pass=False,
            )
            return {
                "status": "COVERAGE_CONTRACT_UNSATISFIABLE",
                "failure_code": "COVERAGE_CONTRACT_UNSATISFIABLE",
                "failure_domain": "PACKAGE_CERTIFICATION_FAILURE",
                "template_id": template_id,
                "template_version": version,
                "template_hash": package.manifest.package_hash,
                "generation_id": generation_id,
                "provider": str(getattr(self.provider, "provider_id", "provider")),
                "model": str(getattr(self.provider, "model", "unknown")),
                "provider_calls": 0,
                "provider_attempts": 0,
                "published": False,
                "checkpoint_path": None,
                "delivery_ready": False,
                "document_state": "REVIEW_REQUIRED",
                "three_gate_certification": {
                    "certification_policy_version": coverage_gate.policy_version,
                    "gate_1": coverage_gate.as_dict(),
                    "gate_2": {"gate": "INPUT_FACT_COMPLETENESS", "status": "NOT_EVALUATED"},
                    "gate_3": {"gate": "GENERATION_GROUNDING", "status": "NOT_EVALUATED"},
                    "highest_priority_unresolved_gate": "COVERAGE_CONTRACT_SATISFIABILITY",
                    "mixed_gate_findings_allowed": False,
                },
                "production_acceptance": acceptance,
                "READY_FOR_INTERNAL_DEMO": acceptance["READY_FOR_INTERNAL_DEMO"],
                "FULL_E2E_PROVEN": acceptance["FULL_E2E_PROVEN"],
            }
        from .certification_gates import input_shape_errors

        shape_errors = input_shape_errors(package, facts)
        if shape_errors:
            return {
                "status": "INVALID_INPUT_CONTRACT", "failure_domain": "INPUT_FAILURE",
                "template_id": template_id, "template_version": version,
                "generation_id": generation_id, "provider_calls": 0, "provider_attempts": 0,
                "published": False, "delivery_ready": False,
                "READY_FOR_INTERNAL_DEMO": False, "FULL_E2E_PROVEN": False,
                "three_gate_certification": {
                    "gate_1": gate_1.as_dict(),
                    "gate_2": {"status": "INVALID_INPUT_CONTRACT", "input_shape_errors": shape_errors},
                    "gate_3": {"status": "NOT_EVALUATED"},
                },
            }
        if self.block_plan is not None:
            self.block_plan.validate_package(package)
        if only_block_ids and (self.block_plan is None or not set(only_block_ids) <= {b.block_id for b in self.block_plan.blocks}):
            raise ValueError("partial canary requires known blocks in an explicit plan")
        active_ids = ({s for b in self.block_plan.blocks if b.block_id in only_block_ids for s in b.destination_ids}
                      if only_block_ids else {s.slot_id for s in package.slot_contracts})
        if self.block_plan is not None:
            base_provider_calls = sum(
                1
                for block in self.block_plan.blocks
                if not only_block_ids or block.block_id in only_block_ids
            )
        else:
            base_provider_calls = sum(
                1
                for slot in package.slot_contracts
                if slot.slot_id in active_ids
                and package.binding(slot.binding_id).value_owner == "LLM_WORDING"
            )
        resolved_max_attempts = self.max_attempts_per_job or max(
            1, base_provider_calls + _DEFAULT_GLOBAL_RETRY_RESERVE
        )
        forced = self._validate_regeneration_request(
            package, regeneration_mode, force_slot_ids
        )
        provider_id = str(getattr(self.provider, "provider_id", "provider"))
        model = str(getattr(self.provider, "model", "unknown"))
        execution_identity = provider_execution_identity(self.provider)
        execution_fingerprint = canonical_hash(execution_identity)
        from .style_authoring import resolve_style_authoring_bundle
        enabled = bool(getattr(self.generation_service, "enable_style_rag", False))
        self.runtime.resolved_style_bundles = {
            slot.slot_id: resolve_style_authoring_bundle(
                slot=slot, template_id=template_id,
                style_retriever=self.style_retriever if enabled else None)
            for slot in package.slot_contracts if slot.content_type is ContentType.NARRATIVE
        }
        self.runtime.resolved_style_identities = {
            key: canonical_hash(style_authoring_fingerprint_identity(bundle))
            for key, bundle in self.runtime.resolved_style_bundles.items()
        }
        self.runtime.effective_safety_identity = {
            "style_enabled": enabled,
            "validator": getattr(getattr(self.generation_service, "validator", None), "policy_version", "no-custom-validator"),
            "explicit_local_style_hash": canonical_hash(list(style_reference_texts or ())),
            "application_metadata": {s.application_value.metadata_key: self.runtime.fact_selector.application_metadata.get(s.application_value.metadata_key)
                for s in package.slot_contracts if s.application_value and s.application_value.strategy == "METADATA"},
        }
        if self.block_plan is not None:
            self.runtime.effective_safety_identity["block_execution"] = {
                "strategy": self.execution_strategy.value,
                "plan_hash": self.block_plan.block_plan_hash,
                "plan_version": self.block_plan.block_plan_version,
                "policy": block_policy_fingerprint(),
                "only_block_ids": sorted(set(only_block_ids)),
            }
        selections = {
            slot.slot_id: self.runtime.fact_selector.select(slot, facts)
            for slot in package.slot_contracts
        }
        readiness = assess_package_readiness(
            package,
            facts,
            generation_mode=resolved_mode,
            fact_selector=self.runtime.fact_selector,
            active_slot_ids=tuple(active_ids),
            selections=selections,
        )
        self.runtime.effective_safety_identity["destination_readiness"] = (
            readiness_fingerprint_material(readiness)
        )
        resume_fingerprint = build_resume_fingerprint(
            runtime=self.runtime,
            package=package,
            facts=facts,
            provider=provider_id,
            model=model,
            provider_execution_fingerprint=execution_fingerprint,
        )
        current_slot_fingerprints = {
            slot.slot_id: slot_generation_fingerprint(
                runtime=self.runtime,
                package=package,
                slot=slot,
                selected_facts=selections[slot.slot_id].selected,
                provider=self.provider,
            )
            for slot in package.slot_contracts
        }

        if resume:
            checkpoint = self.checkpoint_store.load(
                generation_id, expected_fingerprint=resume_fingerprint
            )
            self._validate_resume_slots(
                checkpoint, package, current_slot_fingerprints
            )
            if (
                checkpoint.provider_budget is not None
                and checkpoint.provider_budget.max_attempts_per_job != resolved_max_attempts
            ):
                raise ResumeConfigurationMismatch(
                    "RESUME_CONFIGURATION_MISMATCH: provider request budget changed"
                )
            unconfirmed = self.checkpoint_store.unconfirmed_provider_calls(generation_id)
            if unconfirmed:
                checkpoint = replace_job_status(checkpoint, GenerationJobStatus.FAILED)
                self.checkpoint_store.save_atomic(checkpoint)
                return self._result(
                    checkpoint, package=package, resumed=True,
                    status="PROVIDER_SEND_UNCONFIRMED", published=False,
                    counter_override_zero=True,
                    extra={
                        "unconfirmed_provider_calls": list(unconfirmed),
                        "human_reconciliation_required": True,
                        "review_reasons": ["PROVIDER_SEND_UNCONFIRMED"],
                        "delivery_ready": False, "READY_FOR_INTERNAL_DEMO": False,
                        "FULL_E2E_PROVEN": False,
                    },
                )
            if checkpoint.provider_budget is None:
                checkpoint = checkpoint.model_copy(update={
                    "provider_budget": ProviderBudgetState(
                        max_attempts_per_job=resolved_max_attempts,
                        logical_calls=sum(s.model_call_count for s in checkpoint.slots.values()),
                        actual_attempts=sum(s.provider_attempt_count for s in checkpoint.slots.values()),
                        availability_failure_threshold=self.provider_availability_failure_threshold,
                    )
                })
            checkpoint = replace_job_status(checkpoint, GenerationJobStatus.RUNNING)
            self.checkpoint_store.save_atomic(checkpoint)
        else:
            request_fingerprint = generation_request_fingerprint(
                runtime=self.runtime,
                package=package,
                facts=facts,
                provider=self.provider,
                regeneration_mode=regeneration_mode,
                forced_slot_ids=forced,
                base_generation_id=base_generation_id,
            )
            claim, owned = self.checkpoint_store.claim_request(
                request_fingerprint, generation_id
            )
            if not owned:
                return self._handle_duplicate_request(
                    claim.generation_id,
                    request_fingerprint=request_fingerprint,
                    output_path=output_path,
                    assembly_facts=publish_assembly_facts,
                )
            try:
                base = (
                    self.checkpoint_store.load(base_generation_id)
                    if base_generation_id is not None
                    else None
                )
                if base is not None:
                    self._validate_base_compatibility(base, package)
                initial_slots = self._initial_revision_slots(
                    package=package,
                    base=base,
                    current_fingerprints=current_slot_fingerprints,
                    regeneration_mode=regeneration_mode,
                    forced_slot_ids=frozenset(forced),
                )
                checkpoint = self.checkpoint_store.initialize(
                    generation_id=generation_id,
                    fingerprint=resume_fingerprint,
                    initial_slots=initial_slots,
                    base_generation_id=base_generation_id,
                    generation_request_fingerprint=request_fingerprint,
                    regeneration_mode=regeneration_mode,
                    forced_slot_ids=forced,
                    provider_budget=ProviderBudgetState(
                        max_attempts_per_job=resolved_max_attempts,
                        availability_failure_threshold=self.provider_availability_failure_threshold,
                    ),
                )
            except Exception:
                self.checkpoint_store.release_request_claim(
                    request_fingerprint, generation_id
                )
                raise

        def persist_provider_budget(
            state: ProviderBudgetState, _event: dict[str, Any]
        ) -> None:
            nonlocal checkpoint
            checkpoint = checkpoint.model_copy(update={"provider_budget": state})
            self.checkpoint_store.save_atomic(checkpoint)

        budget_guard = ProviderRequestBudgetGuard(
            state=checkpoint.provider_budget or ProviderBudgetState(
                max_attempts_per_job=resolved_max_attempts,
                availability_failure_threshold=self.provider_availability_failure_threshold,
            ),
            on_state_change=persist_provider_budget,
        )
        if resume:
            previous_reason = budget_guard.state.circuit_break_reason
            budget_guard.reset_for_explicit_resume()
            self.checkpoint_store.append_attempt_event(generation_id, {
                "stage": "PROVIDER_BUDGET",
                "budget_decision": {
                    "action": "CIRCUIT_RESET_ON_RESUME",
                    "previous_reason": previous_reason,
                    **budget_guard.state.model_dump(mode="json"),
                    "remaining_attempts": budget_guard.state.remaining_attempts,
                },
            })
        configure_budget = getattr(
            self.generation_service, "configure_provider_budget", None
        )
        if callable(configure_budget):
            configure_budget(budget_guard)

        missing = {
            slot.slot_id: list(selections[slot.slot_id].missing)
            for slot in package.slot_contracts
            if slot.slot_id in active_ids and selections[slot.slot_id].missing and (slot.required or slot.collection_path or slot.application_value)
        }
        if missing:
            checkpoint = replace_job_status(checkpoint, GenerationJobStatus.FAILED)
            self.checkpoint_store.save_atomic(checkpoint)
            return self._result(
                checkpoint,
                package=package,
                resumed=resume,
                status="MISSING_REQUIRED_FACTS",
                published=False,
                extra={
                    "failure_domain": "INPUT_FAILURE",
                    "input_validation": "FAIL",
                    "missing_by_slot": missing,
                    "document_state": "REVIEW_REQUIRED", "delivery_ready": False,
                    "unresolved_destinations": sorted(missing), "review_reasons": ["NEEDS_INPUT"],
                    "three_gate_certification": {
                        "certification_policy_version": gate_1.policy_version,
                        "gate_1": gate_1.as_dict(),
                        "gate_2": {
                            "gate": "INPUT_FACT_COMPLETENESS",
                            "status": "MISSING_REQUIRED_FACTS",
                            "missing_by_slot": missing,
                        },
                        "gate_3": {"gate": "GENERATION_GROUNDING", "status": "NOT_EVALUATED"},
                        "highest_priority_unresolved_gate": "INPUT_FACT_COMPLETENESS",
                        "mixed_gate_findings_allowed": False,
                    },
                },
            )
        control_metadata_registry = control_metadata_registry_for_package(package)
        control_metadata_leaks: dict[str, list[dict[str, str]]] = {}
        for slot in package.slot_contracts:
            if slot.slot_id not in active_ids:
                continue
            leaks: list[dict[str, str]] = []
            for path, value in selections[slot.slot_id].selected.items():
                is_leak, reason = fact_value_control_metadata_leak(
                    value,
                    control_metadata_registry,
                    requires_semantic_prose=slot.content_type is ContentType.NARRATIVE,
                )
                if is_leak:
                    leaks.append({"fact_path": path, "reason": reason or "UNKNOWN"})
            if leaks:
                control_metadata_leaks[slot.slot_id] = leaks
        if control_metadata_leaks:
            checkpoint = replace_job_status(checkpoint, GenerationJobStatus.FAILED)
            self.checkpoint_store.save_atomic(checkpoint)
            return self._result(
                checkpoint,
                package=package,
                resumed=resume,
                status="FACT_VALUE_CONTROL_METADATA_LEAK",
                published=False,
                extra={
                    "failure_domain": "INPUT_FAILURE",
                    "input_validation": "FAIL",
                    "control_metadata_leaks_by_slot": control_metadata_leaks,
                    "document_state": "REVIEW_REQUIRED", "delivery_ready": False,
                    "unresolved_destinations": sorted(control_metadata_leaks),
                    "review_reasons": ["FACT_VALUE_CONTROL_METADATA_LEAK"],
                    "three_gate_certification": {
                        "certification_policy_version": gate_1.policy_version,
                        "gate_1": gate_1.as_dict(),
                        "gate_2": {
                            "gate": "INPUT_FACT_COMPLETENESS",
                            "status": "FACT_VALUE_CONTROL_METADATA_LEAK",
                            "control_metadata_leaks_by_slot": control_metadata_leaks,
                        },
                        "gate_3": {"gate": "GENERATION_GROUNDING", "status": "NOT_EVALUATED"},
                        "highest_priority_unresolved_gate": "INPUT_FACT_COMPLETENESS",
                        "mixed_gate_findings_allowed": False,
                    },
                },
            )
        # Shared readiness authority — stop before any provider construction/call.
        if not readiness.can_execute_provider:
            checkpoint = replace_job_status(checkpoint, GenerationJobStatus.FAILED)
            self.checkpoint_store.save_atomic(checkpoint)
            return self._result(
                checkpoint,
                package=package,
                resumed=resume,
                status="EVIDENCE_NOT_READY",
                published=False,
                extra={
                    "failure_domain": "INPUT_FAILURE",
                    "input_validation": "FAIL",
                    "destination_readiness": readiness.as_dict(),
                    "actionable_missing": list(readiness.actionable_missing),
                    "generation_mode": resolved_mode,
                    "document_state": "REVIEW_REQUIRED",
                    "delivery_ready": False,
                    "unresolved_destinations": [d.slot_id for d in readiness.blocking],
                    "review_reasons": ["EVIDENCE_NOT_READY"],
                    "provider_calls": 0,
                },
            )
        capacity_failures = self._capacity_failures(package, facts)
        from .evidence_richness import evidence_is_sparse
        checkpoint = checkpoint.model_copy(update={"sparse_slot_ids": tuple(
            s.slot_id for s in package.slot_contracts
            if s.content_type is ContentType.NARRATIVE and evidence_is_sparse(selections[s.slot_id].selected)
        )})

        first_failed_slot_id: str | None = None
        if self.block_plan is not None:
            def persist_block_result(slot_id, generated):
                nonlocal checkpoint
                state = self._checkpoint_slot(checkpoint.slots[slot_id], generated,
                    slot=package.slot(slot_id),
                    current_fingerprint=current_slot_fingerprints[slot_id])
                checkpoint = replace_slot(checkpoint, state)
                self.checkpoint_store.save_atomic(checkpoint)

            for block in self.block_plan.blocks:
                if only_block_ids and block.block_id not in only_block_ids:
                    continue
                from .provider_execution_chunking import destination_needs_block_provider_redrive

                unresolved = tuple(
                    s
                    for s in block.destination_ids
                    if not selections[s].missing
                    and destination_needs_block_provider_redrive(
                        status_name=checkpoint.slots[s].status.value,
                        block_initial_received=checkpoint.slots[s].block_initial_received,
                        pending_block_output=checkpoint.slots[s].pending_block_output,
                        block_repair_started=checkpoint.slots[s].block_repair_started,
                        content_repair_count=checkpoint.slots[s].content_repair_count,
                        hard_fail_findings=checkpoint.slots[s].hard_fail_findings,
                        failure_codes=checkpoint.slots[s].failure_codes,
                    )
                )
                if unresolved:
                    for slot_id, generated in self.generation_service.generate_block(
                        template_id, version, block.model_copy(update={"destination_ids": unresolved}),
                        facts, plan=self.block_plan, style_reference_texts=style_reference_texts):
                        persist_block_result(slot_id, generated)
                # Every first-pass sibling is durable before the first repair call.
                for slot_id in block.destination_ids:
                    state = checkpoint.slots[slot_id]
                    if (
                        state.status is not SlotCheckpointStatus.VALIDATED
                        and state.pending_block_output is not None
                        and not state.block_repair_started
                    ):
                        # Reserve the one repair durably before its external side effect.
                        # A process interruption during transport requires review; it
                        # must not grant another repair on resume.
                        checkpoint = replace_slot(checkpoint, state.model_copy(update={"block_repair_started": True}))
                        self.checkpoint_store.save_atomic(checkpoint)
                        generated = self.generation_service.repair_block_destination(
                            template_id, version, slot_id, facts, state.pending_block_output,
                            style_reference_texts=style_reference_texts)
                        persist_block_result(slot_id, generated)
        for slot in package.slot_contracts:
            if slot.slot_id not in active_ids:
                continue
            if self.block_plan is not None and package.binding(slot.binding_id).value_owner == "LLM_WORDING":
                if checkpoint.slots[slot.slot_id].status is not SlotCheckpointStatus.VALIDATED and first_failed_slot_id is None:
                    first_failed_slot_id = slot.slot_id
                continue
            previous = checkpoint.slots[slot.slot_id]
            if previous.status is SlotCheckpointStatus.VALIDATED:
                continue
            selection = selections[slot.slot_id]
            if selection.missing:
                # APPLICATION_OWNED power may still resolve from ``power`` facts
                # even when the legacy scalar fact path is absent.
                if not (
                    slot.slot_id == "total_power_consumption"
                    and FactSelector._resolve(facts, "power")[0]
                ):
                    continue
            if style_reference_texts is not None:
                generated = self.generation_service.generate_slot(
                    template_id,
                    version,
                    slot.slot_id,
                    facts,
                    style_reference_texts=style_reference_texts,
                )
            else:
                generated = self.generation_service.generate_slot(
                    template_id, version, slot.slot_id, facts
                )
            checkpoint_slot = self._checkpoint_slot(
                previous,
                generated,
                slot=slot,
                current_fingerprint=current_slot_fingerprints[slot.slot_id],
            )
            checkpoint = replace_slot(checkpoint, checkpoint_slot)
            self.checkpoint_store.save_atomic(checkpoint)
            if checkpoint_slot.status is not SlotCheckpointStatus.VALIDATED:
                if first_failed_slot_id is None:
                    first_failed_slot_id = slot.slot_id
                # Independent destinations continue; do not stop the job loop.

        if only_block_ids:
            unresolved = sorted(s for s in active_ids if checkpoint.slots[s].status is not SlotCheckpointStatus.VALIDATED)
            checkpoint = replace_job_status(checkpoint, GenerationJobStatus.FAILED if unresolved else GenerationJobStatus.COMPLETED)
            self.checkpoint_store.save_atomic(checkpoint)
            return self._result(checkpoint, package=package, resumed=resume,
                status="BLOCK_CANARY_FAILED" if unresolved else "BLOCK_CANARY_PASS", published=False,
                extra={"delivery_ready": False, "document_state": "REVIEW_REQUIRED",
                       "review_reasons": ["PARTIAL_BLOCK_CANARY"], "unresolved_destinations": unresolved,
                       "only_block_ids": list(only_block_ids)})

        required_ids = {
            slot.slot_id for slot in package.slot_contracts if slot.required
        }
        failed_required = sorted(
            slot_id
            for slot_id in required_ids
            if checkpoint.slots[slot_id].status is not SlotCheckpointStatus.VALIDATED
        )
        explicit_failures = sorted(
            slot_id
            for slot_id, state in checkpoint.slots.items()
            if state.status
            in {
                SlotCheckpointStatus.FAILED_CONTENT,
                SlotCheckpointStatus.FAILED_PROVIDER,
            }
        )
        incomplete = bool(failed_required) or bool(explicit_failures)
        if incomplete:
            failed_domains = {
                checkpoint.slots[slot_id].status
                for slot_id in (failed_required or explicit_failures)
                if slot_id in checkpoint.slots
            }
            domain = (
                "PROVIDER_FAILURE"
                if SlotCheckpointStatus.FAILED_PROVIDER in failed_domains
                else "CONTENT_FAILURE"
            )
            published = self._publish(
                checkpoint,
                package,
                output_path,
                allow_incomplete_review=True,
                assembly_facts=publish_assembly_facts,
            )
            if published.get("status") == "PUBLISH_FAILED":
                # Nothing validated to bind, or publisher rejected the partial set.
                checkpoint = replace_job_status(checkpoint, GenerationJobStatus.FAILED)
                self.checkpoint_store.save_atomic(checkpoint)
                if published.get("failure_code") == "NO_VALIDATED_CONTENT":
                    return self._result(
                        checkpoint,
                        package=package,
                        resumed=resume,
                        status="VALIDATION_FAILED",
                        published=False,
                        extra={
                            "failure_domain": domain,
                            "input_validation": "PASS",
                            "failed_required_slot_ids": failed_required,
                            "failed_slot_ids": explicit_failures,
                            "stopped_on_slot_id": first_failed_slot_id,
                            "continued_after_failure": True,
                            **published,
                        },
                    )
                return self._result(
                    checkpoint,
                    package=package,
                    resumed=resume,
                    status="PUBLISH_FAILED",
                    published=False,
                    extra={
                        "failure_domain": "PUBLISH_FAILURE",
                        "input_validation": "PASS",
                        "failed_required_slot_ids": failed_required,
                        "failed_slot_ids": explicit_failures,
                        "stopped_on_slot_id": first_failed_slot_id,
                        "continued_after_failure": True,
                        **published,
                    },
                )
            checkpoint = replace_job_status(checkpoint, GenerationJobStatus.FAILED)
            self.checkpoint_store.save_atomic(checkpoint)
            return self._result(
                checkpoint,
                package=package,
                resumed=resume,
                status="REVIEW_REQUIRED",
                published=True,
                extra={
                    **published,
                    "failure_domain": domain,
                    "input_validation": "PASS",
                    "failed_required_slot_ids": failed_required,
                    "failed_slot_ids": explicit_failures,
                    "missing_slot_ids": list(
                        published.get("marked_missing_slot_ids") or ()
                    ),
                    "stopped_on_slot_id": first_failed_slot_id,
                    "continued_after_failure": True,
                    "document_state": "REVIEW_REQUIRED",
                    "delivery_ready": False,
                    "capacity_failures": capacity_failures,
                },
            )

        published = self._publish(
            checkpoint, package, output_path, assembly_facts=publish_assembly_facts
        )
        if published.get("status") == "PUBLISH_FAILED":
            checkpoint = replace_job_status(checkpoint, GenerationJobStatus.FAILED)
            self.checkpoint_store.save_atomic(checkpoint)
            return self._result(
                checkpoint,
                package=package,
                resumed=resume,
                status="PUBLISH_FAILED",
                published=False,
                extra=published,
            )
        from .docx_acceptance import accept_published_docx

        docx_acceptance = accept_published_docx(
            output_path,
            package=package,
            report_path=Path(output_path).with_name(
                Path(output_path).name + ".acceptance.json"
            ),
        ).as_dict()
        from .artifact_history import ArtifactHistoryStore

        acceptance_report_path = docx_acceptance.get("report_path")
        if acceptance_report_path and Path(str(acceptance_report_path)).is_file():
            ArtifactHistoryStore.for_document(output_path).attach_acceptance(
                acceptance_report_path
            )
        if not docx_acceptance.get("accepted"):
            checkpoint = replace_job_status(checkpoint, GenerationJobStatus.FAILED)
            self.checkpoint_store.save_atomic(checkpoint)
            return self._result(
                checkpoint,
                package=package,
                resumed=resume,
                status="DOCX_ACCEPTANCE_FAILED",
                published=True,
                extra={
                    **published,
                    "docx_acceptance": docx_acceptance,
                    "failure_domain": "PUBLISH_FAILURE",
                    "failure_code": "DOCX_ACCEPTANCE_FAILED",
                    "document_state": "REVIEW_REQUIRED",
                    "delivery_ready": False,
                },
            )
        checkpoint = replace_job_status(checkpoint, GenerationJobStatus.COMPLETED)
        self.checkpoint_store.save_atomic(checkpoint)
        document_state = "REVIEW_REQUIRED" if capacity_failures else "GENERATION_COMPLETE"
        return self._result(
            checkpoint,
            package=package,
            resumed=resume,
            status="REVIEW_REQUIRED" if capacity_failures else str(published.get("status", "SUCCESS")),
            published=True,
            extra={
                **published,
                "docx_acceptance": docx_acceptance,
                "input_validation": "PASS",
                "document_state": document_state,
                "delivery_ready": False,
                "capacity_failures": capacity_failures,
                **(
                    {
                        "failure_code": "TEMPLATE_CAPACITY_EXCEEDED",
                        "failure_domain": "INPUT_FAILURE",
                    }
                    if capacity_failures
                    else {}
                ),
                "delivery_gate": {
                    "machine_complete": True,
                    "valid": False,
                    "errors": (
                        ["TEMPLATE_CAPACITY_EXCEEDED"]
                        if capacity_failures
                        else ["HASH_BOUND_RELEASE_ELIGIBILITY_REQUIRED"]
                    ),
                    "unresolved_destinations": [],
                },
            },
        )

    @staticmethod
    def _capacity_failures(
        package: TemplatePackage, facts: Mapping[str, Any]
    ) -> dict[str, dict[str, Any]]:
        """Facts exceeding certified template item capacity must not be silently truncated."""
        failures: dict[str, dict[str, Any]] = {}
        for slot in package.slot_contracts:
            if slot.capacity_items is None:
                continue
            for path in ((slot.collection_path,) if slot.collection_path else slot.required_facts):
                found, value = FactSelector._resolve(facts, path)
                if (
                    found
                    and isinstance(value, (list, tuple))
                    and len(value) > slot.capacity_items
                ):
                    failures[slot.slot_id] = {
                        "code": "TEMPLATE_CAPACITY_EXCEEDED",
                        "fact_path": path,
                        "supplied_count": len(value),
                        "template_capacity": slot.capacity_items,
                    }
        return failures

    @staticmethod
    def _validate_regeneration_request(
        package: TemplatePackage,
        mode: RegenerationMode,
        force_slot_ids: Sequence[str],
    ) -> tuple[str, ...]:
        forced = tuple(sorted(set(force_slot_ids)))
        if len(forced) != len(tuple(force_slot_ids)):
            raise ValueError("forced slot IDs must be unique")
        if mode is RegenerationMode.FORCE_SLOT and not forced:
            raise ValueError("FORCE_SLOT requires at least one exact slot ID")
        if mode is not RegenerationMode.FORCE_SLOT and forced:
            raise ValueError("forced slot IDs are valid only in FORCE_SLOT mode")
        for slot_id in forced:
            try:
                slot = package.slot(slot_id)
            except KeyError as error:
                raise ValueError(f"unknown forced slot ID: {slot_id}") from error
            if slot.content_type is not ContentType.NARRATIVE:
                raise ValueError(f"forced slot is not narrative: {slot_id}")
        return forced

    @staticmethod
    def _validate_base_compatibility(
        base: GenerationCheckpoint,
        package: TemplatePackage,
    ) -> None:
        if base.job_status is GenerationJobStatus.RUNNING:
            raise BaseGenerationConfigurationMismatch(
                "BASE_GENERATION_CONFIGURATION_MISMATCH: base generation is still running"
            )
        expected = (
            package.manifest.identity.template_id,
            package.manifest.identity.template_version,
            package.manifest.package_hash,
        )
        actual = (
            base.fingerprint.template_id,
            base.fingerprint.template_version,
            base.fingerprint.template_hash,
        )
        if actual != expected:
            raise BaseGenerationConfigurationMismatch(
                "BASE_GENERATION_CONFIGURATION_MISMATCH: template package changed"
            )

    @staticmethod
    def _validate_resume_slots(
        checkpoint: GenerationCheckpoint,
        package: TemplatePackage,
        current_fingerprints: Mapping[str, str],
    ) -> None:
        slot_ids = {slot.slot_id for slot in package.slot_contracts}
        if set(checkpoint.slots) != slot_ids:
            raise ResumeConfigurationMismatch(
                "RESUME_CONFIGURATION_MISMATCH: compiled slot set changed"
            )
        for slot_id, state in checkpoint.slots.items():
            if (
                state.slot_generation_fingerprint is not None
                and state.slot_generation_fingerprint != current_fingerprints[slot_id]
            ):
                raise ResumeConfigurationMismatch(
                    "RESUME_CONFIGURATION_MISMATCH: slot generation identity changed"
                )

    @staticmethod
    def _initial_revision_slots(
        *,
        package: TemplatePackage,
        base: GenerationCheckpoint | None,
        current_fingerprints: Mapping[str, str],
        regeneration_mode: RegenerationMode,
        forced_slot_ids: frozenset[str],
    ) -> dict[str, SlotCheckpoint]:
        states: dict[str, SlotCheckpoint] = {}
        for slot in package.slot_contracts:
            previous = base.slots.get(slot.slot_id) if base is not None else None
            forced = (
                slot.content_type is ContentType.NARRATIVE
                and (
                    regeneration_mode is RegenerationMode.FORCE_ALL
                    or slot.slot_id in forced_slot_ids
                )
            )
            fingerprint = current_fingerprints[slot.slot_id]
            disposition = classify_slot_fingerprint(
                previous_status=(previous.status.value if previous is not None else None),
                previous_fingerprint=(
                    previous.slot_generation_fingerprint if previous is not None else None
                ),
                current_fingerprint=fingerprint,
                forced=forced,
            )
            if disposition is SlotFingerprintStatus.CLEAN_REUSABLE:
                assert previous is not None and previous.accepted_value is not None
                states[slot.slot_id] = SlotCheckpoint(
                    slot_id=slot.slot_id,
                    status=SlotCheckpointStatus.VALIDATED,
                    origin=SlotValueOrigin.REUSED_VALIDATED,
                    slot_generation_fingerprint=fingerprint,
                    fingerprint_status=SlotFingerprintStatus.CLEAN_REUSABLE,
                    accepted_value=previous.accepted_value,
                    omission_action=previous.omission_action,
                    word_count=previous.word_count,
                    paragraph_count=previous.paragraph_count,
                    initial_validation=previous.initial_validation,
                    initial_validation_codes=previous.initial_validation_codes,
                    final_validation="PASS",
                    severity_policy_id=previous.severity_policy_id,
                    severity_policy_version=previous.severity_policy_version,
                    severity_disposition=previous.severity_disposition,
                    review_findings=previous.review_findings,
                    hard_fail_findings=(),
                    unmapped_findings=(),
                    historical_model_call_count=(
                        previous.historical_model_call_count
                        + previous.model_call_count
                    ),
                    historical_provider_attempt_count=(
                        previous.historical_provider_attempt_count
                        + previous.provider_attempt_count
                    ),
                    provider_diagnostics=previous.provider_diagnostics,
                )
            else:
                states[slot.slot_id] = SlotCheckpoint(
                    slot_id=slot.slot_id,
                    status=SlotCheckpointStatus.PENDING,
                    slot_generation_fingerprint=fingerprint,
                    fingerprint_status=SlotFingerprintStatus.DIRTY,
                )
        return states

    @staticmethod
    def _checkpoint_slot(
        previous: SlotCheckpoint,
        generated: Mapping[str, Any],
        *,
        slot: SlotContract,
        current_fingerprint: str,
    ) -> SlotCheckpoint:
        validated = generated.get("status") == "VALIDATED"
        failure_domain = generated.get("failure_domain")
        review_findings = tuple(generated.get("review_findings") or ())
        hard_fail_findings = tuple(generated.get("hard_fail_findings") or ())
        unmapped_findings = tuple(generated.get("unmapped_findings") or ())
        severity_disposition = generated.get("severity_disposition")
        if validated:
            status = SlotCheckpointStatus.VALIDATED
            accepted_value = generated.get("value")
            failure_codes: tuple[str, ...] = ()
            if slot.content_type is ContentType.NARRATIVE:
                origin = (
                    SlotValueOrigin.REPAIRED
                    if generated.get("repair_used")
                    else SlotValueOrigin.GENERATED
                )
            else:
                origin = SlotValueOrigin.USER_FACT
        else:
            status = (
                SlotCheckpointStatus.FAILED_PROVIDER
                if failure_domain == "PROVIDER_FAILURE"
                else SlotCheckpointStatus.FAILED_CONTENT
            )
            accepted_value = None
            failure_codes = tuple(generated.get("final_failures") or ())
            origin = None
        return SlotCheckpoint(
            slot_id=previous.slot_id,
            status=status,
            origin=origin,
            slot_generation_fingerprint=current_fingerprint,
            fingerprint_status=SlotFingerprintStatus.DIRTY,
            accepted_value=accepted_value,
            omission_action=generated.get("omission_action"),
            failure_codes=failure_codes,
            word_count=int(generated.get("word_count") or 0),
            paragraph_count=int(generated.get("paragraph_count") or 0),
            initial_validation=str(
                generated.get("initial_validation")
                or ("PASS" if validated else "FAIL")
            ),
            initial_validation_codes=tuple(
                generated.get("initial_failures") or ()
            ),
            final_validation="PASS" if validated else "FAIL",
            severity_policy_id=generated.get("severity_policy_id"),
            severity_policy_version=generated.get("severity_policy_version"),
            severity_disposition=(
                str(severity_disposition) if severity_disposition else None
            ),
            review_findings=review_findings,
            hard_fail_findings=hard_fail_findings if not validated else (),
            unmapped_findings=unmapped_findings if not validated else (),
            model_call_count=(
                previous.model_call_count + int(generated.get("model_call_count") or 0)
            ),
            provider_attempt_count=(
                previous.provider_attempt_count
                + int(generated.get("provider_attempt_count") or 0)
            ),
            content_repair_count=(
                previous.content_repair_count
                + int(generated.get("content_repair_count") or 0)
            ),
            historical_model_call_count=previous.historical_model_call_count,
            historical_provider_attempt_count=previous.historical_provider_attempt_count,
            provider_diagnostics=(
                previous.provider_diagnostics
                + _provider_diagnostics_from_generation(generated)
            ),
            block_initial_received=bool(generated.get("block_initial_received", previous.block_initial_received)),
            pending_block_output=generated.get("pending_block_output"),
            block_repair_started=previous.block_repair_started,
            logical_block_id=(
                generated.get("logical_block_id")
                if generated.get("logical_block_id") is not None
                else previous.logical_block_id
            ),
            execution_chunk_id=(
                generated.get("execution_chunk_id")
                if "execution_chunk_id" in generated
                else previous.execution_chunk_id
            ),
        )

    def _handle_duplicate_request(
        self,
        existing_generation_id: str,
        *,
        request_fingerprint: str,
        output_path: Path,
        assembly_facts: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            checkpoint = self.checkpoint_store.load(existing_generation_id)
        except FileNotFoundError:
            return {
                "status": "DUPLICATE_RUNNING",
                "generation_id": existing_generation_id,
                "generation_request_fingerprint": request_fingerprint,
                "duplicate_suppressed": True,
                "provider_calls": 0,
                "provider_attempts": 0,
                "zero_generation_republish": False,
            }
        if checkpoint.generation_request_fingerprint != request_fingerprint:
            raise RuntimeError("generation request claim/checkpoint mismatch")
        package = self.runtime.load_package(
            checkpoint.fingerprint.template_id,
            checkpoint.fingerprint.template_version,
        )
        if checkpoint.job_status is GenerationJobStatus.RUNNING:
            return self._result(
                checkpoint,
                package=package,
                resumed=False,
                status="DUPLICATE_RUNNING",
                published=False,
                counter_override_zero=True,
                extra={"duplicate_suppressed": True},
            )
        if checkpoint.job_status is GenerationJobStatus.COMPLETED:
            if "PARTIAL_BLOCK_CANARY" in checkpoint.safety_outcome.get("review_reasons", []):
                return self._result(checkpoint, package=package, resumed=False,
                    status=checkpoint.safety_outcome["status"], published=False,
                    counter_override_zero=True,
                    extra={**checkpoint.safety_outcome, "duplicate_suppressed": True})
            published = self._publish(checkpoint, package, output_path, assembly_facts=assembly_facts)
            return self._result(
                checkpoint,
                package=package,
                resumed=False,
                status=("PUBLISH_FAILED" if published.get("status") == "PUBLISH_FAILED" else checkpoint.safety_outcome.get("status", "REVIEW_REQUIRED")),
                published=published.get("status") != "PUBLISH_FAILED",
                counter_override_zero=True,
                report_as_reused=True,
                extra={
                    **published,
                    "duplicate_suppressed": True,
                    "duplicate_of_generation_id": checkpoint.generation_id,
                    **{k: v for k, v in checkpoint.safety_outcome.items() if k != "status"},
                },
            )
        return self._result(
            checkpoint,
            package=package,
            resumed=False,
            status="DUPLICATE_FAILED",
            published=False,
            counter_override_zero=True,
            extra={
                "duplicate_suppressed": True,
                "message": "resume the existing failed generation explicitly",
                **{k: v for k, v in checkpoint.safety_outcome.items() if k != "status"},
            },
        )

    def _publish(
        self,
        checkpoint: GenerationCheckpoint,
        package: TemplatePackage,
        output_path: Path,
        *,
        allow_incomplete_review: bool = False,
        assembly_facts: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        required_ids = {
            slot.slot_id for slot in package.slot_contracts if slot.required
        }
        if not allow_incomplete_review and any(
            checkpoint.slots[slot_id].status is not SlotCheckpointStatus.VALIDATED
            for slot_id in required_ids
        ):
            return {
                "status": "PUBLISH_FAILED",
                "failure_domain": "PUBLISH_FAILURE",
                "failure_code": "BINDING_FAILURE",
                "message": "required slot content is unresolved",
            }
        values = {
            slot_id: state.accepted_value
            for slot_id, state in checkpoint.slots.items()
            if state.status is SlotCheckpointStatus.VALIDATED
            and state.accepted_value is not None
        }
        validated_only = dict(values)
        marked_failed: list[str] = []
        marked_missing: list[str] = []
        if allow_incomplete_review:
            if not validated_only:
                return {
                    "status": "PUBLISH_FAILED",
                    "failure_domain": "PUBLISH_FAILURE",
                    "failure_code": "NO_VALIDATED_CONTENT",
                    "message": "no validated destinations available for review publish",
                }
            failed_marker = package.requirements.generation_failed_marker
            missing_marker = package.requirements.needs_input_marker
            for slot_id, state in checkpoint.slots.items():
                if state.status in {
                    SlotCheckpointStatus.FAILED_CONTENT,
                    SlotCheckpointStatus.FAILED_PROVIDER,
                }:
                    values[slot_id] = failed_marker.format(destination=slot_id)
                    marked_failed.append(slot_id)
                elif (
                    state.status is SlotCheckpointStatus.PENDING
                    and slot_id not in values
                ):
                    values[slot_id] = missing_marker.format(destination=slot_id)
                    marked_missing.append(slot_id)
            marked_failed = sorted(marked_failed)
            marked_missing = sorted(marked_missing)
        try:
            try:
                assembly_kwargs = ({'assembly_facts': assembly_facts}
                    if any(b.operation in {'REPEAT_TABLE_ROW_V1', 'REPEAT_SECTION_GROUP_V1', 'STRUCTURED_TABLE_V1'} for b in package.bindings) else {})
                published = dict(self.publisher.publish(
                    template_id=checkpoint.fingerprint.template_id,
                    version=checkpoint.fingerprint.template_version,
                    validated_content=values,
                    output_path=output_path,
                    enforce_narrative_contracts=not allow_incomplete_review,
                    sparse_slot_ids=checkpoint.sparse_slot_ids,
                    **assembly_kwargs,
                ))
            except TypeError:
                if assembly_kwargs:
                    raise
                # Test doubles may not accept the review contract flag.
                published = dict(self.publisher.publish(
                    template_id=checkpoint.fingerprint.template_id,
                    version=checkpoint.fingerprint.template_version,
                    validated_content=values,
                    output_path=output_path,
                ))
        except ValueError as error:
            return {
                "status": "PUBLISH_FAILED",
                "failure_domain": "PUBLISH_FAILURE",
                "failure_code": getattr(error, 'code', 'BINDING_FAILURE'),
                "message": str(error),
                "structural_diagnostics": getattr(error, 'details', None),
            }
        except (RuntimeError, OSError) as error:
            return {
                "status": "PUBLISH_FAILED",
                "failure_domain": "PUBLISH_FAILURE",
                "failure_code": "DOCX_INTEGRITY_FAILURE",
                "message": str(error),
            }
        if allow_incomplete_review:
            published["status"] = "REVIEW_REQUIRED"
            published["review_publish"] = True
            published["validated_slot_ids"] = sorted(validated_only)
            published["marked_failed_slot_ids"] = marked_failed
            published["marked_missing_slot_ids"] = marked_missing
            published["delivery_ready"] = False
        output = published.get("output_path")
        if output and Path(str(output)).is_file():
            from .artifact_history import ArtifactHistoryStore

            artifact = ArtifactHistoryStore.for_document(output).capture(
                output,
                generation_id=checkpoint.generation_id,
                template_id=checkpoint.fingerprint.template_id,
                template_version=checkpoint.fingerprint.template_version,
            )
            published["artifact_version"] = artifact.as_dict()
        return published

    def _result(
        self,
        checkpoint: GenerationCheckpoint,
        *,
        package: TemplatePackage,
        resumed: bool,
        status: str,
        published: bool,
        extra: Mapping[str, Any],
        counter_override_zero: bool = False,
        report_as_reused: bool = False,
    ) -> dict[str, Any]:
        states = tuple(checkpoint.slots.values())
        review_slot_ids = [
            item.slot_id
            for item in states
            if item.severity_disposition == "REVIEW" and item.review_findings
        ]
        hard_fail_slot_ids = [
            item.slot_id
            for item in states
            if item.severity_disposition == "HARD_FAIL"
            or item.status
            in {
                SlotCheckpointStatus.FAILED_CONTENT,
                SlotCheckpointStatus.FAILED_PROVIDER,
            }
        ]
        if hard_fail_slot_ids:
            aggregate_disposition = "HARD_FAIL"
        elif review_slot_ids:
            aggregate_disposition = "REVIEW"
        else:
            aggregate_disposition = "PASS"
        review_findings_by_slot = {
            slot_id: list(checkpoint.slots[slot_id].review_findings)
            for slot_id in review_slot_ids
        }
        if not counter_override_zero and checkpoint.job_status is not GenerationJobStatus.RUNNING:
            safety_keys = {"document_state", "delivery_ready", "capacity_failures", "delivery_gate",
                           "unresolved_destinations", "review_reasons", "failure_code", "failure_domain",
                           "missing_by_slot", "failed_slot_ids", "missing_slot_ids"}
            outcome = {k: v for k, v in extra.items() if k in safety_keys}
            outcome["status"] = status
            outcome.setdefault("delivery_ready", False)
            outcome.setdefault("document_state", "REVIEW_REQUIRED" if status != "SUCCESS" else "GENERATION_COMPLETE")
            outcome["severity_disposition"] = aggregate_disposition
            outcome["review_slot_ids"] = review_slot_ids
            outcome["hard_fail_slot_ids"] = hard_fail_slot_ids
            if review_findings_by_slot:
                outcome["review_findings_by_slot"] = review_findings_by_slot
                reasons = list(outcome.get("review_reasons") or [])
                if "SEVERITY_REVIEW" not in reasons:
                    reasons.append("SEVERITY_REVIEW")
                outcome["review_reasons"] = reasons
            checkpoint = checkpoint.model_copy(update={"safety_outcome": outcome})
            self.checkpoint_store.save_atomic(checkpoint)
            states = tuple(checkpoint.slots.values())
        model_calls = sum(item.model_call_count for item in states)
        provider_attempts = sum(item.provider_attempt_count for item in states)
        if counter_override_zero:
            model_calls = 0
            provider_attempts = 0
        completed = [
            item.slot_id
            for item in states
            if item.status is SlotCheckpointStatus.VALIDATED
        ]
        reused = [
            item.slot_id
            for item in states
            if (
                item.status is SlotCheckpointStatus.VALIDATED
                and (
                    report_as_reused
                    or item.origin is SlotValueOrigin.REUSED_VALIDATED
                )
            )
        ]
        dirty = [
            item.slot_id
            for item in states
            if (
                not report_as_reused
                and item.fingerprint_status is SlotFingerprintStatus.DIRTY
            )
        ]
        generated = [
            item.slot_id
            for item in states
            if (
                not report_as_reused
                and item.origin in {SlotValueOrigin.GENERATED, SlotValueOrigin.REPAIRED}
            )
        ]
        repaired = [
            item.slot_id
            for item in states
            if not report_as_reused and item.origin is SlotValueOrigin.REPAIRED
        ]
        slot_reports = []
        for item in states:
            report = item.model_dump(mode="json")
            if report_as_reused and item.status is SlotCheckpointStatus.VALIDATED:
                report["origin"] = SlotValueOrigin.REUSED_VALIDATED.value
                report["fingerprint_status"] = (
                    SlotFingerprintStatus.CLEAN_REUSABLE.value
                )
            report.update({
                "provider_calls_this_revision": (
                    0 if counter_override_zero else item.model_call_count
                ),
                "provider_attempts_this_revision": (
                    0 if counter_override_zero else item.provider_attempt_count
                ),
            })
            slot_reports.append(report)
        result: dict[str, Any] = dict(extra)
        if "three_gate_certification" not in result and result.get("input_validation") == "PASS":
            content_failed = any(
                state.status is SlotCheckpointStatus.FAILED_CONTENT for state in states
            )
            provider_failed = any(
                state.status is SlotCheckpointStatus.FAILED_PROVIDER for state in states
            )
            gate_3_status = (
                "FAIL" if content_failed else "INTERRUPTED" if provider_failed else "PASS"
            )
            result["three_gate_certification"] = {
                "certification_policy_version": "three_gate_certification_v1",
                "gate_1": {"gate": "PACKAGE_SCHEMA_SATISFIABILITY", "status": "PASS"},
                "gate_2": {"gate": "INPUT_FACT_COMPLETENESS", "status": "PASS"},
                "gate_3": {"gate": "GENERATION_GROUNDING", "status": gate_3_status},
                "highest_priority_unresolved_gate": (
                    "GENERATION_GROUNDING" if gate_3_status != "PASS" else None
                ),
                "mixed_gate_findings_allowed": False,
            }
        result.update({
            "status": status,
            "template_id": checkpoint.fingerprint.template_id,
            "template_version": checkpoint.fingerprint.template_version,
            "template_hash": checkpoint.fingerprint.template_hash,
            "provider": checkpoint.fingerprint.provider,
            "model": checkpoint.fingerprint.model,
            "generation_id": checkpoint.generation_id,
            "base_generation_id": checkpoint.base_generation_id,
            "generation_request_fingerprint": checkpoint.generation_request_fingerprint,
            "regeneration_mode": checkpoint.regeneration_mode.value,
            "forced_slot_ids": list(checkpoint.forced_slot_ids),
            "resumed": resumed,
            "job_status": checkpoint.job_status.value,
            "total_slots": len(package.slot_contracts),
            "scalar_slots": sum(
                slot.content_type is ContentType.SCALAR
                for slot in package.slot_contracts
            ),
            "narrative_slots": sum(
                slot.content_type is ContentType.NARRATIVE
                for slot in package.slot_contracts
            ),
            "reused_slots": reused,
            "dirty_slots": dirty,
            "generated_slots": generated,
            "repaired_slots": repaired,
            "provider_calls": model_calls,
            "provider_attempts": provider_attempts,
            # Compatibility names retained for provider-hardening manifests.
            "model_call_count": model_calls,
            "provider_attempt_count": provider_attempts,
            "provider_retry_count": max(provider_attempts - model_calls, 0),
            "content_repair_count": (
                0
                if counter_override_zero
                else sum(item.content_repair_count for item in states)
            ),
            "zero_generation_republish": published and model_calls == 0,
            "published": published,
            "completed_slots": completed,
            "checkpoint_path": str(
                self.checkpoint_store.path_for(checkpoint.generation_id)
            ),
            "attempt_trace_path": str(
                self.checkpoint_store.attempt_trace_path_for(checkpoint.generation_id)
            ),
            "attempt_trace_event_count": len(
                self.checkpoint_store.load_attempt_events(checkpoint.generation_id)
            ),
            "slot_states": slot_reports,
            "per_slot": slot_reports,
        })
        calls = [call for state in states for call in state.provider_diagnostics]
        def observed_sum(values):
            values = list(values)
            return sum(values) if values and all(v is not None for v in values) else None
        result["provider_usage"] = {
            "input_tokens": observed_sum(c.prompt_token_count for c in calls),
            "output_tokens": observed_sum(c.candidate_token_count for c in calls),
            "thinking_tokens": observed_sum(c.thoughts_token_count for c in calls),
            "cached_tokens": observed_sum(c.provider_metrics.get("cached_token_count") for c in calls),
            "latency_seconds": observed_sum(c.request_duration_seconds for c in calls),
            "scope": "persisted job calls",
        }
        result["execution_strategy"] = self.execution_strategy.value
        result["unconfirmed_repair_attempts"] = [s.slot_id for s in states
            if s.block_repair_started and s.content_repair_count == 0]
        result["severity_policy_id"] = "universal_severity_policy_v1"
        result["severity_disposition"] = aggregate_disposition
        result["review_slot_ids"] = review_slot_ids
        result["hard_fail_slot_ids"] = hard_fail_slot_ids
        if review_findings_by_slot:
            result["review_findings_by_slot"] = review_findings_by_slot
            reasons = list(result.get("review_reasons") or [])
            if "SEVERITY_REVIEW" not in reasons:
                reasons.append("SEVERITY_REVIEW")
            result["review_reasons"] = reasons

        if self.block_plan is not None:
            result["block_plan_hash"] = self.block_plan.block_plan_hash
            result["block_plan_version"] = self.block_plan.block_plan_version
            result["block_count"] = len(self.block_plan.blocks)
        from pathlib import Path

        from .docx_acceptance import project_current_artifact_acceptance
        from .production_acceptance import evaluate_production_acceptance

        output_path = result.get("output_path")
        document_exists = bool(output_path) and Path(str(output_path)).is_file()
        delivery_gate = result.get("delivery_gate") if isinstance(result.get("delivery_gate"), dict) else {}
        acceptance_report = (
            result.get("docx_acceptance")
            if isinstance(result.get("docx_acceptance"), Mapping)
            else None
        )
        current_artifact_acceptance = project_current_artifact_acceptance(
            output_path,
            acceptance_report=acceptance_report,
            evaluated_for_current_result=acceptance_report is not None,
        ).as_dict()
        document_acceptance_pass = bool(current_artifact_acceptance["accepted"])
        result["current_artifact_acceptance"] = current_artifact_acceptance
        result["document_acceptance_pass"] = document_acceptance_pass

        # Whole-document usability over logical destinations (no provider calls).
        from .document_usability import UsabilityVerdict, assess_document_usability

        slot_texts: dict[str, str] = {}
        slot_fact_paths: dict[str, tuple[str, ...]] = {}
        for slot in package.slot_contracts:
            state = checkpoint.slots.get(slot.slot_id)
            if state is None:
                continue
            text = state.accepted_value
            if text is None:
                continue
            slot_texts[slot.slot_id] = str(text)
            slot_fact_paths[slot.slot_id] = tuple(slot.required_facts)
        usability = assess_document_usability(
            package,
            slot_texts,
            facts={},
            production_mode=getattr(self, "_active_generation_mode", "PRODUCTION")
            != "ARCHITECTURE_CERTIFICATION",
            slot_fact_paths=slot_fact_paths,
        )
        result["document_usability"] = usability.as_dict()
        architecture_run = (
            getattr(self, "_active_generation_mode", "PRODUCTION")
            == "ARCHITECTURE_CERTIFICATION"
            or self.architecture_certification
        )
        if usability.verdict is UsabilityVerdict.HARD_FAIL and not architecture_run:
            result["document_acceptance_pass"] = False
            document_acceptance_pass = False
            reasons = list(result.get("review_reasons") or [])
            reasons.append("DOCUMENT_USABILITY_HARD_FAIL")
            result["review_reasons"] = reasons
            result["document_state"] = "REVIEW_REQUIRED"
            result["delivery_ready"] = False
            hard_extra = list(result.get("hard_fail_findings") or [])
            hard_extra.extend(usability.hard_findings)
            result["hard_fail_findings"] = list(dict.fromkeys(hard_extra))
            # Machine hard block — human approval must not override.
            result["machine_hard_block"] = True
        elif usability.review_findings or (
            usability.verdict is UsabilityVerdict.HARD_FAIL and architecture_run
        ):
            reasons = list(result.get("review_reasons") or [])
            tag = (
                "DOCUMENT_USABILITY_ARCHITECTURE_FINDINGS"
                if architecture_run and usability.verdict is UsabilityVerdict.HARD_FAIL
                else "DOCUMENT_USABILITY_REVIEW"
            )
            if tag not in reasons:
                reasons.append(tag)
            result["review_reasons"] = reasons

        release_path = Path(str(output_path)) if output_path else Path("__missing__.docx")
        from .artifact_history import ArtifactHistoryStore
        from .human_review import HumanReviewStore
        from .release_eligibility import evaluate_release_eligibility

        release = evaluate_release_eligibility(
            registry=self.runtime.registry,
            package=package,
            checkpoint=checkpoint,
            document_path=release_path,
            human_review_store=HumanReviewStore(release_path.resolve().parent),
            artifact_history_store=ArtifactHistoryStore.for_document(release_path),
            acceptance_evaluated_for_current_result=acceptance_report is not None,
        ).as_dict()
        result["release_eligibility"] = release
        result["delivery_ready"] = bool(release["eligible"])
        if release["eligible"]:
            result["document_state"] = "DELIVERY_READY"
        elif result.get("document_state") == "DELIVERY_READY":
            result["document_state"] = "GENERATION_COMPLETE"
        if isinstance(result.get("delivery_gate"), dict):
            result["delivery_gate"]["valid"] = bool(release["eligible"])
            result["delivery_gate"]["errors"] = list(release["reasons"])
            result["delivery_gate"]["release_eligibility"] = release
        acceptance = evaluate_production_acceptance(
            package=package,
            three_gate_certification=result.get("three_gate_certification"),
            slot_states=slot_reports,
            published=bool(published),
            document_path_exists=document_exists,
            document_acceptance_pass=document_acceptance_pass,
            unresolved_destinations=list(
                delivery_gate.get("unresolved_destinations")
                or result.get("unresolved_destinations")
                or ()
            ),
        )
        result["production_acceptance"] = acceptance
        result["READY_FOR_INTERNAL_DEMO"] = acceptance["READY_FOR_INTERNAL_DEMO"]
        result["FULL_E2E_PROVEN"] = acceptance["FULL_E2E_PROVEN"]
        return result


_COMMON_PROVIDER_METRIC_KEYS = {
    "provider",
    "model",
    "visible_output_budget",
    "output_token_budget",
    "provider_execution_budget",
    "prompt_token_count",
    "candidate_token_count",
    "thoughts_token_count",
    "total_token_count",
    "input_tokens",
    "visible_output_tokens",
    "reasoning_or_thinking_tokens",
    "completion_status",
    "finish_reason",
    "raw_finish_reason",
    "done_reason",
    "request_duration_seconds",
    "provider_attempt_count",
    "provider_attempts",
    "provider_failure_category",
    "provider_failure_code",
    "provider_status_code",
}

# Bounded identity / status strings persisted for ledger dedupe (not secrets).
_SAFE_STRING_PROVIDER_METRIC_KEYS = frozenset({"provider_request_id", "stop_reason"})
_SAFE_STRING_PROVIDER_METRIC_MAX_LEN = 256

_SENSITIVE_PROVIDER_METRIC_KEYS = {
    "api_key",
    "apikey",
    "authorization",
    "auth_header",
    "credential",
    "credentials",
    "secret",
    "password",
    "access_token",
    "refresh_token",
    "bearer_token",
    "prompt",
    "system_prompt",
    "user_prompt",
    "raw_http",
    "raw_request",
    "http_request",
    "request_body",
    "response_body",
    "thought_text",
    "reasoning_text",
    "chain_of_thought",
}


def _provider_diagnostics_from_generation(
    generated: Mapping[str, Any],
) -> tuple[ProviderCallDiagnostics, ...]:
    raw_calls = generated.get("metrics")
    if not isinstance(raw_calls, (list, tuple)):
        return ()
    fallback_visible_budget = _optional_nonnegative_int(
        generated.get("visible_output_budget"), positive=True
    )
    diagnostics: list[ProviderCallDiagnostics] = []
    for raw_call in raw_calls:
        if not isinstance(raw_call, Mapping):
            continue
        provider = raw_call.get("provider")
        model = raw_call.get("model")
        completion_status = raw_call.get("completion_status")
        attempts = _optional_nonnegative_int(
            raw_call.get("provider_attempt_count")
            if raw_call.get("provider_attempt_count") is not None
            else raw_call.get("provider_attempts"),
            positive=True,
        )
        if not all((isinstance(provider, str), isinstance(model, str), attempts)):
            continue
        try:
            diagnostic = ProviderCallDiagnostics(
                provider=provider,
                model=model,
                visible_output_budget=(
                    _optional_nonnegative_int(
                        raw_call.get("visible_output_budget"), positive=True
                    )
                    or fallback_visible_budget
                ),
                provider_execution_budget=_optional_nonnegative_int(
                    raw_call.get("provider_execution_budget"), positive=True
                ),
                prompt_token_count=_first_optional_count(
                    raw_call, "prompt_token_count", "input_tokens"
                ),
                candidate_token_count=_first_optional_count(
                    raw_call, "candidate_token_count", "visible_output_tokens"
                ),
                thoughts_token_count=_first_optional_count(
                    raw_call,
                    "thoughts_token_count",
                    "reasoning_or_thinking_tokens",
                ),
                total_token_count=_optional_nonnegative_int(
                    raw_call.get("total_token_count")
                ),
                completion_status=completion_status,
                raw_finish_reason=_optional_string(
                    raw_call.get("raw_finish_reason")
                    if raw_call.get("raw_finish_reason") is not None
                    else raw_call.get("finish_reason")
                ),
                request_duration_seconds=_optional_nonnegative_float(
                    raw_call.get("request_duration_seconds")
                ),
                provider_attempt_count=attempts,
                provider_failure_category=raw_call.get("provider_failure_category"),
                provider_failure_code=_optional_string(
                    raw_call.get("provider_failure_code")
                ),
                provider_status_code=_optional_nonnegative_int(
                    raw_call.get("provider_status_code"), positive=True
                ),
                provider_metrics=_safe_provider_metrics(raw_call),
            )
        except (TypeError, ValueError):
            continue
        diagnostics.append(diagnostic)
    return tuple(diagnostics)


def _safe_provider_metrics(metrics: Mapping[str, Any]) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    for key, value in metrics.items():
        normalized = str(key).casefold().strip()
        if (
            normalized in _COMMON_PROVIDER_METRIC_KEYS
            or normalized in _SENSITIVE_PROVIDER_METRIC_KEYS
        ):
            continue
        if normalized in {"pricing_snapshot", "fx_snapshot"}:
            from .checkpoint import validate_billing_snapshot
            try:
                safe[str(key)] = validate_billing_snapshot(normalized, value)
            except ValueError:
                pass
            continue
        sanitized = _safe_metric_value(value, key=normalized)
        if sanitized is not _UNSAFE_METRIC:
            safe[str(key)] = sanitized
    return safe


_UNSAFE_METRIC = object()


def _safe_metric_value(value: Any, *, key: str | None = None) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else _UNSAFE_METRIC
    if isinstance(value, str):
        if (
            key in _SAFE_STRING_PROVIDER_METRIC_KEYS
            and len(value) <= _SAFE_STRING_PROVIDER_METRIC_MAX_LEN
        ):
            return value
        return _UNSAFE_METRIC
    if isinstance(value, Mapping):
        nested = _safe_provider_metrics(value)
        return nested
    if isinstance(value, (list, tuple)):
        items = [_safe_metric_value(item) for item in value]
        return [item for item in items if item is not _UNSAFE_METRIC]
    return _UNSAFE_METRIC


def _optional_nonnegative_int(value: Any, *, positive: bool = False) -> int | None:
    minimum = 1 if positive else 0
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= minimum else None


def _optional_nonnegative_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    converted = float(value)
    if converted < 0 or converted != converted or abs(converted) == float("inf"):
        return None
    return converted


def _optional_string(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _first_optional_count(metrics: Mapping[str, Any], *keys: str) -> int | None:
    for key in keys:
        value = _optional_nonnegative_int(metrics.get(key))
        if value is not None:
            return value
    return None


__all__ = ["CheckpointedGenerationJob"]
