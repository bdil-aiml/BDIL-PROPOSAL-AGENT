"""Generic proposal human-review workspace (template-agnostic).

Machine generation never releases the final DOCX. Lifecycle:

MACHINE_VALIDATED → HUMAN_REVIEW_REQUIRED → (REVISION_*) → HUMAN_APPROVED → RELEASED

Slot rewrite / fact correction use CheckpointedGenerationJob FORCE_SLOT reuse
so unaffected validated slots are not re-sent to the provider.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import uuid4

from proposal_ai_agent.template_architecture.checkpoint import (
    CheckpointStore,
    SlotCheckpointStatus,
)
from proposal_ai_agent.template_architecture.fingerprints import (
    RegenerationMode,
    SlotValueOrigin,
    canonical_hash,
)
from proposal_ai_agent.template_architecture.generation_block_planner import (
    GenerationBlockPlanStore,
    require_approved_production_plan,
)
from proposal_ai_agent.template_architecture.generation_job import CheckpointedGenerationJob
from proposal_ai_agent.template_architecture.human_review import (
    HumanApprovalStatus,
    HumanReviewStore,
    ReviewFindingDisposition,
    create_human_review,
    machine_acceptance_reference_from_report,
)
from proposal_ai_agent.template_architecture.registry import TemplateRegistry, digest_file
from proposal_ai_agent.template_architecture.runtime import FactSelector, TemplateRuntime
from proposal_ai_agent.template_architecture.models import ContentType
from proposal_ai_agent.template_architecture.style_authoring import style_template_family
from proposal_ai_agent.template_architecture.validated_generation import (
    ValidatedTemplateGenerationService,
)

from ..provider_accounting import diagnostic_usage, summarize_diagnostics
from ..contracts import ProposalJobStatus
from ..paths import APPLICATION_JOBS_ROOT, REGISTRY_ROOT, RUNTIME_PLANS_ROOT
from ..review_policy import (
    REVIEW_LIFECYCLE_V1,
    application_style_rag_enabled,
    final_download_allowed,
)
from .exceptions import raise_app_error
from .job_service import JobService, _read_json, _validate_job_id, _write_json
from .provider_factory import create_application_provider
from .template_service import TemplateService
from .usage_service import harvest_job_usage, owned_billable_request_ids

logger = logging.getLogger(__name__)

_TERMINAL_RELEASE = frozenset(
    {
        ProposalJobStatus.RELEASED.value,
        ProposalJobStatus.REJECTED.value,
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _content_hash(text: str | None) -> str:
    payload = (text or "").encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class ProposalHumanReviewService:
    """Template-generic review actions over application job storage."""

    def __init__(
        self,
        *,
        job_service: JobService | None = None,
        template_service: TemplateService | None = None,
        jobs_root: Path | None = None,
        provider_factory: Any | None = None,
    ) -> None:
        self.jobs = job_service or JobService()
        self.templates = template_service or TemplateService()
        self.jobs_root = (jobs_root or APPLICATION_JOBS_ROOT).resolve()
        self.provider_factory = provider_factory or create_application_provider

    def _job_dir(self, job_id: str) -> Path:
        job_id = _validate_job_id(job_id)
        path = (self.jobs_root / job_id).resolve()
        if path.parent != self.jobs_root:
            raise_app_error("JOB_NOT_FOUND", details={"job_id": job_id})
        return path

    def _meta(self, job_id: str) -> dict[str, Any]:
        path = self._job_dir(job_id) / "meta.json"
        if not path.is_file():
            raise_app_error("JOB_NOT_FOUND", details={"job_id": job_id})
        meta = _read_json(path)
        # Persisted QA markers are an authority hold, not a validator failure.
        # Their presence blocks production review even if incomplete/malformed.
        if "qa_classification" in meta or "qa_release_hold" in meta:
            raise_app_error(
                "DOCUMENT_APPROVAL_BLOCKED",
                message="Certification artifacts cannot enter production review or release.",
                details={"job_id": job_id, "qa_release_hold": True},
            )
        return meta

    def _update_meta(self, job_id: str, **updates: Any) -> dict[str, Any]:
        return self.jobs._update_meta(job_id, **updates)  # noqa: SLF001 — shared adapter

    def _review_state_path(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "human_review_state.json"

    def _revision_log_path(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "slot_revision_history.jsonl"

    def _load_review_state(self, job_id: str) -> dict[str, Any]:
        path = self._review_state_path(job_id)
        if path.is_file():
            return _read_json(path)
        return {
            "schema_version": "1",
            "slots": {},
            "document_disposition": None,
            "document_notes": None,
        }

    def _save_review_state(self, job_id: str, state: dict[str, Any]) -> None:
        _write_json(self._review_state_path(job_id), state)

    def _append_revision(self, job_id: str, record: Mapping[str, Any]) -> None:
        path = self._revision_log_path(job_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(dict(record), default=str) + "\n")

    def _checkpoint(self, job_id: str):
        store = CheckpointStore(self._job_dir(job_id) / "checkpoints")
        return store.load(job_id)

    def ensure_review_initialized(self, job_id: str) -> dict[str, Any]:
        """Seed slot review rows after machine validation."""
        meta = self._meta(job_id)
        state = self._load_review_state(job_id)
        try:
            checkpoint = self._checkpoint(job_id)
        except Exception:
            return state
        package = self.templates.load_package(meta["template_id"], meta["template_version"])
        slots = dict(state.get("slots") or {})
        for slot in package.slot_contracts:
            if slot.content_type is not ContentType.NARRATIVE:
                continue
            existing = slots.get(slot.slot_id) or {}
            cp = checkpoint.slots.get(slot.slot_id)
            accepted = cp.accepted_value if cp is not None else None
            slots[slot.slot_id] = {
                "slot_id": slot.slot_id,
                "display_name": slot.display_name,
                "semantic_role": slot.semantic_role,
                "disposition": existing.get("disposition") or "PENDING",
                "revision_number": int(existing.get("revision_number") or 1),
                "content_hash": existing.get("content_hash") or _content_hash(accepted),
                "rewrite_instruction": existing.get("rewrite_instruction"),
                "last_error": existing.get("last_error"),
            }
        state["slots"] = slots
        self._save_review_state(job_id, state)
        return state

    def build_workspace(self, job_id: str, *, reviewer: str) -> dict[str, Any]:
        """Generic review workspace payload for any active template."""
        meta = self._meta(job_id)
        job = self.jobs.get(job_id)
        state = self.ensure_review_initialized(job_id)
        package = self.templates.load_package(job.template_id, job.template_version)
        try:
            checkpoint = self._checkpoint(job_id)
        except Exception as error:
            raise_app_error(
                "REVIEW_UNAVAILABLE",
                details={"job_id": job_id, "reason": str(error)[:200]},
            )

        plan = require_approved_production_plan(
            package, GenerationBlockPlanStore(RUNTIME_PLANS_ROOT)
        )
        block_by_dest: dict[str, str] = {}
        for block in plan.blocks:
            for dest in block.destination_ids:
                block_by_dest[dest] = block.block_id

        usage = self.job_usage_summary(job_id)
        reviewable: list[dict[str, Any]] = []
        for slot in package.slot_contracts:
            if slot.content_type is not ContentType.NARRATIVE:
                continue
            cp = checkpoint.slots.get(slot.slot_id)
            row = (state.get("slots") or {}).get(slot.slot_id) or {}
            diagnostics = []
            style_ids: list[str] = []
            usage_rows = tuple(cp.provider_diagnostics) if cp is not None else ()
            slot_usage = summarize_diagnostics(usage_rows)
            tokens_in = slot_usage["input_tokens"]
            tokens_out = slot_usage["output_tokens"]
            incremental_cost = slot_usage["estimated_total_cost_usd"]
            for diag in usage_rows:
                row_usage = diagnostic_usage(diag)
                diagnostics.append({**row_usage,
                    "cache_read_input_tokens": row_usage["cache_read_tokens"],
                    "cache_creation_input_tokens": row_usage["cache_write_tokens"],
                    "TOTAL_COST_USD": row_usage["estimated_total_cost_usd"],
                    "stop_reason": (diag.provider_metrics or {}).get("stop_reason") or diag.raw_finish_reason})
            reviewable.append(
                {
                    "slot_id": slot.slot_id,
                    "display_name": slot.display_name,
                    "semantic_role": slot.semantic_role,
                    "block_id": block_by_dest.get(slot.slot_id),
                    "generated_text": cp.accepted_value if cp else None,
                    "revision_number": int(row.get("revision_number") or 1),
                    "disposition": row.get("disposition") or "PENDING",
                    "grounding": (
                        "PASS"
                        if cp and not any("GROUNDING" in f for f in (cp.hard_fail_findings or ()))
                        else "UNKNOWN"
                    ),
                    "validation": cp.final_validation if cp else "PENDING",
                    "severity_disposition": cp.severity_disposition if cp else None,
                    "review_findings": list(cp.review_findings) if cp else [],
                    "hard_fail_findings": list(cp.hard_fail_findings) if cp else [],
                    "content_hash": row.get("content_hash")
                    or _content_hash(cp.accepted_value if cp else None),
                    "source_fact_ids": list(slot.required_facts or ()),
                    "style_reference_ids": style_ids,
                    "tokens_in": tokens_in,
                    "tokens_out": tokens_out,
                    "incremental_cost_usd": round(incremental_cost, 6) if incremental_cost is not None else None,
                    "provider_diagnostics": diagnostics,
                    "last_error": row.get("last_error"),
                    "machine_status": cp.status.value if cp else "MISSING",
                }
            )

        return {
            "job_id": job_id,
            "template_id": job.template_id,
            "template_version": job.template_version,
            "status": job.status.value,
            "reviewer": reviewer,
            "authoring_family": style_template_family(job.template_id),
            "document_disposition": state.get("document_disposition"),
            "download_unlocked": final_download_allowed(job.status, meta=meta),
            "usage": usage,
            "slots": reviewable,
            "rag_enabled": bool(meta.get("rag_enabled")),
        }

    def job_usage_summary(self, job_id: str) -> dict[str, Any]:
        """Billable job estimate aligned with the ledger.

        Checkpoint diagnostics may include copied Claude responses from another
        job. After harvest, only responses owned by this job (or local v1
        ordinals without a provider id) contribute to the job UI totals so the
        UI never falsely charges a job that did not own the billable request.
        Historical ledger costs stay unchanged.
        """
        try:
            harvest_job_usage(job_id=job_id, jobs_root=self.jobs_root)
        except Exception:
            logger.debug("usage harvest skipped for %s", job_id, exc_info=True)
        try:
            checkpoint = self._checkpoint(job_id)
        except Exception:
            return summarize_diagnostics(())
        try:
            owned_ids = owned_billable_request_ids(job_id)
        except Exception:
            logger.debug("owned request id lookup skipped for %s", job_id, exc_info=True)
            owned_ids = set()
        billable = []
        seen_responses = set()
        for slot in checkpoint.slots.values():
            for diag in slot.provider_diagnostics:
                metrics = dict(diag.provider_metrics or {})
                request_id = None
                for key in ("provider_request_id", "request_id", "response_id", "id"):
                    raw = metrics.get(key)
                    if isinstance(raw, str) and raw.strip():
                        request_id = raw.strip()
                        break
                if request_id is None or request_id in owned_ids:
                    if request_id is not None:
                        identity = (diag.provider.casefold(), diag.model, request_id)
                        if identity in seen_responses:
                            continue
                        seen_responses.add(identity)
                    billable.append(diag)
        return summarize_diagnostics(billable)

    def approve_slot(
        self, job_id: str, slot_id: str, *, reviewer: str
    ) -> dict[str, Any]:
        state = self.ensure_review_initialized(job_id)
        slots = dict(state.get("slots") or {})
        if slot_id not in slots:
            raise_app_error("SLOT_NOT_REVIEWABLE", details={"slot_id": slot_id})
        row = dict(slots[slot_id])
        row["disposition"] = "APPROVED"
        row["approved_by"] = reviewer
        row["approved_at"] = _utc_now_iso()
        row["last_error"] = None
        slots[slot_id] = row
        state["slots"] = slots
        self._save_review_state(job_id, state)
        self._append_revision(
            job_id,
            {
                "event": "APPROVE_SLOT",
                "slot_id": slot_id,
                "revision_number": row.get("revision_number"),
                "reviewer": reviewer,
                "timestamp": _utc_now_iso(),
                "human_disposition": "APPROVED",
                "content_hash": row.get("content_hash"),
            },
        )
        return row

    def request_rewrite(
        self,
        job_id: str,
        slot_id: str,
        *,
        instruction: str,
        reviewer: str,
    ) -> dict[str, Any]:
        instruction = (instruction or "").strip()
        if not instruction:
            raise_app_error("REWRITE_INSTRUCTION_REQUIRED", details={"slot_id": slot_id})
        meta = self._meta(job_id)
        job_dir = self._job_dir(job_id)
        # RELEASED revisions are immutable — create linked draft before mutation.
        if (meta.get("status") or "").upper() == ProposalJobStatus.RELEASED.value:
            from proposal_ai_agent.template_architecture.registry import digest_file
            from proposal_ai_agent.template_architecture.revision_model import (
                create_linked_draft_revision,
                latest_released_revision,
                preserve_released_docx_before_mutation,
            )

            doc_name = meta.get(
                "document_name",
                f"{meta['template_id']}_{meta['template_version']}.docx",
            )
            doc_path = job_dir / doc_name
            sha = digest_file(doc_path) if doc_path.is_file() else None
            if sha:
                preserve_released_docx_before_mutation(
                    job_dir,
                    document_name=doc_name,
                    document_sha256=sha,
                    meta=meta,
                )
            parent = latest_released_revision(job_dir)
            draft = create_linked_draft_revision(
                job_dir,
                parent_released_revision_id=(parent or {}).get("revision_id"),
                parent_document_sha256=(parent or {}).get("document_sha256") or sha,
                reason=f"REQUEST_REWRITE:{slot_id}",
                reviewer=reviewer,
            )
            self._update_meta(
                job_id,
                status=ProposalJobStatus.HUMAN_REVIEW_REQUIRED.value,
                artifact_available=False,
                active_draft_revision_id=draft["revision_id"],
                parent_released_revision_id=draft.get("parent_revision_id"),
                parent_released_sha256=draft.get("parent_document_sha256"),
            )
            self._append_revision(
                job_id,
                {
                    "event": "POST_RELEASE_DRAFT_REVISION_CREATED",
                    "draft_revision_id": draft["revision_id"],
                    "parent_revision_id": draft.get("parent_revision_id"),
                    "parent_document_sha256": draft.get("parent_document_sha256"),
                    "reason": draft.get("reason"),
                    "reviewer": reviewer,
                    "timestamp": _utc_now_iso(),
                },
            )

        state = self.ensure_review_initialized(job_id)
        slots = dict(state.get("slots") or {})
        if slot_id not in slots:
            raise_app_error("SLOT_NOT_REVIEWABLE", details={"slot_id": slot_id})
        prior_hashes = {
            sid: dict(row).get("content_hash") for sid, row in slots.items()
        }
        row = dict(slots[slot_id])
        row["disposition"] = "REWRITE_REQUESTED"
        row["rewrite_instruction"] = instruction
        row["requested_by"] = reviewer
        row["requested_at"] = _utc_now_iso()
        slots[slot_id] = row
        state["slots"] = slots
        self._save_review_state(job_id, state)
        self._update_meta(
            job_id,
            status=ProposalJobStatus.REVISION_REQUESTED.value,
            artifact_available=False,
        )

        result = self._run_forced_slots(
            job_id,
            force_slot_ids=(slot_id,),
            rewrite_instructions={slot_id: instruction},
            reviewer=reviewer,
        )
        # Refresh hashes after revision; preserve prior accepted text on hard fail.
        state = self.ensure_review_initialized(job_id)
        slots = dict(state.get("slots") or {})
        row = dict(slots.get(slot_id) or {})
        try:
            checkpoint = self._checkpoint(job_id)
            cp = checkpoint.slots.get(slot_id)
        except Exception:
            cp = None
        if result.get("hard_failed"):
            row["disposition"] = "REWRITE_FAILED"
            row["last_error"] = result.get("failure_message") or "REVISION_HARD_FAIL"
            # Keep prior content_hash / text intact (checkpoint restore handled in runner).
        else:
            new_text = cp.accepted_value if cp else None
            row["revision_number"] = int(row.get("revision_number") or 1) + 1
            row["content_hash"] = _content_hash(new_text)
            row["disposition"] = "PENDING"
            row["last_error"] = None
        slots[slot_id] = row
        state["slots"] = slots
        self._save_review_state(job_id, state)
        self._update_meta(
            job_id,
            status=ProposalJobStatus.HUMAN_REVIEW_REQUIRED.value,
            artifact_available=False,
        )
        unaffected_identical = all(
            (slots.get(sid) or {}).get("content_hash") == prior_hashes.get(sid)
            for sid in prior_hashes
            if sid != slot_id
        )
        self._append_revision(
            job_id,
            {
                "event": "REQUEST_REWRITE",
                "slot_id": slot_id,
                "block_id": result.get("block_id"),
                "revision_number": row.get("revision_number"),
                "old_content_hash": prior_hashes.get(slot_id),
                "new_content_hash": row.get("content_hash"),
                "review_instruction": instruction,
                "reviewer": reviewer,
                "timestamp": _utc_now_iso(),
                "provider_calls": result.get("provider_calls"),
                "input_tokens": result.get("input_tokens"),
                "output_tokens": result.get("output_tokens"),
                "cache_tokens": result.get("cache_tokens"),
                "incremental_cost_usd": result.get("incremental_cost_usd"),
                "schema_result": result.get("schema_result"),
                "grounding_result": result.get("grounding_result"),
                "narrative_result": result.get("narrative_result"),
                "human_disposition": row.get("disposition"),
                "unaffected_hashes_identical": unaffected_identical,
                "hard_failed": bool(result.get("hard_failed")),
            },
        )
        return {
            "slot": row,
            "revision": result,
            "unaffected_hashes_identical": unaffected_identical,
        }

    def correct_source_fact(
        self,
        job_id: str,
        *,
        fact_path: str,
        new_value: Any,
        reviewer: str,
        affected_slot_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Correct a structured fact and regenerate only dependency-affected slots."""
        fact_path = (fact_path or "").strip()
        if not fact_path:
            raise_app_error("FACT_PATH_REQUIRED")
        job_dir = self._job_dir(job_id)
        meta = self._meta(job_id)
        if (meta.get("status") or "").upper() == ProposalJobStatus.RELEASED.value:
            from proposal_ai_agent.template_architecture.registry import digest_file
            from proposal_ai_agent.template_architecture.revision_model import (
                create_linked_draft_revision,
                latest_released_revision,
                preserve_released_docx_before_mutation,
            )

            doc_name = meta.get(
                "document_name",
                f"{meta['template_id']}_{meta['template_version']}.docx",
            )
            doc_path = job_dir / doc_name
            sha = digest_file(doc_path) if doc_path.is_file() else None
            if sha:
                preserve_released_docx_before_mutation(
                    job_dir,
                    document_name=doc_name,
                    document_sha256=sha,
                    meta=meta,
                )
            parent = latest_released_revision(job_dir)
            draft = create_linked_draft_revision(
                job_dir,
                parent_released_revision_id=(parent or {}).get("revision_id"),
                parent_document_sha256=(parent or {}).get("document_sha256") or sha,
                reason=f"CORRECT_SOURCE_FACT:{fact_path}",
                reviewer=reviewer,
            )
            self._update_meta(
                job_id,
                status=ProposalJobStatus.HUMAN_REVIEW_REQUIRED.value,
                artifact_available=False,
                active_draft_revision_id=draft["revision_id"],
                parent_released_revision_id=draft.get("parent_revision_id"),
                parent_released_sha256=draft.get("parent_document_sha256"),
            )
            self._append_revision(
                job_id,
                {
                    "event": "POST_RELEASE_DRAFT_REVISION_CREATED",
                    "draft_revision_id": draft["revision_id"],
                    "parent_revision_id": draft.get("parent_revision_id"),
                    "parent_document_sha256": draft.get("parent_document_sha256"),
                    "reason": draft.get("reason"),
                    "reviewer": reviewer,
                    "timestamp": _utc_now_iso(),
                },
            )
        # Stamp corrected fact as USER_SUPPLIED — never allow caller JSON to
        # self-declare a different trusted authority for this write.
        from proposal_ai_agent.template_architecture.evidence_provenance import (
            EvidenceOrigin,
            stamp_facts_provenance,
        )

        facts_path = job_dir / "facts.json"
        facts = _read_json(facts_path) if facts_path.is_file() else {}
        # Continue with existing correction body after optional draft fork.
        return self._correct_source_fact_continue(
            job_id,
            fact_path=fact_path,
            new_value=new_value,
            reviewer=reviewer,
            affected_slot_ids=affected_slot_ids,
            facts=facts,
            stamp_origin=EvidenceOrigin.USER_SUPPLIED,
        )

    def _correct_source_fact_continue(
        self,
        job_id: str,
        *,
        fact_path: str,
        new_value: Any,
        reviewer: str,
        affected_slot_ids: Sequence[str] | None,
        facts: dict[str, Any],
        stamp_origin: Any,
    ) -> dict[str, Any]:
        from proposal_ai_agent.template_architecture.evidence_provenance import (
            stamp_facts_provenance,
        )

        job_dir = self._job_dir(job_id)
        facts_path = job_dir / "facts.json"
        old_facts = _read_json(facts_path) if facts_path.is_file() else dict(facts)
        old_value = _dig(old_facts, fact_path)
        new_facts = _set_path(dict(old_facts), fact_path, new_value)
        stamp_facts_provenance(
            new_facts,
            [fact_path],
            origin=stamp_origin,
            builder_id="application.correct_source_fact",
            overwrite=True,
        )
        audit = {
            "event": "CORRECT_SOURCE_FACT",
            "fact_path": fact_path,
            "old_value": old_value,
            "new_value": new_value,
            "reviewer": reviewer,
            "timestamp": _utc_now_iso(),
            "origin": getattr(stamp_origin, "value", str(stamp_origin)),
        }
        history_path = job_dir / "fact_correction_history.jsonl"
        with history_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(audit, default=str) + "\n")
        _write_json(facts_path, new_facts)

        meta = self._meta(job_id)
        package = self.templates.load_package(meta["template_id"], meta["template_version"])
        if affected_slot_ids is None:
            affected = _slots_depending_on_fact(package, fact_path)
        else:
            affected = tuple(affected_slot_ids)
        if not affected:
            raise_app_error(
                "NO_AFFECTED_DESTINATIONS",
                details={"fact_path": fact_path},
            )
        state = self.ensure_review_initialized(job_id)
        prior_hashes = {
            sid: (state.get("slots") or {}).get(sid, {}).get("content_hash")
            for sid in (state.get("slots") or {})
        }
        self._update_meta(
            job_id,
            status=ProposalJobStatus.REVISING.value,
            artifact_available=False,
        )
        result = self._run_forced_slots(
            job_id,
            force_slot_ids=affected,
            rewrite_instructions={},
            reviewer=reviewer,
        )
        state = self.ensure_review_initialized(job_id)
        slots = dict(state.get("slots") or {})
        checkpoint = self._checkpoint(job_id)
        for slot_id in affected:
            row = dict(slots.get(slot_id) or {"slot_id": slot_id})
            cp = checkpoint.slots.get(slot_id)
            if result.get("hard_failed") and slot_id in (result.get("failed_slots") or ()):
                row["disposition"] = "REWRITE_FAILED"
                row["last_error"] = result.get("failure_message")
            else:
                row["revision_number"] = int(row.get("revision_number") or 1) + 1
                row["content_hash"] = _content_hash(cp.accepted_value if cp else None)
                row["disposition"] = "PENDING"
                row["last_error"] = None
            slots[slot_id] = row
            self._append_revision(
                job_id,
                {
                    "event": "CORRECT_SOURCE_FACT_REVISION",
                    "slot_id": slot_id,
                    "fact_path": fact_path,
                    "old_content_hash": prior_hashes.get(slot_id),
                    "new_content_hash": row.get("content_hash"),
                    "source_fact_ids": [fact_path],
                    "reviewer": reviewer,
                    "timestamp": _utc_now_iso(),
                    "provider_call_reference": result.get("generation_id"),
                    "incremental_cost_usd": result.get("incremental_cost_usd"),
                    "human_disposition": row.get("disposition"),
                },
            )
        state["slots"] = slots
        self._save_review_state(job_id, state)
        self._update_meta(
            job_id,
            status=ProposalJobStatus.HUMAN_REVIEW_REQUIRED.value,
            artifact_available=False,
        )
        return {
            "fact_path": fact_path,
            "old_value": old_value,
            "new_value": new_value,
            "affected_slot_ids": list(affected),
            "revision": result,
        }

    def approve_document(self, job_id: str, *, reviewer: str) -> dict[str, Any]:
        state = self.ensure_review_initialized(job_id)
        slots = state.get("slots") or {}
        unresolved = [
            sid
            for sid, row in slots.items()
            if row.get("disposition") in {"REWRITE_REQUESTED", "REWRITE_FAILED"}
        ]
        pending_required = [
            sid for sid, row in slots.items() if row.get("disposition") == "PENDING"
        ]
        # Auto-approve remaining pending slots on document approve (MVP: same user).
        for sid in pending_required:
            self.approve_slot(job_id, sid, reviewer=reviewer)
        state = self._load_review_state(job_id)
        unresolved = [
            sid
            for sid, row in (state.get("slots") or {}).items()
            if row.get("disposition") not in {"APPROVED"}
        ]
        if unresolved:
            raise_app_error(
                "DOCUMENT_APPROVAL_BLOCKED",
                details={"unresolved_slots": unresolved},
            )
        checkpoint = self._checkpoint(job_id)
        hard = [
            f"{sid}:{finding}"
            for sid, slot in checkpoint.slots.items()
            for finding in (slot.hard_fail_findings or ())
        ]
        if hard:
            raise_app_error(
                "DOCUMENT_APPROVAL_BLOCKED",
                details={"hard_fail_findings": hard},
            )
        meta = self._meta(job_id)
        doc_path = self._job_dir(job_id) / meta.get(
            "document_name", f"{meta['template_id']}_{meta['template_version']}.docx"
        )
        if not doc_path.is_file():
            raise_app_error("ARTIFACT_UNAVAILABLE", details={"job_id": job_id})
        sha = digest_file(doc_path)
        engine = {}
        engine_path = self._job_dir(job_id) / "engine_result.json"
        if engine_path.is_file():
            engine = _read_json(engine_path)
        if engine.get("machine_hard_block") or (
            isinstance(engine.get("document_usability"), dict)
            and engine["document_usability"].get("verdict") == "HARD_FAIL"
        ):
            raise_app_error(
                "DOCUMENT_APPROVAL_BLOCKED",
                message="Machine hard failure cannot be overridden by human approval.",
                details={
                    "machine_hard_block": True,
                    "usability": engine.get("document_usability"),
                },
            )
        acceptance = engine.get("docx_acceptance") or engine.get("current_artifact_acceptance") or {}
        # Never fabricate machine-PASS acceptance when evidence does not exist.
        if not isinstance(acceptance, dict) or not acceptance.get("accepted"):
            raise_app_error(
                "DOCUMENT_APPROVAL_BLOCKED",
                message="Persisted machine acceptance is required before approval.",
                details={
                    "acceptance_present": isinstance(acceptance, dict),
                    "accepted": bool(isinstance(acceptance, dict) and acceptance.get("accepted")),
                    "document_sha256": sha,
                },
            )
        acceptance = dict(acceptance)
        acceptance_sha = acceptance.get("docx_sha256") or acceptance.get("document_sha256")
        if acceptance_sha and str(acceptance_sha).lower() != sha.lower():
            raise_app_error(
                "DOCUMENT_APPROVAL_BLOCKED",
                message="Acceptance hash does not match current artifact revision.",
                details={
                    "acceptance_sha256": acceptance_sha,
                    "document_sha256": sha,
                },
            )
        acceptance.setdefault("docx_sha256", sha)
        acceptance.setdefault("accepted", True)
        acceptance.setdefault("status", "PASS")
        ref = machine_acceptance_reference_from_report(acceptance)
        review_findings = tuple(
            dict.fromkeys(
                finding
                for slot in checkpoint.slots.values()
                for finding in (slot.review_findings or ())
            )
        )
        dispositions = {
            code: ReviewFindingDisposition.ACCEPTED for code in review_findings
        }
        record = create_human_review(
            document_sha256=sha,
            reviewer=reviewer,
            acceptance_result="APPROVED",
            approval_status=HumanApprovalStatus.APPROVED,
            machine_acceptance_reference=ref,
            review_findings=review_findings,
            finding_dispositions=dispositions,
            hard_fail_findings=(),
            notes="application document approval",
        )
        HumanReviewStore(doc_path.parent).append(record)
        state["document_disposition"] = "APPROVED"
        state["document_approved_by"] = reviewer
        state["document_approved_at"] = _utc_now_iso()
        state["approval_record_id"] = record.record_id
        self._save_review_state(job_id, state)
        approved_at = _utc_now_iso()
        self._update_meta(
            job_id,
            status=ProposalJobStatus.HUMAN_APPROVED.value,
            artifact_available=False,
            human_review_record_id=record.record_id,
            human_approved_at=approved_at,
            review_lifecycle=REVIEW_LIFECYCLE_V1,
        )
        self._append_revision(
            job_id,
            {
                "event": "HUMAN_APPROVED",
                "reviewer": reviewer,
                "timestamp": approved_at,
                "document_sha256": sha,
                "approval_record_id": record.record_id,
                "human_disposition": "APPROVED",
                "status": ProposalJobStatus.HUMAN_APPROVED.value,
            },
        )
        # Separate auditable release transition (MVP may be immediate after approval).
        released_at = _utc_now_iso()
        from proposal_ai_agent.template_architecture.revision_model import (
            record_release_revision,
        )

        release_rev = record_release_revision(
            self._job_dir(job_id),
            document_name=doc_path.name,
            document_sha256=sha,
            approval_record_id=record.record_id,
            released_at=released_at,
        )
        self._update_meta(
            job_id,
            status=ProposalJobStatus.RELEASED.value,
            artifact_available=True,
            released_at=released_at,
            review_lifecycle=REVIEW_LIFECYCLE_V1,
            released_revision_id=release_rev["revision_id"],
            released_document_sha256=sha,
        )
        self._append_revision(
            job_id,
            {
                "event": "RELEASED",
                "reviewer": reviewer,
                "timestamp": released_at,
                "document_sha256": sha,
                "approval_record_id": record.record_id,
                "human_disposition": "RELEASED",
                "status": ProposalJobStatus.RELEASED.value,
                "prior_status": ProposalJobStatus.HUMAN_APPROVED.value,
            },
        )
        return {
            "status": ProposalJobStatus.RELEASED.value,
            "human_approved_status": ProposalJobStatus.HUMAN_APPROVED.value,
            "human_approved_at": approved_at,
            "released_at": released_at,
            "approval_record_id": record.record_id,
            "document_sha256": sha,
        }

    def reject_document(
        self, job_id: str, *, reviewer: str, reason: str | None = None
    ) -> dict[str, Any]:
        state = self.ensure_review_initialized(job_id)
        state["document_disposition"] = "REJECTED"
        state["document_rejected_by"] = reviewer
        state["document_rejected_at"] = _utc_now_iso()
        state["document_notes"] = reason
        self._save_review_state(job_id, state)
        self._update_meta(
            job_id,
            status=ProposalJobStatus.REJECTED.value,
            artifact_available=False,
            user_message=reason or "Document rejected during human review.",
        )
        self._append_revision(
            job_id,
            {
                "event": "REJECT_DOCUMENT",
                "reviewer": reviewer,
                "timestamp": _utc_now_iso(),
                "reason": reason,
                "human_disposition": "REJECTED",
            },
        )
        return {"status": ProposalJobStatus.REJECTED.value}

    def _run_forced_slots(
        self,
        job_id: str,
        *,
        force_slot_ids: Sequence[str],
        rewrite_instructions: Mapping[str, str],
        reviewer: str,
    ) -> dict[str, Any]:
        meta = self._meta(job_id)
        job_dir = self._job_dir(job_id)
        facts = _read_json(job_dir / "facts.json")
        template_id = meta["template_id"]
        template_version = meta["template_version"]
        package = self.templates.load_package(template_id, template_version)
        plan = require_approved_production_plan(
            package, GenerationBlockPlanStore(RUNTIME_PLANS_ROOT)
        )

        # Snapshot prior accepted values for hard-fail restore.
        store = CheckpointStore(job_dir / "checkpoints")
        prior = store.load(job_id)
        prior_values = {
            sid: slot.accepted_value
            for sid, slot in prior.slots.items()
            if slot.status is SlotCheckpointStatus.VALIDATED
        }
        prior_diag_counts = {
            sid: len(slot.provider_diagnostics) for sid, slot in prior.slots.items()
        }

        self._update_meta(job_id, status=ProposalJobStatus.REVISING.value)
        registry = TemplateRegistry(REGISTRY_ROOT)
        runtime = TemplateRuntime(registry)
        runtime.fact_selector = FactSelector(
            application_metadata={
                "document_id": f"{template_id}-{canonical_hash(facts)[:12]}",
                "document_number": f"{template_id}-{canonical_hash(facts)[:12]}",
                "version_number": template_version,
                "issue": "1",
                "revision": "0",
                "date": datetime.now(timezone.utc).date().isoformat(),
            }
        )
        enable_rag = application_style_rag_enabled() or bool(meta.get("rag_enabled"))
        style_retriever = None
        if enable_rag:
            from proposal_ai_agent.proposal_generation.style_retriever_factory import (
                build_approved_style_retriever,
            )

            built = build_approved_style_retriever()
            style_retriever = built.retriever
            runtime.style_retriever = style_retriever

        # Attach rewrite instructions onto resolved style bundles for forced slots.
        if rewrite_instructions:
            bundles: dict[str, Any] = {}
            for slot_id, instruction in rewrite_instructions.items():
                slot = package.slot(slot_id)
                from proposal_ai_agent.template_architecture.style_authoring import (
                    resolve_style_authoring_bundle,
                )

                bundle = resolve_style_authoring_bundle(
                    slot=slot,
                    template_id=template_id,
                    style_retriever=style_retriever,
                )
                contract = dict(bundle.style_contract or {})
                contract["reviewer_rewrite_instruction"] = instruction
                prior_text = prior_values.get(slot_id)
                if prior_text:
                    contract["prior_generated_text"] = prior_text
                bundles[slot_id] = bundle.model_copy(update={"style_contract": contract})
            runtime.resolved_style_bundles = bundles

        try:
            from .spend_budget import guard_job_provider
            provider = guard_job_provider(self.provider_factory(), job_dir=job_dir,
                                          job_id=job_id, metadata=meta)
        except Exception as error:
            return {"hard_failed": True,
                    "failure_message": getattr(error, "code", "PROVIDER_CONFIGURATION_UNAVAILABLE"),
                    "provider_calls": 0, "failed_slots": list(force_slot_ids)}
        service = ValidatedTemplateGenerationService(
            runtime, provider, enable_style_rag=bool(enable_rag and style_retriever)
        )
        revision_id = uuid4().hex
        output_path = job_dir / meta["document_name"]
        job = CheckpointedGenerationJob(
            runtime,
            provider,
            checkpoint_store=store,
            generation_service=service,
            execution_strategy="GENERATION_BLOCK",
            block_plan=plan,
        )
        try:
            result = job.run(
                template_id=template_id,
                version=template_version,
                facts=facts,
                output_path=output_path,
                generation_id=revision_id,
                base_generation_id=job_id,
                regeneration_mode=RegenerationMode.FORCE_SLOT,
                force_slot_ids=list(force_slot_ids),
            )
        except Exception as error:
            logger.exception("slot revision failed job=%s", job_id)
            return {
                "hard_failed": True,
                "failure_message": str(error)[:400],
                "provider_calls": 0,
                "generation_id": revision_id,
                "failed_slots": list(force_slot_ids),
            }

        result_dict = dict(result) if isinstance(result, dict) else {}
        _write_json(job_dir / f"engine_result_revision_{revision_id}.json", result_dict)

        # If forced slots hard-failed, restore prior accepted values into the
        # base checkpoint identity used by the application job id.
        hard_failed = False
        failed_slots: list[str] = []
        try:
            revised = store.load(revision_id)
        except Exception:
            revised = None
        if revised is not None:
            restored_slots = dict(prior.slots)
            revision_diagnostics = []
            provider_calls = 0
            input_tokens = output_tokens = cache_tokens = 0
            incremental_cost = 0.0
            for slot_id in force_slot_ids:
                new_slot = revised.slots.get(slot_id)
                if new_slot is None or new_slot.status is not SlotCheckpointStatus.VALIDATED:
                    hard_failed = True
                    failed_slots.append(slot_id)
                    continue
                restored_slots[slot_id] = new_slot
                # Count only new diagnostics beyond prior count on this logical slot.
                start = prior_diag_counts.get(slot_id, 0)
                new_diags = list(new_slot.provider_diagnostics)[start:] or list(
                    new_slot.provider_diagnostics
                )
                # On FORCE_SLOT, diagnostics on the new slot are typically only this revision.
                if not new_diags:
                    new_diags = list(new_slot.provider_diagnostics)
                revision_diagnostics.extend(new_diags)
            revision_usage = summarize_diagnostics(revision_diagnostics)
            provider_calls = revision_usage["provider_calls"]
            input_tokens = revision_usage["input_tokens"]
            output_tokens = revision_usage["output_tokens"]
            cache_r, cache_w = revision_usage["cache_read_tokens"], revision_usage["cache_write_tokens"]
            cache_tokens = cache_r + cache_w if cache_r is not None and cache_w is not None else None
            incremental_cost = revision_usage["estimated_total_cost_usd"]
            if not hard_failed:
                # Persist merged checkpoint under the original job_id and keep DOCX.
                merged = prior.model_copy(
                    update={
                        "slots": restored_slots,
                        "job_status": prior.job_status,
                    }
                )
                # Overwrite base checkpoint with merged validated slots.
                target = job_dir / "checkpoints" / f"{job_id}.json"
                target.write_text(
                    json.dumps(merged.model_dump(mode="json"), indent=2),
                    encoding="utf-8",
                )
                # Copy revised DOCX over the job document when published.
                if result_dict.get("published") and output_path.is_file():
                    pass  # job.run already wrote output_path
            else:
                # Leave base checkpoint untouched.
                pass
        else:
            hard_failed = True
            provider_calls = 0
            input_tokens = output_tokens = cache_tokens = None
            incremental_cost = None

        block_id = None
        for block in plan.blocks:
            if any(sid in block.destination_ids for sid in force_slot_ids):
                block_id = block.block_id
                break

        return {
            "hard_failed": hard_failed,
            "failed_slots": failed_slots,
            "failure_message": result_dict.get("failure_message")
            or result_dict.get("message"),
            "provider_calls": provider_calls if not hard_failed else provider_calls,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_tokens": cache_tokens,
            "incremental_cost_usd": round(incremental_cost, 6) if incremental_cost is not None else None,
            "generation_id": revision_id,
            "block_id": block_id,
            "schema_result": "PASS" if not hard_failed else "FAIL",
            "grounding_result": "PASS" if not hard_failed else "FAIL",
            "narrative_result": "PASS" if not hard_failed else "FAIL",
            "reviewer": reviewer,
            "forced_slot_ids": list(force_slot_ids),
            "engine_status": result_dict.get("status"),
        }

    def document_preview(self, job_id: str) -> dict[str, Any]:
        """Outline the published DOCX. Does not regenerate text."""
        from zipfile import ZipFile

        from lxml import etree

        from proposal_ai_agent.template_architecture.revision_model import load_revision_index

        meta = self._meta(job_id)
        name = str(meta.get("document_name") or "")
        path = self._job_dir(job_id) / name
        if not name or not path.is_file():
            raise_app_error("ARTIFACT_UNAVAILABLE", details={"job_id": job_id})
        namespace = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        with ZipFile(path) as package:
            root = etree.fromstring(package.read("word/document.xml"))
        headings = []
        for paragraph in root.xpath(".//w:p", namespaces=namespace):
            style = paragraph.xpath("./w:pPr/w:pStyle/@w:val", namespaces=namespace)
            text = "".join(paragraph.xpath(".//w:t/text()", namespaces=namespace)).strip()
            if style and text and str(style[0]).lower().startswith("heading"):
                headings.append({"style": str(style[0]), "text": text[:240]})
        index = load_revision_index(self._job_dir(job_id))
        return {
            "job_id": job_id,
            "document_name": name,
            "document_sha256": digest_file(path),
            "current_revision_id": index.get("current_revision_id"),
            "headings": headings,
            "source": "published_docx",
        }

    def list_revisions(self, job_id: str) -> dict[str, Any]:
        from proposal_ai_agent.template_architecture.revision_model import load_revision_index

        self._meta(job_id)
        return load_revision_index(self._job_dir(job_id))

    def rollback_released_revision(
        self,
        job_id: str,
        revision_id: str,
        *,
        expected_document_sha256: str,
        reviewer: str,
    ) -> dict[str, Any]:
        """Restore an immutable released snapshot over the working DOCX."""
        import shutil

        from proposal_ai_agent.template_architecture.revision_model import load_revision_index

        meta = self._meta(job_id)
        index = load_revision_index(self._job_dir(job_id))
        match = next(
            (
                item
                for item in index.get("revisions") or []
                if isinstance(item, Mapping) and item.get("revision_id") == revision_id
            ),
            None,
        )
        if not match or match.get("kind") != "RELEASED" or match.get("immutable") is not True:
            raise_app_error("REVISION_NOT_FOUND", details={"revision_id": revision_id})
        job_dir = self._job_dir(job_id)
        snapshot = job_dir / "released_revisions" / revision_id / str(match["document_name"])
        if not snapshot.is_file() or digest_file(snapshot) != match.get("document_sha256"):
            raise_app_error("REVISION_NOT_FOUND", details={"revision_id": revision_id})
        current_name = str(meta.get("document_name") or match["document_name"])
        current = job_dir / current_name
        if not current.is_file() or digest_file(current) != expected_document_sha256:
            raise_app_error(
                "STALE_REVISION",
                details={"revision_id": revision_id, "document_sha256": digest_file(current) if current.is_file() else None},
            )
        if current.resolve() == snapshot.resolve():
            return {
                "revision_id": revision_id,
                "document_sha256": expected_document_sha256,
                "restored": False,
            }
        backup = job_dir / "manual_revisions" / f"before_rollback_{uuid4().hex[:16]}"
        backup.mkdir(parents=True, exist_ok=True)
        shutil.copy2(current, backup / current_name)
        shutil.copy2(snapshot, current)
        restored = digest_file(current)
        self._append_revision(
            job_id,
            {
                "event": "ROLLBACK_RELEASED_REVISION",
                "revision_id": revision_id,
                "previous_document_sha256": expected_document_sha256,
                "document_sha256": restored,
                "reviewer": reviewer,
                "timestamp": _utc_now_iso(),
                "provider_calls": 0,
            },
        )
        return {
            "revision_id": revision_id,
            "previous_document_sha256": expected_document_sha256,
            "document_sha256": restored,
            "provider_calls": 0,
        }

    def apply_manual_slot_text(
        self,
        job_id: str,
        slot_id: str,
        *,
        text: str,
        expected_content_hash: str,
        reviewer: str,
    ) -> dict[str, Any]:
        """Replace one validated slot and republish. Does not call the provider."""
        from proposal_ai_agent.template_architecture.publisher import TemplatePublisher
        from proposal_ai_agent.template_architecture.registry import TemplateRegistry

        text = (text or "").strip()
        if not text or len(text) > 8000:
            raise_app_error("REWRITE_INSTRUCTION_REQUIRED", details={"slot_id": slot_id})
        meta = self._meta(job_id)
        state = self._load_review_state(job_id)
        slots = dict(state.get("slots") or {})
        if slot_id not in slots:
            raise_app_error("SLOT_NOT_REVIEWABLE", details={"slot_id": slot_id})
        checkpoint = self._checkpoint(job_id)
        current = checkpoint.slots.get(slot_id)
        if (
            current is None
            or current.status is not SlotCheckpointStatus.VALIDATED
            or not current.accepted_value
        ):
            raise_app_error("SLOT_NOT_REVIEWABLE", details={"slot_id": slot_id})
        current_hash = _content_hash(current.accepted_value)
        if expected_content_hash != current_hash:
            raise_app_error(
                "STALE_REVISION",
                details={"slot_id": slot_id, "content_hash": current_hash},
            )
        other_hashes = {
            sid: _content_hash(item.accepted_value)
            for sid, item in checkpoint.slots.items()
            if sid != slot_id and item.accepted_value is not None
        }
        job_dir = self._job_dir(job_id)
        doc_name = str(
            meta.get("document_name")
            or f"{meta['template_id']}_{meta['template_version']}.docx"
        )
        document = job_dir / doc_name
        if not document.is_file():
            raise_app_error("ARTIFACT_UNAVAILABLE", details={"job_id": job_id})
        original_bytes = document.read_bytes()
        original_sha = hashlib.sha256(original_bytes).hexdigest()
        revision_id = f"manual_{uuid4().hex[:16]}"
        kept = job_dir / "manual_revisions" / revision_id
        kept.mkdir(parents=True, exist_ok=True)
        (kept / doc_name).write_bytes(original_bytes)
        updated_slot = current.model_copy(
            update={
                "accepted_value": text,
                "word_count": len(text.split()),
                "paragraph_count": text.count("\n") + 1,
                "origin": SlotValueOrigin.REUSED_VALIDATED,
            }
        )
        new_slots = dict(checkpoint.slots)
        new_slots[slot_id] = updated_slot
        updated_checkpoint = checkpoint.model_copy(update={"slots": new_slots})
        values = {
            sid: item.accepted_value
            for sid, item in new_slots.items()
            if item.status is SlotCheckpointStatus.VALIDATED and item.accepted_value is not None
        }
        temp = document.with_suffix(".manual.tmp.docx")
        try:
            TemplatePublisher(TemplateRegistry(REGISTRY_ROOT)).publish(
                template_id=meta["template_id"],
                version=meta["template_version"],
                validated_content=values,
                output_path=temp,
            )
        except Exception as error:
            temp.unlink(missing_ok=True)
            raise_app_error(
                "PUBLISH_FAILURE",
                message=str(error)[:240],
                details={"slot_id": slot_id},
            )
        if not temp.is_file():
            raise_app_error("PUBLISH_FAILURE", details={"slot_id": slot_id})
        try:
            temp.replace(document)
            CheckpointStore(job_dir / "checkpoints").save_atomic(updated_checkpoint)
        except Exception as error:
            document.write_bytes(original_bytes)
            temp.unlink(missing_ok=True)
            raise_app_error(
                "PUBLISH_FAILURE",
                message=str(error)[:240],
                details={"slot_id": slot_id},
            )
        reloaded = self._checkpoint(job_id)
        for sid, digest in other_hashes.items():
            if _content_hash(reloaded.slots[sid].accepted_value) != digest:
                document.write_bytes(original_bytes)
                CheckpointStore(job_dir / "checkpoints").save_atomic(checkpoint)
                raise_app_error("PUBLISH_FAILURE", details={"slot_id": slot_id})
        row = dict(slots[slot_id])
        row["content_hash"] = _content_hash(text)
        row["revision_number"] = int(row.get("revision_number") or 1) + 1
        row["disposition"] = "PENDING"
        slots[slot_id] = row
        state["slots"] = slots
        self._save_review_state(job_id, state)
        new_sha = hashlib.sha256(document.read_bytes()).hexdigest()
        self._append_revision(
            job_id,
            {
                "event": "MANUAL_SLOT_EDIT",
                "slot_id": slot_id,
                "revision_id": revision_id,
                "previous_document_sha256": original_sha,
                "document_sha256": new_sha,
                "previous_content_hash": current_hash,
                "content_hash": row["content_hash"],
                "previous_text": current.accepted_value,
                "new_text": text,
                "reviewer": reviewer,
                "timestamp": _utc_now_iso(),
                "provider_calls": 0,
            },
        )
        return {
            "slot_id": slot_id,
            "revision_id": revision_id,
            "previous_document_sha256": original_sha,
            "document_sha256": new_sha,
            "provider_calls": 0,
            "unaffected_content_hashes": other_hashes,
        }


def _dig(payload: Mapping[str, Any], path: str) -> Any:
    node: Any = payload
    for part in path.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def _set_path(payload: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    parts = path.split(".")
    node: dict[str, Any] = payload
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value
    return payload


def _slots_depending_on_fact(package, fact_path: str) -> tuple[str, ...]:
    affected: list[str] = []
    needle = fact_path.strip()
    for slot in package.slot_contracts:
        if slot.content_type is not ContentType.NARRATIVE:
            continue
        required = tuple(slot.required_facts or ())
        optional = tuple(getattr(slot, "optional_facts", None) or ())
        all_facts = required + optional
        if any(
            needle == item or needle.startswith(f"{item}.") or item.startswith(f"{needle}.")
            for item in all_facts
        ):
            affected.append(slot.slot_id)
    return tuple(affected)


__all__ = [
    "ProposalHumanReviewService",
]
