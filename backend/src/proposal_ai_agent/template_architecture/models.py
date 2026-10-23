"""Schema-backed contracts for compiled, immutable template intelligence."""

from __future__ import annotations

from enum import Enum
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


SHA256_PATTERN = r"^[0-9a-fA-F]{64}$"


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RegistrationStatus(str, Enum):
    DRAFT = "DRAFT"
    APPROVED = "APPROVED"


class HumanReviewStatus(str, Enum):
    APPROVED = "APPROVED"
    PENDING_HUMAN_REVIEW = "PENDING_HUMAN_REVIEW"


class ContentType(str, Enum):
    NARRATIVE = "narrative"
    SCALAR = "scalar"
    TABLE = "table"


class CoverageProvenance(str, Enum):
    STRUCTURAL_OR_ROUTING = "STRUCTURAL_OR_ROUTING"
    EVIDENCE_SEMANTIC = "EVIDENCE_SEMANTIC"


class DestinationClassification(str, Enum):
    DIRECT_FACT = "DIRECT_FACT"
    NARRATIVE = "NARRATIVE"


class RenderShape(str, Enum):
    SCALAR = "SCALAR"
    FORMATTED_SCALAR = "FORMATTED_SCALAR"
    TITLE_LINE = "TITLE_LINE"
    NARRATIVE_PARAGRAPHS = "NARRATIVE_PARAGRAPHS"
    BULLET_PARAGRAPHS = "BULLET_PARAGRAPHS"
    NUMBERED_PARAGRAPHS = "NUMBERED_PARAGRAPHS"
    ORDERED_PARAGRAPHS = "ORDERED_PARAGRAPHS"
    REFERENCE_PARAGRAPHS = "REFERENCE_PARAGRAPHS"


class SelectorStrategy(str, Enum):
    EXACT = "EXACT"
    REUSE = "REUSE"
    DERIVED = "DERIVED"


class DeterministicSelector(FrozenModel):
    strategy: SelectorStrategy
    fact_paths: tuple[str, ...] = Field(min_length=1)
    derivation_id: str | None = None

    @model_validator(mode="after")
    def validate_derivation(self) -> "DeterministicSelector":
        if len(self.fact_paths) != len(set(self.fact_paths)):
            raise ValueError("deterministic selector paths must be unique")
        if self.strategy is SelectorStrategy.DERIVED and not self.derivation_id:
            raise ValueError("derived selector requires a derivation_id")
        if self.strategy is not SelectorStrategy.DERIVED and self.derivation_id is not None:
            raise ValueError("only a derived selector may declare a derivation_id")
        return self


class GenerationBlockContract(FrozenModel):
    block_id: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    destination_slot_ids: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_destinations(self) -> "GenerationBlockContract":
        if len(self.destination_slot_ids) != len(set(self.destination_slot_ids)):
            raise ValueError("generation block destinations must be unique")
        return self


