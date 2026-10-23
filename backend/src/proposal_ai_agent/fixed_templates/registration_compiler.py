"""Deterministic discovery, human confirmation, and registration compilation for fixed templates.

Enables new DOCX templates to become registerable without writing template-specific
SlotDefinitions by hand, compiling directly to existing fail-closed contracts.
"""

from __future__ import annotations

# Onboarding compiler only. Production writable authority is SlotRegistry.
PRODUCTION_RUNTIME_AUTHORITY = False
COMPONENT_ROLE = "ONBOARDING_ONLY"

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
from types import MappingProxyType
from typing import Mapping, Sequence
from zipfile import BadZipFile, ZipFile

from lxml import etree

from .catalog import (
    CertifiedTemplatePackage,
    TemplateCapability,
    TemplateCertificationStatus,
    TemplateKey,
    TemplateManifest,
    TemplateVersion,
    artifact,
)
from .contracts import (
    AlignmentPolicy,
    CapacityStatus,
    ContentMode,
    EmptyParagraphLocator,
    ExpectedCurrentState,
    FixedSkeletonOperation,
    LocatorType,
    SemanticContentType,
    SlotDefinition,
    SlotRegistry,
    SlotState,
    StructuralLocator,
    TableCellLocator,
    TemplateDescriptor,
    TemplateIdentity,
    TextLocator,
    ValueOwner,
    VisualOverflowPolicy,
    template_identity_value,
)

_WORD_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
DOCX_PACKAGE_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)


class CandidateType(str, Enum):
    EMPTY_PARAGRAPH = "EMPTY_PARAGRAPH"
    TABLE_CELL = "TABLE_CELL"
    TEXT_REPLACEMENT = "TEXT_REPLACEMENT"


class CandidateClassification(str, Enum):
    SCALAR = "scalar"
    NARRATIVE = "narrative"
    IGNORE = "ignore"


@dataclass(frozen=True)
class RegistrationCandidate:
    candidate_id: str
    candidate_type: CandidateType
    locator: StructuralLocator
    context: str
    evidence: str
    suggested_slot_id: str
    suggested_content_mode: ContentMode


@dataclass(frozen=True)
class CandidateDecision:
    candidate_id: str
    classification: CandidateClassification
    slot_id_override: str | None = None
    semantic_purpose: str | None = None
    value_owner: ValueOwner | None = None
    semantic_content_type: SemanticContentType | None = None


@dataclass(frozen=True)
class ConfirmedCandidate:
    candidate: RegistrationCandidate
    classification: CandidateClassification
    slot_id: str
    semantic_purpose: str
    value_owner: ValueOwner
    semantic_content_type: SemanticContentType


def _text(node) -> str:
    return "".join(node.xpath(".//w:t/text()", namespaces=_WORD_NS)).strip()


def _table_sha256(node) -> str:
    return sha256(etree.tostring(node, method="c14n")).hexdigest()


def _table_matrix(table) -> tuple[tuple[str, ...], ...]:
    return tuple(
        tuple(_text(cell) for cell in row.xpath("./w:tc", namespaces=_WORD_NS))
        for row in table.xpath("./w:tr", namespaces=_WORD_NS)
    )


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug or "slot"


