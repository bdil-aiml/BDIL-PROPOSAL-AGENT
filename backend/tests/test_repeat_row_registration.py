"""Reviewed RepeatRowV1 attachment. Tokens in a table are not repeat intent."""
from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

import pytest
from docx import Document
from docx.oxml import OxmlElement
from lxml import etree

from proposal_ai_agent.application.auth.users import Role, create_user
from proposal_ai_agent.application.config import reset_settings_cache
from proposal_ai_agent.application.persistence.db import initialize_database, reset_db_state
from proposal_ai_agent.application.services.exceptions import ApplicationException
from proposal_ai_agent.application.services.guided_review_service import (
    attach_reviewed_repeat_row,
    save_guided_review,
    seed_guided_review_from_named_tokens,
    update_guided_slot,
    validate_guided_review,
)
from proposal_ai_agent.application.services.template_admin_service import (
    compile_template,
    ensure_template_admin_schema,
    upload_template,
)
from proposal_ai_agent.template_architecture.generation_block_planner import GenerationBlockPlanStore
from proposal_ai_agent.template_architecture.named_token import scan_docx_tokens
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.repeat_rows import (
    AssemblyError,
    apply_repeat_rows,
    build_reviewed_repeat_binding,
    prepare_repeat_rows,
    project_rows,
)

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}
CELLS = (
    {"cell_index": 0, "token": "watch_id", "item_path": "watch_id"},
    {"cell_index": 1, "fixed_text": "Fast", "item_path": "mark"},
)


def _document_xml(path: Path) -> bytes:
    return ZipFile(path).read("word/document.xml")


def _table_docx(path: Path, *, bold: bool = False) -> None:
    doc = Document()
    doc.add_paragraph("{{ project_name }}")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Watch"
    table.cell(0, 1).text = "Note"
    table.cell(1, 0).text = "{{ watch_id }}"
    table.cell(1, 1).text = "Fast"
    if bold:
        table.cell(1, 0).paragraphs[0].runs[0].bold = True
    header = table.rows[0]._tr.get_or_add_trPr()
    header.append(OxmlElement("w:tblHeader"))
    doc.save(path)


def _binding(path: Path, **overrides):
    fields = dict(
        document_xml=_document_xml(path),
        destination_id="watch_rows",
        binding_id="binding_901",
        table_index=0,
        table_label="Watch",
        prototype_row_index=1,
        replace_row_count=1,
        collection_path="watches",
        cells=CELLS,
        empty_policy="REMOVE_REPEAT_ROWS",
        header_row_indexes=(0,),
        max_items=3,
    )
    fields.update(overrides)
    return build_reviewed_repeat_binding(**fields)


def _texts(table) -> list[list[str]]:
    rows = []
    for row in table.findall("w:tr", NS):
        rows.append([
            "".join(cell.xpath(".//w:t/text()", namespaces=NS))
            for cell in row.findall("w:tc", NS)
        ])
    return rows


def test_ordinary_table_token_is_not_repeat_intent(tmp_path: Path) -> None:
    path = tmp_path / "plain.docx"
    _table_docx(path)
    matches = [item for item in scan_docx_tokens(path) if item.token_id == "watch_id"]
    assert matches and matches[0].in_table and not matches[0].in_repeating_section


def test_word_repeating_section_is_recognized_and_not_scalar(tmp_path: Path) -> None:
    path = tmp_path / "marked.docx"
    _table_docx(path)
    root = etree.fromstring(_document_xml(path))
    body = root.find(f"{{{W}}}body")
    table = body.find(f"{{{W}}}tbl")
    control = etree.Element(f"{{{W}}}sdt")
    props = etree.SubElement(control, f"{{{W}}}sdtPr")
    etree.SubElement(props, "{http://schemas.microsoft.com/office/word/2012/wordml}repeatingSection")
    content = etree.SubElement(control, f"{{{W}}}sdtContent")
    body.replace(table, control)
    content.append(table)
    payload = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    import io
    import zipfile
    buffer = io.BytesIO()
    with ZipFile(path) as source, zipfile.ZipFile(buffer, "w") as dest:
        for item in source.infolist():
            data = payload if item.filename == "word/document.xml" else source.read(item.filename)
            dest.writestr(item, data)
    path.write_bytes(buffer.getvalue())
    matches = [item for item in scan_docx_tokens(path) if item.token_id == "watch_id"]
    assert matches[0].in_repeating_section


