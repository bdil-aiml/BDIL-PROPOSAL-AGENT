"""Generic registration gaps found by the isolated berth_watch_report attempt."""
from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

import pytest
from docx import Document
from lxml import etree

from proposal_ai_agent.application.auth.users import Role, create_user
from proposal_ai_agent.application.config import reset_settings_cache
from proposal_ai_agent.application.persistence.db import initialize_database, reset_db_state
from proposal_ai_agent.application.services.exceptions import ApplicationException
from proposal_ai_agent.application.services.guided_review_service import (
    _load_meta,
    _save_meta,
    save_guided_review,
    seed_guided_review_from_named_tokens,
    update_guided_slot,
    validate_guided_review,
)
from proposal_ai_agent.application.services.template_admin_service import (
    approve_template,
    compile_template,
    ensure_template_admin_schema,
    get_template_record,
    inspect_template,
    upload_template,
)
from proposal_ai_agent.template_architecture.compiler import TemplateCompiler
from proposal_ai_agent.template_architecture.generation_block_planner import (
    GenerationBlockPlanStore,
)
from proposal_ai_agent.template_architecture.publisher import publish_docx_operations
from proposal_ai_agent.template_architecture.named_token import (
    malformed_mustache_texts,
    scan_docx_token_diagnostics,
    scan_docx_tokens,
)
from proposal_ai_agent.template_architecture.named_token_rebaseline import propose_destinations
from proposal_ai_agent.template_architecture.registry import (
    ImmutableTemplateError,
    TemplateRegistry,
    digest_file,
)
from proposal_ai_agent.template_architecture.registration_inspector import (
    TemplateRegistrationInspector,
)

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


@pytest.fixture()
def app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PROPOSAL_APP_DB_PATH", str(tmp_path / "reg.db"))
    monkeypatch.setenv("PROPOSAL_APP_SESSION_SECRET", "future-template-secret")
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


def test_malformed_tokens_are_explicit_diagnostics() -> None:
    assert malformed_mustache_texts("{{ project_name }} {{ bad-token }} {{ }}") == (
        "{{ bad-token }}",
        "{{ }}",
    )


def test_identity_occurrences_keep_separate_bindings(tmp_path: Path) -> None:
    doc = Document()
    doc.add_paragraph("{{ project_name }}")
    doc.add_paragraph("{{ project_name }}")
    doc.sections[0].header.paragraphs[0].text = "{{ project_name }}"
    path = tmp_path / "identity.docx"
    doc.save(path)
    matches = scan_docx_tokens(path)
    assert len(matches) == 3
    destinations = propose_destinations("berth_watch_report", matches, digest_file(path))
    assert [item.slot_id for item in destinations] == ["project_name"]
    bindings = destinations[0].bindings
    assert len(bindings) == 3
    assert {item.locator["occurrence_index"] for item in bindings} >= {0, 1}
    assert {item.locator["shared_value_group"] for item in bindings} == {"identity:project_name"}
    assert {item.locator["story"] for item in bindings} == {"BODY", "HEADER"}
    assert destinations[0].required_facts == ("project_name",)


