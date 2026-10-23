"""Opt-in, package-owned assembly contracts. No provider or template policy."""
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class AssemblyContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PolishV1(AssemblyContract):
    version: Literal["DOCUMENT_POLISH_V1"] = "DOCUMENT_POLISH_V1"
    role: Literal["heading", "body", "cell"]
    max_spacing_twips: int | None = Field(default=None, ge=0, le=2880)
    horizontal: Literal["left", "center", "right"] | None = None
    vertical: Literal["top", "center", "bottom"] | None = None


class TableCellContentBudgetV1(AssemblyContract):
    """Opt-in reviewer limits. Preferred length never authorizes rewriting facts."""
    preferred_words: int | None = Field(default=None, strict=True, ge=0)
    max_words: int | None = Field(default=None, strict=True, ge=0)
    max_characters: int | None = Field(default=None, strict=True, ge=0)

    @model_validator(mode="after")
    def ordered(self):
        if self.preferred_words is not None and self.max_words is not None and self.preferred_words > self.max_words:
            raise ValueError("preferred words cannot exceed maximum")
        return self


class RepeatCellV1(AssemblyContract):
    cell_index: int = Field(ge=0)
    token: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_]+$")
    fixed_text: str | None = None
    item_path: str | None = None
    serial: bool = False
    none_text: str | None = None
    polish: PolishV1 | None = None
    content_budget: TableCellContentBudgetV1 | None = None

    @model_validator(mode="after")
    def exclusive_sources(self):
        if (self.token is None) == (self.fixed_text is None):
            raise ValueError("cell requires exactly one token or certified fixed text")
        if self.fixed_text is not None and not self.fixed_text.strip():
            raise ValueError("fixed text must be nonempty")
        if bool(self.item_path) == self.serial:
            raise ValueError("cell requires exactly one item path or serial mapping")
        if self.item_path and any(not p or p.strip() != p for p in self.item_path.split('.')):
            raise ValueError("invalid item path")
        return self


class RepeatRowV1(AssemblyContract):
    schema_version: Literal["REPEAT_TABLE_ROW_V1"]
    package_part: str
    table_index: int = Field(ge=0)
    table_label: str = Field(min_length=1)
    table_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    prototype_row_index: int = Field(ge=0)
    prototype_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    # Explicit certified contiguous body band replaced by the repeated prototype.
    replace_row_count: int = Field(default=1, ge=1)
    expected_cell_count: int = Field(ge=1)
    expected_structure: dict[str, Any]
    collection_path: str = Field(min_length=1)
    cells: tuple[RepeatCellV1, ...] = Field(min_length=1)
    serial_start: int = Field(default=1, ge=0)
    empty_policy: Literal["NEEDS_INPUT", "KEEP_PROTOTYPE_BLANK", "REMOVE_REPEAT_ROWS", "RENDER_NONE_ROW"] = "NEEDS_INPUT"
    # Package-declared only. The binder never infers splitting from row text or length.
    row_split_policy: Literal["INHERIT_TEMPLATE", "KEEP_ROW_TOGETHER", "ALLOW_ROW_SPLIT"] = "INHERIT_TEMPLATE"
    max_items: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def coherent_shape(self):
        if sorted(c.cell_index for c in self.cells) != list(range(self.expected_cell_count)):
            raise ValueError("exactly one mapping per physical cell is required")
        tokens = [c.token for c in self.cells if c.token]
        if len(tokens) != len(set(tokens)):
            raise ValueError("repeat tokens must be distinct")
        if any(not p or p.strip() != p for p in self.collection_path.split('.')):
            raise ValueError("invalid collection path")
        if self.empty_policy == "RENDER_NONE_ROW" and any(c.none_text is None for c in self.cells):
            raise ValueError("RENDER_NONE_ROW requires explicit package text for every cell")
        return self


class SectionNumberingV1(AssemblyContract):
    """Package-owned numbering. Never trusts prototype literal numbers."""

    parent_number: str = Field(min_length=1, pattern=r"^[0-9]+(?:\.[0-9]+)*$")
    group_heading_template: str = Field(default="{number} {title}")
    subsection_heading_template: str = Field(default="{number} {title}")


class SectionContentBindV1(AssemblyContract):
    """Rewrite one certified token or whole-node text inside the prototype range."""

    body_offset: int = Field(ge=0)
    token: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_]+$")
    item_path: str | None = None
    serial: bool = False
    join_with: str = "\n\n"
    optional: bool = False

    @model_validator(mode="after")
    def exclusive_sources(self):
        if bool(self.item_path) == self.serial:
            raise ValueError("content bind requires exactly one item path or serial mapping")
        if self.item_path and any(not p or p.strip() != p for p in self.item_path.split(".")):
            raise ValueError("invalid item path")
        return self


