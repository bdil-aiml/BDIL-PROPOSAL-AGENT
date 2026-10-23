"""Binding-driven DOCX publisher for compiled packages.

The publisher consumes only frozen BindingIR and validated values. It never
searches for headings, writable regions, or semantic destinations.
"""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from pathlib import Path
import shutil
from typing import Mapping
from zipfile import ZipFile

from .models import ContentType
from .ooxml_binding import mutate_package_xml, replace_zip_part
from .registry import TemplateRegistry, digest_file


def _package_parts(path: Path, *, exclude: frozenset[str] = frozenset({"word/document.xml"})) -> dict[str, str]:
    with ZipFile(path) as package:
        return {
            name: sha256(package.read(name)).hexdigest()
            for name in package.namelist()
            if name not in exclude
        }


class TemplatePublisher:
    def __init__(self, registry: TemplateRegistry):
        self.registry = registry

    def publish(
        self,
        *,
        template_id: str,
        version: str,
        validated_content: Mapping[str, str],
        output_path: Path,
        enforce_narrative_contracts: bool = True,
        sparse_slot_ids: tuple[str, ...] = (),
        assembly_facts: Mapping | None = None,
    ) -> dict[str, object]:
        package = self.registry.load(template_id, version)
        source = Path(package.package_directory) / "template.docx"
        before_hash = digest_file(source)
        # Requiredness is authoritative across slot and package contracts.
        required_ids = set(package.requirements.required_slot_ids) | {
            slot.slot_id for slot in package.slot_contracts if slot.required
        }
        for slot_id in sorted(required_ids):
            value = validated_content.get(slot_id)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"REQUIRED_MISSING: {slot_id}")
        from .repeat_rows import project_rows
        from .section_groups import resolve_display_section_numbers, resolve_document_instance_plan
        from .structured_tables import project_structured_table
        from .assembly_contracts import RepeatSectionGroupV1
        repeat_bindings = [b for b in package.bindings if b.operation == 'REPEAT_TABLE_ROW_V1']
        section_bindings = [b for b in package.bindings if b.operation == 'REPEAT_SECTION_GROUP_V1']
        structured_bindings = [b for b in package.bindings if b.operation == 'STRUCTURED_TABLE_V1']
        repeats = [(b, project_rows(b, assembly_facts or {})) for b in repeat_bindings]
        display_numbers = resolve_display_section_numbers(section_bindings, assembly_facts or {})
        sections = []
        for binding in section_bindings:
            semantic_parent = RepeatSectionGroupV1.model_validate(binding.locator).numbering.parent_number
            display_parent = display_numbers.get(semantic_parent)
            plan = resolve_document_instance_plan(
                binding,
                assembly_facts or {},
                display_parent_number=display_parent,
            )
            sections.append((binding, plan.instances))
        structured = [(b, project_structured_table(b, assembly_facts or {})) for b in structured_bindings]
        # Blank optional capacity candidates that near-duplicate a kept family
        # member (same semantic role + required facts). Checkpoint values unchanged.
        from .document_usability import saturated_optional_slot_ids

        publish_values = dict(validated_content)
        for slot_id in saturated_optional_slot_ids(package, publish_values):
            slot = package.slot(slot_id)
            bindings = tuple(
                package.binding(item)
                for item in ((slot.binding_id,) + slot.additional_binding_ids)
            )
            blank_ok = slot_id not in required_ids and all(
                item.locator_type == "NAMED_TOKEN"
                and item.locator.get("fallback_behavior") == "BLANK"
                for item in bindings
            )
            if blank_ok:
                publish_values[slot_id] = ""

        operations = []
        for slot_id, value in publish_values.items():
            slot = package.slot(slot_id)
            from .evidence_richness import effective_length_slot
            slot = effective_length_slot(slot, sparse=slot_id in sparse_slot_ids)
            binding_ids = (slot.binding_id,) + slot.additional_binding_ids
            bindings = tuple(package.binding(item) for item in binding_ids)
            blank_ok = slot_id not in required_ids and all(
                item.locator_type == "NAMED_TOKEN" and item.locator.get("fallback_behavior") == "BLANK"
                for item in bindings
            )
            if not isinstance(value, str) or (not value.strip() and not blank_ok):
                raise ValueError(f"validated content must be non-empty text: {slot_id}")
            words = len(value.split()) if value.strip() else 0
            if (
                enforce_narrative_contracts
                and slot.content_type is ContentType.NARRATIVE
                and value.strip()
            ):
                paragraphs = len(tuple(item for item in value.split("\n\n") if item.strip()))
                semantic = package.semantic_section(slot_id)
                from .length_flexibility import (
                    publication_failure_codes,
                    resolve_narrative_length,
                )
                bounds = resolve_narrative_length(
                    content_type=slot.content_type.value,
                    min_words=slot.length.min_words,
                    preferred_words=slot.length.preferred_words,
                    max_words=slot.length.max_words,
                    target_words=getattr(semantic, "target_words", None),
                )
                codes = publication_failure_codes(
                    words,
                    bounds,
                    soft_length_guidance=bool(semantic.soft_length_guidance),
                )
                if codes:
                    raise ValueError(f"validated narrative violates word contract: {slot_id}")
                if semantic.soft_length_guidance:
                    if paragraphs > slot.paragraphs.max:
                        raise ValueError(
                            f"validated narrative exceeds structural upper bound: {slot_id}"
                        )
                elif not slot.paragraphs.min <= paragraphs <= slot.paragraphs.max:
                    raise ValueError(
                        f"validated narrative violates paragraph contract: {slot_id}"
                    )
            rendered = value.strip()
            for binding in bindings:
                operations.append((binding, rendered))
        output_path = output_path.resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path == source.resolve():
            raise ValueError("output path may not overwrite the registered template")
        by_part: dict[str, list] = defaultdict(list)
        for binding, value in operations:
            by_part[binding.package_part].append((binding, value))
        for binding, rows in repeats:
            by_part.setdefault(binding.package_part, [])
        for binding, _instances in sections:
            by_part.setdefault(binding.package_part, [])
        for binding, _projection in structured:
            by_part.setdefault(binding.package_part, [])
        writable = frozenset(by_part)
        if sections and any(
            RepeatSectionGroupV1.model_validate(b.locator).toc_update_fields_on_open
            for b, _ in sections
        ):
            writable = frozenset(set(writable) | {"word/settings.xml"})
        before_parts = _package_parts(source, exclude=writable)
        changed: list[str] = []
        rendered_parts = {}
        quality_findings = []
        settings_payload = None
        with ZipFile(source) as zipped:
            for part_name, part_operations in by_part.items():
                source_xml = zipped.read(part_name)
                row_operations = [(b, rows) for b, rows in repeats if b.package_part == part_name]
                section_operations = [(b, instances) for b, instances in sections if b.package_part == part_name]
                structured_operations = [
                    (b, projection) for b, projection in structured if b.package_part == part_name
                ]
                document_xml, part_changed = mutate_package_xml(
                    source_xml,
                    tuple(part_operations),
                    repeat_operations=row_operations,
                    section_operations=section_operations,
                    structured_table_operations=structured_operations,
                    quality_findings=quality_findings,
                    display_section_numbers=display_numbers if part_name == "word/document.xml" else None,
                )
                rendered_parts[part_name] = document_xml
                changed.extend(part_changed)
            if "word/settings.xml" in writable and "word/settings.xml" in zipped.namelist():
                from .section_groups import ensure_update_fields_on_open
                settings_payload = ensure_update_fields_on_open(zipped.read("word/settings.xml"))
        # Enrich omission audit records from the same authoritative contracts used
        # above. This metadata is never read by omission decision code.
        for finding in quality_findings:
            if finding.get("code") not in {
                "OPTIONAL_PARAGRAPH_OMITTED", "OPTIONAL_BLANK_SHELL_RETAINED_PROTECTED"
            }:
                continue
            finding["package_hash"] = package.manifest.package_hash
            for owner in finding["controlling_owners"]:
                owner_slot = package.slot(owner["slot_id"])
                owner["requiredness_authority"] = {
                    "status": "VERIFIED",
                    "slot_required": owner_slot.required,
                    "package_required": owner_slot.slot_id in package.requirements.required_slot_ids,
                    "package_optional": owner_slot.slot_id in package.requirements.optional_slot_ids,
                    "effective_required": owner_slot.slot_id in required_ids,
                    "omission_policy": owner_slot.omission_policy,
                    "source": "SlotContract.required OR TemplateRequirements.required_slot_ids",
                }
        # Validate all parts before creating an output, including structural mismatch.
        shutil.copyfile(source, output_path)
        for part_name, payload in rendered_parts.items():
            replace_zip_part(output_path, part_name, payload)
        if settings_payload is not None:
            replace_zip_part(output_path, "word/settings.xml", settings_payload)
        if digest_file(source) != before_hash:
            raise RuntimeError("registered source template was mutated")
        if _package_parts(output_path, exclude=writable) != before_parts:
            raise RuntimeError("publisher changed unrelated DOCX package parts")
        result = {
            "status": "SUCCESS",
            "template_id": template_id,
            "template_version": version,
            "source_template_hash": before_hash,
            "output_path": str(output_path),
            "output_hash": digest_file(output_path),
            "changed_slot_ids": list(changed),
            "source_immutable": True,
            "mutated_package_parts": sorted(writable),
        }
        # Findings must also be observable for plain named-token packages without
        # repeat, section, structured-table, or polish operations.
        if quality_findings:
            result["assembly_quality"] = quality_findings
        if repeats or sections or structured or any('polish_v1' in b.locator for b, _ in operations):
            from .document_polish import text_quality
            result['assembly_quality'] = quality_findings + text_quality(value for slot_id, value in validated_content.items() if package.slot(slot_id).content_type is ContentType.NARRATIVE)
            if repeats:
                result['repeat_rows'] = [{'binding_id': b.binding_id, 'row_count': len(rows)} for b, rows in repeats]
            if sections:
                result['section_groups'] = [
                    {
                        'binding_id': b.binding_id,
                        'instance_count': len(instances),
                        'kept_subsections': [list(item.get('kept_subsections') or ()) for item in instances],
                    }
                    for b, instances in sections
                ]
                result['toc_update_fields_on_open'] = settings_payload is not None
                result['display_section_numbers'] = dict(display_numbers)
            if structured:
                result['structured_tables'] = [
                    {
                        'binding_id': b.binding_id,
                        'table_id': b.locator.get('table_id'),
                        'table_type': b.locator.get('table_type'),
                        'row_count': len(projection.rows),
                        'column_count': len(projection.headers),
                        'removed': projection.remove,
                    }
                    for b, projection in structured
                ]
        return result


