"""Exact descriptors and approved slot registries for fixed templates."""

from __future__ import annotations

# Registration migration evidence only. Compiled JSON packages are the runtime
# authority for the supported operator CLI.
LEGACY_COMPATIBILITY_ONLY = True

from pathlib import PurePosixPath

from .contracts import (
    AlternateContentMirroredInlineLocator,
    AlignmentPolicy,
    CapacityStatus,
    ContentMode,
    EmptyParagraphLocator,
    ExpectedCurrentState,
    FixedSkeletonOperation,
    InlineTextPlaceholderLocator,
    LocatorType,
    SemanticContentType,
    SectionBodyParagraphLocator,
    SlotDefinition,
    SlotRegistry,
    SlotState,
    TableCellLocator,
    TemplateDescriptor,
    TemplateId,
    TextLocator,
    UnusableSlot,
    UnusableSlotClassification,
    ValueOwner,
    VisualOverflowPolicy,
)


DOCX_PACKAGE_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)
PROJECT_PRU_SHA256 = "CD66CD0D1ECBF28A635CBA41B4D1D3F788E80FAAD14097052F62BFCB28BFC89A"
COMPANY_PROPOSAL_SHA256 = "92C91389A46234E45B5B6643E9499DA732177A393B65BA4510217AB4CBFADEAF"
TEMPLATE_VERSION = "1.0.0"

COMPANY_PROPOSAL_DESCRIPTOR = TemplateDescriptor(
    template_id=TemplateId.COMPANY_PROPOSAL,
    version=TEMPLATE_VERSION,
    source_path=PurePosixPath(
        "documents/Template Document/company_proposal/proposal template.docx"
    ),
    sha256=COMPANY_PROPOSAL_SHA256,
    package_type=DOCX_PACKAGE_TYPE,
    slot_registry_id="company_proposal_v1_slots",
)

PROJECT_PRU_DESCRIPTOR = TemplateDescriptor(
    template_id=TemplateId.PROJECT_PRU,
    version=TEMPLATE_VERSION,
    source_path=PurePosixPath(
        "documents/Template Document/project_pru/BDIL Temp Certified.docx"
    ),
    sha256=PROJECT_PRU_SHA256,
    package_type=DOCX_PACKAGE_TYPE,
    slot_registry_id="project_pru_v1_slots",
)

_METADATA_TABLE_TEXT = (
    ("Document No.", ""),
    ("Programme", ""),
    ("Reference", ""),
    ("Prepared by", ""),
)
_REVISION_TABLE_TEXT = (
    ("DOCUMENT NO", "ISSUE", "REVISION", "DATE"),
    ("", "", "", ""),
)


def _blank_cell_slot(
    slot_id: str,
    *,
    table_index: int,
    table_sha256: str,
    row_count: int,
    column_count: int,
    row_index: int,
    column_index: int,
    contextual_label: str,
    expected_table_text: tuple[tuple[str, ...], ...],
    semantic_content_type: SemanticContentType = SemanticContentType.PLAIN_TEXT_SCALAR,
    value_owner: ValueOwner,
    semantic_purpose: str,
) -> SlotDefinition:
    locator = TableCellLocator(
        package_part="word/document.xml",
        table_index=table_index,
        table_sha256=table_sha256,
        row_count=row_count,
        column_count=column_count,
        row_index=row_index,
        column_index=column_index,
        contextual_label=contextual_label,
        expected_table_text=expected_table_text,
    )
    return SlotDefinition(
        slot_id=slot_id,
        template_id=TemplateId.PROJECT_PRU,
        template_version=TEMPLATE_VERSION,
        template_sha256=PROJECT_PRU_SHA256,
        package_part=locator.package_part,
        locator_type=LocatorType.TABLE_CELL,
        locator=locator,
        expected_current_state=ExpectedCurrentState.EMPTY_TABLE_CELL,
        allowed_operation=FixedSkeletonOperation.FILL_EXISTING_EMPTY_TABLE_CELL,
        semantic_content_type=semantic_content_type,
        semantic_purpose=semantic_purpose,
        required=False,
        value_owner=value_owner,
        capacity_status=CapacityStatus.UNRESOLVED,
        visual_overflow_policy=VisualOverflowPolicy.FAIL_ON_VISUAL_OVERFLOW,
        alignment_policy=AlignmentPolicy.PRESERVE_EXISTING,
        maximum_length=None,
        preserve_formatting=True,
        slot_state=SlotState.REPLACEABLE,
    )


def _text_slot(
    slot_id: str,
    locator: TextLocator,
    *,
    semantic_purpose: str,
) -> SlotDefinition:
    return SlotDefinition(
        slot_id=slot_id,
        template_id=TemplateId.PROJECT_PRU,
        template_version=TEMPLATE_VERSION,
        template_sha256=PROJECT_PRU_SHA256,
        package_part=locator.package_part,
        locator_type=LocatorType.TEXT,
        locator=locator,
        expected_current_state=ExpectedCurrentState.EXACT_TEXT,
        allowed_operation=FixedSkeletonOperation.REPLACE_EXISTING_TEXT,
        semantic_content_type=SemanticContentType.PLAIN_TEXT_SCALAR,
        semantic_purpose=semantic_purpose,
        required=False,
        value_owner=ValueOwner.USER_FACT,
        capacity_status=CapacityStatus.UNRESOLVED,
        visual_overflow_policy=VisualOverflowPolicy.FAIL_ON_VISUAL_OVERFLOW,
        alignment_policy=AlignmentPolicy.PRESERVE_EXISTING,
        maximum_length=None,
        preserve_formatting=True,
        slot_state=SlotState.REPLACEABLE,
    )


