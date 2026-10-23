"""Test-only semantic map for the sanitized publisher structural fixture."""

from __future__ import annotations

from pathlib import Path

from proposal_ai_agent.proposal_generation.publishing import file_sha256
from proposal_ai_agent.proposal_generation.publishing.template_map import (
    ComponentPrototype,
    DocumentRegion,
    ElementKind,
    ReusableComponent,
    SemanticField,
    SemanticTarget,
    Story,
    StructuralLocator,
    TemplateSemanticMap,
)

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "docx"
    / "publisher_structural_fixture.docx"
)
FOOTER_BRANDING = "Synthetic Org Limited"
HEADER_TEXT = "Synthetic Programme Alpha — Structural Fixture"


def publisher_structural_semantic_map(
    template_path: str | Path | None = None,
) -> TemplateSemanticMap:
    path = Path(template_path) if template_path is not None else FIXTURE
    path = path.resolve()
    digest = file_sha256(path)

    cell_fields = (
        (SemanticField.DOCUMENT_NUMBER, 0, "Document No.", "TEST-001"),
        (SemanticField.PROGRAMME_NAME, 1, "Programme", "Synthetic Programme Alpha"),
        (SemanticField.REFERENCE_NUMBER, 2, "Reference", "REF-SYN-001"),
        (SemanticField.DOCUMENT_DATE, 3, "Date", "01 January 2026"),
        (SemanticField.PREPARED_BY, 4, "Prepared by", "Synthetic Author"),
        (SemanticField.STATUS, 5, "Status", "Synthetic — Test Fixture"),
    )
    targets = [
        SemanticTarget(
            field=field,
            locators=(
                StructuralLocator(
                    story=Story.BODY,
                    element_kind=ElementKind.TABLE_CELL,
                    table_index=0,
                    row_index=row,
                    cell_index=1,
                    surrounding_label=label,
                    expected_text=expected,
                ),
            ),
        )
        for field, row, label, expected in cell_fields
    ]
    targets.extend(
        [
            SemanticTarget(
                field=SemanticField.PROGRAMME_LABEL,
                locators=(
                    StructuralLocator(
                        story=Story.BODY,
                        element_kind=ElementKind.PARAGRAPH,
                        body_node_index=0,
                        expected_text="SYNTHETIC PROGRAMME ALPHA",
                    ),
                ),
            ),
            SemanticTarget(
                field=SemanticField.PROJECT_SUBTITLE,
                locators=(
                    StructuralLocator(
                        story=Story.BODY,
                        element_kind=ElementKind.PARAGRAPH,
                        body_node_index=1,
                        expected_text="Synthetic Structural Fixture Subtitle",
                    ),
                ),
            ),
            SemanticTarget(
                field=SemanticField.DOCUMENT_TITLE,
                locators=(
                    StructuralLocator(
                        story=Story.BODY,
                        element_kind=ElementKind.PARAGRAPH,
                        body_node_index=2,
                        expected_text="SYNTHETIC STRUCTURAL FIXTURE",
                    ),
                ),
            ),
            SemanticTarget(
                field=SemanticField.HEADER_PROJECT_TEXT,
                locators=(
                    StructuralLocator(
                        story=Story.HEADER,
                        element_kind=ElementKind.DRAWING_TEXT,
                        part_name="word/header1.xml",
                        drawing_name="Textbox Header",
                        expected_text=HEADER_TEXT,
                    ),
                ),
            ),
        ]
    )
    prototypes = (
        ComponentPrototype(
            component=ReusableComponent.MODULE_BANNER,
            locator=StructuralLocator(
                story=Story.BODY,
                element_kind=ElementKind.DRAWING_TEXT,
                body_node_index=8,
                drawing_name="Textbox Banner",
                expected_text="MODULE A | SYNTHETIC SYSTEM",
            ),
        ),
        ComponentPrototype(
            component=ReusableComponent.SECTION_HEADING,
            locator=StructuralLocator(
                story=Story.BODY,
                element_kind=ElementKind.PARAGRAPH,
                body_node_index=9,
                expected_text="Integration",
            ),
        ),
        ComponentPrototype(
            component=ReusableComponent.BODY_PARAGRAPH,
            locator=StructuralLocator(
                story=Story.BODY,
                element_kind=ElementKind.PARAGRAPH,
                body_node_index=10,
                expected_text="Synthetic body paragraph prototype.",
            ),
        ),
        ComponentPrototype(
            component=ReusableComponent.BULLET_LIST,
            locator=StructuralLocator(
                story=Story.BODY,
                element_kind=ElementKind.PARAGRAPH,
                body_node_index=10,
                expected_text="Synthetic body paragraph prototype.",
            ),
            numbering_id=1,
            numbering_level=3,
        ),
        ComponentPrototype(
            component=ReusableComponent.DIAGRAM_PLACEHOLDER,
            locator=StructuralLocator(
                story=Story.BODY,
                element_kind=ElementKind.DRAWING_TEXT,
                body_node_index=11,
                drawing_name="Textbox Diagram",
                expected_text="[ SPACE RESERVED FOR SYNTHETIC DIAGRAM ]",
            ),
        ),
        ComponentPrototype(
            component=ReusableComponent.LEGACY_POWER_TABLE,
            locator=StructuralLocator(
                story=Story.BODY,
                element_kind=ElementKind.BODY_REGION,
                body_node_index=12,
                table_index=1,
            ),
            column_count=3,
            header_row_index=0,
            data_row_indexes=(1,),
        ),
        ComponentPrototype(
            component=ReusableComponent.LEGACY_BOM_TABLE,
            locator=StructuralLocator(
                story=Story.BODY,
                element_kind=ElementKind.BODY_REGION,
                body_node_index=13,
                table_index=2,
            ),
            column_count=4,
            header_row_index=0,
            data_row_indexes=(1,),
        ),
        ComponentPrototype(
            component=ReusableComponent.ORANGE_BOM_TABLE,
            locator=StructuralLocator(
                story=Story.BODY,
                element_kind=ElementKind.BODY_REGION,
                body_node_index=14,
                table_index=3,
            ),
            column_count=5,
            header_row_index=0,
            data_row_indexes=(1, 2),
        ),
        ComponentPrototype(
            component=ReusableComponent.ORANGE_POWER_TABLE,
            locator=StructuralLocator(
                story=Story.BODY,
                element_kind=ElementKind.BODY_REGION,
                body_node_index=15,
                table_index=4,
            ),
            column_count=6,
            header_row_index=0,
            data_row_indexes=(1,),
        ),
    )
    return TemplateSemanticMap(
        template_name="publisher_structural_fixture",
        template_path=path,
        template_sha256=digest,
        map_version="1.0-synthetic",
        footer_branding_text=FOOTER_BRANDING,
        dynamic_fields=tuple(targets),
        reusable_components=prototypes,
        document_regions=(
            DocumentRegion(name="cover", start_body_node=0, end_body_node=6),
            DocumentRegion(name="module_region", start_body_node=7, end_body_node=16),
        ),
    )