class TemplateIdentity(FrozenModel):
    template_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    template_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    template_hash: str = Field(pattern=SHA256_PATTERN)
    registration_status: RegistrationStatus
    created_at: str
    source_template_filename: str
    review_version: str | None = None
    certification_ledger_hash: str | None = None
    certified_at: str | None = None
    reviewer: str | None = None
    human_review_status: HumanReviewStatus | None = None
    pending_review_scope: str | None = None
    approval_evidence_version: str | None = Field(
        default=None, pattern=r"^\d+\.\d+\.\d+$"
    )

    @field_validator("source_template_filename")
    @classmethod
    def validate_filename(cls, value: str) -> str:
        if not value.lower().endswith(".docx") or "/" in value or "\\" in value:
            raise ValueError("source template filename must be one DOCX filename")
        return value

    @field_validator("certification_ledger_hash")
    @classmethod
    def validate_ledger_hash(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if re.fullmatch(SHA256_PATTERN, value) is None:
            raise ValueError("certification ledger hash must be SHA-256 hex")
        return value

    @model_validator(mode="after")
    def validate_governance_evidence(self) -> "TemplateIdentity":
        if self.reviewer == HumanReviewStatus.PENDING_HUMAN_REVIEW.value:
            raise ValueError(
                "reviewer must identify a reviewer; pending review belongs in human_review_status"
            )
        if self.human_review_status is HumanReviewStatus.PENDING_HUMAN_REVIEW:
            if self.registration_status is not RegistrationStatus.APPROVED:
                raise ValueError("pending amendment review is only valid on an approved base")
            if not (
                self.reviewer
                and self.certification_ledger_hash
                and self.pending_review_scope
                and self.approval_evidence_version
            ):
                raise ValueError(
                    "pending amendment review requires inherited approval evidence and scope"
                )
        if self.pending_review_scope and (
            self.human_review_status is not HumanReviewStatus.PENDING_HUMAN_REVIEW
        ):
            raise ValueError("pending_review_scope requires pending human review status")
        return self


class HeadingIR(FrozenModel):
    heading_id: str
    text: str
    level: int
    parent_heading_id: str | None = None
    body_index: int
    style: str | None = None


class ParagraphRegionIR(FrozenModel):
    region_id: str
    package_part: str
    body_index: int
    text: str
    style: str | None = None
    section_index: int = 0
    fixed: bool = True
    writable_candidate: bool = False
    preceding_heading_id: str | None = None
    fingerprint: str


class TableIR(FrozenModel):
    table_id: str
    package_part: str
    body_index: int
    rows: int
    columns: int
    cell_text: tuple[tuple[str, ...], ...]
    fingerprint: str


class SectionIR(FrozenModel):
    section_id: str
    start_body_index: int
    end_body_index: int


class HeaderFooterIR(FrozenModel):
    package_part: str
    kind: str
    text: str
    fingerprint: str


class StructuralIR(FrozenModel):
    headings: tuple[HeadingIR, ...]
    paragraph_regions: tuple[ParagraphRegionIR, ...]
    tables: tuple[TableIR, ...]
    sections: tuple[SectionIR, ...]
    headers_footers: tuple[HeaderFooterIR, ...] = ()

    @property
    def writable_regions(self) -> tuple[ParagraphRegionIR, ...]:
        return tuple(item for item in self.paragraph_regions if item.writable_candidate)


class LengthContract(FrozenModel):
    min_words: int = Field(ge=0)
    preferred_words: int = Field(ge=0)
    max_words: int = Field(ge=0)

    @model_validator(mode="after")
    def ordered(self) -> "LengthContract":
        if not self.min_words <= self.preferred_words <= self.max_words:
            raise ValueError("word limits must be ordered")
        return self


class ParagraphContract(FrozenModel):
    min: int = Field(ge=1)
    preferred: int = Field(ge=1)
    max: int = Field(ge=1)

    @model_validator(mode="after")
    def ordered(self) -> "ParagraphContract":
        if not self.min <= self.preferred <= self.max:
            raise ValueError("paragraph limits must be ordered")
        return self


class SemanticSectionIR(FrozenModel):
    slot_id: str
    display_name: str
    semantic_role: str
    content_type: ContentType
    purpose: str
    required_facts: tuple[str, ...]
    coverage_requirements: tuple[str, ...]
    coverage_evidence_paths: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    coverage_provenance: dict[str, CoverageProvenance] = Field(default_factory=dict)
    expected_output_type: str
    depends_on: tuple[str, ...] = ()
    classification: DestinationClassification | None = None
    selector: DeterministicSelector | None = None
    render_shape: RenderShape | None = None
    review_required: bool | None = None
    delivery_required: bool | None = None
    generation_block_id: str | None = None
    soft_length_guidance: bool = False
    target_words: int | None = Field(default=None, ge=1)


class SemanticIR(FrozenModel):
    sections: tuple[SemanticSectionIR, ...]
    contract_version: Literal["1", "2"] = "1"
    generation_blocks: tuple[GenerationBlockContract, ...] = ()

    @model_validator(mode="after")
    def validate_contract(self) -> "SemanticIR":
        if self.contract_version == "1":
            if self.generation_blocks or any(
                item.classification is not None
                or item.selector is not None
                or item.render_shape is not None
                or item.review_required is not None
                or item.delivery_required is not None
                or item.generation_block_id is not None
                or item.soft_length_guidance
                or item.target_words is not None
                for item in self.sections
            ):
                raise ValueError("version-1 semantic IR cannot contain version-2 fields")
            return self

        slot_ids = {item.slot_id for item in self.sections}
        narrative_ids = {
            item.slot_id for item in self.sections
            if item.classification is DestinationClassification.NARRATIVE
        }
        direct_ids = {
            item.slot_id for item in self.sections
            if item.classification is DestinationClassification.DIRECT_FACT
        }
        if narrative_ids | direct_ids != slot_ids or narrative_ids & direct_ids:
            raise ValueError("version-2 destinations require exactly one classification")
        for item in self.sections:
            if item.render_shape is None or item.review_required is None or item.delivery_required is None:
                raise ValueError("version-2 destination metadata is incomplete")
            if item.classification is DestinationClassification.DIRECT_FACT:
                if item.selector is None or item.generation_block_id is not None:
                    raise ValueError("DIRECT_FACT requires a selector and no generation block")
                if item.content_type is ContentType.NARRATIVE:
                    raise ValueError("DIRECT_FACT cannot use narrative content type")
            else:
                if item.selector is not None or not item.generation_block_id:
                    raise ValueError("NARRATIVE requires exactly one generation block and no selector")
                if item.content_type is not ContentType.NARRATIVE:
                    raise ValueError("NARRATIVE classification requires narrative content type")

        block_ids = tuple(item.block_id for item in self.generation_blocks)
        if len(block_ids) != len(set(block_ids)):
            raise ValueError("generation block IDs must be unique")
        assigned = tuple(
            slot_id
            for block in self.generation_blocks
            for slot_id in block.destination_slot_ids
        )
        if len(assigned) != len(set(assigned)) or set(assigned) != narrative_ids:
            raise ValueError("every narrative destination must belong to exactly one block")
        if any(slot_id not in slot_ids for slot_id in assigned):
            raise ValueError("generation block contains an unknown destination")
        declared = {
            item.slot_id: item.generation_block_id
            for item in self.sections if item.classification is DestinationClassification.NARRATIVE
        }
        if any(declared[slot_id] != block.block_id for block in self.generation_blocks for slot_id in block.destination_slot_ids):
            raise ValueError("section and block generation ownership disagree")
        return self


class BindingIR(FrozenModel):
    binding_id: str = Field(pattern=r"^binding_[0-9]{3,}$")
    slot_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    package_part: str
    locator_type: Literal[
        "TABLE_CELL", "TEXT", "EMPTY_PARAGRAPH", "SECTION_BODY_PARAGRAPH",
        "INLINE_TEXT_PLACEHOLDER", "ALTERNATE_CONTENT_MIRRORED_INLINE",
        "NAMED_TOKEN", "REPEAT_TABLE_ROW_V1", "REPEAT_SECTION_GROUP_V1",
        "STRUCTURED_TABLE_V1",
    ]
    locator: dict[str, Any]
    operation: Literal[
        "FILL_EXISTING_EMPTY_TABLE_CELL", "REPLACE_EXISTING_TEXT",
        "FILL_EXISTING_EMPTY_PARAGRAPH", "FILL_INLINE_PLACEHOLDER",
        "REPLACE_NAMED_TOKEN", "REPEAT_TABLE_ROW_V1", "REPEAT_SECTION_GROUP_V1",
        "STRUCTURED_TABLE_V1",
    ]
    expected_current_state: Literal[
        "EMPTY_TABLE_CELL", "EXACT_TEXT", "EMPTY_PARAGRAPH", "INLINE_PLACEHOLDER",
        "NAMED_TOKEN", "CERTIFIED_PROTOTYPE_ROW", "CERTIFIED_PROTOTYPE_SECTION_GROUP",
        "CERTIFIED_TABLE_ANCHOR",
    ]
    value_owner: Literal["APPLICATION_OWNED", "USER_FACT", "LLM_WORDING"]
    visual_overflow_policy: Literal["ALLOW_NATURAL_REFLOW", "FAIL_ON_VISUAL_OVERFLOW"]
    alignment_policy: Literal["PRESERVE_EXISTING", "JUSTIFY_NARRATIVE"]
    expected_render_shape: RenderShape | None = None

    @model_validator(mode="after")
    def validate_frozen_locator(self) -> "BindingIR":
        from .named_token import is_allowed_package_part

        if self.locator_type == "REPEAT_TABLE_ROW_V1":
            from .assembly_contracts import RepeatRowV1
            rule = RepeatRowV1.model_validate(self.locator)
            if (self.operation, self.expected_current_state, self.value_owner) != (
                "REPEAT_TABLE_ROW_V1", "CERTIFIED_PROTOTYPE_ROW", "USER_FACT"
            ):
                raise ValueError("repeat rows require deterministic USER_FACT authority")
            if rule.package_part != self.package_part or not is_allowed_package_part(self.package_part):
                raise ValueError("repeat package part is inconsistent")
            if self.alignment_policy != "PRESERVE_EXISTING":
                raise ValueError("repeat alignment must use explicit cell rules")
            return self
        if self.locator_type == "REPEAT_SECTION_GROUP_V1":
            from .assembly_contracts import RepeatSectionGroupV1
            rule = RepeatSectionGroupV1.model_validate(self.locator)
            if rule.schema_version not in {"REPEAT_SECTION_GROUP_V1", "MODULE_COLLECTION_V1"}:
                raise ValueError("unsupported section group schema")
            if (self.operation, self.expected_current_state, self.value_owner) != (
                "REPEAT_SECTION_GROUP_V1", "CERTIFIED_PROTOTYPE_SECTION_GROUP", "USER_FACT"
            ):
                raise ValueError("section groups require deterministic USER_FACT authority")
            if rule.package_part != self.package_part or not is_allowed_package_part(self.package_part):
                raise ValueError("section group package part is inconsistent")
            if self.alignment_policy != "PRESERVE_EXISTING":
                raise ValueError("section group alignment must preserve certified styles")
            return self
        if self.locator_type == "STRUCTURED_TABLE_V1":
            from .assembly_contracts import StructuredTableV1
            rule = StructuredTableV1.model_validate(self.locator)
            if (self.operation, self.expected_current_state, self.value_owner) != (
                "STRUCTURED_TABLE_V1", "CERTIFIED_TABLE_ANCHOR", "USER_FACT"
            ):
                raise ValueError("structured tables require deterministic USER_FACT authority")
            if rule.package_part != self.package_part or not is_allowed_package_part(self.package_part):
                raise ValueError("structured table package part is inconsistent")
            if self.alignment_policy != "PRESERVE_EXISTING":
                raise ValueError("structured table alignment must preserve certified styles")
            return self
        if "polish_v1" in self.locator:
            from .assembly_contracts import PolishV1
            PolishV1.model_validate(self.locator["polish_v1"])
            if self.locator_type == 'ALTERNATE_CONTENT_MIRRORED_INLINE':
                raise ValueError('mirrored inline polish is not certified in V1')

        fields = {
            "TABLE_CELL": {
                "package_part", "table_index", "table_sha256", "row_count", "column_count",
                "row_index", "column_index", "contextual_label", "expected_table_text",
            },
            "TEXT": {
                "package_part", "expected_text", "occurrence_count", "expected_run_text",
                "parent_table_sha256", "expected_cell_paragraph_text", "preceding_body_text",
                "following_body_text", "following_paragraph_has_page_break", "target_run_index",
            },
            "EMPTY_PARAGRAPH": {
                "package_part", "paragraph_sha256", "preceding_heading", "following_text",
                "expected_run_structure", "expected_style", "page_break_run_index", "page_break_type",
            },
            "SECTION_BODY_PARAGRAPH": {
                "package_part", "body_child_index", "paragraph_sha256",
                "preceding_heading_body_child_index", "preceding_heading",
                "following_boundary_body_child_index", "following_boundary_text",
                "following_boundary_sha256", "expected_style", "expected_run_structure",
            },
            "INLINE_TEXT_PLACEHOLDER": {
                "package_part", "body_child_index", "paragraph_sha256", "visible_fixed_prefix",
                "xml_fixed_prefix", "placeholder_representation", "fixed_suffix", "occurrence_count",
                "placeholder_run_indices", "placeholder_text_node_indices", "run_property_hashes",
                "paragraph_property_hash", "numbering_label", "visual_capacity_points",
                "minimum_length", "maximum_length", "maximum_words", "allowed_character_policy",
                "required_value_type", "grounding_source", "fallback_behavior",
            },
            "ALTERNATE_CONTENT_MIRRORED_INLINE": {
                "package_part", "body_child_index", "owning_paragraph_sha256",
                "alternate_content_xpath", "alternate_content_sha256",
                "expected_alternate_content_count", "expected_choice_count",
                "expected_fallback_count", "choice_target_xpath", "fallback_target_xpath",
                "choice_paragraph_sha256", "fallback_paragraph_sha256",
                "choice_run_property_hash", "fallback_run_property_hash", "expected_prefix",
                "expected_suffix", "placeholder_representation", "semantic_slot_id",
                "source_template_sha256", "visual_capacity_points", "minimum_length",
                "maximum_length", "maximum_words", "allowed_character_policy",
                "required_value_type", "grounding_source", "fallback_behavior",
            },
            "NAMED_TOKEN": {
                "package_part", "token_id", "token_syntax", "story", "occurrence_index",
                "occurrence_count", "textbox_index", "preceding_visible_text",
                "following_visible_text", "replace_scope", "shared_value_group",
                "fallback_behavior", "source_template_sha256",
            },
        }
        if self.locator_type not in fields:
            raise ValueError("unsupported binding locator type")
        # Optional human-certified packing authority, covered by bindings.json's
        # package hash. It does not alter the physical insertion locator.
        packing_key = "certified_packable_region_id"
        if packing_key in self.locator:
            region = self.locator[packing_key]
            if not isinstance(region, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]{0,127}", region):
                raise ValueError("certified packable region ID must be a nonempty identifier")
        decision = self.locator.get("table_decision")
        if decision is not None and decision not in {"UNDECIDED", "SCALAR", "REPEAT"}:
            raise ValueError("table_decision must be UNDECIDED, SCALAR, or REPEAT")
        if set(self.locator) - {packing_key, "polish_v1", "table_decision"} != fields[self.locator_type]:
            raise ValueError("binding locator fields do not match its declared type")
        if self.locator.get("package_part") != self.package_part or not is_allowed_package_part(self.package_part):
            raise ValueError("binding package part is inconsistent or unsupported")
        expected = {
            "TABLE_CELL": ("FILL_EXISTING_EMPTY_TABLE_CELL", "EMPTY_TABLE_CELL"),
            "TEXT": ("REPLACE_EXISTING_TEXT", "EXACT_TEXT"),
            "EMPTY_PARAGRAPH": ("FILL_EXISTING_EMPTY_PARAGRAPH", "EMPTY_PARAGRAPH"),
            "SECTION_BODY_PARAGRAPH": ("FILL_EXISTING_EMPTY_PARAGRAPH", "EMPTY_PARAGRAPH"),
            "INLINE_TEXT_PLACEHOLDER": ("FILL_INLINE_PLACEHOLDER", "INLINE_PLACEHOLDER"),
            "ALTERNATE_CONTENT_MIRRORED_INLINE": ("FILL_INLINE_PLACEHOLDER", "INLINE_PLACEHOLDER"),
            "NAMED_TOKEN": ("REPLACE_NAMED_TOKEN", "NAMED_TOKEN"),
        }[self.locator_type]
        if (self.operation, self.expected_current_state) != expected:
            raise ValueError("binding operation/state does not match locator type")
        if self.locator_type == "NAMED_TOKEN":
            if self.locator["token_syntax"] not in {"MUSTACHE", "BRACKET"}:
                raise ValueError("named token syntax must be MUSTACHE or BRACKET")
            if self.locator["story"] not in {"BODY", "HEADER", "FOOTER", "TEXTBOX"}:
                raise ValueError("named token story is unsupported")
            if self.locator["replace_scope"] not in {"ONE", "CERTIFIED_GROUP"}:
                raise ValueError("named token replace_scope is unsupported")
            if self.locator["fallback_behavior"] not in {"FAIL", "BLANK"}:
                raise ValueError("named token fallback_behavior is unsupported")
            if self.locator["shared_value_group"] is not None and (
                not isinstance(self.locator["shared_value_group"], str)
                or not self.locator["shared_value_group"].strip()
            ):
                raise ValueError("named token shared_value_group must be null or non-empty")
            if not isinstance(self.locator["token_id"], str) or not self.locator["token_id"]:
                raise ValueError("named token_id must be non-empty")
        for name, value in self.locator.items():
            if name.endswith("sha256") and value is not None:
                if not isinstance(value, str) or re.fullmatch(SHA256_PATTERN, value) is None:
                    raise ValueError(f"binding locator has invalid hash: {name}")
            if name.endswith("index") and value is not None and (not isinstance(value, int) or value < 0):
                raise ValueError(f"binding locator has invalid index: {name}")
        return self


class ApplicationValue(FrozenModel):
    """Certified deterministic rule; operands remain ProjectFacts paths."""
    strategy: Literal["METADATA", "CONSTANT", "SUM"]
    metadata_key: Literal["document_id", "document_number", "version_number", "issue", "revision", "date"] | None = None
    constant: str | None = None
    operand_paths: tuple[str, ...] = ()
    reconciliation_path: str | None = None

    @model_validator(mode="after")
    def check_rule(self):
        if self.strategy == "METADATA" and (not self.metadata_key or self.constant is not None or self.operand_paths):
            raise ValueError("metadata rule requires only a controlled metadata key")
        if self.strategy == "CONSTANT" and (not self.constant or self.metadata_key or self.operand_paths):
            raise ValueError("constant rule requires only a certified label")
        if self.strategy == "SUM" and (not self.operand_paths or len(set(self.operand_paths)) != len(self.operand_paths) or self.metadata_key or self.constant is not None):
            raise ValueError("sum requires distinct comparable operands")
        return self


class SlotFactPolicy(FrozenModel):
    # Defaults preserve existing packages. New certification must explicitly set
    # omission policy; a physical suffix alone never authorizes omission.
    collection_path: str | None = None
    row_index: int | None = Field(default=None, ge=0)
    scalar_separator: str | None = None
    omission_policy: Literal["NEEDS_INPUT", "BLANK_UNUSED_ROW", "BLANK_IF_MISSING"] = "NEEDS_INPUT"
    allow_na: bool = False
    authoring_family: str | None = None
    application_value: ApplicationValue | None = None
    # Each mandatory semantic coverage concept must be justified by paths in
    # this destination's own required_facts. Historical packages omit this;
    # new approval is enforced by the coverage certification gate.
    coverage_evidence_paths: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    coverage_provenance: dict[str, CoverageProvenance] = Field(default_factory=dict)


class SlotContract(SlotFactPolicy):
    slot_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    display_name: str
    semantic_role: str
    content_type: ContentType
    purpose: str
    required_facts: tuple[str, ...]
    coverage_requirements: tuple[str, ...]
    length: LengthContract
    paragraphs: ParagraphContract
    depends_on: tuple[str, ...] = ()
    binding_id: str
    required: bool = True
    additional_binding_ids: tuple[str, ...] = ()
    capacity_items: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_slot_shape(self) -> "SlotContract":
        if not self.display_name.strip() or not self.purpose.strip():
            raise ValueError("slot display name and purpose must be non-empty")
        if self.row_index is not None and not self.collection_path:
            raise ValueError("row projection requires source collection identity")
        if self.omission_policy != "NEEDS_INPUT" and self.required:
            raise ValueError("required destinations cannot have a blank omission policy")
        if self.omission_policy == "BLANK_UNUSED_ROW" and self.row_index is None:
            raise ValueError("unused row omission requires an explicit logical row")
        if len(self.coverage_requirements) != len(set(self.coverage_requirements)):
            raise ValueError("slot coverage requirements must be unique")
        if set(self.coverage_evidence_paths) - set(self.coverage_requirements):
            raise ValueError("coverage evidence cannot reference an undeclared requirement")
        if set(self.coverage_provenance) - set(self.coverage_requirements):
            raise ValueError("coverage provenance cannot reference an undeclared requirement")
        if any(
            not paths or len(paths) != len(set(paths))
            for paths in self.coverage_evidence_paths.values()
        ):
            raise ValueError("coverage evidence paths must be non-empty and unique")
        if len(self.required_facts) != len(set(self.required_facts)):
            raise ValueError("slot required facts must be unique")
        if len(self.depends_on) != len(set(self.depends_on)):
            raise ValueError("slot dependencies must be unique")
        if self.content_type is not ContentType.NARRATIVE and self.paragraphs != ParagraphContract(min=1, preferred=1, max=1):
            raise ValueError("non-narrative slots must use one paragraph")
        if self.binding_id in self.additional_binding_ids:
            raise ValueError("additional binding IDs must not repeat the primary binding")
        if len(self.additional_binding_ids) != len(set(self.additional_binding_ids)):
            raise ValueError("additional binding IDs must be unique")
        return self


class ReviewedSlot(SlotFactPolicy):
    slot_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    display_name: str
    semantic_role: str
    content_type: ContentType
    purpose: str
    required_facts: tuple[str, ...]
    coverage_requirements: tuple[str, ...]
    length: LengthContract
    paragraphs: ParagraphContract
    binding: BindingIR
    required: bool = True
    # False until a reviewer explicitly chooses required or optional.
    requirement_classified: bool = False
    depends_on: tuple[str, ...] = ()
    additional_bindings: tuple[BindingIR, ...] = ()
    capacity_items: int | None = Field(default=None, ge=1)
    classification: DestinationClassification | None = None
    selector: DeterministicSelector | None = None
    render_shape: RenderShape | None = None
    review_required: bool | None = None
    delivery_required: bool | None = None
    generation_block_id: str | None = None
    soft_length_guidance: bool = False
    target_words: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_binding_identity(self) -> "ReviewedSlot":
        if self.binding.slot_id != self.slot_id:
            raise ValueError("reviewed slot and binding disagree")
        if any(item.slot_id != self.slot_id for item in self.additional_bindings):
            raise ValueError("additional reviewed bindings must share the slot_id")
        extra_ids = tuple(item.binding_id for item in self.additional_bindings)
        if self.binding.binding_id in extra_ids or len(extra_ids) != len(set(extra_ids)):
            raise ValueError("additional reviewed bindings must be unique")
        SlotContract(
            slot_id=self.slot_id, display_name=self.display_name,
            semantic_role=self.semantic_role, content_type=self.content_type,
            purpose=self.purpose, required_facts=self.required_facts,
            coverage_requirements=self.coverage_requirements, length=self.length,
            paragraphs=self.paragraphs, depends_on=self.depends_on,
            binding_id=self.binding.binding_id, required=self.required,
            additional_binding_ids=extra_ids,
            capacity_items=self.capacity_items,
            **self.model_dump(include=set(SlotFactPolicy.model_fields)),
        )
        return self


class InputFieldContract(FrozenModel):
    """Package-owned JSON shape. Required presence is owned by destinations.

    `json` is the compatibility leaf for old packages without declared types.
    No coercion, defaults, or factual values are synthesized by this contract.
    """

    kind: Literal["object", "array", "string", "number", "integer", "boolean", "json"]
    properties: dict[str, InputFieldContract] = Field(default_factory=dict)
    items: InputFieldContract | None = None
    allowed_values: tuple[str | int | float | bool, ...] | None = None
    additional_properties: bool = False

    @model_validator(mode="after")
    def coherent_shape(self) -> "InputFieldContract":
        if self.kind != "object" and (self.properties or self.additional_properties):
            raise ValueError("only object contracts declare properties")
        if (self.kind == "array") != (self.items is not None):
            raise ValueError("only array contracts require items")
        if self.allowed_values is not None and self.kind in {"object", "array", "json"}:
            raise ValueError("allowed values require an atomic type")
        return self


class TemplateReview(FrozenModel):
    template_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    template_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    source_template_hash: str = Field(pattern=SHA256_PATTERN)
    reviewed_slots: tuple[ReviewedSlot, ...] = Field(min_length=1)
    input_contract: InputFieldContract | None = None
    assembly_bindings: tuple[BindingIR, ...] = ()
    contract_version: Literal["1", "2"] = "1"
    generation_blocks: tuple[GenerationBlockContract, ...] = ()
    toc_human_update_required: bool = False

    @model_validator(mode="after")
    def validate_review(self) -> "TemplateReview":
        slot_ids = tuple(item.slot_id for item in self.reviewed_slots)
        binding_ids: list[str] = []
        for item in self.reviewed_slots:
            binding_ids.append(item.binding.binding_id)
            binding_ids.extend(binding.binding_id for binding in item.additional_bindings)
        allowed_assembly = {"REPEAT_TABLE_ROW_V1", "REPEAT_SECTION_GROUP_V1", "STRUCTURED_TABLE_V1"}
        if any(b.operation not in allowed_assembly for b in self.assembly_bindings):
            raise ValueError("assembly bindings must declare a certified assembly operation")
        binding_ids.extend(b.binding_id for b in self.assembly_bindings)
        if set(slot_ids) & {b.slot_id for b in self.assembly_bindings}:
            raise ValueError("assembly destination IDs must be separate from prose slots")
        if len(slot_ids) != len(set(slot_ids)) or len(binding_ids) != len(set(binding_ids)):
            raise ValueError("reviewed slot and binding IDs must be unique")
        if any(not set(item.depends_on) <= set(slot_ids) for item in self.reviewed_slots):
            raise ValueError("reviewed slot dependency is unknown")
        for item in self.reviewed_slots:
            frozen_hash = item.binding.locator.get("source_template_sha256")
            if frozen_hash is not None and frozen_hash.lower() != self.source_template_hash.lower():
                raise ValueError("reviewed binding source hash differs from review identity")
        if self.contract_version == "2":
            # Validate exactly the reviewer-owned v2 graph before compilation.
            SemanticIR(
                contract_version="2", generation_blocks=self.generation_blocks,
                sections=tuple(SemanticSectionIR(
                    slot_id=item.slot_id, display_name=item.display_name,
                    semantic_role=item.semantic_role, content_type=item.content_type,
                    purpose=item.purpose, required_facts=item.required_facts,
                    coverage_requirements=item.coverage_requirements,
                    expected_output_type="reviewed destination", depends_on=item.depends_on,
                    **item.model_dump(include={"classification", "selector", "render_shape",
                        "review_required", "delivery_required", "generation_block_id",
                        "soft_length_guidance", "target_words"}),
                ) for item in self.reviewed_slots),
            )
        elif self.generation_blocks:
            raise ValueError("version-1 reviews cannot declare version-2 blocks")
        return self


class TemplateRequirements(FrozenModel):
    input_contract: InputFieldContract | None = None
    required_slot_ids: tuple[str, ...]
    optional_slot_ids: tuple[str, ...]
    contract_version: Literal["1", "2"] = "1"
    review_required_slot_ids: tuple[str, ...] = ()
    delivery_required_slot_ids: tuple[str, ...] = ()
    na_exception_slot_ids: tuple[str, ...] = ()
    needs_input_marker: str = "NEEDS_INPUT:{destination}"
    generation_failed_marker: str = "GENERATION_FAILED:{destination}"
    toc_human_update_required: bool = False

    @model_validator(mode="after")
    def validate_unique_partition(self) -> "TemplateRequirements":
        combined = self.required_slot_ids + self.optional_slot_ids
        if len(combined) != len(set(combined)):
            raise ValueError("required and optional slot IDs must form a unique partition")
        if self.contract_version == "1":
            if (
                self.review_required_slot_ids or self.delivery_required_slot_ids
                or self.na_exception_slot_ids or self.toc_human_update_required
            ):
                raise ValueError("version-1 requirements cannot contain version-2 rules")
            return self
        all_slots = set(combined)
        if set(self.review_required_slot_ids) != all_slots:
            raise ValueError("version-2 review requirements must cover every slot")
        if set(self.delivery_required_slot_ids) != all_slots:
            raise ValueError("version-2 delivery requirements must cover every slot")
        if not set(self.na_exception_slot_ids) <= all_slots:
            raise ValueError("N/A exception references an unknown slot")
        for marker in (self.needs_input_marker, self.generation_failed_marker):
            if marker.count("{destination}") != 1:
                raise ValueError("diagnostic marker must contain one destination placeholder")
        if not self.toc_human_update_required:
            raise ValueError("version-2 delivery requires human TOC update")
        return self


class SelectorResolutionReference(FrozenModel):
    """Hash anchor required when a package corrects certified selectors."""

    replaces_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    decision_path: str = Field(min_length=1)
    decision_hash: str = Field(pattern=SHA256_PATTERN)

    @field_validator("decision_path")
    @classmethod
    def validate_decision_path(cls, value: str) -> str:
        path = value.replace("\\", "/")
        if path.startswith("/") or ".." in path.split("/"):
            raise ValueError("selector-resolution decision path must be repository-relative")
        return path


class CoverageResolutionReference(FrozenModel):
    """Hash anchor required when certified coverage metadata is corrected."""

    replaces_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    decision_path: str = Field(min_length=1)
    decision_hash: str = Field(pattern=SHA256_PATTERN)

    @field_validator("decision_path")
    @classmethod
    def validate_decision_path(cls, value: str) -> str:
        path = value.replace("\\", "/")
        if path.startswith("/") or ".." in path.split("/"):
            raise ValueError("coverage-resolution decision path must be repository-relative")
        return path


class TemplateManifest(FrozenModel):
    identity: TemplateIdentity
    prompt_contract_version: str = Field(default="1", pattern=r"^[1-9][0-9]*$")
    package_contract_version: Literal["1", "2"] = "1"
    package_hash_version: Literal["1", "2"] = "1"
    artifact_hashes: dict[str, str]
    selector_resolution: SelectorResolutionReference | None = None
    coverage_resolution: CoverageResolutionReference | None = None
    package_hash: str = Field(pattern=SHA256_PATTERN)

    @field_validator("artifact_hashes")
    @classmethod
    def validate_artifact_hashes(cls, value: dict[str, str]) -> dict[str, str]:
        if not value or any(re.fullmatch(SHA256_PATTERN, digest) is None for digest in value.values()):
            raise ValueError("manifest artifact hashes must be SHA-256 values")
        return value


class VerifiedFactRenderItem(FrozenModel):
    label: str = Field(min_length=1)
    value: str = Field(min_length=1)


class PromptRenderInput(FrozenModel):
    section_display_name: str = Field(min_length=1)
    semantic_purpose: str = Field(min_length=1)
    required_coverage: tuple[str, ...]
    verified_facts: tuple[VerifiedFactRenderItem, ...]
    minimum_words: int = Field(ge=0)
    preferred_words: int = Field(ge=0)
    maximum_words: int = Field(ge=0)
    preferred_min_words: int | None = Field(default=None, ge=0)
    preferred_max_words: int | None = Field(default=None, ge=0)
    minimum_paragraphs: int = Field(ge=1)
    preferred_paragraphs: int = Field(ge=1)
    maximum_paragraphs: int = Field(ge=1)
    output_preamble: str = Field(min_length=1)
    output_style_requirements: tuple[str, ...] = Field(min_length=1)
    grounding_policy: tuple[str, ...] = Field(min_length=1)
    craft_requirements: tuple[str, ...] = ()
    style_guidance_block: str | None = None

    @model_validator(mode="after")
    def validate_ranges(self) -> "PromptRenderInput":
        if not self.minimum_words <= self.preferred_words <= self.maximum_words:
            raise ValueError("render word limits must be ordered")
        if not self.minimum_paragraphs <= self.preferred_paragraphs <= self.maximum_paragraphs:
            raise ValueError("render paragraph limits must be ordered")
        if (
            self.preferred_min_words is not None
            and self.preferred_max_words is not None
            and not self.preferred_min_words <= self.preferred_max_words
        ):
            raise ValueError("preferred word range must be ordered")
        return self


class PromptRenderResult(FrozenModel):
    policy_id: str = Field(min_length=1)
    system_prompt: str = Field(min_length=1)
    user_prompt: str = Field(min_length=1)


class TemplatePackage(FrozenModel):
    manifest: TemplateManifest
    structural_ir: StructuralIR
    semantic_ir: SemanticIR
    slot_contracts: tuple[SlotContract, ...]
    bindings: tuple[BindingIR, ...]
    requirements: TemplateRequirements
    package_directory: str

    @model_validator(mode="after")
    def validate_isolation(self) -> "TemplatePackage":
        slot_ids = tuple(item.slot_id for item in self.slot_contracts)
        binding_ids = tuple(item.binding_id for item in self.bindings)
        if len(slot_ids) != len(set(slot_ids)):
            raise ValueError("slot IDs must be unique within a template package")
        if len(binding_ids) != len(set(binding_ids)):
            raise ValueError("binding IDs must be unique within a template package")
        if {item.slot_id for item in self.semantic_ir.sections} != set(slot_ids):
            raise ValueError("semantic IR and slot contracts disagree")
        semantic_by_slot = {item.slot_id: item for item in self.semantic_ir.sections}
        for slot in self.slot_contracts:
            semantic = semantic_by_slot[slot.slot_id]
            if (
                semantic.coverage_requirements != slot.coverage_requirements
                or semantic.coverage_evidence_paths != slot.coverage_evidence_paths
                or semantic.coverage_provenance != slot.coverage_provenance
            ):
                raise ValueError("semantic IR and slot coverage contracts disagree")
        assembly_ops = {"REPEAT_TABLE_ROW_V1", "REPEAT_SECTION_GROUP_V1", "STRUCTURED_TABLE_V1"}
        assembly = tuple(b for b in self.bindings if b.operation in assembly_ops)
        ordinary = tuple(b for b in self.bindings if b.operation not in assembly_ops)
        if len({b.slot_id for b in assembly}) != len(assembly) or set(slot_ids) & {b.slot_id for b in assembly}:
            raise ValueError("assembly destination IDs must be unique and separate")
        if {item.slot_id for item in ordinary} != set(slot_ids):
            raise ValueError("bindings and slot contracts disagree")
        referenced_bindings: list[str] = []
        for slot in self.slot_contracts:
            referenced_bindings.append(slot.binding_id)
            referenced_bindings.extend(slot.additional_binding_ids)
        if len(referenced_bindings) != len(set(referenced_bindings)):
            raise ValueError("slot binding references must be unique")
        if set(referenced_bindings) != {b.binding_id for b in ordinary}:
            raise ValueError("slot binding references are incomplete")
        if set(self.requirements.required_slot_ids) | set(self.requirements.optional_slot_ids) != set(slot_ids):
            raise ValueError("template requirements do not cover exactly the compiled slots")
        if any(not set(item.depends_on) <= set(slot_ids) for item in self.slot_contracts):
            raise ValueError("slot dependency references an unknown slot")
        if len(self.semantic_ir.sections) != len({item.slot_id for item in self.semantic_ir.sections}):
            raise ValueError("semantic section slot IDs must be unique")
        versions = {
            self.manifest.package_contract_version,
            self.semantic_ir.contract_version,
            self.requirements.contract_version,
        }
        if len(versions) != 1:
            raise ValueError("package contract versions disagree")
        for binding in self.bindings:
            frozen_hash = binding.locator.get("source_template_sha256")
            if frozen_hash is not None and frozen_hash.lower() != self.manifest.identity.template_hash.lower():
                raise ValueError("binding source hash differs from package identity")
        return self

    def slot(self, slot_id: str) -> SlotContract:
        matches = tuple(item for item in self.slot_contracts if item.slot_id == slot_id)
        if len(matches) != 1:
            raise KeyError(f"unknown slot for selected template package: {slot_id}")
        return matches[0]

    def binding(self, binding_id: str) -> BindingIR:
        matches = tuple(item for item in self.bindings if item.binding_id == binding_id)
        if len(matches) != 1:
            raise KeyError(f"unknown binding for selected template package: {binding_id}")
        return matches[0]

    def semantic_section(self, slot_id: str) -> SemanticSectionIR:
        matches = tuple(item for item in self.semantic_ir.sections if item.slot_id == slot_id)
        if len(matches) != 1:
            raise KeyError(f"unknown semantic section for selected template package: {slot_id}")
        return matches[0]


__all__ = [
    "BindingIR", "ContentType", "CoverageProvenance", "DestinationClassification", "DeterministicSelector",
    "GenerationBlockContract", "HeaderFooterIR", "HeadingIR", "LengthContract",
    "HumanReviewStatus", "ParagraphContract", "ParagraphRegionIR", "RegistrationStatus", "SectionIR",
    "CoverageResolutionReference", "RenderShape", "SelectorStrategy", "SemanticIR", "SemanticSectionIR",
    "SlotContract", "StructuralIR", "TableIR",
    "PromptRenderInput", "PromptRenderResult", "ReviewedSlot", "TemplateIdentity",
    "TemplateManifest", "TemplatePackage", "TemplateRequirements", "TemplateReview",
    "VerifiedFactRenderItem",
]