def test_zero_row_policies_keep_header_and_reject_table_omission(tmp_path: Path) -> None:
    path = tmp_path / "rows.docx"
    _table_docx(path)
    with pytest.raises(AssemblyError, match="cannot omit the table"):
        _binding(path, empty_policy="OMIT_TABLE")
    removed = _binding(path, empty_policy="REMOVE_REPEAT_ROWS")
    assert project_rows(removed, {"watches": []}) == []
    blank = _binding(path, empty_policy="KEEP_PROTOTYPE_BLANK")
    assert project_rows(blank, {"watches": []}) == [["", ""]]
    needed = _binding(path, empty_policy="NEEDS_INPUT")
    with pytest.raises(AssemblyError) as caught:
        project_rows(needed, {"watches": []})
    assert caught.value.code == "REPEAT_ROW_NEEDS_INPUT"
    assert caught.value.details["destination_id"] == "watch_rows"
    root = etree.fromstring(_document_xml(path))
    apply_repeat_rows(prepare_repeat_rows(root, removed), [])
    assert _texts(root.find(f".//{{{W}}}tbl")) == [["Watch", "Note"]]
    assert root.find(f".//{{{W}}}tblHeader", NS) is not None


def test_one_and_three_rows_keep_order_values_and_bold(tmp_path: Path) -> None:
    path = tmp_path / "values.docx"
    _table_docx(path, bold=True)
    binding = _binding(path, max_items=3)
    rows = [
        {"watch_id": "A", "mark": "Fast"},
        {"watch_id": "B", "mark": "Fast"},
        {"watch_id": "C", "mark": "Fast"},
    ]
    root = etree.fromstring(_document_xml(path))
    apply_repeat_rows(prepare_repeat_rows(root, binding), project_rows(binding, {"watches": rows[:1]}))
    assert _texts(root.find(f".//{{{W}}}tbl")) == [["Watch", "Note"], ["A", "Fast"]]
    assert root.find(f".//{{{W}}}b", NS) is not None
    root = etree.fromstring(_document_xml(path))
    apply_repeat_rows(prepare_repeat_rows(root, binding), project_rows(binding, {"watches": rows}))
    assert _texts(root.find(f".//{{{W}}}tbl")) == [
        ["Watch", "Note"], ["A", "Fast"], ["B", "Fast"], ["C", "Fast"],
    ]
    assert root.find(f".//{{{W}}}tblHeader", NS) is not None


def test_capacity_and_missing_collection_name_the_destination(tmp_path: Path) -> None:
    path = tmp_path / "capacity.docx"
    _table_docx(path)
    binding = _binding(path, max_items=3)
    rows = [{"watch_id": str(i), "mark": "Fast"} for i in range(4)]
    with pytest.raises(AssemblyError) as capacity:
        project_rows(binding, {"watches": rows})
    assert capacity.value.code == "TEMPLATE_CAPACITY_EXCEEDED"
    assert capacity.value.details["destination_id"] == "watch_rows"
    with pytest.raises(AssemblyError) as missing:
        project_rows(binding, {})
    assert missing.value.code == "REPEAT_ROW_NEEDS_INPUT"
    assert missing.value.details["destination_id"] == "watch_rows"


def test_merged_nested_and_bad_hash_fail_closed(tmp_path: Path) -> None:
    path = tmp_path / "bad.docx"
    _table_docx(path)
    root = etree.fromstring(_document_xml(path))
    prototype = root.findall(f".//{{{W}}}tr")[1]
    cell = prototype.find(f"{{{W}}}tc")
    props = cell.find(f"{{{W}}}tcPr")
    if props is None:
        props = etree.Element(f"{{{W}}}tcPr")
        cell.insert(0, props)
    span = etree.SubElement(props, f"{{{W}}}gridSpan")
    span.set(f"{{{W}}}val", "2")
    merged = etree.tostring(root)
    with pytest.raises(AssemblyError):
        build_reviewed_repeat_binding(
            document_xml=merged,
            destination_id="watch_rows",
            binding_id="binding_901",
            table_index=0,
            table_label="Watch",
            prototype_row_index=1,
            replace_row_count=1,
            collection_path="watches",
            cells=CELLS,
            empty_policy="REMOVE_REPEAT_ROWS",
            header_row_indexes=(0,),
        )
    nested_root = etree.fromstring(_document_xml(path))
    prototype = nested_root.findall(f".//{{{W}}}tr")[1]
    prototype.find(f"{{{W}}}tc").append(etree.Element(f"{{{W}}}tbl"))
    with pytest.raises(AssemblyError):
        build_reviewed_repeat_binding(
            document_xml=etree.tostring(nested_root),
            destination_id="watch_rows",
            binding_id="binding_901",
            table_index=0,
            table_label="Watch",
            prototype_row_index=1,
            replace_row_count=1,
            collection_path="watches",
            cells=CELLS,
            empty_policy="REMOVE_REPEAT_ROWS",
            header_row_indexes=(0,),
        )
    binding = _binding(path)
    tampered = binding.model_copy(update={"locator": {**binding.locator, "prototype_sha256": "0" * 64}})
    with pytest.raises(AssemblyError) as changed:
        prepare_repeat_rows(etree.fromstring(_document_xml(path)), tampered)
    assert changed.value.code == "REPEAT_ROW_STRUCTURE_MISMATCH"