def publish_docx_operations(
    source: Path,
    output_path: Path,
    operations: tuple,
) -> dict[str, object]:
    """Apply frozen BindingIR operations to a DOCX copy without a registry package.

    Used by structural binding acceptance. Not a second publisher class.
    """
    source = source.resolve()
    output_path = output_path.resolve()
    if output_path == source:
        raise ValueError("output path may not overwrite the source template")
    before_hash = digest_file(source)
    by_part: dict[str, list] = defaultdict(list)
    for binding, value in operations:
        by_part[binding.package_part].append((binding, value))
    writable = frozenset(by_part)
    before_parts = _package_parts(source, exclude=writable)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, output_path)
    changed: list[str] = []
    with ZipFile(source) as zipped:
        for part_name, part_operations in by_part.items():
            source_xml = zipped.read(part_name)
            document_xml, part_changed = mutate_package_xml(source_xml, tuple(part_operations))
            replace_zip_part(output_path, part_name, document_xml)
            changed.extend(part_changed)
    if digest_file(source) != before_hash:
        raise RuntimeError("source template was mutated")
    if _package_parts(output_path, exclude=writable) != before_parts:
        raise RuntimeError("publisher changed unrelated DOCX package parts")
    return {
        "status": "SUCCESS",
        "source_template_hash": before_hash,
        "output_path": str(output_path),
        "output_hash": digest_file(output_path),
        "changed_slot_ids": list(changed),
        "mutated_package_parts": sorted(writable),
        "source_immutable": True,
    }


__all__ = ["TemplatePublisher", "publish_docx_operations"]