class SectionHeadingBindV1(AssemblyContract):
    body_offset: int = Field(ge=0)
    role: Literal["group", "subsection"]
    subsection_id: str | None = None
    title_item_path: str | None = None
    title_fixed: str | None = None
    token: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_]+$")

    @model_validator(mode="after")
    def coherent(self):
        if self.role == "subsection" and not self.subsection_id:
            raise ValueError("subsection heading requires subsection_id")
        if self.role == "group" and self.subsection_id is not None:
            raise ValueError("group heading cannot name a subsection")
        if (self.title_item_path is None) == (self.title_fixed is None):
            raise ValueError("heading requires exactly one title path or fixed title")
        if self.title_item_path and any(
            not p or p.strip() != p for p in self.title_item_path.split(".")
        ):
            raise ValueError("invalid title path")
        return self


class SectionSubsectionV1(AssemblyContract):
    subsection_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    label: str = Field(min_length=1)
    start_offset: int = Field(ge=0)
    end_offset: int = Field(ge=1)
    # Keep the subsection when any of these item-relative paths is populated.
    presence_paths: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def coherent_range(self):
        if self.end_offset <= self.start_offset:
            raise ValueError("subsection end_offset must be greater than start_offset")
        for path in self.presence_paths:
            if any(not p or p.strip() != p for p in path.split(".")):
                raise ValueError("invalid presence path")
        return self


class NestedSectionRepeatRowV1(AssemblyContract):
    """REPEAT_TABLE_ROW_V1 scoped to one table inside a section-group prototype.

    ``collection_path`` is resolved relative to each section item (not document root).
    ``table_body_offset`` is the prototype-group body offset of the ``w:tbl``.
    """

    schema_version: Literal["REPEAT_TABLE_ROW_V1"] = "REPEAT_TABLE_ROW_V1"
    table_body_offset: int = Field(ge=0)
    table_label: str = Field(min_length=1)
    table_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    prototype_row_index: int = Field(ge=0)
    prototype_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    replace_row_count: int = Field(default=1, ge=1)
    expected_cell_count: int = Field(ge=1)
    expected_structure: dict[str, Any]
    collection_path: str = Field(min_length=1)
    cells: tuple[RepeatCellV1, ...] = Field(min_length=1)
    serial_start: int = Field(default=1, ge=0)
    empty_policy: Literal[
        "NEEDS_INPUT", "KEEP_PROTOTYPE_BLANK", "REMOVE_REPEAT_ROWS", "RENDER_NONE_ROW"
    ] = "NEEDS_INPUT"
    row_split_policy: Literal["INHERIT_TEMPLATE", "KEEP_ROW_TOGETHER", "ALLOW_ROW_SPLIT"] = (
        "INHERIT_TEMPLATE"
    )
    max_items: int | None = Field(default=None, ge=1)
    # When set, nested rows run only if this subsection is kept for the instance.
    subsection_id: str | None = None

    @model_validator(mode="after")
    def coherent_shape(self):
        if sorted(c.cell_index for c in self.cells) != list(range(self.expected_cell_count)):
            raise ValueError("exactly one mapping per physical cell is required")
        tokens = [c.token for c in self.cells if c.token]
        if len(tokens) != len(set(tokens)):
            raise ValueError("nested repeat tokens must be distinct")
        if any(not p or p.strip() != p for p in self.collection_path.split(".")):
            raise ValueError("invalid nested collection path")
        if self.empty_policy == "RENDER_NONE_ROW" and any(c.none_text is None for c in self.cells):
            raise ValueError("RENDER_NONE_ROW requires explicit package text for every cell")
        return self


class RepeatSectionGroupV1(AssemblyContract):
    """Opt-in certified body-range clone. Generic; no template identity.

    ``MODULE_COLLECTION_V1`` is the PRU-facing alias of the same structural contract.
    """

    schema_version: Literal["REPEAT_SECTION_GROUP_V1", "MODULE_COLLECTION_V1"]
    package_part: str
    start_body_index: int = Field(ge=0)
    end_body_index: int = Field(ge=1)
    group_label: str = Field(min_length=1)
    group_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_structure: dict[str, Any]
    collection_path: str = Field(min_length=1)
    subsections: tuple[SectionSubsectionV1, ...] = Field(min_length=1)
    subsection_order: tuple[str, ...] = Field(min_length=1)
    heading_bindings: tuple[SectionHeadingBindV1, ...] = ()
    content_bindings: tuple[SectionContentBindV1, ...] = ()
    nested_row_bindings: tuple[NestedSectionRepeatRowV1, ...] = ()
    numbering: SectionNumberingV1
    empty_policy: Literal["NEEDS_INPUT", "REMOVE_GROUP", "KEEP_PROTOTYPE"] = "NEEDS_INPUT"
    min_items: int | None = Field(default=None, ge=0)
    max_items: int | None = Field(default=None, ge=1)
    toc_update_fields_on_open: bool = True

    @model_validator(mode="after")
    def coherent_shape(self):
        if self.end_body_index <= self.start_body_index:
            raise ValueError("section group end_body_index must be greater than start")
        length = self.end_body_index - self.start_body_index
        ids = tuple(item.subsection_id for item in self.subsections)
        if len(ids) != len(set(ids)):
            raise ValueError("subsection IDs must be unique")
        if len(self.subsection_order) != len(ids) or set(self.subsection_order) != set(ids):
            raise ValueError("subsection_order must name every subsection exactly once")
        if len(set(self.subsection_order)) != len(self.subsection_order):
            raise ValueError("subsection_order must not contain duplicates")
        for item in self.subsections:
            if item.end_offset > length:
                raise ValueError(f"subsection {item.subsection_id} extends past the group")
        for binding in self.heading_bindings:
            if binding.body_offset >= length:
                raise ValueError("heading binding offset is outside the group")
        for binding in self.content_bindings:
            if binding.body_offset >= length:
                raise ValueError("content binding offset is outside the group")
        subsection_ids = set(ids)
        for nested in self.nested_row_bindings:
            if nested.table_body_offset >= length:
                raise ValueError("nested row table_body_offset is outside the group")
            if nested.subsection_id is not None and nested.subsection_id not in subsection_ids:
                raise ValueError("nested row subsection_id must name a declared subsection")
        if any(not p or p.strip() != p for p in self.collection_path.split(".")):
            raise ValueError("invalid collection path")
        if self.min_items is not None and self.max_items is not None and self.min_items > self.max_items:
            raise ValueError("min_items cannot exceed max_items")
        return self