def test_table_token_requires_a_human_decision_before_optional_compile(app_env: Path) -> None:
    admin = create_user(name="Admin", email="reg-admin@example.test", password="pass-reg-1", role=Role.ADMIN)
    doc = Document()
    doc.add_paragraph("{{ annex_note }}")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Watch"
    table.cell(0, 1).text = "Note"
    table.cell(1, 0).text = "{{ watch_id }}"
    table.cell(1, 1).text = "Fast"
    path = app_env / "watch.docx"
    doc.save(path)
    registry = TemplateRegistry(app_env / "registry")
    upload_template(
        actor=admin,
        display_name="Watch",
        template_id="berth_watch_report",
        version="0.1.0",
        filename="watch.docx",
        content=path.read_bytes(),
        registry=registry,
    )
    inspected = inspect_template(actor=admin, template_id="berth_watch_report", version="0.1.0")
    assert inspected.status in {"INSPECTED", "REVIEW_REQUIRED"}
    assert inspected.status not in {"APPROVED", "ACTIVE"}
    seed_guided_review_from_named_tokens(actor=admin, template_id="berth_watch_report", version="0.1.0")
    blocked = validate_guided_review(actor=admin, template_id="berth_watch_report", version="0.1.0")
    assert blocked["ok"] is False
    assert any("requirement classification missing" in item for item in blocked["findings"])
    assert any("table binding decision missing" in item for item in blocked["findings"])

    update_guided_slot(
        actor=admin,
        template_id="berth_watch_report",
        version="0.1.0",
        slot_id="annex_note",
        required=False,
        confirm=True,
    )
    update_guided_slot(
        actor=admin,
        template_id="berth_watch_report",
        version="0.1.0",
        slot_id="watch_id",
        required=True,
        table_decision="SCALAR",
        confirm=True,
    )
    ready = validate_guided_review(actor=admin, template_id="berth_watch_report", version="0.1.0")
    assert ready["ok"] is True, ready["findings"]
    save_guided_review(actor=admin, template_id="berth_watch_report", version="0.1.0")
    compiled = compile_template(
        actor=admin,
        template_id="berth_watch_report",
        version="0.1.0",
        registry_root=registry.root,
    )
    assert compiled.status == "COMPILED"
    package = registry.load_isolated_draft("berth_watch_report", "0.1.0")
    assert package.manifest.identity.registration_status.value == "DRAFT"
    assert "annex_note" in package.requirements.optional_slot_ids
    assert "watch_id" in package.requirements.required_slot_ids
    published = registry.root / "berth_watch_report" / "0.1.0" / "template.docx"
    assert b"Fast" in ZipFile(published).read("word/document.xml")
    with pytest.raises(ImmutableTemplateError, match="APPROVED"):
        registry.load("berth_watch_report", "0.1.0")
    with pytest.raises(ValueError, match="package must be approved before plan approval"):
        GenerationBlockPlanStore(app_env / "plans").approve_candidate(package, actor="qa-reviewer")


def test_locked_control_and_malformed_token_block_review(app_env: Path) -> None:
    admin = create_user(name="Admin", email="reg-admin2@example.test", password="pass-reg-1", role=Role.ADMIN)
    doc = Document()
    doc.add_paragraph("{{ project_name }}")
    doc.add_paragraph("{{ bad-token }}")
    path = app_env / "locked.docx"
    doc.save(path)
    root = etree.fromstring(ZipFile(path).read("word/document.xml"))
    body = root.find(f"{{{W}}}body")
    control = etree.Element(f"{{{W}}}sdt")
    props = etree.SubElement(control, f"{{{W}}}sdtPr")
    tag = etree.SubElement(props, f"{{{W}}}tag")
    tag.set(f"{{{W}}}val", "protected_clause")
    lock = etree.SubElement(props, f"{{{W}}}lock")
    lock.set(f"{{{W}}}val", "contentLocked")
    content = etree.SubElement(control, f"{{{W}}}sdtContent")
    paragraph = etree.SubElement(content, f"{{{W}}}p")
    run = etree.SubElement(paragraph, f"{{{W}}}r")
    text = etree.SubElement(run, f"{{{W}}}t")
    text.text = "{{ secret_name }}"
    body.insert(0, control)
    updated = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    import io
    import zipfile
    buffer = io.BytesIO()
    with ZipFile(path) as source, zipfile.ZipFile(buffer, "w") as dest:
        for item in source.infolist():
            payload = updated if item.filename == "word/document.xml" else source.read(item.filename)
            dest.writestr(item, payload)
    path.write_bytes(buffer.getvalue())

    diagnostics = scan_docx_token_diagnostics(path)
    assert any(item[1] == "MALFORMED_NAMED_TOKEN" for item in diagnostics)
    assert any(item[1] == "PROTECTED_CONTENT_TOKEN" for item in diagnostics)
    matches = scan_docx_tokens(path)
    destinations = propose_destinations("berth_watch_report", matches, digest_file(path))
    assert all(item.physical_token_id != "secret_name" for item in destinations)
    inventory = TemplateRegistrationInspector().inspect(path)
    kinds = {item.exception_type for item in inventory.exceptions}
    assert "MALFORMED_NAMED_TOKEN" in kinds
    assert "PROTECTED_CONTENT_TOKEN" in kinds

    registry = TemplateRegistry(app_env / "registry2")
    upload_template(
        actor=admin,
        display_name="Locked",
        template_id="berth_watch_locked",
        version="0.1.0",
        filename="locked.docx",
        content=path.read_bytes(),
        registry=registry,
    )
    seed_guided_review_from_named_tokens(actor=admin, template_id="berth_watch_locked", version="0.1.0")
    update_guided_slot(
        actor=admin,
        template_id="berth_watch_locked",
        version="0.1.0",
        slot_id="project_name",
        required=True,
        confirm=True,
    )
    blocked = validate_guided_review(actor=admin, template_id="berth_watch_locked", version="0.1.0")
    assert blocked["ok"] is False
    assert any("Malformed token" in item for item in blocked["findings"])
    assert any("Locked content control" in item for item in blocked["findings"])


