"""Admin-only deterministic DOCX compiler and immutable package writer.

This module is intentionally not imported by :mod:`runtime`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
from typing import Any, Sequence
from zipfile import BadZipFile, ZipFile

from lxml import etree

from .models import (
    BindingIR, ContentType, GenerationBlockContract, HeaderFooterIR, HeadingIR, LengthContract,
    ParagraphContract, ParagraphRegionIR, RegistrationStatus, ReviewedSlot, SectionIR,
    SemanticIR, SemanticSectionIR, SlotContract, StructuralIR, TableIR,
    CoverageResolutionReference, SelectorResolutionReference, TemplateIdentity, TemplateManifest, TemplatePackage,
    TemplateRequirements, TemplateReview, InputFieldContract,
)
from .registry import (
    ARTIFACT_FILES, ImmutableTemplateError, TemplateRegistry, canonical_json,
    digest_bytes, digest_file, manifest_package_hash,
)


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}


@dataclass(frozen=True)
class CompilationResult:
    identity: TemplateIdentity
    package_directory: Path
    structural_ir: StructuralIR
    slots: tuple[SlotContract, ...]
    bindings: tuple[BindingIR, ...]
    candidate_block_plan: Any | None = None

    def report(self) -> dict[str, Any]:
        payload = {
            "template_id": self.identity.template_id,
            "version": self.identity.template_version,
            "template_hash": self.identity.template_hash,
            "detected_headings": [item.text for item in self.structural_ir.headings],
            "detected_tables": len(self.structural_ir.tables),
            "detected_writable_regions": len(self.structural_ir.writable_regions),
            "compiled_slots": [
                {
                    "slot_id": slot.slot_id,
                    "semantic_role": slot.semantic_role,
                    "required_facts": list(slot.required_facts),
                    "word_targets": slot.length.model_dump(),
                    "paragraph_targets": slot.paragraphs.model_dump(),
                    "binding": slot.binding_id,
                }
                for slot in self.slots
            ],
            "registration_status": self.identity.registration_status.value,
        }
        if self.candidate_block_plan is not None:
            payload["candidate_block_plan_hash"] = self.candidate_block_plan.plan_hash
            payload["candidate_block_plan_status"] = self.candidate_block_plan.approval_status.value
            payload["candidate_generation_blocks"] = len(self.candidate_block_plan.plan.blocks)
        return payload


def _text(node: etree._Element) -> str:
    return "".join(node.xpath(".//w:t/text()", namespaces=NS)).strip()


def _fingerprint(node: etree._Element) -> str:
    return sha256(etree.tostring(node, method="c14n")).hexdigest()


def _style_levels(styles: etree._Element | None) -> dict[str, int]:
    if styles is None:
        return {}
    result: dict[str, int] = {}
    for style in styles.xpath("./w:style[@w:type='paragraph']", namespaces=NS):
        style_id = style.get(f"{{{W}}}styleId")
        levels = style.xpath("./w:pPr/w:outlineLvl/@w:val", namespaces=NS)
        names = style.xpath("./w:name/@w:val", namespaces=NS)
        level: int | None = int(levels[0]) + 1 if levels else None
        if level is None and names:
            import re
            match = re.search(r"heading\s*([1-9])", names[0], re.IGNORECASE)
            level = int(match.group(1)) if match else None
        if style_id and level:
            result[style_id] = level
    return result


def _created_at(package: ZipFile) -> str:
    try:
        core = etree.fromstring(package.read("docProps/core.xml"))
        values = core.xpath("//*[local-name()='created']/text()")
        if values:
            value = str(values[0])
            return value if value.endswith("Z") else value + "Z"
    except (KeyError, etree.XMLSyntaxError):
        pass
    dt = datetime(*package.getinfo("word/document.xml").date_time, tzinfo=timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


class TemplateCompiler:
    """Compile structural and reviewed semantic intelligence exactly once."""

    def analyze(self, source: Path, writable_fingerprints: set[str] | None = None) -> StructuralIR:
        writable_fingerprints = writable_fingerprints or set()
        try:
            with ZipFile(source) as package:
                root = etree.fromstring(package.read("word/document.xml"))
                try:
                    styles = etree.fromstring(package.read("word/styles.xml"))
                except KeyError:
                    styles = None
                header_footer_parts = tuple(
                    name for name in package.namelist()
                    if name.startswith("word/header") or name.startswith("word/footer")
                )
                header_footer_payloads = tuple((name, package.read(name)) for name in header_footer_parts)
        except (BadZipFile, KeyError, etree.XMLSyntaxError) as error:
            raise ValueError("source template is not a valid DOCX package") from error

        levels = _style_levels(styles)
        body = root.xpath("./w:body", namespaces=NS)[0]
        body_nodes = list(body)
        headings: list[HeadingIR] = []
        regions: list[ParagraphRegionIR] = []
        tables: list[TableIR] = []
        heading_stack: list[HeadingIR] = []
        section_index = 0
        section_start = 0
        sections: list[SectionIR] = []

        for body_index, node in enumerate(body_nodes):
            kind = etree.QName(node).localname
            if kind == "p":
                text = _text(node)
                style_values = node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
                style = style_values[0] if style_values else None
                level = levels.get(style or "")
                current_heading = heading_stack[-1] if heading_stack else None
                if level is not None and text:
                    while heading_stack and heading_stack[-1].level >= level:
                        heading_stack.pop()
                    parent = heading_stack[-1] if heading_stack else None
                    heading = HeadingIR(
                        heading_id=f"heading_{len(headings) + 1:03d}", text=text, level=level,
                        parent_heading_id=parent.heading_id if parent else None,
                        body_index=body_index, style=style,
                    )
                    headings.append(heading)
                    heading_stack.append(heading)
                    current_heading = heading
                fingerprint = _fingerprint(node)
                regions.append(ParagraphRegionIR(
                    region_id=f"paragraph_{body_index:04d}", package_part="word/document.xml",
                    body_index=body_index, text=text, style=style, section_index=section_index,
                    fixed=fingerprint not in writable_fingerprints,
                    writable_candidate=fingerprint in writable_fingerprints,
                    preceding_heading_id=current_heading.heading_id if current_heading else None,
                    fingerprint=fingerprint,
                ))
                if node.xpath("./w:pPr/w:sectPr", namespaces=NS):
                    sections.append(SectionIR(
                        section_id=f"section_{section_index + 1:03d}",
                        start_body_index=section_start, end_body_index=body_index,
                    ))
                    section_index += 1
                    section_start = body_index + 1
            elif kind == "tbl":
                matrix = tuple(
                    tuple(_text(cell) for cell in row.xpath("./w:tc", namespaces=NS))
                    for row in node.xpath("./w:tr", namespaces=NS)
                )
                tables.append(TableIR(
                    table_id=f"table_{len(tables) + 1:03d}", package_part="word/document.xml",
                    body_index=body_index, rows=len(matrix),
                    columns=max((len(row) for row in matrix), default=0),
                    cell_text=matrix, fingerprint=_fingerprint(node),
                ))
        if section_start < len(body_nodes):
            sections.append(SectionIR(
                section_id=f"section_{section_index + 1:03d}",
                start_body_index=section_start, end_body_index=len(body_nodes) - 1,
            ))
        headers_footers = tuple(
            HeaderFooterIR(
                package_part=name,
                kind="header" if "/header" in name else "footer",
                text=_text(etree.fromstring(payload)),
                fingerprint=digest_bytes(payload),
            )
            for name, payload in header_footer_payloads
        )
        return StructuralIR(
            headings=tuple(headings), paragraph_regions=tuple(regions), tables=tuple(tables),
            sections=tuple(sections), headers_footers=headers_footers,
        )

    def compile(
        self,
        *,
        source: Path,
        registry_root: Path,
        template_id: str,
        version: str,
        reviewed_slots: Sequence[ReviewedSlot],
        approve: bool,
        assembly_bindings: Sequence[BindingIR] = (),
        package_contract_version: str = "1",
        generation_blocks: Sequence[GenerationBlockContract] = (),
        na_exception_slot_ids: Sequence[str] = (),
        toc_human_update_required: bool = False,
        review_version: str | None = None,
        certification_ledger_hash: str | None = None,
        certified_at: str | None = None,
        reviewer: str | None = None,
        block_plan_root: Path | None = None,
        selector_resolution: SelectorResolutionReference | None = None,
        coverage_resolution: CoverageResolutionReference | None = None,
        input_contract: InputFieldContract | None = None,
    ) -> CompilationResult:
        source = source.resolve()
        if not source.is_file() or source.suffix.lower() != ".docx":
            raise FileNotFoundError(source)
        if len({item.slot_id for item in reviewed_slots}) != len(reviewed_slots):
            raise ValueError("reviewed slot IDs must be unique")
        if any(item.binding.slot_id != item.slot_id for item in reviewed_slots):
            raise ValueError("reviewed slots and bindings disagree")
        template_hash = digest_file(source)
        with ZipFile(source) as package:
            created_at = _created_at(package)
        identity = TemplateIdentity(
            template_id=template_id, template_version=version, template_hash=template_hash,
            registration_status=RegistrationStatus.APPROVED if approve else RegistrationStatus.DRAFT,
            created_at=created_at, source_template_filename=source.name,
            review_version=review_version,
            certification_ledger_hash=certification_ledger_hash,
            certified_at=certified_at,
            reviewer=reviewer,
        )
        writable = {
            str(item.binding.locator.get("paragraph_sha256") or item.binding.locator.get("owning_paragraph_sha256"))
            for item in reviewed_slots
        } - {"None"}
        structural = self.analyze(source, writable)
        semantic = SemanticIR(contract_version=package_contract_version, sections=tuple(
            SemanticSectionIR(
                slot_id=item.slot_id, display_name=item.display_name,
                semantic_role=item.semantic_role, content_type=item.content_type,
                purpose=item.purpose, required_facts=item.required_facts,
                coverage_requirements=item.coverage_requirements,
                coverage_evidence_paths=item.coverage_evidence_paths,
                coverage_provenance=item.coverage_provenance,
                expected_output_type="professional narrative" if item.content_type is ContentType.NARRATIVE else "plain text value",
                depends_on=item.depends_on,
                classification=item.classification,
                selector=item.selector,
                render_shape=item.render_shape,
                review_required=item.review_required,
                delivery_required=item.delivery_required,
                generation_block_id=item.generation_block_id,
                soft_length_guidance=item.soft_length_guidance,
                target_words=item.target_words,
            ) for item in reviewed_slots
        ), generation_blocks=tuple(generation_blocks))
        slots = tuple(SlotContract(
            slot_id=item.slot_id, display_name=item.display_name,
            semantic_role=item.semantic_role, content_type=item.content_type,
            purpose=item.purpose, required_facts=item.required_facts,
            coverage_requirements=item.coverage_requirements,
            length=item.length, paragraphs=item.paragraphs,
            depends_on=item.depends_on, binding_id=item.binding.binding_id,
            required=item.required,
            additional_binding_ids=tuple(
                binding.binding_id for binding in item.additional_bindings
            ),
            capacity_items=item.capacity_items,
            **item.model_dump(include={
                "collection_path", "row_index", "scalar_separator", "omission_policy",
                "allow_na", "authoring_family", "application_value",
                "coverage_evidence_paths",
                "coverage_provenance",
            }),
        ) for item in reviewed_slots)
        bindings: list[BindingIR] = []
        for item in reviewed_slots:
            bindings.append(item.binding)
            bindings.extend(item.additional_bindings)
        for binding in bindings:
            if binding.locator_type != "NAMED_TOKEN":
                continue
            decision = binding.locator.get("table_decision")
            if decision == "UNDECIDED":
                raise ValueError(f"table binding decision missing on {binding.slot_id}")
            if decision == "REPEAT" and binding.operation == "REPLACE_NAMED_TOKEN":
                raise ValueError(
                    "reviewed row prototype required on "
                    f"{binding.slot_id}; repeat markers cannot be compiled as scalar named tokens"
                )
        if any(
            b.operation
            not in {"REPEAT_TABLE_ROW_V1", "REPEAT_SECTION_GROUP_V1", "STRUCTURED_TABLE_V1"}
            for b in assembly_bindings
        ):
            raise ValueError("assembly bindings must be explicit certified assembly contracts")
        if assembly_bindings:
            from .repeat_rows import prepare_repeat_rows
            from .section_groups import prepare_section_group
            from .structured_tables import prepare_structured_table
            with ZipFile(source) as archive:
                for binding in assembly_bindings:
                    root = etree.fromstring(archive.read(binding.package_part))
                    if binding.operation == "REPEAT_TABLE_ROW_V1":
                        prepare_repeat_rows(root, binding)
                    elif binding.operation == "REPEAT_SECTION_GROUP_V1":
                        prepare_section_group(root, binding)
                    else:
                        prepare_structured_table(root, binding)
        bindings.extend(assembly_bindings)
        bindings = tuple(bindings)
        requirements = TemplateRequirements(
            input_contract=input_contract,
            required_slot_ids=tuple(item.slot_id for item in reviewed_slots if item.required),
            optional_slot_ids=tuple(item.slot_id for item in reviewed_slots if not item.required),
            contract_version=package_contract_version,
            review_required_slot_ids=tuple(
                item.slot_id for item in reviewed_slots if item.review_required
            ),
            delivery_required_slot_ids=tuple(
                item.slot_id for item in reviewed_slots if item.delivery_required
            ),
            na_exception_slot_ids=tuple(na_exception_slot_ids),
            toc_human_update_required=toc_human_update_required,
        )
        from .certification_gates import (
            require_coverage_contract_satisfiable,
            require_package_schema_satisfiable,
        )

        require_coverage_contract_satisfiable(
            slots, template_id=template_id, template_version=version,
        )
        if approve:

            require_package_schema_satisfiable(
                slots, template_id=template_id, template_version=version,
                schema_model=input_contract,
            )
        destination = (registry_root.resolve() / template_id / version)
        if destination.exists():
            if approve:
                raise FileExistsError(
                    f"approved package is immutable; register a new version: {template_id}/{version}"
                )
            raise FileExistsError(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = destination.with_name(f".{version}.staging-{template_hash[:12]}")
        if staging.exists():
            raise FileExistsError(f"registration staging directory already exists: {staging}")
        staging.mkdir()
        try:
            shutil.copyfile(source, staging / "template.docx")
            semantic_payload = semantic.model_dump(mode="json")
            requirements_payload = requirements.model_dump(mode="json")
            if input_contract is None:
                requirements_payload.pop("input_contract", None)
            binding_payloads = [item.model_dump(mode="json") for item in bindings]
            if package_contract_version == "1":
                semantic_payload.pop("contract_version", None)
                semantic_payload.pop("generation_blocks", None)
                for section in semantic_payload["sections"]:
                    for name in (
                        "classification", "selector", "render_shape", "review_required",
                        "delivery_required", "generation_block_id", "soft_length_guidance",
                        "target_words",
                    ):
                        section.pop(name, None)
                for name in (
                    "contract_version", "review_required_slot_ids",
                    "delivery_required_slot_ids", "na_exception_slot_ids",
                    "needs_input_marker", "generation_failed_marker",
                    "toc_human_update_required",
                ):
                    requirements_payload.pop(name, None)
                for binding in binding_payloads:
                    binding.pop("expected_render_shape", None)
            payloads = {
                "structural_ir.json": structural.model_dump(mode="json"),
                "semantic_ir.json": semantic_payload,
                "slots.json": [item.model_dump(mode="json") for item in slots],
                "bindings.json": binding_payloads,
                "requirements.json": requirements_payload,
            }
            for filename, payload in payloads.items():
                (staging / filename).write_bytes(canonical_json(payload))
            artifact_hashes = {name: digest_file(staging / name) for name in ARTIFACT_FILES}
            unsigned_manifest = {
                "identity": identity.model_dump(mode="json", exclude_none=True),
                "prompt_contract_version": "1",
                "package_hash_version": "2",
                "artifact_hashes": artifact_hashes,
            }
            if package_contract_version != "1":
                unsigned_manifest["package_contract_version"] = package_contract_version
            if selector_resolution is not None:
                unsigned_manifest["selector_resolution"] = selector_resolution.model_dump(mode="json")
            if coverage_resolution is not None:
                unsigned_manifest["coverage_resolution"] = coverage_resolution.model_dump(mode="json")
            manifest = dict(unsigned_manifest)
            manifest["package_hash"] = manifest_package_hash(unsigned_manifest)
            (staging / "manifest.json").write_bytes(canonical_json(manifest))
            staging.rename(destination)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        from .generation_block_planner import GenerationBlockPlanStore, plan_generation_blocks

        manifest = TemplateManifest.model_validate_json(
            (destination / "manifest.json").read_text(encoding="utf-8")
        )
        package = TemplatePackage(
            manifest=manifest,
            structural_ir=structural,
            semantic_ir=semantic,
            slot_contracts=slots,
            bindings=bindings,
            requirements=requirements,
            package_directory=str(destination),
        )
        candidate = plan_generation_blocks(package)
        if block_plan_root is not None:
            GenerationBlockPlanStore(block_plan_root).write_candidate(candidate)
        return CompilationResult(
            identity, destination, structural, slots, bindings, candidate_block_plan=candidate
        )

    def compile_review(
        self,
        *,
        source: Path,
        registry_root: Path,
        review: TemplateReview,
        approve: bool,
        review_version: str | None = None,
        certification_ledger_hash: str | None = None,
        certified_at: str | None = None,
        reviewer: str | None = None,
        block_plan_root: Path | None = None,
        selector_resolution: SelectorResolutionReference | None = None,
        coverage_resolution: CoverageResolutionReference | None = None,
    ) -> CompilationResult:
        actual_hash = digest_file(source.resolve())
        if actual_hash.lower() != review.source_template_hash.lower():
            raise ValueError("review artifact does not belong to the supplied source template")
        return self.compile(
            source=source,
            registry_root=registry_root,
            template_id=review.template_id,
            version=review.template_version,
            reviewed_slots=review.reviewed_slots,
            assembly_bindings=review.assembly_bindings,
            package_contract_version=review.contract_version,
            generation_blocks=review.generation_blocks,
            toc_human_update_required=review.toc_human_update_required,
            approve=approve,
            review_version=review_version,
            certification_ledger_hash=certification_ledger_hash,
            certified_at=certified_at,
            reviewer=reviewer,
            block_plan_root=block_plan_root,
            selector_resolution=selector_resolution,
            coverage_resolution=coverage_resolution,
            input_contract=review.input_contract,
        )

    def approve(self, registry_root: Path, template_id: str, version: str, *, actor: str = "template compiler") -> TemplateIdentity:
        """Promote one reviewed draft; approved packages can never be rewritten."""
        package_dir = registry_root.resolve() / template_id / version
        manifest_path = package_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        identity = TemplateIdentity.model_validate(manifest["identity"])
        if identity.template_id != template_id or identity.template_version != version:
            raise ValueError("draft identity differs from approval coordinates")
        if identity.registration_status is RegistrationStatus.APPROVED:
            raise FileExistsError("approved package is immutable")
        for filename, expected in manifest["artifact_hashes"].items():
            if filename not in ARTIFACT_FILES or digest_file(package_dir / filename) != expected:
                raise ValueError(f"draft artifact changed before approval: {filename}")
        package = TemplateRegistry(registry_root).load_isolated_draft(template_id, version)
        from .certification_gates import (
            require_coverage_contract_satisfiable,
            require_package_schema_satisfiable,
        )

        require_package_schema_satisfiable(package)
        require_coverage_contract_satisfiable(package)
        self._require_selector_resolution_for_correction(
            registry_root.resolve(), package
        )
        self._require_coverage_resolution_for_correction(
            registry_root.resolve(), package
        )
        approved = identity.model_copy(update={"registration_status": RegistrationStatus.APPROVED})
        unsigned = {
            "identity": approved.model_dump(mode="json", exclude_none=True),
            "prompt_contract_version": manifest["prompt_contract_version"],
            "artifact_hashes": manifest["artifact_hashes"],
        }
        if "package_hash_version" in manifest:
            unsigned["package_hash_version"] = manifest["package_hash_version"]
        if manifest.get("package_contract_version", "1") != "1":
            unsigned["package_contract_version"] = manifest["package_contract_version"]
        if manifest.get("selector_resolution") is not None:
            unsigned["selector_resolution"] = manifest["selector_resolution"]
        if manifest.get("coverage_resolution") is not None:
            unsigned["coverage_resolution"] = manifest["coverage_resolution"]
        final = dict(unsigned)
        final["package_hash"] = manifest_package_hash(unsigned)
        from .package_lifecycle import reserve_approval_lifecycle
        from .checkpoint import _atomic_write_bytes

        # Every artifact/schema/review prerequisite has passed. Reserve the
        # future APPROVED identity before exposing it through the manifest.
        reserve_approval_lifecycle(
            TemplateRegistry(registry_root), package, final["package_hash"], actor=actor,
        )
        _atomic_write_bytes(manifest_path, canonical_json(final), replace=True)
        return approved

    @staticmethod
    def _require_selector_resolution_for_correction(
        registry_root: Path, package: TemplatePackage
    ) -> None:
        """Same-DOCX selector corrections require a hash-anchored decision."""

        current = package.manifest.identity
        prior_candidates: list[TemplatePackage] = []
        registry = TemplateRegistry(registry_root)
        for template_id, version in registry.list():
            if template_id != current.template_id or version == current.template_version:
                continue
            try:
                prior = registry.load(template_id, version)
            except (FileNotFoundError, ValueError, ImmutableTemplateError):
                continue
            if prior.manifest.identity.template_hash == current.template_hash:
                prior_candidates.append(prior)
        if not prior_candidates:
            return
        prior = max(
            prior_candidates,
            key=lambda item: tuple(int(part) for part in item.manifest.identity.template_version.split(".")),
        )
        old = {slot.slot_id: slot.required_facts for slot in prior.slot_contracts}
        new = {slot.slot_id: slot.required_facts for slot in package.slot_contracts}
        if old == new:
            return
        reference = package.manifest.selector_resolution
        if reference is None:
            raise ValueError("selector correction requires a hash-anchored resolution decision")
        if reference.replaces_version != prior.manifest.identity.template_version:
            raise ValueError("selector-resolution decision does not reference the corrected package")
        from .selector_resolution import load_and_verify_decision, resolve_decision_path

        decision_path = resolve_decision_path(registry_root.parent, reference.decision_path)
        if not decision_path.is_file():
            raise ValueError("selector-resolution decision is missing")
        load_and_verify_decision(decision_path, reference.decision_hash)

    @staticmethod
    def _require_coverage_resolution_for_correction(
        registry_root: Path, package: TemplatePackage
    ) -> None:
        """Same-DOCX coverage corrections require a hash-anchored decision."""

        current = package.manifest.identity
        registry = TemplateRegistry(registry_root)
        prior_candidates: list[TemplatePackage] = []
        for template_id, version in registry.list():
            if template_id != current.template_id or version == current.template_version:
                continue
            try:
                prior = registry.load(template_id, version)
            except (FileNotFoundError, ValueError, ImmutableTemplateError):
                continue
            if prior.manifest.identity.template_hash == current.template_hash:
                prior_candidates.append(prior)
        if not prior_candidates:
            return
        prior = max(
            prior_candidates,
            key=lambda item: tuple(
                int(part) for part in item.manifest.identity.template_version.split(".")
            ),
        )
        old = {
            slot.slot_id: (
                slot.coverage_requirements,
                slot.coverage_evidence_paths,
                slot.coverage_provenance,
            )
            for slot in prior.slot_contracts
        }
        new = {
            slot.slot_id: (
                slot.coverage_requirements,
                slot.coverage_evidence_paths,
                slot.coverage_provenance,
            )
            for slot in package.slot_contracts
        }
        if old == new:
            return
        reference = package.manifest.coverage_resolution
        if reference is None:
            raise ValueError("coverage correction requires a hash-anchored resolution decision")
        if reference.replaces_version != prior.manifest.identity.template_version:
            raise ValueError("coverage-resolution decision does not reference the corrected package")
        from .selector_resolution import load_and_verify_decision, resolve_decision_path

        decision_path = resolve_decision_path(registry_root.parent, reference.decision_path)
        if not decision_path.is_file():
            raise ValueError("coverage-resolution decision is missing")
        load_and_verify_decision(decision_path, reference.decision_hash)


__all__ = ["CompilationResult", "TemplateCompiler"]