class StructuredTableColumnV1(AssemblyContract):
    """Package-owned column identity. Appearance comes from the style profile/prototype."""

    column_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    header: str = Field(min_length=1)
    # Optional hint only; BDIL_STANDARD_TABLE_V1 may override from prototype cell.
    alignment: Literal["left", "center", "right"] | None = None


class StructuredTableV1(AssemblyContract):
    """Certified structured table insertion. LLM supplies values only via facts.

    Style is cloned from a package-certified prototype table identified by
    ``style_profile`` + ``prototype_table_*``. Placement is limited to the
    certified body-child anchor. Arbitrary OOXML from the LLM is rejected.
    """

    schema_version: Literal["STRUCTURED_TABLE_V1"] = "STRUCTURED_TABLE_V1"
    package_part: str
    table_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    table_type: Literal["KEY_VALUE_TABLE", "RECORD_TABLE", "COMPARISON_TABLE"]
    insertion_mode: Literal["REPLACE_BODY_CHILD", "INSERT_AFTER_BODY_CHILD"]
    body_child_index: int = Field(ge=0)
    anchor_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    style_profile: Literal["BDIL_STANDARD_TABLE_V1"]
    prototype_table_index: int = Field(ge=0)
    prototype_table_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    # RECORD: required explicit columns. KEY_VALUE: empty â†’ Parameter|Value.
    # COMPARISON: first column is Parameter; option columns come from facts and are validated.
    columns: tuple[StructuredTableColumnV1, ...] = ()
    collection_path: str = Field(min_length=1)
    empty_policy: Literal["NEEDS_INPUT", "REMOVE_TABLE", "KEEP_ANCHOR"] = "NEEDS_INPUT"
    max_rows: int | None = Field(default=None, ge=1)
    max_columns: int | None = Field(default=None, ge=1)
    available_content_width_twips: int = Field(ge=1440, le=20000)
    width_policy: Literal["CLONE_PROTOTYPE", "DISTRIBUTE_CONTENT_WIDTH"] = "DISTRIBUTE_CONTENT_WIDTH"
    min_column_width_twips: int = Field(default=720, ge=360, le=5760)
    header_row: bool = True
    row_split_policy: Literal["INHERIT_TEMPLATE", "KEEP_ROW_TOGETHER", "ALLOW_ROW_SPLIT"] = (
        "INHERIT_TEMPLATE"
    )

    @model_validator(mode="after")
    def coherent_shape(self):
        if any(not p or p.strip() != p for p in self.collection_path.split(".")):
            raise ValueError("invalid collection path")
        ids = tuple(c.column_id for c in self.columns)
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate column IDs")
        if self.table_type == "KEY_VALUE_TABLE":
            if self.columns and len(self.columns) != 2:
                raise ValueError("KEY_VALUE_TABLE requires exactly two columns or defaults")
            if self.max_columns is not None and self.max_columns < 2:
                raise ValueError("KEY_VALUE_TABLE max_columns must be at least 2")
        elif self.table_type == "RECORD_TABLE":
            if len(self.columns) < 1:
                raise ValueError("RECORD_TABLE requires certified columns")
            if self.max_columns is not None and len(self.columns) > self.max_columns:
                raise ValueError("RECORD_TABLE columns exceed max_columns")
        elif self.table_type == "COMPARISON_TABLE":
            if not self.columns:
                raise ValueError("COMPARISON_TABLE requires a certified Parameter column")
            if self.columns[0].column_id != "parameter":
                raise ValueError("COMPARISON_TABLE first column must be column_id=parameter")
            if self.max_columns is None:
                raise ValueError("COMPARISON_TABLE requires max_columns")
            if self.max_columns < 2:
                raise ValueError("COMPARISON_TABLE max_columns must allow Parameter + options")
        if self.max_rows is not None and self.max_rows < 1:
            raise ValueError("max_rows must be >= 1")
        return self


KEY_VALUE_DEFAULT_COLUMNS = (
    StructuredTableColumnV1(column_id="parameter", header="Parameter"),
    StructuredTableColumnV1(column_id="value", header="Value"),
)
