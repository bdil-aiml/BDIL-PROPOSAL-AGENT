"""Step 1B-B: dry-parse Style-RAG corpus and prepare human-review mappings.

Reuses the existing parse → validate → chunk → enrich path. Does not embed,
write to Qdrant, approve sources, or connect Style RAG to live generation.
All proposed points remain DRAFT_STYLE_REFERENCE pending human approval.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from typing import Any, Iterable, Mapping, Sequence

from proposal_ai_agent.ingestion.chunker import ChunkConfig, chunk_document
from proposal_ai_agent.ingestion.loader import load_document
from proposal_ai_agent.ingestion.metadata import enrich_chunks
from proposal_ai_agent.ingestion.models import Document, Image, ListElement, Paragraph, Section, Table
from proposal_ai_agent.ingestion.parser import DocumentParser
from proposal_ai_agent.ingestion.pdf_parser import PDFParser
from proposal_ai_agent.ingestion.style_metadata import (
    RetrievalPurpose,
    StyleStatus,
    compute_logical_source_id,
    compute_source_version_id,
    relative_reference_path,
)
from proposal_ai_agent.ingestion.validator import DocumentValidator
from proposal_ai_agent.indexing.index_pipeline import IndexPipeline
from proposal_ai_agent.indexing.models import DocumentRole

REVIEW_STATUS_PENDING = "PENDING_HUMAN_REVIEW"
DRY_PARSE_SCHEMA_VERSION = "1b_b_dry_parse_v1"

# Controlled Style-RAG role vocabulary (proposals only — not auto-approved).
CONTROLLED_SEMANTIC_ROLES: frozenset[str] = frozenset(
    {
        "executive_summary",
        "company_overview",
        "past_projects",
        "strategic_alignment",
        "project_vision",
        "objectives",
        "scope_body",
        "purpose_body",
        "objective_body",
        "funding_plan",
        "execution_team",
        "partnership_ask",
        "impact_statement",
        "conclusion_narrative",
        "milestones",
        "engineering_module",
        "integration",
        "power_consumption",
        "bill_of_materials",
        "technical_approach",
        "technical_background",
        "risk_assessment",
        "trl_assessment",
        "work_breakdown",
        "resource_requirements",
        "indigenization_ip",
        "budget_estimate",
        "compliance_alignment",
        "dual_use",
        "table_of_contents",
        "annexure",
        "platform_survey",
        "unspecified_style",
    }
)

CONTROLLED_TEMPLATE_FAMILIES: frozenset[str] = frozenset(
    {
        "project_pru",
        "company_proposal",
        "shipyard_proposal",
        "shipping_policy_proposal",
        "technical_proposal",
    }
)

_HEADING_ROLE_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("table of contents", "contents"), "table_of_contents"),
    (("executive summary",), "executive_summary"),
    (("about bdil", "legacy and transformation", "integrated defence"), "company_overview"),
    (("past projects",), "past_projects"),
    (("strategic rationale", "strategic alignment", "amrit kaal", "defence minister"), "strategic_alignment"),
    (("project vision", "the project", "greenfield"), "project_vision"),
    (("strategic objectives", "objectives"), "objectives"),
    (("purpose",), "purpose_body"),
    (("project objective", "objective"), "objective_body"),
    (("scope",), "scope_body"),
    (("funding",), "funding_plan"),
    (("execution team", "leadership"), "execution_team"),
    (("partnership", "partnership ask", "site, infrastructure"), "partnership_ask"),
    (("economic", "strategic impact", "impact"), "impact_statement"),
    (("conclusion",), "conclusion_narrative"),
    (("milestone",), "milestones"),
    (("module", "system modules", "drive-by-wire", "health parameter", "nsvt", "situational", "isr", "bms"), "engineering_module"),
    (("integration",), "integration"),
    (("power consumption",), "power_consumption"),
    (("bill of materials", "bom"), "bill_of_materials"),
    (("technical approach", "proposed technical", "system architecture"), "technical_approach"),
    (("technical background", "state of the art", "problem statement"), "technical_background"),
    (("risk",), "risk_assessment"),
    (("trl", "technology readiness"), "trl_assessment"),
    (("work breakdown", "wbs"), "work_breakdown"),
    (("resource", "infrastructure requirements"), "resource_requirements"),
    (("indigenization", " ip"), "indigenization_ip"),
    (("budget",), "budget_estimate"),
    (("compliance", "alignment"), "compliance_alignment"),
    (("dual-use", "dual use", "broader applications"), "dual_use"),
    (("annexure", "annex", "appendix"), "annexure"),
    (("platform survey", "survey objective", "survey observations"), "platform_survey"),
)


@dataclass(frozen=True, slots=True)
class ProposedSourceIdentity:
    """Human-reviewable source identity and family proposal for one file."""

    relative_path: str
    source_doc: str
    source_type: str
    logical_source_id: str
    source_version_id: str
    document_fingerprint: str
    proposed_template_family: str | None
    proposed_template_semantic_identity: str | None
    proposed_include_as_style_source: bool | None
    style_status: str = StyleStatus.DRAFT_STYLE_REFERENCE.value
    review_status: str = REVIEW_STATUS_PENDING
    notes: str = ""


@dataclass(frozen=True, slots=True)
class ProposedSemanticRole:
    """Per-section semantic-role proposal (not approved)."""

    section_path: tuple[str, ...]
    heading: str
    heading_level: int | None
    proposed_semantic_role: str
    confidence: str
    rationale: str
    review_status: str = REVIEW_STATUS_PENDING


@dataclass(frozen=True, slots=True)
class StructuralIssue:
    severity: str
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class SectionInventoryItem:
    section_path: tuple[str, ...]
    heading: str
    heading_level: int | None
    element_counts: Mapping[str, int]
    subsection_count: int


@dataclass(frozen=True, slots=True)
class DryParsedDocument:
    relative_path: str
    source_path: str
    parse_status: str
    title: str | None
    document_fingerprint: str
    logical_source_id: str
    source_version_id: str
    validation_is_valid: bool
    section_count: int
    chunk_count: int
    chunk_element_types: Mapping[str, int]
    root_element_counts: Mapping[str, int]
    sections: tuple[SectionInventoryItem, ...]
    structural_issues: tuple[StructuralIssue, ...]
    source_identity: ProposedSourceIdentity
    proposed_semantic_roles: tuple[ProposedSemanticRole, ...]
    error: str | None = None


@dataclass(frozen=True, slots=True)
class DuplicateRelationship:
    relationship: str
    left_relative_path: str
    right_relative_path: str
    evidence: str
    review_status: str = REVIEW_STATUS_PENDING


@dataclass(frozen=True, slots=True)
class StyleCorpusDryParseReport:
    schema_version: str
    generated_at: str
    reference_root: str
    provider_calls: int
    qdrant_writes: int
    style_status_for_all_new_material: str
    documents: tuple[DryParsedDocument, ...]
    duplicate_relationships: tuple[DuplicateRelationship, ...]
    human_review_items: tuple[str, ...]
    statistics: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def propose_semantic_role(heading: str | None, section_path: Sequence[str] = ()) -> ProposedSemanticRole:
    """Map a heading to a controlled Style-RAG role proposal for human review."""
    heading_text = (heading or "").strip()
    folded_heading = " ".join(heading_text.casefold().split())
    if not folded_heading:
        return ProposedSemanticRole(
            section_path=tuple(section_path),
            heading=heading or "",
            heading_level=None,
            proposed_semantic_role="unspecified_style",
            confidence="low",
            rationale="Empty or whitespace-only heading; human must assign or exclude.",
        )
    for needles, role in _HEADING_ROLE_RULES:
        if any(needle in folded_heading for needle in needles):
            assert role in CONTROLLED_SEMANTIC_ROLES
            return ProposedSemanticRole(
                section_path=tuple(section_path),
                heading=heading or "",
                heading_level=None,
                proposed_semantic_role=role,
                confidence="medium",
                rationale=f"Leaf heading matched controlled keyword rule for '{role}'.",
            )
    path_text = " ".join(part for part in (section_path or ()) if part).strip()
    folded_path = " ".join(path_text.casefold().split())
    for needles, role in _HEADING_ROLE_RULES:
        if any(needle in folded_path for needle in needles):
            assert role in CONTROLLED_SEMANTIC_ROLES
            return ProposedSemanticRole(
                section_path=tuple(section_path),
                heading=heading or "",
                heading_level=None,
                proposed_semantic_role=role,
                confidence="low",
                rationale=(
                    f"No leaf match; inherited path matched '{role}'. "
                    "Human should confirm or override."
                ),
            )
    return ProposedSemanticRole(
        section_path=tuple(section_path),
        heading=heading or "",
        heading_level=None,
        proposed_semantic_role="unspecified_style",
        confidence="low",
        rationale="No controlled keyword match; human must assign a role or exclude.",
    )


def propose_source_identity(
    *,
    relative_path: str,
    fingerprint: str,
    logical_source_id: str,
    source_version_id: str,
) -> ProposedSourceIdentity:
    """Build a DRAFT source-identity proposal from filename heuristics only."""
    name = Path(relative_path).name.casefold()
    stem = Path(relative_path).stem
    source_type = Path(relative_path).suffix.lower().lstrip(".") or "unknown"

    family: str | None = None
    identity: str | None = None
    include: bool | None = None
    notes = ""

    if "pru" in name or "module_breakdown" in name or "t72" in name:
        family = "project_pru"
        if name.endswith(".pdf") and "pru1" in name:
            identity = "project_pru_full_reference_pdf"
            include = True
            notes = "Likely full PRU narrative/style reference; confirm vs module-breakdown companion."
        elif "module" in name or "t72" in name:
            identity = "project_pru_module_breakdown"
            include = True
            notes = "Module BOM/integration companion; confirm whether style-eligible or technical-only."
        else:
            identity = f"project_pru_{stem.casefold()}"
            include = None
            notes = "PRU-named source; confirm family and include decision."
    elif "shipyard" in name or "maharashtra" in name or "central_government" in name:
        family = "shipping_policy_proposal"
        if "maharashtra" in name:
            identity = "shipyard_proposal_maharashtra_variant"
            include = True
            notes = "State-government shipyard variant; family shipping_policy_proposal."
        elif "central" in name:
            identity = "shipyard_proposal_central_government_variant"
            include = True
            notes = "Central-government shipyard variant; family shipping_policy_proposal."
        else:
            identity = f"shipyard_proposal_{stem.casefold()}"
            include = None
            notes = "Shipyard-named source; confirm variant identity."
    elif "tech_proposal" in name or "technical" in name:
        family = "technical_proposal"
        identity = "technical_proposal_quantum_radar_aditi"
        include = True
        notes = "Technical proposal style reference; many null DOCX styles — verify heading fidelity after parse."
    else:
        family = None
        identity = f"unassigned_{stem.casefold()}"
        include = None
        notes = "No controlled family heuristic; human must assign template_family or exclude."

    if family is not None and family not in CONTROLLED_TEMPLATE_FAMILIES:
        raise ValueError(f"uncontrolled template family proposal: {family}")

    return ProposedSourceIdentity(
        relative_path=relative_path.replace("\\", "/"),
        source_doc=Path(relative_path).name,
        source_type=source_type,
        logical_source_id=logical_source_id,
        source_version_id=source_version_id,
        document_fingerprint=fingerprint,
        proposed_template_family=family,
        proposed_template_semantic_identity=identity,
        proposed_include_as_style_source=include,
        notes=notes,
    )


def detect_duplicate_relationships(
    documents: Sequence[DryParsedDocument],
) -> tuple[DuplicateRelationship, ...]:
    """Propose version/sibling relationships from structure — never auto-merge."""
    by_path = {doc.relative_path: doc for doc in documents if doc.parse_status != "failed"}
    relationships: list[DuplicateRelationship] = []

    central = next((p for p in by_path if "central_government_shipyard" in p.casefold()), None)
    maharashtra = next((p for p in by_path if "maharashtra_shipyard" in p.casefold()), None)
    if central and maharashtra:
        left = by_path[central]
        right = by_path[maharashtra]
        left_heads = {item.heading.strip().casefold() for item in left.sections if item.heading.strip()}
        right_heads = {item.heading.strip().casefold() for item in right.sections if item.heading.strip()}
        shared = sorted(left_heads & right_heads)
        relationships.append(
            DuplicateRelationship(
                relationship="destination_variant_siblings",
                left_relative_path=central,
                right_relative_path=maharashtra,
                evidence=(
                    f"Shared non-empty headings={len(shared)}; "
                    f"left_sections={left.section_count}; right_sections={right.section_count}; "
                    f"distinct fingerprints; treat as related versions, not duplicates."
                ),
            )
        )

    pru_pdf = next((p for p in by_path if p.casefold().endswith("pru1.pdf")), None)
    pru_docx = next((p for p in by_path if "pru_t72_module_breakdown" in p.casefold()), None)
    if pru_pdf and pru_docx:
        relationships.append(
            DuplicateRelationship(
                relationship="pru_companion_set",
                left_relative_path=pru_pdf,
                right_relative_path=pru_docx,
                evidence=(
                    "PDF appears to be a full PRU narrative; DOCX is module BOM/integration "
                    "breakdown. Confirm whether both are style sources or one is technical-only."
                ),
            )
        )

    fingerprints = Counter(doc.document_fingerprint for doc in by_path.values())
    for fingerprint, count in fingerprints.items():
        if count < 2:
            continue
        paths = sorted(p for p, doc in by_path.items() if doc.document_fingerprint == fingerprint)
        for index in range(len(paths) - 1):
            relationships.append(
                DuplicateRelationship(
                    relationship="exact_byte_duplicate",
                    left_relative_path=paths[index],
                    right_relative_path=paths[index + 1],
                    evidence=f"Identical document_fingerprint={fingerprint[:16]}…",
                )
            )
    return tuple(relationships)


def _count_elements(elements: Iterable[Any]) -> dict[str, int]:
    counts = {"paragraph": 0, "table": 0, "list": 0, "image": 0, "other": 0}
    for element in elements:
        if isinstance(element, Paragraph):
            counts["paragraph"] += 1
        elif isinstance(element, Table):
            counts["table"] += 1
        elif isinstance(element, ListElement):
            counts["list"] += 1
        elif isinstance(element, Image):
            counts["image"] += 1
        else:
            counts["other"] += 1
    return counts


def _walk_sections(
    sections: Sequence[Section],
    parent_path: tuple[str, ...] = (),
) -> list[SectionInventoryItem]:
    items: list[SectionInventoryItem] = []
    for section in sections:
        heading = section.heading or ""
        path = (*parent_path, heading) if heading else parent_path
        items.append(
            SectionInventoryItem(
                section_path=path,
                heading=heading,
                heading_level=section.section_level,
                element_counts=_count_elements(section.elements),
                subsection_count=len(section.subsections),
            )
        )
        items.extend(_walk_sections(section.subsections, path))
    return items


def _validation_issues(validation: Any) -> list[StructuralIssue]:
    issues: list[StructuralIssue] = []
    for error in getattr(validation, "errors", ()) or ():
        issues.append(
            StructuralIssue(
                severity="error",
                code=str(getattr(error, "code", "VALIDATION_ERROR")),
                message=str(getattr(error, "message", error)),
            )
        )
    for warning in getattr(validation, "warnings", ()) or ():
        issues.append(
            StructuralIssue(
                severity="warning",
                code=str(getattr(warning, "code", "VALIDATION_WARNING")),
                message=str(getattr(warning, "message", warning)),
            )
        )
    return issues


def _role_proposals_for_sections(
    sections: Sequence[SectionInventoryItem],
) -> tuple[ProposedSemanticRole, ...]:
    proposals: list[ProposedSemanticRole] = []
    for item in sections:
        proposal = propose_semantic_role(item.heading, item.section_path)
        proposals.append(
            ProposedSemanticRole(
                section_path=item.section_path,
                heading=item.heading,
                heading_level=item.heading_level,
                proposed_semantic_role=proposal.proposed_semantic_role,
                confidence=proposal.confidence,
                rationale=proposal.rationale,
            )
        )
    return tuple(proposals)


def _build_human_review_items(
    documents: Sequence[DryParsedDocument],
    relationships: Sequence[DuplicateRelationship],
) -> tuple[str, ...]:
    items: list[str] = [
        "Approve or reject each proposed template_family / template_semantic_identity.",
        "Approve or reassign each proposed semantic_role; unspecified_style must not be auto-approved.",
        "Decide include_as_style_source per file; DRAFT remains non-retrievable until APPROVED_STYLE_REFERENCE.",
        "Confirm destination-variant and PRU companion relationships before indexing.",
        "Do not upsert to Qdrant until human review completes for selected sources.",
    ]
    for document in documents:
        if document.parse_status == "failed":
            items.append(f"Investigate parse failure: {document.relative_path} — {document.error}")
            continue
        if not document.validation_is_valid:
            items.append(
                f"Resolve validation errors before indexing: {document.relative_path} "
                f"({sum(1 for i in document.structural_issues if i.severity == 'error')} errors)."
            )
        if any(not item.heading.strip() for item in document.sections):
            items.append(
                f"Empty section heading present in {document.relative_path}; "
                "exclude or repair before style approval."
            )
        low_roles = sum(1 for role in document.proposed_semantic_roles if role.confidence == "low")
        if low_roles:
            items.append(
                f"Assign roles for {low_roles} low-confidence section(s) in {document.relative_path}."
            )
        if document.source_identity.proposed_include_as_style_source is None:
            items.append(f"Decide include/exclude for {document.relative_path}.")
    for relationship in relationships:
        items.append(
            f"Review relationship '{relationship.relationship}' between "
            f"{relationship.left_relative_path} and {relationship.right_relative_path}."
        )
    return tuple(dict.fromkeys(items))


class StyleCorpusDryParser:
    """Offline dry-parse + review preparation over the authorized reference root."""

    def __init__(
        self,
        reference_root: Path | None = None,
        chunk_config: ChunkConfig | None = None,
    ) -> None:
        self._reference_root = (
            Path(reference_root).resolve()
            if reference_root is not None
            else IndexPipeline._REFERENCE_KNOWLEDGE_ROOT
        )
        self._chunk_config = chunk_config or ChunkConfig()

    def dry_parse(self, input_path: Path | None = None) -> StyleCorpusDryParseReport:
        started = perf_counter()
        target = Path(input_path).resolve() if input_path is not None else self._reference_root
        paths = IndexPipeline._discover_paths(target)
        self._authorize_paths(paths)

        documents: list[DryParsedDocument] = []
        for path in paths:
            documents.append(self._dry_parse_one(path))

        relationships = detect_duplicate_relationships(documents)
        review_items = _build_human_review_items(documents, relationships)
        elapsed_ms = (perf_counter() - started) * 1000
        stats = {
            "documents_discovered": len(paths),
            "documents_parsed": sum(1 for doc in documents if doc.parse_status != "failed"),
            "documents_failed": sum(1 for doc in documents if doc.parse_status == "failed"),
            "documents_with_validation_errors": sum(
                1 for doc in documents if doc.parse_status != "failed" and not doc.validation_is_valid
            ),
            "total_sections": sum(doc.section_count for doc in documents),
            "total_chunks": sum(doc.chunk_count for doc in documents),
            "elapsed_ms": elapsed_ms,
        }
        return StyleCorpusDryParseReport(
            schema_version=DRY_PARSE_SCHEMA_VERSION,
            generated_at=datetime.now(timezone.utc).isoformat(),
            reference_root=str(self._reference_root),
            provider_calls=0,
            qdrant_writes=0,
            style_status_for_all_new_material=StyleStatus.DRAFT_STYLE_REFERENCE.value,
            documents=tuple(documents),
            duplicate_relationships=relationships,
            human_review_items=review_items,
            statistics=stats,
        )

    def _dry_parse_one(self, path: Path) -> DryParsedDocument:
        relative = relative_reference_path(path, self._reference_root)
        fingerprint = sha256(path.read_bytes()).hexdigest()
        logical_source_id = compute_logical_source_id(relative)
        source_version_id = compute_source_version_id(fingerprint)
        identity = propose_source_identity(
            relative_path=relative,
            fingerprint=fingerprint,
            logical_source_id=logical_source_id,
            source_version_id=source_version_id,
        )
        try:
            document = self._parse_document(path)
        except Exception as error:  # noqa: BLE001 — dry-parse must inventory failures
            return DryParsedDocument(
                relative_path=relative.replace("\\", "/"),
                source_path=str(path),
                parse_status="failed",
                title=None,
                document_fingerprint=fingerprint,
                logical_source_id=logical_source_id,
                source_version_id=source_version_id,
                validation_is_valid=False,
                section_count=0,
                chunk_count=0,
                chunk_element_types={},
                root_element_counts={},
                sections=(),
                structural_issues=(
                    StructuralIssue(severity="error", code="PARSE_FAILED", message=str(error)),
                ),
                source_identity=identity,
                proposed_semantic_roles=(),
                error=str(error),
            )

        validation = DocumentValidator().validate(document)
        issues = _validation_issues(validation)
        sections = tuple(_walk_sections(document.sections))
        chunks = chunk_document(document, self._chunk_config)
        style_metadata = {
            "logical_source_id": logical_source_id,
            "source_version_id": source_version_id,
            "source_doc": path.name,
            "source_type": path.suffix.lower().lstrip(".") or None,
            "template_family": identity.proposed_template_family,
            "template_semantic_identity": identity.proposed_template_semantic_identity,
            "style_status": StyleStatus.DRAFT_STYLE_REFERENCE.value,
            "retrieval_purpose": RetrievalPurpose.STYLE.value,
        }
        # Enrichment proves DRAFT payload wiring; result is not persisted.
        enrich_chunks(
            chunks,
            datetime.now(timezone.utc),
            document_role=DocumentRole.REFERENCE_KNOWLEDGE.value,
            style_metadata=style_metadata,
        )
        if any(not item.heading.strip() for item in sections):
            issues.append(
                StructuralIssue(
                    severity="error",
                    code="EMPTY_OR_WHITESPACE_HEADING",
                    message="One or more sections have empty/whitespace headings.",
                )
            )
        null_style_note = path.suffix.lower() == ".docx" and "tech_proposal" in path.name.casefold()
        if null_style_note:
            issues.append(
                StructuralIssue(
                    severity="warning",
                    code="NULL_DOCX_STYLES_COMMON",
                    message=(
                        "Source commonly uses null paragraph styles; headings rely on "
                        "explicit Heading styles only where present."
                    ),
                )
            )

        chunk_types = Counter(chunk.element_type or "unknown" for chunk in chunks)
        parse_status = "parsed_with_issues" if (not validation.is_valid or issues) else "parsed_ok"
        return DryParsedDocument(
            relative_path=relative.replace("\\", "/"),
            source_path=str(path),
            parse_status=parse_status,
            title=document.title,
            document_fingerprint=fingerprint,
            logical_source_id=logical_source_id,
            source_version_id=source_version_id,
            validation_is_valid=bool(validation.is_valid),
            section_count=len(sections),
            chunk_count=len(chunks),
            chunk_element_types=dict(chunk_types),
            root_element_counts=_count_elements(document.elements),
            sections=sections,
            structural_issues=tuple(issues),
            source_identity=identity,
            proposed_semantic_roles=_role_proposals_for_sections(sections),
            error=None,
        )

    def _authorize_paths(self, paths: Iterable[Path]) -> None:
        """Mirror IndexPipeline reference-root authorization against this dry-parse root."""
        from proposal_ai_agent.indexing.exceptions import DocumentRoleAuthorizationError

        resolved_paths = tuple(Path(path).resolve() for path in paths)
        for path in resolved_paths:
            if path == self._reference_root or self._reference_root in path.parents:
                continue
            raise DocumentRoleAuthorizationError(
                f"dry-parse refused: path={path}; "
                f"authorized_root={self._reference_root}; "
                "operation=style-corpus dry-parse"
            )

    @staticmethod
    def _parse_document(path: Path) -> Document:
        loaded = load_document(path)
        if path.suffix.lower() == ".pdf":
            try:
                return PDFParser().parse(
                    loaded, path, source_document=path.stem, document_title=path.stem
                )
            finally:
                loaded.close()
        return DocumentParser().parse(
            loaded, path, source_document=path.stem, document_title=path.stem
        )


def render_human_review_markdown(report: StyleCorpusDryParseReport) -> str:
    """Render a review packet without copying proposal body prose."""
    lines: list[str] = [
        "# STEP 1B-B — Style-RAG Corpus Dry Parse / Human Review",
        "",
        f"- Schema: `{report.schema_version}`",
        f"- Generated (UTC): `{report.generated_at}`",
        f"- Reference root: `{report.reference_root}`",
        f"- Provider calls: `{report.provider_calls}`",
        f"- Qdrant writes: `{report.qdrant_writes}`",
        f"- New material status: `{report.style_status_for_all_new_material}`",
        "",
        "## Statistics",
        "",
    ]
    for key, value in report.statistics.items():
        lines.append(f"- `{key}`: `{value}`")
    lines.extend(["", "## Corpus inventory", ""])
    for document in report.documents:
        identity = document.source_identity
        lines.extend(
            [
                f"### `{document.relative_path}`",
                "",
                f"- Parse status: `{document.parse_status}`",
                f"- Validation valid: `{document.validation_is_valid}`",
                f"- Sections / chunks: `{document.section_count}` / `{document.chunk_count}`",
                f"- Chunk types: `{dict(document.chunk_element_types)}`",
                f"- logical_source_id: `{identity.logical_source_id}`",
                f"- source_version_id: `{identity.source_version_id[:16]}…`",
                f"- Proposed family: `{identity.proposed_template_family}`",
                f"- Proposed identity: `{identity.proposed_template_semantic_identity}`",
                f"- Proposed include: `{identity.proposed_include_as_style_source}`",
                f"- Notes: {identity.notes}",
                "",
            ]
        )
        if document.structural_issues:
            lines.append("Structural issues:")
            for issue in document.structural_issues:
                lines.append(f"- `{issue.severity}` `{issue.code}`: {issue.message}")
            lines.append("")
        if document.sections:
            lines.append("Section outline (headings only):")
            for section in document.sections:
                level = section.heading_level if section.heading_level is not None else "?"
                role = next(
                    (
                        item.proposed_semantic_role
                        for item in document.proposed_semantic_roles
                        if item.section_path == section.section_path
                    ),
                    "unspecified_style",
                )
                heading = section.heading.replace("\n", "\\n") or "(empty)"
                lines.append(
                    f"- L{level} `{heading}` → `{role}` "
                    f"(els={dict(section.element_counts)})"
                )
            lines.append("")
    lines.extend(["## Duplicate / version relationships", ""])
    if not report.duplicate_relationships:
        lines.append("- None detected.")
    for relationship in report.duplicate_relationships:
        lines.append(
            f"- `{relationship.relationship}`: `{relationship.left_relative_path}` ↔ "
            f"`{relationship.right_relative_path}` — {relationship.evidence}"
        )
    lines.extend(["", "## Human review checklist", ""])
    for item in report.human_review_items:
        lines.append(f"- [ ] {item}")
    lines.extend(
        [
            "",
            "## Explicit non-actions",
            "",
            "- Sources are **not** approved.",
            "- No Qdrant upsert was performed.",
            "- Style RAG is **not** connected to live generation.",
            "- All new material remains `DRAFT_STYLE_REFERENCE`.",
            "",
        ]
    )
    return "\n".join(lines)


__all__ = [
    "CONTROLLED_SEMANTIC_ROLES",
    "CONTROLLED_TEMPLATE_FAMILIES",
    "DRY_PARSE_SCHEMA_VERSION",
    "DryParsedDocument",
    "DuplicateRelationship",
    "ProposedSemanticRole",
    "ProposedSourceIdentity",
    "REVIEW_STATUS_PENDING",
    "StructuralIssue",
    "StyleCorpusDryParseReport",
    "StyleCorpusDryParser",
    "detect_duplicate_relationships",
    "propose_semantic_role",
    "propose_source_identity",
    "render_human_review_markdown",
]