def _blank_paragraph_slot(
    slot_id: str,
    *,
    paragraph_sha256: str,
    preceding_heading: str,
    following_text: str,
    semantic_purpose: str,
    value_owner: ValueOwner = ValueOwner.LLM_WORDING,
    content_mode: ContentMode = ContentMode.SCALAR,
    minimum_narrative_words: int = 0,
    minimum_narrative_paragraphs: int = 1,
) -> SlotDefinition:
    locator = EmptyParagraphLocator(
        package_part="word/document.xml",
        paragraph_sha256=paragraph_sha256,
        preceding_heading=preceding_heading,
        following_text=following_text,
        expected_run_structure=(("br:page",),),
        expected_style=None,
        page_break_run_index=0,
        page_break_type="page",
    )
    return SlotDefinition(
        slot_id=slot_id,
        template_id=TemplateId.PROJECT_PRU,
        template_version=TEMPLATE_VERSION,
        template_sha256=PROJECT_PRU_SHA256,
        package_part=locator.package_part,
        locator_type=LocatorType.EMPTY_PARAGRAPH,
        locator=locator,
        expected_current_state=ExpectedCurrentState.EMPTY_PARAGRAPH,
        allowed_operation=FixedSkeletonOperation.FILL_EXISTING_EMPTY_PARAGRAPH,
        semantic_content_type=SemanticContentType.PLAIN_TEXT_SCALAR,
        semantic_purpose=semantic_purpose,
        required=False,
        value_owner=value_owner,
        capacity_status=CapacityStatus.UNRESOLVED,
        visual_overflow_policy=VisualOverflowPolicy.ALLOW_NATURAL_REFLOW,
        alignment_policy=AlignmentPolicy.JUSTIFY_NARRATIVE,
        maximum_length=None,
        preserve_formatting=True,
        slot_state=SlotState.REPLACEABLE,
        content_mode=content_mode,
        minimum_narrative_words=minimum_narrative_words,
        minimum_narrative_paragraphs=minimum_narrative_paragraphs,
    )


def _pru_milestone_body_slot(
    slot_id: str,
    *,
    body_child_index: int,
    paragraph_sha256: str,
    preceding_heading_body_child_index: int,
    preceding_heading: str,
    following_boundary_body_child_index: int,
    following_boundary_text: str,
    following_boundary_sha256: str,
    expected_run_structure: tuple[tuple[str, ...], ...],
) -> SlotDefinition:
    locator = SectionBodyParagraphLocator(
        package_part="word/document.xml",
        body_child_index=body_child_index,
        paragraph_sha256=paragraph_sha256,
        preceding_heading_body_child_index=preceding_heading_body_child_index,
        preceding_heading=preceding_heading,
        following_boundary_body_child_index=following_boundary_body_child_index,
        following_boundary_text=following_boundary_text,
        following_boundary_sha256=following_boundary_sha256,
        expected_style="Normal",
        expected_run_structure=expected_run_structure,
    )
    return SlotDefinition(
        slot_id=slot_id,
        template_id=TemplateId.PROJECT_PRU,
        template_version=TEMPLATE_VERSION,
        template_sha256=PROJECT_PRU_SHA256,
        package_part=locator.package_part,
        locator_type=LocatorType.SECTION_BODY_PARAGRAPH,
        locator=locator,
        expected_current_state=ExpectedCurrentState.EMPTY_PARAGRAPH,
        allowed_operation=FixedSkeletonOperation.FILL_EXISTING_EMPTY_PARAGRAPH,
        semantic_content_type=SemanticContentType.PLAIN_TEXT_SCALAR,
        semantic_purpose=(
            "Professional body wording for the corresponding template-owned milestone."
        ),
        required=True,
        value_owner=ValueOwner.LLM_WORDING,
        capacity_status=CapacityStatus.UNRESOLVED,
        visual_overflow_policy=VisualOverflowPolicy.ALLOW_NATURAL_REFLOW,
        alignment_policy=AlignmentPolicy.JUSTIFY_NARRATIVE,
        maximum_length=None,
        preserve_formatting=True,
        slot_state=SlotState.REPLACEABLE,
        content_mode=ContentMode.NARRATIVE,
        minimum_narrative_words=50,
        minimum_narrative_paragraphs=1,
    )
