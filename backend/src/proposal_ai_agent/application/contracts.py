"""Application-layer DTOs. Adapters only — not replacements for engine models."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _AppModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposalJobStatus(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    VALIDATING = "VALIDATING"
    PUBLISHING = "PUBLISHING"
    # Machine finished validators successfully; human gate required before release.
    MACHINE_VALIDATED = "MACHINE_VALIDATED"
    HUMAN_REVIEW_REQUIRED = "HUMAN_REVIEW_REQUIRED"
    REVISION_REQUESTED = "REVISION_REQUESTED"
    REVISING = "REVISING"
    HUMAN_APPROVED = "HUMAN_APPROVED"
    RELEASED = "RELEASED"
    REJECTED = "REJECTED"
    # Legacy aliases retained for older jobs / soft machine review paths.
    COMPLETED = "COMPLETED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    FAILED = "FAILED"


class TemplateSummary(_AppModel):
    template_id: str
    version: str
    display_name: str
    status: Literal["APPROVED"] = "APPROVED"


class TemplateDetail(TemplateSummary):
    registration_status: str
    human_review_status: str | None = None
    slot_count: int | None = None


class BriefInput(_AppModel):
    """Application input boundary for the vertical slice.

    ``project_brief`` is the user-facing free-form text.
    ``structured_facts`` is optional ProjectFacts-compatible JSON for cases
    where deterministic conversion from prose is not available. The brief is
    never silently turned into fabricated facts.
    """

    project_brief: str = Field(default="", max_length=1_000_000)
    structured_facts: dict[str, Any] | None = None


class ProposalAnalyzeRequest(_AppModel):
    template_id: str
    template_version: str
    project_brief: str = Field(default="", max_length=1_000_000)
    supplemental_brief: str = Field(default="", max_length=1_000_000)
    structured_facts: dict[str, Any] | None = None
    table_intents: tuple[StructuredTableRequest, ...] = ()


class ProposalCreateRequest(_AppModel):
    template_id: str
    template_version: str
    project_brief: str = Field(default="", max_length=1_000_000)
    supplemental_brief: str = Field(default="", max_length=1_000_000)
    structured_facts: dict[str, Any] | None = None
    confirm_generate: bool = True
    authorize_above_target: bool = Field(default=False, strict=True)
    table_intents: tuple[StructuredTableRequest, ...] = ()


class MissingInformation(_AppModel):
    category: str
    label: str
    detail: str | None = None
    fact_paths: tuple[str, ...] = ()


class DetectedInformation(_AppModel):
    category: str
    label: str
    detail: str | None = None
    group: Literal["project", "technical", "other"] = "other"


class InvalidInformation(_AppModel):
    category: str
    label: str
    detail: str | None = None


class ProposalAnalysis(_AppModel):
    template_id: str
    template_version: str
    display_name: str
    available: tuple[DetectedInformation, ...] = ()
    missing: tuple[MissingInformation, ...] = ()
    invalid: tuple[InvalidInformation, ...] = ()
    validation_findings: tuple[str, ...] = ()
    can_generate: bool = False
    gate_2_status: str
    input_mode: Literal[
        "STRUCTURED_FACTS",
        "PROJECT_BRIEF_V1",
        "LABEL_VALUE_TEXT",
        "FREEFORM_BRIEF_ONLY",
        "FREEFORM_EXTRACTED",
        "MERGED_INPUT",
    ]
    prepared_facts: dict[str, Any] = Field(default_factory=dict)
    missing_required_count: int = 0
    combined_brief: str = ""
    # Presentation intent only — not ProjectFacts authority.
    table_intents: tuple[StructuredTableRequest, ...] = ()
    # Evidence readiness (contract-level) — distinct from structural Gate-2.
    structural_complete: bool = True
    evidence_ready: bool = True
    evidence_readiness_status: str | None = None
    actionable_missing_labels: tuple[str, ...] = ()
    readiness_policy_version: str | None = None


class GenerationProgress(_AppModel):
    completed_blocks: int = 0
    total_blocks: int = 0
    completed_destinations: int = 0
    total_destinations: int = 0
    current_block_id: str | None = None


class JobValidationSummary(_AppModel):
    machine_validation: str = "UNKNOWN"
    grounding: str = "UNKNOWN"
    unsupported_elaboration: str = "UNKNOWN"
    placeholders: int | None = None
    unresolved_destinations: int | None = None
    human_review: str = "UNKNOWN"
    document_state: str | None = None


class ProposalJob(_AppModel):
    job_id: str
    status: ProposalJobStatus
    template_id: str
    template_version: str
    created_at: datetime
    updated_at: datetime
    provider: str = "offline"
    progress: GenerationProgress = Field(default_factory=GenerationProgress)
    artifact_available: bool = False
    findings: tuple[str, ...] = ()
    user_message: str | None = None
    engine_status: str | None = None
    validation_summary: JobValidationSummary = Field(default_factory=JobValidationSummary)


class ArtifactResult(_AppModel):
    job_id: str
    available: bool
    filename: str | None = None
    content_type: str = (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )


class ApplicationError(_AppModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


# --- STRUCTURED_TABLE_V1 application intent (no rendering authority) ---

TableTypeName = Literal["KEY_VALUE_TABLE", "RECORD_TABLE", "COMPARISON_TABLE"]
TableValueSource = Literal["USER_INPUT", "PROJECT_FACT", "APPLICATION_STRUCTURED"]


class TableValueProvenance(_AppModel):
    """Trace a cell/row value back to user input or project facts."""

    source: TableValueSource
    path: str = Field(min_length=1)
    note: str | None = None


class StructuredTableColumnRequest(_AppModel):
    """User/application column identity only. Appearance is package-owned."""

    column_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    header: str = Field(min_length=1)


class StructuredTableRowRequest(_AppModel):
    """One table row. Missing cells stay missing — never invented."""

    # KEY_VALUE / RECORD: column_id → value (None = missing)
    cells: dict[str, str | None] = Field(default_factory=dict)
    # COMPARISON: parameter label + parallel option values
    parameter: str | None = None
    option_values: tuple[str | None, ...] = ()
    provenance: TableValueProvenance
    cell_provenance: dict[str, TableValueProvenance] = Field(default_factory=dict)


class StructuredTableRequest(_AppModel):
    """Application TableIntent: explicit tabular representation request.

    Style, widths, fonts, borders, OOXML, and insertion geometry are forbidden
    here (``extra=forbid``). The package policy resolves those.
    """

    requested: bool
    table_type: TableTypeName | None = None
    title: str | None = None
    target_semantic_section: str = Field(min_length=1)
    columns: tuple[StructuredTableColumnRequest, ...] = ()
    rows: tuple[StructuredTableRowRequest, ...] = ()
    option_headers: tuple[str, ...] = ()
    source_collection: str | None = None


# Alias for callers that prefer the intent name from the product brief.
TableIntent = StructuredTableRequest


class PackageStructuredTablePolicy(_AppModel):
    """Package-approved table destination. Owns style, anchor, and capacity."""

    semantic_section: str = Field(min_length=1)
    slot_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    binding_id: str = Field(pattern=r"^binding_[0-9]{3,}$")
    # True when the package semantic contract declares this field table-rendered
    # even without an explicit user request.
    table_rendered_by_default: bool = False
    # StructuredTableV1 locator dump from BindingIR (package-owned).
    locator: dict[str, Any]


class CellProvenanceRecord(_AppModel):
    table_id: str
    row_index: int
    column_id: str
    value: str
    provenance: TableValueProvenance


class ActivatedStructuredTable(_AppModel):
    """One table approved for STRUCTURED_TABLE_V1 assembly."""

    binding_id: str
    slot_id: str
    table_id: str
    table_type: TableTypeName
    collection_path: str
    title: str | None = None
    assembly_payload: dict[str, Any]
    provenance: tuple[CellProvenanceRecord, ...] = ()
    authorization: Literal["USER_EXPLICIT_REQUEST", "PACKAGE_TABLE_RENDERED"] = (
        "USER_EXPLICIT_REQUEST"
    )


class SkippedStructuredTable(_AppModel):
    semantic_section: str
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)


class ResolvedStructuredTablePlan(_AppModel):
    """Deterministic plan ready for TemplatePublisher assembly_facts."""

    activated: tuple[ActivatedStructuredTable, ...] = ()
    skipped: tuple[SkippedStructuredTable, ...] = ()
    assembly_facts: dict[str, Any] = Field(default_factory=dict)
    provenance: tuple[CellProvenanceRecord, ...] = ()