def test_recognized_repeating_section_requires_reviewed_row_prototype(app_env: Path) -> None:
    admin = create_user(name="Admin", email="reg-admin4@example.test", password="pass-reg-1", role=Role.ADMIN)
    doc = Document()
    table = doc.add_table(rows=2, cols=1)
    table.cell(0, 0).text = "Watch"
    table.cell(1, 0).text = "{{ watch_id }}"
    path = app_env / "repeat.docx"
    doc.save(path)
    root = etree.fromstring(ZipFile(path).read("word/document.xml"))
    body = root.find(f"{{{W}}}body")
    assert body is not None
    tbl = body.find(f"{{{W}}}tbl")
    assert tbl is not None
    control = etree.Element(f"{{{W}}}sdt")
    props = etree.SubElement(control, f"{{{W}}}sdtPr")
    etree.SubElement(props, f"{{{W}}}repeatingSection")
    content = etree.SubElement(control, f"{{{W}}}sdtContent")
    body.replace(tbl, control)
    content.append(tbl)
    updated = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    import io
    import zipfile
    buffer = io.BytesIO()
    with ZipFile(path) as source, zipfile.ZipFile(buffer, "w") as dest:
        for item in source.infolist():
            payload = updated if item.filename == "word/document.xml" else source.read(item.filename)
            dest.writestr(item, payload)
    path.write_bytes(buffer.getvalue())

    matches = scan_docx_tokens(path)
    assert matches and all(item.in_repeating_section for item in matches)
    destinations = propose_destinations("berth_watch_report", matches, digest_file(path))
    assert destinations[0].bindings[0].locator["table_decision"] == "REPEAT"
    registry = TemplateRegistry(app_env / "registry4")
    upload_template(
        actor=admin,
        display_name="Repeat",
        template_id="berth_watch_repeat",
        version="0.1.0",
        filename="repeat.docx",
        content=path.read_bytes(),
        registry=registry,
    )
    seed_guided_review_from_named_tokens(actor=admin, template_id="berth_watch_repeat", version="0.1.0")
    update_guided_slot(
        actor=admin,
        template_id="berth_watch_repeat",
        version="0.1.0",
        slot_id="watch_id",
        required=True,
        confirm=True,
    )
    blocked = validate_guided_review(actor=admin, template_id="berth_watch_repeat", version="0.1.0")
    assert blocked["ok"] is False
    assert any("reviewed row prototype required" in item for item in blocked["findings"])
    with pytest.raises(ApplicationException, match="cannot be mapped as a scalar"):
        update_guided_slot(
            actor=admin,
            template_id="berth_watch_repeat",
            version="0.1.0",
            slot_id="watch_id",
            table_decision="SCALAR",
            confirm=True,
        )
    review = validate_guided_review(actor=admin, template_id="berth_watch_repeat", version="0.1.0")
    assert review["ok"] is False
    from proposal_ai_agent.template_architecture.models import TemplateReview

    draft = TemplateReview.model_validate_json(
        (app_env / "workspace" / "berth_watch_repeat" / "0.1.0" / "guided_review" / "draft_template_review.json").read_text(
            encoding="utf-8"
        )
    )
    with pytest.raises(ValueError, match="cannot be compiled as scalar named tokens"):
        TemplateCompiler().compile_review(
            source=Path(get_template_record("berth_watch_repeat", "0.1.0").source_docx),
            registry_root=registry.root,
            review=draft,
            approve=False,
        )