PROJECT_PRU_SLOTS = (
    _blank_cell_slot(
        "document_number", table_index=1,
        table_sha256="e49927b1e4694359fd4ea2ed5675d4cf3cde5d8c42cdf1bc2928a059585f1184",
        row_count=4, column_count=2, row_index=0, column_index=1,
        contextual_label="Document No.", expected_table_text=_METADATA_TABLE_TEXT,
        semantic_content_type=SemanticContentType.IDENTIFIER,
        value_owner=ValueOwner.APPLICATION_OWNED,
        semantic_purpose="Application-owned document number.",
    ),
    _blank_cell_slot(
        "programme", table_index=1,
        table_sha256="e49927b1e4694359fd4ea2ed5675d4cf3cde5d8c42cdf1bc2928a059585f1184",
        row_count=4, column_count=2, row_index=1, column_index=1,
        contextual_label="Programme", expected_table_text=_METADATA_TABLE_TEXT,
        value_owner=ValueOwner.USER_FACT,
        semantic_purpose="User-supplied programme name.",
    ),
    _blank_cell_slot(
        "reference", table_index=1,
        table_sha256="e49927b1e4694359fd4ea2ed5675d4cf3cde5d8c42cdf1bc2928a059585f1184",
        row_count=4, column_count=2, row_index=2, column_index=1,
        contextual_label="Reference", expected_table_text=_METADATA_TABLE_TEXT,
        value_owner=ValueOwner.USER_FACT,
        semantic_purpose="User-supplied project reference.",
    ),
    _blank_cell_slot(
        "prepared_by", table_index=1,
        table_sha256="e49927b1e4694359fd4ea2ed5675d4cf3cde5d8c42cdf1bc2928a059585f1184",
        row_count=4, column_count=2, row_index=3, column_index=1,
        contextual_label="Prepared by", expected_table_text=_METADATA_TABLE_TEXT,
        value_owner=ValueOwner.USER_FACT,
        semantic_purpose="User-supplied preparer identity.",
    ),
    _blank_cell_slot(
        "revision_document_number", table_index=2,
        table_sha256="5f52ff7b1a0cd37f457583cabf5b5c809811f093eedd0b45cbebe727b79815e5",
        row_count=2, column_count=4, row_index=1, column_index=0,
        contextual_label="DOCUMENT NO", expected_table_text=_REVISION_TABLE_TEXT,
        semantic_content_type=SemanticContentType.IDENTIFIER,
        value_owner=ValueOwner.APPLICATION_OWNED,
        semantic_purpose="Application-owned revision-table document number.",
    ),
    _blank_cell_slot(
        "issue", table_index=2,
        table_sha256="5f52ff7b1a0cd37f457583cabf5b5c809811f093eedd0b45cbebe727b79815e5",
        row_count=2, column_count=4, row_index=1, column_index=1,
        contextual_label="ISSUE", expected_table_text=_REVISION_TABLE_TEXT,
        semantic_content_type=SemanticContentType.IDENTIFIER,
        value_owner=ValueOwner.APPLICATION_OWNED,
        semantic_purpose="Application-owned issue identifier.",
    ),
    _blank_cell_slot(
        "revision", table_index=2,
        table_sha256="5f52ff7b1a0cd37f457583cabf5b5c809811f093eedd0b45cbebe727b79815e5",
        row_count=2, column_count=4, row_index=1, column_index=2,
        contextual_label="REVISION", expected_table_text=_REVISION_TABLE_TEXT,
        semantic_content_type=SemanticContentType.IDENTIFIER,
        value_owner=ValueOwner.APPLICATION_OWNED,
        semantic_purpose="Application-owned revision identifier.",
    ),
    _blank_cell_slot(
        "date", table_index=2,
        table_sha256="5f52ff7b1a0cd37f457583cabf5b5c809811f093eedd0b45cbebe727b79815e5",
        row_count=2, column_count=4, row_index=1, column_index=3,
        contextual_label="DATE", expected_table_text=_REVISION_TABLE_TEXT,
        semantic_content_type=SemanticContentType.DATE_TEXT,
        value_owner=ValueOwner.APPLICATION_OWNED,
        semantic_purpose="Application-owned document date.",
    ),
    _text_slot(
        "project_label",
        TextLocator(
            package_part="word/document.xml",
            expected_text="PROJECT",
            occurrence_count=1,
            expected_run_text=("PROJECT",),
            parent_table_sha256=
                "90a8418852c4a9dc572a293b4d35b7064599f220724dc45d0756620666de1171",
            expected_cell_paragraph_text=(
                "PROJECT", "PRODUCT REQUIREMENT UNIT (PRU)", "",
            ),
        ),
        semantic_purpose="User-supplied project label replacing the existing cover text.",
    ),
    _blank_paragraph_slot(
        "scope",
        paragraph_sha256="d7859e854f1deb106f264ab9e67eebdaeaac2d58095b89e437fbea0855d4f0d8",
        preceding_heading="1.3 Scope",
        following_text="2. Project Milestones",
        semantic_purpose="Concise professional wording of user-supplied project scope facts.",
        content_mode=ContentMode.NARRATIVE,
        minimum_narrative_words=100,
        minimum_narrative_paragraphs=2,
    ),
    _pru_milestone_body_slot(
        "milestone_1_body",
        body_child_index=39,
        paragraph_sha256="ea4c162654898dfa1344d5137ce4663d52656dbbcab7c19f73a94f99ef694934",
        preceding_heading_body_child_index=38,
        preceding_heading="2.1 Milestone 1",
        following_boundary_body_child_index=40,
        following_boundary_text="2.2 Milestone 2",
        following_boundary_sha256="9f60a04078873218ce173dfea585cb48786b3033a94505769b728a20538b618a",
        expected_run_structure=(),
    ),
    _pru_milestone_body_slot(
        "milestone_2_body",
        body_child_index=41,
        paragraph_sha256="ea4c162654898dfa1344d5137ce4663d52656dbbcab7c19f73a94f99ef694934",
        preceding_heading_body_child_index=40,
        preceding_heading="2.2 Milestone 2",
        following_boundary_body_child_index=42,
        following_boundary_text="2.3 Milestone 3",
        following_boundary_sha256="beecd4da28821e59db017ef17875e94e0c5a2f9f8cb5a451a0f62a321288f90a",
        expected_run_structure=(),
    ),
    _pru_milestone_body_slot(
        "milestone_3_body",
        body_child_index=43,
        paragraph_sha256="9b71c322599b3d7cd46722af025751f0ca4e3c27248aa1064d63f1ba204c48e0",
        preceding_heading_body_child_index=42,
        preceding_heading="2.3 Milestone 3",
        following_boundary_body_child_index=44,
        following_boundary_text="3. System Modules",
        following_boundary_sha256="2f45251a7659211fed3e9f20e80560392d89c7c4bcd6107935c0e9710742abbb",
        expected_run_structure=(("br",),),
    ),
    _blank_paragraph_slot(
        "total_power_consumption",
        paragraph_sha256="b99ecc3edd25509e26b06c78d9d96f4d2d22e3b2b3a46d6513d506d5bea7c89b",
        preceding_heading="4. Total Power Consumption",
        following_text="5. Key Engineering Focus Areas During Prototype Development",
        semantic_purpose="Concise wording of user-supplied total power-consumption facts.",
        value_owner=ValueOwner.APPLICATION_OWNED,
    ),
    _blank_paragraph_slot(
        "engineering_focus_areas",
        paragraph_sha256="229604e11922c4e048529c618862e838dd9e40d27aee21ee433addd621176bd6",
        preceding_heading="5. Key Engineering Focus Areas During Prototype Development",
        following_text="6. Level 1 Test Criteria – Subsystem Verification",
        semantic_purpose="Concise professional wording of user-supplied engineering focus facts.",
        content_mode=ContentMode.NARRATIVE,
        minimum_narrative_words=75,
        minimum_narrative_paragraphs=3,
    ),
    _blank_paragraph_slot(
        "level_1_completion_criteria",
        paragraph_sha256="98e91ef11c66ac3396bd688358d2b3709a31c6733d6685434ebc4a694dccae54",
        preceding_heading="6.1 Level 1 Completion Criteria",
        following_text="7. Technology Readiness Level (TRL) Roadmap",
        semantic_purpose=(
            "Concise wording of user-supplied subsystem completion criteria."
        ),
        content_mode=ContentMode.NARRATIVE,
        minimum_narrative_words=60,
        minimum_narrative_paragraphs=3,
    ),
    _blank_paragraph_slot(
        "technology_readiness_level_roadmap",
        paragraph_sha256="e6bd1048d43042b5cc684edecea504bb336a8b2aaa26265883fe256a76891c37",
        preceding_heading="7. Technology Readiness Level (TRL) Roadmap",
        following_text="8. Integration Timeline",
        semantic_purpose="Concise wording of the user-supplied technology-readiness roadmap.",
        content_mode=ContentMode.NARRATIVE,
        minimum_narrative_words=120,
        minimum_narrative_paragraphs=3,
    ),
    _blank_paragraph_slot(
        "integration_timeline",
        paragraph_sha256="7a54fc96fe5b0418676c32502487712c7be3cd5ce1b25c45618a2575c6018f2a",
        preceding_heading="8. Integration Timeline",
        following_text="9. Reference Material Required",
        semantic_purpose="Concise professional wording of user-supplied integration timeline facts.",
        content_mode=ContentMode.NARRATIVE,
        minimum_narrative_words=70,
        minimum_narrative_paragraphs=4,
    ),
)


