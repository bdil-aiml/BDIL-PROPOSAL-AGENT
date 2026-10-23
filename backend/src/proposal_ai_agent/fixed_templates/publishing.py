"""Atomic capability-driven publishing for certified fixed templates."""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
from shutil import copy2
import tempfile
from uuid import UUID

from .binding_contracts import (
    FixedTemplatePublishingResult,
    PublishingFailure,
    PublishingStatus,
    ReplacementOnlyBindingPlan,
    VisualValidationStatus,
)
from .contracts import template_identity_value
from .fixed_binding import FixedTemplateBinding, file_sha256
from .generation_contracts import FixedTemplateGenerationResult
from .resolver import ResolvedTemplate, TemplateResolver
from .slot_mapper import FixedTemplateSlotMapper, NoApprovedFillableSlotsError
from .structural_validation import FixedTemplateStructuralValidator
from .final_completeness import FixedTemplateFinalCompletenessGate


class FixedTemplatePublishingService:
    """Publish only registry-approved replacements to an atomic working copy."""

    def __init__(
        self,
        *,
        output_root: str | Path,
        resolver: TemplateResolver | None = None,
        mapper: FixedTemplateSlotMapper | None = None,
        binder: FixedTemplateBinding | None = None,
        structural_validator: FixedTemplateStructuralValidator | None = None,
        final_completeness_gate: FixedTemplateFinalCompletenessGate | None = None,
    ) -> None:
        self._output_root = Path(output_root).resolve()
        self._resolver = resolver or TemplateResolver()
        self._mapper = mapper or FixedTemplateSlotMapper()
        self._binder = binder or FixedTemplateBinding()
        self._structural_validator = (
            structural_validator or FixedTemplateStructuralValidator()
        )
        self._final_completeness_gate = (
            final_completeness_gate or FixedTemplateFinalCompletenessGate()
        )

    def publish(
        self,
        result: FixedTemplateGenerationResult,
        *,
        output_path: str | Path,
        allow_overwrite: bool = False,
    ) -> FixedTemplatePublishingResult:
        resolved = self._resolver.resolve(result.template_id)
        source_before = file_sha256(resolved.source_path)
        if not resolved.slot_registry.slots:
            return self._report(
                result=result,
                resolved=resolved,
                source_before=source_before,
                source_after=file_sha256(resolved.source_path),
                status=PublishingStatus.NO_APPROVED_FILLABLE_SLOTS,
                output_path=None,
                plan=None,
                failure=None,
            )
        plan: ReplacementOnlyBindingPlan | None = None
        destination: Path | None = None
        working_copy: Path | None = None
        backup: Path | None = None
        structural = None
        output_sha = None
        changed: tuple[str, ...] = ()
        published = False
        stage = "path_validation"
        try:
            destination = self._resolve_output_path(
                output_path, resolved, allow_overwrite=allow_overwrite
            )
            stage = "mapping"
            plan = self._mapper.map(result, resolved)
            stage = "working_copy"
            destination.parent.mkdir(parents=True, exist_ok=True)
            handle = tempfile.NamedTemporaryFile(
                prefix=f"{template_identity_value(result.template_id)}-working-",
                suffix=".docx",
                dir=destination.parent,
                delete=False,
            )
            working_copy = Path(handle.name)
            handle.close()
            copy2(resolved.source_path, working_copy)
            stage = "binding"
            changed = self._binder.apply(plan, resolved, working_copy)
            stage = "structural_validation"
            structural = self._structural_validator.validate(
                resolved.source_path, working_copy, plan, resolved, changed
            )
            if not structural.passed:
                raise ValueError("; ".join(structural.failures))
            source_after_validation = file_sha256(resolved.source_path)
            if source_after_validation != source_before:
                raise ValueError("source master changed before atomic publication")
            output_sha = file_sha256(working_copy)
            stage = "atomic_publish"
            if destination.exists():
                backup_handle = tempfile.NamedTemporaryFile(
                    prefix=f"{template_identity_value(result.template_id)}-output-backup-",
                    suffix=".docx",
                    dir=destination.parent,
                    delete=False,
                )
                backup = Path(backup_handle.name)
                backup_handle.close()
                copy2(destination, backup)
            os.replace(working_copy, destination)
            working_copy = None
            published = True
            stage = "final_completeness"
            self._final_completeness_gate.validate(
                resolved=resolved,
                output_path=destination,
                generation_result=result,
                populated_slot_ids=changed,
            )
            source_after = file_sha256(resolved.source_path)
            if source_after != source_before:
                raise ValueError("source master changed during atomic publication")
            if backup is not None:
                backup.unlink()
                backup = None
            return FixedTemplatePublishingResult(
                request_id=result.request_id,
                plan_id=plan.plan_id,
                template_id=result.template_id,
                template_version=resolved.descriptor.version,
                source_sha256_before=source_before,
                source_sha256_after=source_after,
                output_path=destination,
                output_sha256=output_sha,
                populated_slot_ids=changed,
                populated_value_sha256=tuple(
                    (operation.slot_id, sha256(operation.value.encode("utf-8")).hexdigest())
                    for operation in plan.operations
                ),
                unsupported_unmapped_input=plan.unsupported_unmapped_input,
                unresolved_capacity_warnings=plan.unresolved_capacity_warnings,
                structural_validation=structural,
                visual_validation_status=VisualValidationStatus.NOT_VERIFIED,
                source_immutable=True,
                output_created=True,
                status=PublishingStatus.SUCCESS,
                failures=(),
            )
        except Exception as error:
            if working_copy is not None and working_copy.exists():
                working_copy.unlink()
            if published and destination is not None and destination.exists():
                destination.unlink()
            if published and backup is not None and backup.exists() and destination is not None:
                os.replace(backup, destination)
                backup = None
            if backup is not None and backup.exists():
                backup.unlink()
            source_after = file_sha256(resolved.source_path)
            return self._report(
                result=result,
                resolved=resolved,
                source_before=source_before,
                source_after=source_after,
                status=PublishingStatus.FAILED,
                output_path=destination,
                plan=plan,
                failure=PublishingFailure(stage=stage, reason=str(error)),
                structural=structural,
            )

    def _resolve_output_path(
        self,
        output_path: str | Path,
        resolved: ResolvedTemplate,
        *,
        allow_overwrite: bool,
    ) -> Path:
        requested = Path(output_path)
        destination = (
            requested.resolve()
            if requested.is_absolute()
            else (self._output_root / requested).resolve()
        )
        if not destination.is_relative_to(self._output_root):
            raise ValueError("output path escapes the approved output root")
        if destination == resolved.source_path.resolve():
            raise ValueError("output path cannot equal the source master")
        source = resolved.source_path.resolve()
        protected_roots = tuple(
            ancestor for ancestor in source.parents
            if ancestor.name.casefold() == "template document"
        )
        template_document_root = protected_roots[0] if protected_roots else source.parent
        if destination.is_relative_to(template_document_root):
            raise ValueError("output cannot be created inside Template Document")
        if destination.suffix.lower() != ".docx":
            raise ValueError("output path must end in .docx")
        if destination.exists() and not allow_overwrite:
            raise FileExistsError("output already exists and overwrite is not permitted")
        return destination

    @staticmethod
    def _report(
        *,
        result: FixedTemplateGenerationResult,
        resolved: ResolvedTemplate,
        source_before: str,
        source_after: str,
        status: PublishingStatus,
        output_path: Path | None,
        plan: ReplacementOnlyBindingPlan | None,
        failure: PublishingFailure | None,
        structural=None,
    ) -> FixedTemplatePublishingResult:
        return FixedTemplatePublishingResult(
            request_id=result.request_id,
            plan_id=plan.plan_id if plan else None,
            template_id=result.template_id,
            template_version=resolved.descriptor.version,
            source_sha256_before=source_before,
            source_sha256_after=source_after,
            output_path=output_path,
            output_sha256=None,
            populated_slot_ids=(),
            populated_value_sha256=(),
            unsupported_unmapped_input=result.unsupported_unmapped_input,
            unresolved_capacity_warnings=(
                plan.unresolved_capacity_warnings
                if plan else result.unresolved_capacity_warnings
            ),
            structural_validation=structural,
            visual_validation_status=VisualValidationStatus.NOT_VERIFIED,
            source_immutable=source_before == source_after,
            output_created=False,
            status=status,
            failures=((failure,) if failure else ()),
        )


__all__ = ["FixedTemplatePublishingService"]