def discover_candidates(
    docx_path: Path | str,
    package_part: str = "word/document.xml",
) -> tuple[RegistrationCandidate, ...]:
    """Deterministic, offline discovery of fillable slot candidates from a DOCX package."""
    path = Path(docx_path)
    if not path.is_file():
        raise FileNotFoundError(f"DOCX template not found: {path}")

    try:
        with ZipFile(path) as pkg:
            doc_xml = pkg.read(package_part)
    except (BadZipFile, KeyError, OSError) as exc:
        raise ValueError(f"Failed to read {package_part} from {path}") from exc

    root = etree.fromstring(doc_xml)
    body_nodes = root.xpath("./w:body/*", namespaces=_WORD_NS)
    candidates: list[RegistrationCandidate] = []
    seen_ids: set[str] = set()

    def _unique_candidate_id(prefix: str, base_slug: str, index: int) -> str:
        cid = f"{prefix}_{index:02d}_{base_slug}"
        if cid in seen_ids:
            counter = 2
            while f"{cid}_{counter}" in seen_ids:
                counter += 1
            cid = f"{cid}_{counter}"
        seen_ids.add(cid)
        return cid

    # 1. Discover EMPTY_PARAGRAPH candidates
    # A body paragraph with no visible text, between non-empty boundary nodes, with page-break run
    for index in range(1, len(body_nodes) - 1):
        node = body_nodes[index]
        if etree.QName(node).localname != "p" or _text(node):
            continue

        runs = node.xpath("./w:r", namespaces=_WORD_NS)
        break_runs = [
            (r_idx, r) for r_idx, r in enumerate(runs)
            if r.xpath("./w:br[@w:type='page']", namespaces=_WORD_NS)
        ]
        if len(break_runs) != 1:
            continue

        page_break_run_index, page_break_run = break_runs[0]
        break_node = page_break_run.xpath("./w:br[@w:type='page']", namespaces=_WORD_NS)[0]
        page_break_type = break_node.get(f"{{{_WORD_NS['w']}}}type", "page")

        preceding = _text(body_nodes[index - 1])
        following = _text(body_nodes[index + 1])
        if not preceding or not following:
            continue

        style_values = node.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_WORD_NS)
        expected_style = style_values[0] if style_values else None

        run_structure = tuple(
            tuple(
                f"br:{child.get(f'{{{_WORD_NS['w']}}}type') or 'textWrapping'}"
                if etree.QName(child).localname == "br"
                else etree.QName(child).localname
                for child in r
            )
            for r in runs
        )

        p_sha = _table_sha256(node)
        locator = EmptyParagraphLocator(
            package_part=package_part,
            paragraph_sha256=p_sha,
            preceding_heading=preceding,
            following_text=following,
            expected_run_structure=run_structure,
            expected_style=expected_style,
            page_break_run_index=page_break_run_index,
            page_break_type=page_break_type,
        )

        base_slug = _slugify(preceding)
        cid = _unique_candidate_id("ep", base_slug, index)
        candidates.append(
            RegistrationCandidate(
                candidate_id=cid,
                candidate_type=CandidateType.EMPTY_PARAGRAPH,
                locator=locator,
                context=f"Preceding: {preceding!r} | Following: {following!r}",
                evidence=f"Empty body paragraph at child index {index} with preserved page break after heading {preceding!r}",
                suggested_slot_id=base_slug,
                suggested_content_mode=ContentMode.SCALAR,
            )
        )

    # 2. Discover TABLE_CELL candidates
    tables = root.xpath("./w:body/w:tbl", namespaces=_WORD_NS)
    for t_idx, table in enumerate(tables):
        t_sha = _table_sha256(table)
        rows = table.xpath("./w:tr", namespaces=_WORD_NS)
        row_count = len(rows)
        if row_count == 0:
            continue
        first_row_cells = rows[0].xpath("./w:tc", namespaces=_WORD_NS)
        col_count = len(first_row_cells)
        if col_count == 0:
            continue
        matrix = _table_matrix(table)

        for r_idx, row in enumerate(rows):
            cells = row.xpath("./w:tc", namespaces=_WORD_NS)
            if len(cells) != col_count:
                continue
            for c_idx, cell in enumerate(cells):
                cell_text = _text(cell)
                # We discover empty table cells that have at least one <w:p>
                if not cell_text and cell.xpath("./w:p", namespaces=_WORD_NS):
                    # Contextual label resolution matching resolver convention
                    if t_idx == 1 and col_count >= 1:
                        label = _text(cells[0])
                    else:
                        label = _text(rows[0].xpath("./w:tc", namespaces=_WORD_NS)[c_idx])

                    if not label:
                        # Fallback to row 0 cell or column 0 cell
                        label = _text(cells[0]) or _text(rows[0].xpath("./w:tc", namespaces=_WORD_NS)[c_idx])
                    if not label:
                        label = f"tbl{t_idx}_r{r_idx}_c{c_idx}"

                    locator = TableCellLocator(
                        package_part=package_part,
                        table_index=t_idx,
                        table_sha256=t_sha,
                        row_count=row_count,
                        column_count=col_count,
                        row_index=r_idx,
                        column_index=c_idx,
                        contextual_label=label,
                        expected_table_text=matrix,
                    )

                    base_slug = _slugify(label)
                    cid = _unique_candidate_id("tc", f"tbl{t_idx}_{base_slug}", r_idx * 10 + c_idx)
                    candidates.append(
                        RegistrationCandidate(
                            candidate_id=cid,
                            candidate_type=CandidateType.TABLE_CELL,
                            locator=locator,
                            context=f"Table {t_idx}, Row {r_idx}, Col {c_idx} (Label: {label!r})",
                            evidence=f"Empty table cell at table index {t_idx} [row={r_idx}, col={c_idx}] matching label {label!r}",
                            suggested_slot_id=base_slug,
                            suggested_content_mode=ContentMode.SCALAR,
                        )
                    )

    # 3. Discover TEXT_REPLACEMENT candidates (standalone top-level body placeholders)
    body_paragraphs = root.xpath("./w:body/w:p", namespaces=_WORD_NS)
    for p_idx, paragraph in enumerate(body_paragraphs):
        p_text = _text(paragraph)
        if p_text and (
            (p_text.isupper() and len(p_text) <= 40 and not p_text.isdigit())
            or ("PLACEHOLDER" in p_text and len(p_text) <= 60)
        ):
            # Check if this paragraph has child runs
            runs = paragraph.xpath("./w:r", namespaces=_WORD_NS)
            if not runs:
                continue

            # Exclude paragraphs that are headings or empty-paragraph boundaries
            pStyle = paragraph.xpath("./w:pPr/w:pStyle/@w:val", namespaces=_WORD_NS)
            if pStyle and pStyle[0].lower().startswith("heading"):
                continue

            # Ensure text is unique across all paragraphs
            all_matches = [p for p in root.xpath(".//w:p", namespaces=_WORD_NS) if _text(p) == p_text]
            if len(all_matches) != 1:
                continue

            run_text = tuple(
                "".join(run.xpath(".//w:t/text()", namespaces=_WORD_NS))
                for run in runs
            )

            body_pos = [i for i, n in enumerate(body_nodes) if n is paragraph]
            if len(body_pos) != 1:
                continue
            pos = body_pos[0]

            before_text = _text(body_nodes[pos - 1]) if pos > 0 else ""
            after_text = _text(body_nodes[pos + 1]) if pos + 1 < len(body_nodes) else ""
            after_has_break = (
                bool(body_nodes[pos + 1].xpath(".//w:br[@w:type='page']", namespaces=_WORD_NS))
                if pos + 1 < len(body_nodes)
                else None
            )

            locator = TextLocator(
                package_part=package_part,
                expected_text=p_text,
                occurrence_count=1,
                expected_run_text=run_text,
                preceding_body_text=before_text,
                following_body_text=after_text,
                following_paragraph_has_page_break=after_has_break,
            )

            base_slug = _slugify(p_text)
            cid = _unique_candidate_id("txt", base_slug, p_idx)
            candidates.append(
                RegistrationCandidate(
                    candidate_id=cid,
                    candidate_type=CandidateType.TEXT_REPLACEMENT,
                    locator=locator,
                    context=f"Exact Text: {p_text!r}",
                    evidence=f"Standalone placeholder text node {p_text!r} resolving uniquely in body",
                    suggested_slot_id=base_slug,
                    suggested_content_mode=ContentMode.SCALAR,
                )
            )

    return tuple(candidates)