_COMPANY_COVER_TITLE_LOCATOR = TextLocator(
    package_part="word/document.xml",
    expected_text="TITLESUBTITLE",
    occurrence_count=1,
    expected_run_text=("TITLE", "", "SUBTITLE") + ("",) * 21,
    preceding_body_text="Prepared byBharati|ExicomSubmitted to",
    following_body_text="2026 | Confidential",
    target_run_index=0,
)

_COMPANY_COVER_SUBTITLE_LOCATOR = TextLocator(
    package_part="word/document.xml",
    expected_text="TITLESUBTITLE",
    occurrence_count=1,
    expected_run_text=("TITLE", "", "SUBTITLE") + ("",) * 21,
    preceding_body_text="Prepared byBharati|ExicomSubmitted to",
    following_body_text="2026 | Confidential",
    target_run_index=2,
)

_EXEC_SUMMARY_ALTERNATE_CONTENT_XPATH = (
    "/w:document/w:body/w:p[23]/w:r[1]/mc:AlternateContent"
)
_EXEC_SUMMARY_CHOICE_BASE = (
    "./mc:Choice/w:drawing/wp:anchor/a:graphic/a:graphicData/wpg:wgp/"
)
_EXEC_SUMMARY_FALLBACK_BASE = (
    "./mc:Fallback/w:pict/v:group/"
)


def _executive_summary_mirrored_locator(
    slot_id: str,
    *,
    choice_target: str,
    fallback_target: str,
    choice_paragraph_sha256: str,
    fallback_paragraph_sha256: str,
    choice_run_property_hash: str,
    fallback_run_property_hash: str,
    expected_prefix: str,
    expected_suffix: str,
    maximum_length: int,
    maximum_words: int,
) -> AlternateContentMirroredInlineLocator:
    return AlternateContentMirroredInlineLocator(
        package_part="word/document.xml",
        body_child_index=24,
        owning_paragraph_sha256="f9adc31ac39731a0ba7431044325dd85376fe4042af11364d438c7177c0489d8",
        alternate_content_xpath=_EXEC_SUMMARY_ALTERNATE_CONTENT_XPATH,
        alternate_content_sha256="55a994ac5648366131a081b6b9d7879d157111dca820c52071d3f5fe7938adb0",
        expected_alternate_content_count=1,
        expected_choice_count=1,
        expected_fallback_count=1,
        choice_target_xpath=choice_target,
        fallback_target_xpath=fallback_target,
        choice_paragraph_sha256=choice_paragraph_sha256,
        fallback_paragraph_sha256=fallback_paragraph_sha256,
        choice_run_property_hash=choice_run_property_hash,
        fallback_run_property_hash=fallback_run_property_hash,
        expected_prefix=expected_prefix,
        expected_suffix=expected_suffix,
        placeholder_representation="UNDERLINED_TAB",
        semantic_slot_id=slot_id,
        source_template_sha256=COMPANY_PROPOSAL_SHA256,
        visual_capacity_points=150.0,
        minimum_length=1,
        maximum_length=maximum_length,
        maximum_words=maximum_words,
        allowed_character_policy="SAFE_PLAIN_TEXT_SCALAR",
        required_value_type="EXPLICIT_USER_FACT",
        grounding_source="EXPLICIT_USER_INPUT_ONLY",
        fallback_behavior="PRESERVE_BOTH_BRANCH_PLACEHOLDERS_WHEN_UNPOPULATED",
    )


_COLLABORATION_PARTNER_LOCATOR = _executive_summary_mirrored_locator(
    "collaboration_partner_name",
    choice_target=_EXEC_SUMMARY_CHOICE_BASE
    + "wps:wsp[2]/wps:txbx/w:txbxContent/w:p[1]/w:r[23]",
    fallback_target=_EXEC_SUMMARY_FALLBACK_BASE
    + "v:shape[2]/v:textbox/w:txbxContent/w:p[1]/w:r[23]",
    choice_paragraph_sha256="f7c645c496c52d9c07ccc0090a8b1ebaaf5b1668ee2eb5f44d110988950893bc",
    fallback_paragraph_sha256="9ecd9874ce1c6f217607fd6cef14a3fbbb1ec6a2ba27a85bec27dc968ddda264",
    choice_run_property_hash="189bb871d21358bf601dc44ae7f8391c91279ef210ab29ed7345f8bb75a328ee",
    fallback_run_property_hash="11dde5145deae6102a583a14cf314b80551177d7f9dfca36b50d0ce5615f5fed",
    expected_prefix="This proposal presents a strategic collaboration framework between Bharati Exicom and ",
    expected_suffix=", aimed",
    maximum_length=40,
    maximum_words=5,
)

_COLLABORATION_OBJECTIVE_LOCATOR = _executive_summary_mirrored_locator(
    "collaboration_objective",
    choice_target=_EXEC_SUMMARY_CHOICE_BASE
    + "wps:wsp[2]/wps:txbx/w:txbxContent/w:p[2]/w:r[2]",
    fallback_target=_EXEC_SUMMARY_FALLBACK_BASE
    + "v:shape[2]/v:textbox/w:txbxContent/w:p[2]/w:r[2]",
    choice_paragraph_sha256="e8505be2c3019697e12d61e2d6f2ae2a08943aef5fa51b453ed37d6e0833b500",
    fallback_paragraph_sha256="9350b528c102d90da780ef2e16e74b334a809d6eb4d9d0f43e65898a370ca344",
    choice_run_property_hash="189bb871d21358bf601dc44ae7f8391c91279ef210ab29ed7345f8bb75a328ee",
    fallback_run_property_hash="11dde5145deae6102a583a14cf314b80551177d7f9dfca36b50d0ce5615f5fed",
    expected_prefix="at ",
    expected_suffix=". Bharati Exicom offers  direct access to the Indian defence establishment,",
    maximum_length=48,
    maximum_words=7,
)