@pytest.fixture()
def app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PROPOSAL_APP_DB_PATH", str(tmp_path / "reg.db"))
    monkeypatch.setenv("PROPOSAL_APP_SESSION_SECRET", "repeat-row-secret")
    monkeypatch.setenv("PROPOSAL_APP_COOKIE_SECURE", "false")
    reset_settings_cache()
    reset_db_state()
    initialize_database()
    ensure_template_admin_schema()
    monkeypatch.setattr(
        "proposal_ai_agent.application.services.template_admin_service.TEMPLATE_WORKSPACE_ROOT",
        tmp_path / "workspace",
    )
    plans = tmp_path / "plans"
    plans.mkdir()
    monkeypatch.setattr(
        "proposal_ai_agent.application.services.template_admin_service.RUNTIME_PLANS_ROOT",
        plans,
    )
    yield tmp_path
    reset_db_state()
    reset_settings_cache()


def test_reviewed_prototype_compiles_without_approval(app_env: Path) -> None:
    admin = create_user(name="Admin", email="repeat-admin@example.test", password="pass-reg-1", role=Role.ADMIN)
    path = app_env / "watch.docx"
    _table_docx(path)
    registry = TemplateRegistry(app_env / "registry")
    upload_template(
        actor=admin,
        display_name="Watch",
        template_id="watch_cycle_report",
        version="0.1.0",
        filename="watch.docx",
        content=path.read_bytes(),
        registry=registry,
    )
    seed_guided_review_from_named_tokens(actor=admin, template_id="watch_cycle_report", version="0.1.0")
    blocked = validate_guided_review(actor=admin, template_id="watch_cycle_report", version="0.1.0")
    assert any("table binding decision missing" in item for item in blocked["findings"])
    with pytest.raises(ApplicationException, match="explicit confirmation"):
        attach_reviewed_repeat_row(
            actor=admin,
            template_id="watch_cycle_report",
            version="0.1.0",
            destination_id="watch_rows",
            table_index=0,
            table_label="Watch",
            prototype_row_index=1,
            collection_path="watches",
            cells=list(CELLS),
            empty_policy="REMOVE_REPEAT_ROWS",
            header_row_indexes=[0],
            max_items=3,
            confirm=False,
        )
    update_guided_slot(
        actor=admin,
        template_id="watch_cycle_report",
        version="0.1.0",
        slot_id="project_name",
        required=True,
        confirm=True,
    )
    attach_reviewed_repeat_row(
        actor=admin,
        template_id="watch_cycle_report",
        version="0.1.0",
        destination_id="watch_rows",
        table_index=0,
        table_label="Watch",
        prototype_row_index=1,
        collection_path="watches",
        cells=list(CELLS),
        empty_policy="REMOVE_REPEAT_ROWS",
        header_row_indexes=[0],
        max_items=3,
        confirm=True,
    )
    ready = validate_guided_review(actor=admin, template_id="watch_cycle_report", version="0.1.0")
    assert ready["ok"] is True, ready["findings"]
    save_guided_review(actor=admin, template_id="watch_cycle_report", version="0.1.0")
    compiled = compile_template(
        actor=admin,
        template_id="watch_cycle_report",
        version="0.1.0",
        registry_root=registry.root,
    )
    assert compiled.status == "COMPILED"
    package = registry.load_isolated_draft("watch_cycle_report", "0.1.0")
    assert package.manifest.identity.registration_status.value == "DRAFT"
    assert any(item.operation == "REPEAT_TABLE_ROW_V1" for item in package.bindings)
    assert "watch_id" not in {slot.slot_id for slot in package.slot_contracts}
    with pytest.raises(ValueError, match="package must be approved before plan approval"):
        GenerationBlockPlanStore(app_env / "plans").approve_candidate(package, actor="qa-reviewer")