def confirm_candidates(
    candidates: Sequence[RegistrationCandidate],
    decisions: Mapping[str, CandidateDecision],
) -> tuple[ConfirmedCandidate, ...]:
    """Validate explicit human confirmation for every discovered candidate."""
    cand_by_id = {c.candidate_id: c for c in candidates}
    missing = set(cand_by_id) - set(decisions)
    if missing:
        raise ValueError(
            f"Missing explicit human decisions for candidates: {sorted(missing)}"
        )

    confirmed: list[ConfirmedCandidate] = []
    used_slot_ids: set[str] = set()

    for cand in candidates:
        dec = decisions[cand.candidate_id]
        if dec.classification == CandidateClassification.IGNORE:
            continue

        if dec.classification == CandidateClassification.NARRATIVE:
            if cand.candidate_type != CandidateType.EMPTY_PARAGRAPH:
                raise ValueError(
                    f"Candidate {cand.candidate_id} of type {cand.candidate_type.value} cannot be classified as NARRATIVE (only EMPTY_PARAGRAPH supported)"
                )

        slot_id = (dec.slot_id_override or cand.suggested_slot_id).strip()
        if not slot_id:
            raise ValueError(f"Slot ID for candidate {cand.candidate_id} must not be empty")
        if slot_id in used_slot_ids:
            raise ValueError(f"Duplicate slot ID {slot_id!r} assigned across candidates")
        used_slot_ids.add(slot_id)

        purpose = (
            dec.semantic_purpose
            or f"Registered {cand.candidate_type.value} slot for {slot_id}."
        )

        owner = dec.value_owner or (
            ValueOwner.LLM_WORDING
            if cand.candidate_type == CandidateType.EMPTY_PARAGRAPH
            else ValueOwner.USER_FACT
        )

        sem_type = dec.semantic_content_type or SemanticContentType.PLAIN_TEXT_SCALAR

        confirmed.append(
            ConfirmedCandidate(
                candidate=cand,
                classification=dec.classification,
                slot_id=slot_id,
                semantic_purpose=purpose,
                value_owner=owner,
                semantic_content_type=sem_type,
            )
        )

    return tuple(confirmed)


