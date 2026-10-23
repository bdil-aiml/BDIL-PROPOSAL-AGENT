"""Filesystem-backed application job orchestration over CheckpointedGenerationJob."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from proposal_ai_agent.template_architecture.checkpoint import (
    CheckpointStore,
    GenerationJobStatus,
    SlotCheckpointStatus,
)
from proposal_ai_agent.template_architecture.fingerprints import canonical_hash
from proposal_ai_agent.template_architecture.generation_block_planner import (
    GenerationBlockPlanStore,
    require_approved_production_plan,
)
from proposal_ai_agent.template_architecture.generation_job import CheckpointedGenerationJob
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.runtime import FactSelector, TemplateRuntime
from proposal_ai_agent.template_architecture.validated_generation import (
    ValidatedTemplateGenerationService,
)

from ..contracts import (
    GenerationProgress,
    JobValidationSummary,
    ProposalCreateRequest,
    ProposalJob,
    ProposalJobStatus,
)
from ..paths import APPLICATION_JOBS_ROOT, REGISTRY_ROOT, RUNTIME_PLANS_ROOT
from .error_mapper import map_engine_status, map_error
from .exceptions import ApplicationException, raise_app_error
from .preflight_service import PreflightService
from .provider_factory import configured_provider_name, create_application_provider
from ..review_policy import (
    REVIEW_LIFECYCLE_V1,
    application_style_rag_enabled,
    final_download_allowed,
)
from .template_service import TemplateService
from ..background_jobs import JobCapacityError, submit_job

logger = logging.getLogger(__name__)

_JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, default=str)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".job-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _validate_job_id(job_id: str) -> str:
    if not _JOB_ID_RE.fullmatch(job_id or ""):
        raise_app_error("JOB_NOT_FOUND", details={"job_id": job_id})
    return job_id


def _validation_summary_from_result(result: dict[str, Any]) -> JobValidationSummary:
    findings_blob = " ".join(
        str(item)
        for item in (
            list(result.get("review_reasons") or [])
            + list(result.get("hard_fail_slot_ids") or [])
            + ([result.get("failure_code")] if result.get("failure_code") else [])
            + ([result.get("failure_message")] if result.get("failure_message") else [])
        )
    ).upper()
    grounding = "PASS"
    elaboration = "PASS"
    if "GROUNDING" in findings_blob or "STATUS_STRENGTHENING" in findings_blob:
        grounding = "FINDINGS"
    if "UNSUPPORTED_ELABORATION" in findings_blob:
        elaboration = "FINDINGS"
    if result.get("status") in {"FAILED", "PUBLISH_FAILED"}:
        machine = "FAIL"
    elif result.get("document_state") == "REVIEW_REQUIRED" or result.get("status") == "REVIEW_REQUIRED":
        machine = "REVIEW"
    elif result.get("published"):
        machine = "PASS"
    else:
        machine = "UNKNOWN"

    unresolved = result.get("unresolved_destinations")
    if unresolved is None and isinstance(result.get("safety_outcome"), dict):
        unresolved = result["safety_outcome"].get("unresolved_destinations")
    unresolved_count = len(unresolved) if isinstance(unresolved, list) else None

    placeholders = None
    audit = result.get("placeholder_audit") or result.get("residual_placeholders")
    if isinstance(audit, dict):
        counts = audit.get("counts") or {}
        try:
            placeholders = int(counts.get("UNKNOWN") or 0) + int(counts.get("CERTIFIED") or 0)
        except (TypeError, ValueError):
            placeholders = None

    human_review = "REQUIRED" if (
        result.get("document_state") == "REVIEW_REQUIRED"
        or result.get("delivery_ready") is False
        or result.get("status") == "REVIEW_REQUIRED"
    ) else "UNKNOWN"
    if result.get("delivery_ready") is True:
        human_review = "APPROVED"

    return JobValidationSummary(
        machine_validation=machine,
        grounding=grounding,
        unsupported_elaboration=elaboration,
        placeholders=placeholders,
        unresolved_destinations=unresolved_count,
        human_review=human_review,
        document_state=(str(result.get("document_state")) if result.get("document_state") else None),
    )


class JobService:
    def __init__(
        self,
        *,
        jobs_root: Path | None = None,
        template_service: TemplateService | None = None,
        preflight_service: PreflightService | None = None,
        provider_factory: Callable[..., Any] | None = None,
        run_inline: bool = False,
        provider_name: str | None = None,
    ) -> None:
        self.jobs_root = (jobs_root or APPLICATION_JOBS_ROOT).resolve()
        self.templates = template_service or TemplateService()
        self.preflight = preflight_service or PreflightService(self.templates)
        self.provider_factory = provider_factory or create_application_provider
        self.run_inline = run_inline
        self.provider_name = configured_provider_name(provider_name=provider_name)
        self.jobs_root.mkdir(parents=True, exist_ok=True)

    def _job_dir(self, job_id: str) -> Path:
        job_id = _validate_job_id(job_id)
        path = (self.jobs_root / job_id).resolve()
        if path.parent != self.jobs_root:
            raise_app_error("JOB_NOT_FOUND", details={"job_id": job_id})
        return path

    def _meta_path(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "meta.json"

    def create(self, request: ProposalCreateRequest, *, job_id: str | None = None) -> ProposalJob:
        from ..contracts import ProposalAnalyzeRequest

        analysis = self.preflight.analyze(
            ProposalAnalyzeRequest(
                template_id=request.template_id,
                template_version=request.template_version,
                project_brief=request.project_brief,
                supplemental_brief=request.supplemental_brief,
                structured_facts=request.structured_facts,
                table_intents=getattr(request, "table_intents", ()) or (),
            )
        )
        if not analysis.can_generate:
            missing_labels = [item.label for item in analysis.missing]
            raise_app_error(
                "INPUT_INCOMPLETE",
                details={
                    "gate_2_status": analysis.gate_2_status,
                    "missing": missing_labels,
                    "missing_detail": [item.model_dump(mode="json") for item in analysis.missing],
                },
            )

        package = self.templates.load_package(
            request.template_id, request.template_version
        )
        plan = require_approved_production_plan(
            package, GenerationBlockPlanStore(RUNTIME_PLANS_ROOT)
        )
        total_blocks = len(plan.blocks)
        total_destinations = sum(len(block.destination_ids) for block in plan.blocks)


        job_id = _validate_job_id(job_id) if job_id else uuid4().hex
        now = _utc_now()
        job_dir = self._job_dir(job_id)
        try:
            # One creator owns this job directory. Never replace prior facts,
            # checkpoints or accepted content when an identifier is reused.
            job_dir.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            raise_app_error("JOB_ALREADY_EXISTS", message="This job already exists.",
                            details={"job_id": job_id})
        (job_dir / "brief.txt").write_text(analysis.combined_brief or request.project_brief or "", encoding="utf-8")
        _write_json(job_dir / "facts.json", analysis.prepared_facts)
        table_intents = tuple(getattr(request, "table_intents", ()) or ())
        if table_intents:
            _write_json(
                job_dir / "table_intents.json",
                [item.model_dump(mode="json") for item in table_intents],
            )
        elif (job_dir / "table_intents.json").exists():
            (job_dir / "table_intents.json").unlink()


        meta = {
            "job_id": job_id,
            "status": ProposalJobStatus.QUEUED.value,
            "template_id": request.template_id,
            "template_version": request.template_version,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
            "provider": self.provider_name,
            "authorize_above_target": request.authorize_above_target,
            "progress": {
                "completed_blocks": 0,
                "total_blocks": total_blocks,
                "completed_destinations": 0,
                "total_destinations": total_destinations,
                "current_block_id": None,
            },
            "artifact_available": False,
            "findings": [],
            "user_message": None,
            "engine_status": None,
            "validation_summary": JobValidationSummary().model_dump(mode="json"),
            "generation_id": job_id,
            "document_name": f"{request.template_id}_{request.template_version}.docx",
            # New jobs cannot unlock final download via legacy COMPLETED.
            "review_lifecycle": REVIEW_LIFECYCLE_V1,
        }
        _write_json(self._meta_path(job_id), meta)
        self._observe_ownership(job_id, meta)

        if self.run_inline:
            self._execute(job_id)
        else:
            try:
                submit_job(self._execute, job_id)
            except JobCapacityError:
                self._update_meta(job_id, status=ProposalJobStatus.FAILED.value,
                                  user_message="Generation capacity is full; retry later.")
                raise_app_error("SERVICE_UNAVAILABLE", message="Generation capacity is full; retry later.")

        return self.get(job_id)

    def _observe_ownership(self, job_id: str, meta: dict[str, Any]) -> None:
        try:
            from .ownership_service import observe_filesystem_meta

            document_name = meta.get("document_name")
            artifact_path = None
            if document_name and meta.get("artifact_available"):
                candidate = self._job_dir(job_id) / str(document_name)
                if candidate.is_file():
                    artifact_path = candidate
            observe_meta = dict(meta)
            observe_meta["_jobs_root"] = str(self.jobs_root)
            observe_filesystem_meta(job_id, observe_meta, artifact_path=artifact_path)
        except Exception:  # noqa: BLE001 — never break generation for ownership
            logger.exception("ownership sync skipped for job %s", job_id)

    def _update_meta(self, job_id: str, **updates: Any) -> dict[str, Any]:
        meta = _read_json(self._meta_path(job_id))
        meta.update(updates)
        meta["updated_at"] = _utc_now().isoformat()
        _write_json(self._meta_path(job_id), meta)
        self._observe_ownership(job_id, meta)
        return meta

    def filesystem_job_exists(self, job_id: str) -> bool:
        try:
            return self._meta_path(job_id).is_file()
        except Exception:
            return False

    def _execute(self, job_id: str) -> None:
        meta = _read_json(self._meta_path(job_id))
        job_dir = self._job_dir(job_id)
        try:
            self._update_meta(job_id, status=ProposalJobStatus.RUNNING.value)
            facts = _read_json(job_dir / "facts.json")
            template_id = meta["template_id"]
            template_version = meta["template_version"]
            package = self.templates.load_package(template_id, template_version)
            plan = require_approved_production_plan(
                package, GenerationBlockPlanStore(RUNTIME_PLANS_ROOT)
            )

            assembly_facts = None
            intents_path = job_dir / "table_intents.json"
            if intents_path.is_file():
                from ..contracts import StructuredTableRequest
                from ..table_form import merge_table_intents_into_facts

                raw_intents = _read_json(intents_path)
                table_intents = tuple(
                    StructuredTableRequest.model_validate(item) for item in raw_intents
                )
                # Derived presentation mapping only — facts.json stays canonical.
                assembly_facts = merge_table_intents_into_facts(
                    prepared_facts=facts,
                    intents=table_intents,
                    package=package,
                )

            registry = TemplateRegistry(REGISTRY_ROOT)
            runtime = TemplateRuntime(registry)
            runtime.fact_selector = FactSelector(
                application_metadata={
                    "document_id": f"{template_id}-{canonical_hash(facts)[:12]}",
                    "document_number": f"{template_id}-{canonical_hash(facts)[:12]}",
                    "version_number": template_version,
                    "issue": "1",
                    "revision": "0",
                    "date": _utc_now().date().isoformat(),
                }
            )
            provider = self.provider_factory()
            from .spend_budget import guard_job_provider
            provider = guard_job_provider(provider, job_dir=job_dir, job_id=job_id, metadata=meta)
            enable_style_rag = application_style_rag_enabled()
            style_retriever = None
            style_rag_diagnostic = None
            if enable_style_rag:
                from proposal_ai_agent.proposal_generation.style_retriever_factory import (
                    build_approved_style_retriever,
                )

                built = build_approved_style_retriever()
                style_retriever = built.retriever
                style_rag_diagnostic = built.diagnostic
                runtime.style_retriever = style_retriever
                if style_retriever is None:
                    logger.warning(
                        "APPLICATION_ENABLE_STYLE_RAG set but retriever unavailable: %s",
                        style_rag_diagnostic,
                    )
            service = ValidatedTemplateGenerationService(
                runtime,
                provider,
                enable_style_rag=bool(enable_style_rag and style_retriever),
            )
            checkpoint_dir = job_dir / "checkpoints"
            (checkpoint_dir / "requests").mkdir(parents=True, exist_ok=True)
            checkpoint_store = CheckpointStore(checkpoint_dir)
            output_path = job_dir / meta["document_name"]
            job = CheckpointedGenerationJob(
                runtime,
                provider,
                checkpoint_store=checkpoint_store,
                generation_service=service,
                execution_strategy="GENERATION_BLOCK",
                block_plan=plan,
            )
            self._update_meta(
                job_id,
                status=ProposalJobStatus.VALIDATING.value,
                rag_enabled=bool(enable_style_rag and style_retriever),
                style_rag_diagnostic=style_rag_diagnostic,
            )
            run_kwargs = {
                "template_id": template_id,
                "version": template_version,
                "facts": facts,
                "output_path": output_path,
                "generation_id": job_id,
                "generation_mode": "PRODUCTION",
            }
            if assembly_facts is not None:
                run_kwargs["assembly_facts"] = assembly_facts
            from .spend_budget import JobSpendAdmissionError
            try:
                result = job.run(**run_kwargs)
            except JobSpendAdmissionError as error:
                # A spend denial is an admission stop, not partial-content policy.
                # Never expose a partial artifact or silently grant extra consent.
                result = {
                    "status": error.code, "published": False,
                    "document_state": "REVIEW_REQUIRED", "delivery_ready": False,
                    "review_reasons": [error.code], "failure_code": error.code,
                    "provider_usage": {"usage_state": "UNKNOWN"},
                }
            result_dict = dict(result) if isinstance(result, dict) else {"result": str(result)}
            _write_json(job_dir / "engine_result.json", result_dict)

            engine_status = str(result_dict.get("status") if isinstance(result, dict) else "UNKNOWN")
            published = bool(result_dict.get("published")) if isinstance(result, dict) else False
            document_state = (
                str(result_dict.get("document_state") or "")
                if isinstance(result, dict)
                else ""
            )
            findings: list[str] = []
            if isinstance(result, dict):
                for key in ("failure_code", "failure_message", "message"):
                    value = result.get(key)
                    if value:
                        findings.append(str(value))
                review_reasons = (
                    result.get("review_reasons") or []
                    if isinstance(result.get("review_reasons"), list)
                    else []
                )
                findings.extend(str(item) for item in review_reasons[:12])

            progress = self._progress_from_checkpoint(
                job_id, plan, default_total_blocks=len(plan.blocks)
            )

            if published and output_path.is_file():
                self._update_meta(job_id, status=ProposalJobStatus.PUBLISHING.value)

            app_status = self._map_result_to_app_status(
                engine_status=engine_status,
                published=published,
                document_state=document_state,
                output_exists=output_path.is_file(),
            )
            # Machine success enters mandatory human review; final download stays locked.
            # Never leave new jobs in COMPLETED (legacy download bypass).
            if app_status is ProposalJobStatus.COMPLETED:
                app_status = ProposalJobStatus.MACHINE_VALIDATED
            if app_status is ProposalJobStatus.REVIEW_REQUIRED:
                app_status = ProposalJobStatus.HUMAN_REVIEW_REQUIRED
            if app_status is ProposalJobStatus.MACHINE_VALIDATED:
                self._update_meta(
                    job_id,
                    status=ProposalJobStatus.MACHINE_VALIDATED.value,
                    artifact_available=False,
                    review_lifecycle=REVIEW_LIFECYCLE_V1,
                )
                app_status = ProposalJobStatus.HUMAN_REVIEW_REQUIRED
            artifact_available = (
                final_download_allowed(
                    app_status, meta={"review_lifecycle": REVIEW_LIFECYCLE_V1}
                )
                and output_path.is_file()
            )

            user_message = None
            if app_status is ProposalJobStatus.FAILED:
                code = map_engine_status(engine_status)
                user_message = map_error(code).message
            elif app_status is ProposalJobStatus.HUMAN_REVIEW_REQUIRED:
                user_message = (
                    "Machine validation complete. Human review is required before "
                    "final DOCX release."
                )

            validation_summary = (
                _validation_summary_from_result(result_dict)
                if isinstance(result, dict)
                else JobValidationSummary()
            )
            if app_status is ProposalJobStatus.HUMAN_REVIEW_REQUIRED:
                validation_summary = validation_summary.model_copy(
                    update={"human_review": "REQUIRED"}
                )

            self._update_meta(
                job_id,
                status=app_status.value,
                engine_status=engine_status,
                artifact_available=artifact_available,
                findings=findings,
                user_message=user_message,
                progress=progress.model_dump(mode="json"),
                validation_summary=validation_summary.model_dump(mode="json"),
            )
            if app_status is ProposalJobStatus.HUMAN_REVIEW_REQUIRED:
                try:
                    from .proposal_human_review_service import ProposalHumanReviewService

                    ProposalHumanReviewService(
                        job_service=self, template_service=self.templates, jobs_root=self.jobs_root
                    ).ensure_review_initialized(job_id)
                except Exception:
                    logger.exception("human review init skipped for job %s", job_id)
        except ApplicationException as error:
            logger.exception("application job %s failed", job_id)
            self._update_meta(
                job_id,
                status=ProposalJobStatus.FAILED.value,
                findings=[error.error.code],
                user_message=error.error.message,
                engine_status=error.error.code,
            )
        except Exception as error:
            logger.exception("application job %s crashed", job_id)
            mapped = map_error(
                map_engine_status(str(error)),
                details={"reason": str(error)[:400]},
            )
            self._update_meta(
                job_id,
                status=ProposalJobStatus.FAILED.value,
                findings=[str(error)[:400]],
                user_message=mapped.message,
                engine_status=type(error).__name__,
            )

    def _map_result_to_app_status(
        self,
        *,
        engine_status: str,
        published: bool,
        document_state: str,
        output_exists: bool,
    ) -> ProposalJobStatus:
        upper = engine_status.upper()
        if upper in {"FAILED", "PUBLISH_FAILED"} or ("FAIL" in upper and "REVIEW" not in upper):
            if upper in {
                "PACKAGE_SCHEMA_UNSATISFIABLE",
                "COVERAGE_CONTRACT_UNSATISFIABLE",
                "DUPLICATE_FAILED",
            }:
                return ProposalJobStatus.FAILED
            if not published and not output_exists:
                return ProposalJobStatus.FAILED
        if upper == "REVIEW_REQUIRED" or document_state.upper() == "REVIEW_REQUIRED":
            return ProposalJobStatus.HUMAN_REVIEW_REQUIRED
        if upper in {"SUCCESS", "GENERATION_COMPLETE"} and published and output_exists:
            if document_state.upper() == "REVIEW_REQUIRED":
                return ProposalJobStatus.HUMAN_REVIEW_REQUIRED
            return ProposalJobStatus.MACHINE_VALIDATED
        if published and output_exists:
            return ProposalJobStatus.HUMAN_REVIEW_REQUIRED
        if output_exists:
            return ProposalJobStatus.HUMAN_REVIEW_REQUIRED
        return ProposalJobStatus.FAILED

    def _progress_from_checkpoint(
        self, job_id: str, plan, *, default_total_blocks: int
    ) -> GenerationProgress:
        checkpoint_path = self._job_dir(job_id) / "checkpoints" / f"{job_id}.json"
        total_blocks = len(plan.blocks)
        total_destinations = sum(len(block.destination_ids) for block in plan.blocks)
        if not checkpoint_path.is_file():
            return GenerationProgress(
                completed_blocks=0,
                total_blocks=total_blocks or default_total_blocks,
                completed_destinations=0,
                total_destinations=total_destinations,
            )
        try:
            store = CheckpointStore(self._job_dir(job_id) / "checkpoints")
            checkpoint = store.load(job_id)
        except Exception:
            return GenerationProgress(
                completed_blocks=0,
                total_blocks=total_blocks,
                completed_destinations=0,
                total_destinations=total_destinations,
            )

        completed_destinations = 0
        completed_blocks = 0
        current_block_id = None
        for block in plan.blocks:
            block_done = True
            block_started = False
            for destination_id in block.destination_ids:
                slot = checkpoint.slots.get(destination_id)
                if slot is None:
                    block_done = False
                    continue
                block_started = True
                if slot.status is SlotCheckpointStatus.VALIDATED:
                    completed_destinations += 1
                else:
                    block_done = False
            if block_done and block.destination_ids:
                completed_blocks += 1
            elif block_started and current_block_id is None:
                current_block_id = block.block_id

        if checkpoint.job_status is GenerationJobStatus.RUNNING and current_block_id is None:
            for block in plan.blocks:
                if any(
                    destination_id not in checkpoint.slots
                    or checkpoint.slots[destination_id].status
                    is not SlotCheckpointStatus.VALIDATED
                    for destination_id in block.destination_ids
                ):
                    current_block_id = block.block_id
                    break

        return GenerationProgress(
            completed_blocks=completed_blocks,
            total_blocks=total_blocks,
            completed_destinations=completed_destinations,
            total_destinations=total_destinations,
            current_block_id=current_block_id,
        )

    def get(self, job_id: str) -> ProposalJob:
        _validate_job_id(job_id)
        meta_path = self._meta_path(job_id)
        if not meta_path.is_file():
            raise_app_error("JOB_NOT_FOUND", details={"job_id": job_id})
        meta = _read_json(meta_path)

        status = ProposalJobStatus(meta["status"])
        progress = GenerationProgress.model_validate(meta.get("progress") or {})
        if status in {
            ProposalJobStatus.QUEUED,
            ProposalJobStatus.RUNNING,
            ProposalJobStatus.VALIDATING,
            ProposalJobStatus.PUBLISHING,
        }:
            try:
                package = self.templates.load_package(
                    meta["template_id"], meta["template_version"]
                )
                plan = require_approved_production_plan(
                    package, GenerationBlockPlanStore(RUNTIME_PLANS_ROOT)
                )
                progress = self._progress_from_checkpoint(
                    job_id, plan, default_total_blocks=progress.total_blocks
                )
                meta["progress"] = progress.model_dump(mode="json")
                _write_json(meta_path, meta)
            except Exception:
                logger.debug("progress refresh skipped for %s", job_id, exc_info=True)

        document_path = self._job_dir(job_id) / meta.get(
            "document_name", f"{meta['template_id']}_{meta['template_version']}.docx"
        )
        # Ensure artifact path cannot escape the job directory.
        if document_path.resolve().parent != self._job_dir(job_id):
            raise_app_error("ARTIFACT_UNAVAILABLE", details={"job_id": job_id})

        status = ProposalJobStatus(meta["status"])
        artifact_available = (
            bool(meta.get("artifact_available"))
            and document_path.is_file()
            and final_download_allowed(status, meta=meta)
        )
        return ProposalJob(
            job_id=meta["job_id"],
            status=status,
            template_id=meta["template_id"],
            template_version=meta["template_version"],
            created_at=datetime.fromisoformat(meta["created_at"]),
            updated_at=datetime.fromisoformat(meta["updated_at"]),
            provider=str(meta.get("provider") or self.provider_name),
            progress=progress,
            artifact_available=artifact_available,
            findings=tuple(meta.get("findings") or ()),
            user_message=meta.get("user_message"),
            engine_status=meta.get("engine_status"),
            validation_summary=JobValidationSummary.model_validate(
                meta.get("validation_summary") or {}
            ),
        )

    def artifact_path(self, job_id: str) -> Path:
        job = self.get(job_id)
        if not job.artifact_available:
            raise_app_error(
                "ARTIFACT_UNAVAILABLE",
                details={"job_id": job_id, "status": job.status.value},
            )
        meta = _read_json(self._meta_path(job_id))
        job_dir = self._job_dir(job_id)
        # Prefer immutable released revision snapshot when present.
        released_rev = meta.get("released_revision_id")
        released_sha = meta.get("released_document_sha256")
        doc_name = meta.get(
            "document_name", f"{job.template_id}_{job.template_version}.docx"
        )
        if released_rev:
            snap = (job_dir / "released_revisions" / str(released_rev) / doc_name).resolve()
            if snap.is_file() and snap.parent.parent.parent == job_dir:
                if released_sha:
                    from proposal_ai_agent.template_architecture.registry import digest_file

                    if digest_file(snap).lower() != str(released_sha).lower():
                        raise_app_error(
                            "ARTIFACT_UNAVAILABLE",
                            message="Released revision hash mismatch.",
                            details={"job_id": job_id, "released_revision_id": released_rev},
                        )
                return snap
        path = (job_dir / doc_name).resolve()
        if path.parent != job_dir:
            raise_app_error("ARTIFACT_UNAVAILABLE", details={"job_id": job_id})
        if not path.is_file():
            raise_app_error(
                "ARTIFACT_UNAVAILABLE",
                details={"job_id": job_id, "status": job.status.value},
            )
        # When a released hash is recorded, working copy must still match it
        # for download (changed hash cannot reuse stale approval).
        if released_sha:
            from proposal_ai_agent.template_architecture.registry import digest_file

            if digest_file(path).lower() != str(released_sha).lower():
                raise_app_error(
                    "ARTIFACT_UNAVAILABLE",
                    message=(
                        "Working artifact hash no longer matches the released "
                        "revision. Download the immutable released revision or "
                        "complete a new approval/release for the draft."
                    ),
                    details={
                        "job_id": job_id,
                        "released_document_sha256": released_sha,
                    },
                )
        return path