_INSTITUTIONAL_ACCESS_LOCATOR = _executive_summary_mirrored_locator(
    "institutional_access_qualifier",
    choice_target=_EXEC_SUMMARY_CHOICE_BASE
    + "wps:wsp[2]/wps:txbx/w:txbxContent/w:p[2]/w:r[11]",
    fallback_target=_EXEC_SUMMARY_FALLBACK_BASE
    + "v:shape[2]/v:textbox/w:txbxContent/w:p[2]/w:r[11]",
    choice_paragraph_sha256="e8505be2c3019697e12d61e2d6f2ae2a08943aef5fa51b453ed37d6e0833b500",
    fallback_paragraph_sha256="9350b528c102d90da780ef2e16e74b334a809d6eb4d9d0f43e65898a370ca344",
    choice_run_property_hash="189bb871d21358bf601dc44ae7f8391c91279ef210ab29ed7345f8bb75a328ee",
    fallback_run_property_hash="11dde5145deae6102a583a14cf314b80551177d7f9dfca36b50d0ce5615f5fed",
    expected_prefix="at . Bharati Exicom offers ",
    expected_suffix=" direct access to the Indian defence establishment,",
    maximum_length=32,
    maximum_words=5,
)

_POSITIONED_PARTNER_LOCATOR = _executive_summary_mirrored_locator(
    "positioned_partner_name",
    choice_target=_EXEC_SUMMARY_CHOICE_BASE
    + "wps:wsp[3]/wps:txbx/w:txbxContent/w:p/w:r[7]",
    fallback_target=_EXEC_SUMMARY_FALLBACK_BASE
    + "v:shape[3]/v:textbox/w:txbxContent/w:p/w:r[7]",
    choice_paragraph_sha256="608f3ada9daac647e98cbf88e806a47fbb5f931a43216505f02abbff856e9b63",
    fallback_paragraph_sha256="1e7c4eb3127d0c5d6a46e2a3fd961fd17b019ca123c5bd441d10bb51ab3f7454",
    choice_run_property_hash="fe7148e40a179c9376720cca16a6c3da763ac368934114b57efce42f104c8779",
    fallback_run_property_hash="21bc0eed9b5952c626f6b9ba0ab4db77a223f5e885d0675cfb03e396e2d120d6",
    expected_prefix="This collaboration positions ",
    expected_suffix=(
        " not merely as a connectivity provider, but as a mission-enabling solution partner "
        "across some of India's most demanding operational environments."
    ),
    maximum_length=40,
    maximum_words=5,
)

_STRATEGIC_VALUE_FOR_LOCATOR = InlineTextPlaceholderLocator(
    package_part="word/document.xml",
    body_child_index=214,
    paragraph_sha256="618dd1ed4cb42bdef8628e922ecea489d5bbb02e13d7ad2ef8b4544aa5913a2c",
    visible_fixed_prefix="11. Strategic Value",
    xml_fixed_prefix="Strategic Value ",
    placeholder_representation="UNDERLINED_TAB",
    fixed_suffix="",
    occurrence_count=1,
    placeholder_run_indices=(2,),
    placeholder_text_node_indices=(),
    run_property_hashes=(
        "75c416e5481f9658186089464b96f9014ea27498590e29d48025112924461839",
    ),
    paragraph_property_hash="9a61e1d1204cc699d430eff243e0b7320f3aa4096ebc828c3dce45f1b0e2425f",
    numbering_label="11.",
    visual_capacity_points=180.0,
    minimum_length=1,
    maximum_length=32,
    maximum_words=5,
    allowed_character_policy="ASCII_ALPHANUMERIC_PLUS_HYPHEN_SLASH",
    required_value_type="SHORT_EXPLICIT_STRATEGIC_BENEFICIARY",
    grounding_source="EXPLICIT_USER_INPUT_ONLY",
    fallback_behavior="PRESERVE_PLACEHOLDER_WHEN_UNPOPULATED",
)


def _company_section_body_locator(
    *,
    body_child_index: int,
    paragraph_sha256: str,
    preceding_heading_body_child_index: int,
    preceding_heading: str,
    following_boundary_body_child_index: int,
    following_boundary_text: str,
    following_boundary_sha256: str,
    expected_run_structure: tuple[tuple[str, ...], ...] = (("rPr", "AlternateContent"),),
) -> SectionBodyParagraphLocator:
    return SectionBodyParagraphLocator(
        package_part="word/document.xml",
        body_child_index=body_child_index,
        paragraph_sha256=paragraph_sha256,
        preceding_heading_body_child_index=preceding_heading_body_child_index,
        preceding_heading=preceding_heading,
        following_boundary_body_child_index=following_boundary_body_child_index,
        following_boundary_text=following_boundary_text,
        following_boundary_sha256=following_boundary_sha256,
        expected_style="BodyText",
        expected_run_structure=expected_run_structure,
    )