def compile_registry(
    template_id: str,
    version: str,
    source_path: Path | PurePosixPath | str,
    confirmed_candidates: Sequence[ConfirmedCandidate],
    template_sha256: str | None = None,
    repository_root: Path | str | None = None,
) -> tuple[TemplateDescriptor, SlotRegistry, CertifiedTemplatePackage]:
    """Compile confirmed candidates into exact SlotDefinition, SlotRegistry, and CertifiedTemplatePackage."""
    norm_template_id = template_identity_value(template_id)
    posix_source = (
        source_path
        if isinstance(source_path, PurePosixPath)
        else PurePosixPath(str(source_path).replace("\\", "/"))
    )

    if template_sha256 is None:
        if repository_root is None:
            raise ValueError("Must provide either template_sha256 or repository_root")
        abs_path = (Path(repository_root) / Path(*posix_source.parts)).resolve()
        digest = sha256()
        with abs_path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        template_sha256 = digest.hexdigest().upper()

    descriptor = TemplateDescriptor(
        template_id=norm_template_id,
        version=version,
        source_path=posix_source,
        sha256=template_sha256,
        package_type=DOCX_PACKAGE_TYPE,
        slot_registry_id=f"{norm_template_id}_v{version.replace('.', '_')}_slots",
    )

    slots: list[SlotDefinition] = []
    for conf in confirmed_candidates:
        cand = conf.candidate
        if cand.candidate_type == CandidateType.EMPTY_PARAGRAPH:
            expected_state = ExpectedCurrentState.EMPTY_PARAGRAPH
            allowed_op = FixedSkeletonOperation.FILL_EXISTING_EMPTY_PARAGRAPH
            loc_type = LocatorType.EMPTY_PARAGRAPH
            overflow_policy = VisualOverflowPolicy.ALLOW_NATURAL_REFLOW
            alignment_policy = AlignmentPolicy.JUSTIFY_NARRATIVE
            capacity_status = CapacityStatus.UNRESOLVED
            max_len = None
        elif cand.candidate_type == CandidateType.TABLE_CELL:
            expected_state = ExpectedCurrentState.EMPTY_TABLE_CELL
            allowed_op = FixedSkeletonOperation.FILL_EXISTING_EMPTY_TABLE_CELL
            loc_type = LocatorType.TABLE_CELL
            overflow_policy = VisualOverflowPolicy.FAIL_ON_VISUAL_OVERFLOW
            alignment_policy = AlignmentPolicy.PRESERVE_EXISTING
            capacity_status = CapacityStatus.UNRESOLVED
            max_len = None
        elif cand.candidate_type == CandidateType.TEXT_REPLACEMENT:
            expected_state = ExpectedCurrentState.EXACT_TEXT
            allowed_op = FixedSkeletonOperation.REPLACE_EXISTING_TEXT
            loc_type = LocatorType.TEXT
            overflow_policy = VisualOverflowPolicy.FAIL_ON_VISUAL_OVERFLOW
            alignment_policy = AlignmentPolicy.PRESERVE_EXISTING
            capacity_status = CapacityStatus.UNRESOLVED
            max_len = None
        else:
            raise ValueError(f"Unsupported candidate type: {cand.candidate_type}")

        mode = (
            ContentMode.NARRATIVE
            if conf.classification == CandidateClassification.NARRATIVE
            else ContentMode.SCALAR
        )

        slot = SlotDefinition(
            slot_id=conf.slot_id,
            template_id=norm_template_id,
            template_version=version,
            template_sha256=template_sha256,
            package_part="word/document.xml",
            locator_type=loc_type,
            locator=cand.locator,
            expected_current_state=expected_state,
            allowed_operation=allowed_op,
            semantic_content_type=conf.semantic_content_type,
            semantic_purpose=conf.semantic_purpose,
            required=False,
            value_owner=conf.value_owner,
            capacity_status=capacity_status,
            visual_overflow_policy=overflow_policy,
            alignment_policy=alignment_policy,
            maximum_length=max_len,
            preserve_formatting=True,
            slot_state=SlotState.REPLACEABLE,
            content_mode=mode,
            minimum_narrative_words=50 if mode is ContentMode.NARRATIVE else 0,
        )
        slots.append(slot)

    slot_registry = SlotRegistry(
        registry_id=descriptor.slot_registry_id,
        template_id=norm_template_id,
        template_version=version,
        template_sha256=template_sha256,
        slots=tuple(slots),
    )

    # Build certification artifact payloads
    slot_rows = [
        {
            "slot_id": s.slot_id,
            "locator_type": s.locator_type.value,
            "operation": s.allowed_operation.value,
            "overflow": s.visual_overflow_policy.value,
            "owner": s.value_owner.value,
            "content_mode": s.content_mode.value,
        }
        for s in slots
    ]

    def _json_bytes(val: object) -> bytes:
        return json.dumps(val, sort_keys=True, separators=(",", ":")).encode("utf-8")

    payloads = {
        "outline": _json_bytes({"artifact": f"{norm_template_id}_outline", "source": template_sha256}),
        "template_schema": _json_bytes({"document_type": norm_template_id}),
        "slot_registry": _json_bytes(slot_rows),
        "destination_map": _json_bytes({r["slot_id"]: r["locator_type"] for r in slot_rows}),
        "mutation_policy": _json_bytes({"operations": [s.allowed_operation.value for s in slots]}),
        "authoring_reference_policy": _json_bytes({"document_role": "REFERENCE_KNOWLEDGE"}),
        "validation_policy": _json_bytes({"source_hash_bound": True, "package_parts_preserved": True}),
    }

    capabilities: set[TemplateCapability] = {
        TemplateCapability.PRESERVE_STATIC_VISUAL,
        TemplateCapability.FAIL_ON_VISUAL_OVERFLOW,
    }
    for s in slots:
        if s.allowed_operation == FixedSkeletonOperation.REPLACE_EXISTING_TEXT:
            capabilities.add(TemplateCapability.REPLACE_EXISTING_TEXT)
        elif s.allowed_operation == FixedSkeletonOperation.FILL_EXISTING_EMPTY_PARAGRAPH:
            capabilities.add(TemplateCapability.FILL_EXISTING_EMPTY_PARAGRAPH)
            capabilities.add(TemplateCapability.JUSTIFY_NARRATIVE)
            capabilities.add(TemplateCapability.ALLOW_NATURAL_REFLOW)
        elif s.allowed_operation == FixedSkeletonOperation.FILL_EXISTING_EMPTY_TABLE_CELL:
            capabilities.add(TemplateCapability.FILL_TABLE_CELL)

    manifest = TemplateManifest(
        template_key=TemplateKey(norm_template_id),
        template_version=TemplateVersion(version),
        document_type=norm_template_id,
        source_path=posix_source,
        source_sha256=template_sha256,
        manifest_schema_version="1.0",
        artifacts=tuple(artifact(name, data) for name, data in payloads.items()),
        capabilities=frozenset(capabilities),
        certification_status=TemplateCertificationStatus.CERTIFIED,
        certification_timestamp=datetime.now(timezone.utc),
    )

    package = CertifiedTemplatePackage(
        manifest=manifest,
        descriptor=descriptor,
        slot_registry=slot_registry,
        artifact_payloads=MappingProxyType(payloads),
    )

    return descriptor, slot_registry, package


__all__ = [
    "CandidateClassification",
    "CandidateDecision",
    "CandidateType",
    "ConfirmedCandidate",
    "RegistrationCandidate",
    "compile_registry",
    "confirm_candidates",
    "discover_candidates",
]