def _classify(admin, template_id: str, **updates) -> None:
    update_guided_slot(
        actor=admin,
        template_id=template_id,
        version="0.1.0",
        confirm=True,
        **updates,
    )


def test_optional_paragraph_is_omitted_or_retained_in_docx(app_env: Path) -> None:
    admin = create_user(name="Admin", email="reg-admin5@example.test", password="pass-reg-1", role=Role.ADMIN)
    doc = Document()
    doc.add_heading("Annex", level=1)
    doc.add_paragraph("{{ annex_note }}")
    doc.add_paragraph("Fixed trailer")
    doc.add_paragraph("{{ project_name }}")
    path = app_env / "annex.docx"
    doc.save(path)
    registry = TemplateRegistry(app_env / "registry5")
    upload_template(
        actor=admin,
        display_name="Annex",
        template_id="annex_note_report",
        version="0.1.0",
        filename="annex.docx",
        content=path.read_bytes(),
        registry=registry,
    )
    seed_guided_review_from_named_tokens(actor=admin, template_id="annex_note_report", version="0.1.0")
    unconfirmed = validate_guided_review(actor=admin, template_id="annex_note_report", version="0.1.0")
    assert unconfirmed["ok"] is False
    assert any("not confirmed" in item for item in unconfirmed["findings"])
    _classify(admin, "annex_note_report", slot_id="project_name", required=True)
    _classify(admin, "annex_note_report", slot_id="annex_note", required=False)
    ready = validate_guided_review(actor=admin, template_id="annex_note_report", version="0.1.0")
    assert ready["ok"] is True, ready["findings"]
    save_guided_review(actor=admin, template_id="annex_note_report", version="0.1.0")
    compiled = compile_template(
        actor=admin,
        template_id="annex_note_report",
        version="0.1.0",
        registry_root=registry.root,
    )
    assert compiled.status == "COMPILED"
    package = registry.load_isolated_draft("annex_note_report", "0.1.0")
    annex = next(item for item in package.slot_contracts if item.slot_id == "annex_note")
    assert annex.required is False
    assert annex.omission_policy == "BLANK_IF_MISSING"
    assert package.binding(annex.binding_id).locator["fallback_behavior"] == "BLANK"
    project = next(item for item in package.slot_contracts if item.slot_id == "project_name")
    assert package.binding(project.binding_id).locator["fallback_behavior"] == "FAIL"
    source = registry.root / "annex_note_report" / "0.1.0" / "template.docx"
    source_hash = digest_file(source)
    plans = GenerationBlockPlanStore(app_env / "plans")
    candidate = plans.load_candidate("annex_note_report", "0.1.0")
    assert candidate.approval_status.value == "CANDIDATE"
    assert not plans.approved_path("annex_note_report", "0.1.0").is_file()
    with pytest.raises(ValueError, match="package must be approved before plan approval"):
        plans.approve_candidate(package, actor="qa-reviewer")

    def publish(name: str, annex_value: str) -> bytes:
        output = app_env / name
        publish_docx_operations(
            source,
            output,
            (
                (package.binding(project.binding_id), "Harbour Watch"),
                (package.binding(annex.binding_id), annex_value),
            ),
        )
        assert digest_file(source) == source_hash
        return ZipFile(output).read("word/document.xml")

    omitted = publish("omitted.docx", "")
    retained = publish("retained.docx", "Night tide annex.")
    assert b"Annex" in omitted and b"Fixed trailer" in omitted and b"Harbour Watch" in omitted
    assert b"annex_note" not in omitted and b"Night tide annex." not in omitted
    assert b"Night tide annex." in retained and b"Annex" in retained and b"Fixed trailer" in retained
    assert digest_file(app_env / "omitted.docx") != digest_file(app_env / "retained.docx")
    meta = _load_meta("annex_note_report", "0.1.0")
    meta["confirmed"] = ["project_name"]
    _save_meta("annex_note_report", "0.1.0", meta)
    with pytest.raises(ApplicationException, match="Guided mapping is not approved"):
        approve_template(
            actor=admin,
            template_id="annex_note_report",
            version="0.1.0",
            registry_root=registry.root,
        )
    assert package.manifest.identity.registration_status.value == "DRAFT"