_CUSTOMER_SEGMENTS_BODY = _company_section_body_locator(
    body_child_index=193,
    paragraph_sha256="4111836bfb9cfd68c5bf2001db1c2a14d00686eabca5121b34aa0fcd457a2292",
    preceding_heading_body_child_index=192,
    preceding_heading="Customer Segments",
    following_boundary_body_child_index=202,
    following_boundary_text="Defence Applications with Integration",
    following_boundary_sha256="a846f5b1f1a454f87a40aa4d1ef925e38fdefbc02a465ff4e63f001c7ba977f4",
)
_DEFENCE_APPLICATIONS_BODY = _company_section_body_locator(
    body_child_index=203,
    paragraph_sha256="707b52e3688182c489619991756d760072a60eb2b2834c5395094b6435846c02",
    preceding_heading_body_child_index=202,
    preceding_heading="Defence Applications with Integration",
    following_boundary_body_child_index=207,
    following_boundary_text="Civil Applications with               Integration",
    following_boundary_sha256="d237fb057dccdb70e5fb6cd327965fb79fc9ba51f935b551ad762b5a8c9b022d",
)
_CIVIL_APPLICATIONS_BODY = _company_section_body_locator(
    body_child_index=209,
    paragraph_sha256="380edcb146af47edae2957cd4ab5c398c5a72c7aa30c1500b0bf99da95f41440",
    preceding_heading_body_child_index=207,
    preceding_heading="Civil Applications with               Integration",
    following_boundary_body_child_index=211,
    following_boundary_text="Manufacturing Capability & Scale",
    following_boundary_sha256="2545f9ea38bb69da7a324347ff9becdb1f5cb18e30e56764694a6e40391e63e2",
    expected_run_structure=(),
)
_MANUFACTURING_CAPABILITY_BODY = _company_section_body_locator(
    body_child_index=212,
    paragraph_sha256="a378de33ccc61287d01db7cf9134d5df74e27fbb2413f4d352edca6d3aad0179",
    preceding_heading_body_child_index=211,
    preceding_heading="Manufacturing Capability & Scale",
    following_boundary_body_child_index=214,
    following_boundary_text="Strategic Value",
    following_boundary_sha256="618dd1ed4cb42bdef8628e922ecea489d5bbb02e13d7ad2ef8b4544aa5913a2c",
)
_STRATEGIC_VALUE_BODY = _company_section_body_locator(
    body_child_index=215,
    paragraph_sha256="1896cb3f86f963ec5861f105741a6d533a7ec352f8d2553efa1cc6e858494092",
    preceding_heading_body_child_index=214,
    preceding_heading="Strategic Value",
    following_boundary_body_child_index=217,
    following_boundary_text="Conclusion",
    following_boundary_sha256="a3dc0033449e6ea49318a0ed011b6888a6d7a5edecdc3545032acbe4a8a7a4ee",
)
_CONCLUSION_BODY = _company_section_body_locator(
    body_child_index=218,
    paragraph_sha256="4b7fbb81b6ed65a654d88a48ded5bd7115b5d827962b18896695696b76a729e9",
    preceding_heading_body_child_index=217,
    preceding_heading="Conclusion",
    following_boundary_body_child_index=225,
    following_boundary_text=(
        "Bharati|Exicom - Strategic Communication SolutionsHead Office: Unit No. 1002, "
        "Quantum Towers, Rambaug Lane, Malad West, Mumbai400064Websites: https://exicom.co.in | "
        "https://bharatidefence.com Email: raghav.agarwal@bharatidefence.com#CommsOnTheMove"
        "Bharati|Exicom - Strategic Communication SolutionsHead Office: Unit No. 1002, "
        "Quantum Towers, Rambaug Lane, Malad West, Mumbai400064Websites: https://exicom.co.in | "
        "https://bharatidefence.com Email: raghav.agarwal@bharatidefence.com#CommsOnTheMove"
    ),
    following_boundary_sha256="a4023440649b862173ab85ff1ecbfbc990ce0d2236325bf499c38313333becaf",
)

_DEFENCE_INTEGRATION_LOCATOR = InlineTextPlaceholderLocator(
    package_part="word/document.xml",
    body_child_index=202,
    paragraph_sha256="a846f5b1f1a454f87a40aa4d1ef925e38fdefbc02a465ff4e63f001c7ba977f4",
    visible_fixed_prefix="8. Defence Applications with",
    xml_fixed_prefix="Defence Applications with ",
    placeholder_representation="UNDERLINED_TAB",
    fixed_suffix="Integration",
    occurrence_count=1,
    placeholder_run_indices=(2,),
    placeholder_text_node_indices=(),
    run_property_hashes=(
        "75c416e5481f9658186089464b96f9014ea27498590e29d48025112924461839",
    ),
    paragraph_property_hash="bd5a4f7830192e8859ccb2be4d7ad9fe5b979110a92a7fc0f40ca64a9a60bd0c",
    numbering_label="8.",
    visual_capacity_points=180.0,
    minimum_length=1,
    maximum_length=24,
    maximum_words=3,
    allowed_character_policy="ASCII_ALPHANUMERIC_PLUS_HYPHEN_SLASH",
    required_value_type="SHORT_PROJECT_TECHNOLOGY_OR_SYSTEM_QUALIFIER",
    grounding_source="EXPLICIT_USER_OR_APPROVED_CURRENT_PROJECT_TECHNICAL_EVIDENCE",
    fallback_behavior="PRESERVE_PLACEHOLDER_AND_REPORT_MISSING_INLINE_PLACEHOLDER_VALUE",
)

_CIVIL_INTEGRATION_LOCATOR = InlineTextPlaceholderLocator(
    package_part="word/document.xml",
    body_child_index=207,
    paragraph_sha256="d237fb057dccdb70e5fb6cd327965fb79fc9ba51f935b551ad762b5a8c9b022d",
    visible_fixed_prefix="9. Civil Applications with",
    xml_fixed_prefix="Civil Applications with ",
    placeholder_representation="UNDERLINED_PRESERVED_SPACES:13",
    fixed_suffix=" Integration",
    occurrence_count=1,
    placeholder_run_indices=(6,),
    placeholder_text_node_indices=(6,),
    run_property_hashes=(
        "ac3e0a1f1aefcaa6479a3bf874583c2bae2a000f0240f2e2e26e65b5704f1ca3",
    ),
    paragraph_property_hash="4caebbc13dd475f50809ac5725c101d81278976efcde6f20008a6a83ff8e636d",
    numbering_label="9.",
    visual_capacity_points=180.0,
    minimum_length=1,
    maximum_length=24,
    maximum_words=3,
    allowed_character_policy="ASCII_ALPHANUMERIC_PLUS_HYPHEN_SLASH",
    required_value_type="SHORT_PROJECT_TECHNOLOGY_OR_SYSTEM_QUALIFIER",
    grounding_source="EXPLICIT_USER_OR_APPROVED_CURRENT_PROJECT_TECHNICAL_EVIDENCE",
    fallback_behavior="PRESERVE_PLACEHOLDER_AND_REPORT_MISSING_INLINE_PLACEHOLDER_VALUE",
)


def _company_inline_slot(
    slot_id: str,
    locator: InlineTextPlaceholderLocator,
    semantic_purpose: str,
    *,
    required: bool = True,
) -> SlotDefinition:
    return SlotDefinition(
        slot_id=slot_id,
        template_id=TemplateId.COMPANY_PROPOSAL,
        template_version=TEMPLATE_VERSION,
        template_sha256=COMPANY_PROPOSAL_SHA256,
        package_part=locator.package_part,
        locator_type=LocatorType.INLINE_TEXT_PLACEHOLDER,
        locator=locator,
        expected_current_state=ExpectedCurrentState.INLINE_PLACEHOLDER,
        allowed_operation=FixedSkeletonOperation.FILL_INLINE_PLACEHOLDER,
        semantic_content_type=SemanticContentType.PLAIN_TEXT_SCALAR,
        semantic_purpose=semantic_purpose,
        required=required,
        value_owner=ValueOwner.USER_FACT,
        capacity_status=CapacityStatus.KNOWN,
        visual_overflow_policy=VisualOverflowPolicy.FAIL_ON_VISUAL_OVERFLOW,
        alignment_policy=AlignmentPolicy.PRESERVE_EXISTING,
        maximum_length=locator.maximum_length,
        preserve_formatting=True,
        slot_state=SlotState.REPLACEABLE,
    )


def _company_mirrored_inline_slot(
    locator: AlternateContentMirroredInlineLocator,
    semantic_purpose: str,
    *,
    required: bool = False,
) -> SlotDefinition:
    return SlotDefinition(
        slot_id=locator.semantic_slot_id,
        template_id=TemplateId.COMPANY_PROPOSAL,
        template_version=TEMPLATE_VERSION,
        template_sha256=COMPANY_PROPOSAL_SHA256,
        package_part=locator.package_part,
        locator_type=LocatorType.ALTERNATE_CONTENT_MIRRORED_INLINE,
        locator=locator,
        expected_current_state=ExpectedCurrentState.INLINE_PLACEHOLDER,
        allowed_operation=FixedSkeletonOperation.FILL_INLINE_PLACEHOLDER,
        semantic_content_type=SemanticContentType.PLAIN_TEXT_SCALAR,
        semantic_purpose=semantic_purpose,
        required=required,
        value_owner=ValueOwner.USER_FACT,
        capacity_status=CapacityStatus.KNOWN,
        visual_overflow_policy=VisualOverflowPolicy.FAIL_ON_VISUAL_OVERFLOW,
        alignment_policy=AlignmentPolicy.PRESERVE_EXISTING,
        maximum_length=locator.maximum_length,
        preserve_formatting=True,
        slot_state=SlotState.REPLACEABLE,
    )


def _company_section_slot(
    slot_id: str,
    locator: SectionBodyParagraphLocator,
    semantic_purpose: str,
) -> SlotDefinition:
    return SlotDefinition(
        slot_id=slot_id,
        template_id=TemplateId.COMPANY_PROPOSAL,
        template_version=TEMPLATE_VERSION,
        template_sha256=COMPANY_PROPOSAL_SHA256,
        package_part=locator.package_part,
        locator_type=LocatorType.SECTION_BODY_PARAGRAPH,
        locator=locator,
        expected_current_state=ExpectedCurrentState.EMPTY_PARAGRAPH,
        allowed_operation=FixedSkeletonOperation.FILL_EXISTING_EMPTY_PARAGRAPH,
        semantic_content_type=SemanticContentType.PLAIN_TEXT_SCALAR,
        semantic_purpose=semantic_purpose,
        required=True,
        value_owner=ValueOwner.LLM_WORDING,
        capacity_status=CapacityStatus.UNRESOLVED,
        visual_overflow_policy=VisualOverflowPolicy.ALLOW_NATURAL_REFLOW,
        alignment_policy=AlignmentPolicy.JUSTIFY_NARRATIVE,
        maximum_length=None,
        preserve_formatting=True,
        slot_state=SlotState.REPLACEABLE,
        content_mode=ContentMode.NARRATIVE,
        minimum_narrative_words=30,
        minimum_narrative_paragraphs=1,
    )