def test_blocking_inspector_exceptions_stop_qa_certification(app_env: Path) -> None:
    admin = create_user(name="Admin", email="reg-admin6@example.test", password="pass-reg-1", role=Role.ADMIN)
    doc = Document()
    doc.add_paragraph("{{ project_name }}")
    path = app_env / "clean.docx"
    doc.save(path)
    registry = TemplateRegistry(app_env / "registry6")
    upload_template(
        actor=admin,
        display_name="Clean",
        template_id="clean_note_report",
        version="0.1.0",
        filename="clean.docx",
        content=path.read_bytes(),
        registry=registry,
    )
    seed_guided_review_from_named_tokens(actor=admin, template_id="clean_note_report", version="0.1.0")
    _classify(admin, "clean_note_report", slot_id="project_name", required=True)
    save_guided_review(actor=admin, template_id="clean_note_report", version="0.1.0")
    compile_template(
        actor=admin,
        template_id="clean_note_report",
        version="0.1.0",
        registry_root=registry.root,
    )
    record = get_template_record("clean_note_report", "0.1.0")
    assert record is not None and record.source_docx is not None
    source = Path(record.source_docx)
    root = etree.fromstring(ZipFile(source).read("word/document.xml"))
    text = root.find(f".//{{{W}}}t")
    assert text is not None and text.text is not None
    text.text = text.text + " {{ bad-token }}"
    updated = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    import io
    import zipfile
    buffer = io.BytesIO()
    with ZipFile(source) as incoming, zipfile.ZipFile(buffer, "w") as dest:
        for item in incoming.infolist():
            payload = updated if item.filename == "word/document.xml" else incoming.read(item.filename)
            dest.writestr(item, payload)
    source.write_bytes(buffer.getvalue())
    with pytest.raises(ApplicationException, match="Blocking registration exceptions"):
        approve_template(
            actor=admin,
            template_id="clean_note_report",
            version="0.1.0",
            registry_root=registry.root,
        )
    assert registry.load_isolated_draft("clean_note_report", "0.1.0").manifest.identity.registration_status.value == "DRAFT"


def test_malformed_docx_upload_is_rejected(app_env: Path) -> None:
    admin = create_user(name="Admin", email="reg-admin3@example.test", password="pass-reg-1", role=Role.ADMIN)
    with pytest.raises(ApplicationException) as caught:
        upload_template(
            actor=admin,
            display_name="Broken",
            template_id="berth_watch_broken",
            version="0.1.0",
            filename="broken.docx",
            content=b"not-a-docx",
            registry=TemplateRegistry(app_env / "registry3"),
        )
    assert caught.value.error.code == "TEMPLATE_UPLOAD_INVALID"