COMPANY_PROPOSAL_SLOTS = (
    SlotDefinition(
        slot_id="cover_title",
        template_id=TemplateId.COMPANY_PROPOSAL,
        template_version=TEMPLATE_VERSION,
        template_sha256=COMPANY_PROPOSAL_SHA256,
        package_part="word/document.xml",
        locator_type=LocatorType.TEXT,
        locator=_COMPANY_COVER_TITLE_LOCATOR,
        expected_current_state=ExpectedCurrentState.EXACT_TEXT,
        allowed_operation=FixedSkeletonOperation.REPLACE_EXISTING_TEXT,
        semantic_content_type=SemanticContentType.PLAIN_TEXT_SCALAR,
        semantic_purpose="User-supplied proposal title on the existing cover paragraph.",
        required=True,
        value_owner=ValueOwner.USER_FACT,
        capacity_status=CapacityStatus.KNOWN,
        visual_overflow_policy=VisualOverflowPolicy.FAIL_ON_VISUAL_OVERFLOW,
        alignment_policy=AlignmentPolicy.PRESERVE_EXISTING,
        maximum_length=48,
        preserve_formatting=True,
        slot_state=SlotState.REPLACEABLE,
    ),
    SlotDefinition(
        slot_id="cover_subtitle",
        template_id=TemplateId.COMPANY_PROPOSAL,
        template_version=TEMPLATE_VERSION,
        template_sha256=COMPANY_PROPOSAL_SHA256,
        package_part="word/document.xml",
        locator_type=LocatorType.TEXT,
        locator=_COMPANY_COVER_SUBTITLE_LOCATOR,
        expected_current_state=ExpectedCurrentState.EXACT_TEXT,
        allowed_operation=FixedSkeletonOperation.REPLACE_EXISTING_TEXT,
        semantic_content_type=SemanticContentType.PLAIN_TEXT_SCALAR,
        semantic_purpose="Explicitly supplied subtitle on the existing visible cover subtitle run.",
        required=True,
        value_owner=ValueOwner.USER_FACT,
        capacity_status=CapacityStatus.KNOWN,
        visual_overflow_policy=VisualOverflowPolicy.FAIL_ON_VISUAL_OVERFLOW,
        alignment_policy=AlignmentPolicy.PRESERVE_EXISTING,
        maximum_length=72,
        preserve_formatting=True,
        slot_state=SlotState.REPLACEABLE,
    ),
    _company_mirrored_inline_slot(
        _COLLABORATION_PARTNER_LOCATOR,
        "Explicitly supplied collaboration partner named in the Executive Summary.",
        required=True,
    ),
    _company_mirrored_inline_slot(
        _COLLABORATION_OBJECTIVE_LOCATOR,
        "Explicitly supplied objective phrase for the Executive Summary collaboration.",
        required=True,
    ),
    _company_mirrored_inline_slot(
        _INSTITUTIONAL_ACCESS_LOCATOR,
        "Optional explicitly supplied qualifier preceding institutional access wording.",
        required=False,
    ),
    _company_mirrored_inline_slot(
        _POSITIONED_PARTNER_LOCATOR,
        "Explicitly supplied partner name positioned by the Executive Summary.",
        required=True,
    ),
    _company_inline_slot(
        "defence_application_integration_type",
        _DEFENCE_INTEGRATION_LOCATOR,
        "Short project-specific technology or system qualifier in the Defence Applications heading.",
    ),
    _company_inline_slot(
        "civil_application_integration_type",
        _CIVIL_INTEGRATION_LOCATOR,
        "Short project-specific technology or system qualifier in the Civil Applications heading.",
    ),
    _company_inline_slot(
        "strategic_value_for",
        _STRATEGIC_VALUE_FOR_LOCATOR,
        "Optional explicitly supplied beneficiary qualifier in the Strategic Value heading.",
        required=False,
    ),
    _company_section_slot(
        "customer_segments_narrative",
        _CUSTOMER_SEGMENTS_BODY,
        "Describe only supplied customer-segment facts. Cover Indian Armed Forces, CPMF, defence industry, or academic and research institutions only when the assigned facts explicitly name them; do not create subsection headings.",
    ),
    _company_section_slot(
        "defence_applications_narrative",
        _DEFENCE_APPLICATIONS_BODY,
        "Describe only supplied defence application facts. Cover Indian Armed Forces, CPMF, Police and Homeland Security, or Unmanned Systems only when the assigned facts explicitly support them; do not create subsection headings.",
    ),
    _company_section_slot(
        "civil_applications_narrative",
        _CIVIL_APPLICATIONS_BODY,
        "Describe only supplied civil application facts. Cover Oil and Gas, Mining, State Government Infrastructure, Disaster Management, Forest, Fisheries and Maritime Civil, Remote and Rural Healthcare, or Broadcasting and Media only when assigned facts explicitly support them; do not create subsection headings.",
    ),
    _company_section_slot(
        "manufacturing_capability_scale_narrative",
        _MANUFACTURING_CAPABILITY_BODY,
        "Describe only supplied manufacturing capability and scale facts, including facility capability or group scale only when explicitly supported; do not create subsection headings.",
    ),
    _company_section_slot(
        "strategic_value_narrative",
        _STRATEGIC_VALUE_BODY,
        "Describe only supplied strategic-value facts and supported beneficiary outcomes.",
    ),
    _company_section_slot(
        "conclusion_narrative",
        _CONCLUSION_BODY,
        "Conclude using only explicitly supplied company proposal facts assigned to this section.",
    ),
)

COMPANY_PROPOSAL_SLOT_REGISTRY = SlotRegistry(
    registry_id=COMPANY_PROPOSAL_DESCRIPTOR.slot_registry_id,
    template_id=TemplateId.COMPANY_PROPOSAL,
    template_version=TEMPLATE_VERSION,
    template_sha256=COMPANY_PROPOSAL_SHA256,
    slots=COMPANY_PROPOSAL_SLOTS,
)

PROJECT_PRU_SLOT_REGISTRY = SlotRegistry(
    registry_id=PROJECT_PRU_DESCRIPTOR.slot_registry_id,
    template_id=TemplateId.PROJECT_PRU,
    template_version=TEMPLATE_VERSION,
    template_sha256=PROJECT_PRU_SHA256,
    slots=PROJECT_PRU_SLOTS,
    unusable_slots=(
        UnusableSlot(
            slot_id="module_banner",
            classification=UnusableSlotClassification.UNUSABLE_VISUAL_STYLE,
            reason="WHITE_TEXT_ON_WHITE_BACKGROUND",
        ),
    ),
)

# Explicit PRU schema authority.  This is intentionally the PRU registry itself,
# not a merged cross-template schema or a second runtime route.
PROJECT_PRU_SCHEMA = PROJECT_PRU_SLOT_REGISTRY

DESCRIPTORS = {
    TemplateId.COMPANY_PROPOSAL: COMPANY_PROPOSAL_DESCRIPTOR,
    TemplateId.PROJECT_PRU: PROJECT_PRU_DESCRIPTOR,
}

SLOT_REGISTRIES = {
    TemplateId.COMPANY_PROPOSAL: COMPANY_PROPOSAL_SLOT_REGISTRY,
    TemplateId.PROJECT_PRU: PROJECT_PRU_SLOT_REGISTRY,
}


__all__ = [
    "COMPANY_PROPOSAL_DESCRIPTOR",
    "COMPANY_PROPOSAL_SHA256",
    "COMPANY_PROPOSAL_SLOT_REGISTRY",
    "COMPANY_PROPOSAL_SLOTS",
    "DESCRIPTORS",
    "DOCX_PACKAGE_TYPE",
    "PROJECT_PRU_DESCRIPTOR",
    "PROJECT_PRU_SHA256",
    "PROJECT_PRU_SCHEMA",
    "PROJECT_PRU_SLOT_REGISTRY",
    "PROJECT_PRU_SLOTS",
    "SLOT_REGISTRIES",
    "TEMPLATE_VERSION",
]
