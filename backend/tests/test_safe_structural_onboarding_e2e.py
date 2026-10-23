"""SAFE verification — structural onboarding E2E for a synthetic unseen DOCX.

Proves application-layer lifecycle only (upload → inspect → guided review →
validate → compile → approve → activate → live catalog).

Evidence boundary (IMPORTANT):
- This test exercises current activate_template() behavior, which does NOT
  require an APPROVED matching runtime plan before activation.
- Therefore it does NOT prove future safe/atomic activation governance.
- TODO(debt/activation-governance): require matching approved runtime plan
  as an atomic activation precondition; update this test when that lands.

Does NOT claim region promotion, evidence-contract expansion, or live prose.
No live provider calls. Isolated tmp registry/workspace/SQLite only.
"""

from __future__ import annotations

import hashlib
import re
import socket
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

from proposal_ai_agent.api.app import create_app
from proposal_ai_agent.application.auth.users import Role, create_user
from proposal_ai_agent.application.config import reset_settings_cache
from proposal_ai_agent.application.persistence.db import (
    get_connection,
    initialize_database,
    reset_db_state,
)
from proposal_ai_agent.application.services.exceptions import ApplicationException
from proposal_ai_agent.application.services.guided_review_service import (
    load_guided_review_page,
    save_guided_review,
    seed_guided_review_from_named_tokens,
    update_guided_slot,
    validate_guided_review,
)
from proposal_ai_agent.application.services.template_admin_service import (
    activate_template,
    approve_template,
    compile_template,
    ensure_template_admin_schema,
    get_template_record,
    inspect_template,
    upload_template,
    validate_template,
)
from proposal_ai_agent.application.services.template_service import TemplateService
from proposal_ai_agent.template_architecture.models import RegistrationStatus
from proposal_ai_agent.template_architecture.named_token import scan_docx_tokens
from proposal_ai_agent.template_architecture.package_lifecycle import LifecycleStatus
from proposal_ai_agent.template_architecture.registry import TemplateRegistry, digest_file

TEMPLATE_ID = "equipment_inspection_report"
VERSION_V1 = "1.0.0"
VERSION_V2 = "1.0.1"

# MUSTACHE convention discovered from named_token.MUSTACHE_ANY:
# {{ token_id }} where token_id matches [A-Za-z0-9][A-Za-z0-9_]* with ≥1 letter.
# Avoid NARRATIVE_STEMS so propose_destinations stays USER_FACT / APPLICATION_OWNED.
_TOKEN_LINES = (
    ("Document Number", "document_number"),  # APPLICATION_OWNED
    ("Version", "VERSION_NUMBER"),  # APPLICATION_OWNED
    ("Project Name", "project_name"),  # USER_FACT (identity shared token id)
    ("Inspection Date", "inspection_date"),
    ("Equipment Name", "equipment_name"),
    ("Equipment ID", "equipment_id"),
    ("Manufacturer", "manufacturer_name"),
    ("Model", "equipment_model"),
    ("Serial Number", "serial_number"),
    ("Rated Power", "rated_power"),
    ("Operating Voltage", "operating_voltage"),
    ("Operating Temperature", "operating_temperature"),
    ("Weight", "weight_kg"),
    ("Prepared By", "prepared_by"),
    ("Reviewed By", "reviewed_by"),
    ("Approved By", "approved_by"),
    # APPLICATION_OWNED optional-style identity field (supported; no empty USER_FACT)
    ("Document ID", "DOCUMENT_ID"),
)

_CSRF_RE = re.compile(
    r'name=["\']csrf_token["\'][^>]*value=["\']([^"\']+)["\']'
    r'|value=["\']([^"\']+)["\'][^>]*name=["\']csrf_token["\']'
)


def _mustache(token_id: str) -> str:
    return "{{ " + token_id + " }}"


def build_equipment_inspection_docx(path: Path, *, variant: str = "v1") -> Path:
    """Create a valid Equipment Inspection Report DOCX with supported named tokens."""
    doc = Document()
    # Ensure Heading styles exist (python-docx default template provides them).
    doc.add_heading("Equipment Inspection Report", level=1)
    doc.add_paragraph(
        "Synthetic structural-onboarding fixture — not derived from BDIL proposal templates."
    )
    if variant != "v1":
        doc.add_paragraph(f"Variant marker: {variant}")

    doc.add_heading("Cover Information", level=1)
    for label, token in _TOKEN_LINES[:4]:
        doc.add_paragraph(f"{label}: {_mustache(token)}")

    doc.add_heading("1. Inspection Overview", level=1)
    doc.add_heading("1.1 Purpose", level=2)
    doc.add_paragraph(
        "This report records equipment inspection results for contractual acceptance."
    )
    doc.add_heading("1.2 Inspection Scope", level=2)
    doc.add_paragraph(
        "Scope covers identity verification, technical parameters, and checklist observations."
    )

    doc.add_heading("2. Equipment Information", level=1)
    for label, token in _TOKEN_LINES[4:9]:
        doc.add_paragraph(f"{label}: {_mustache(token)}")

    doc.add_heading("3. Technical Parameters", level=1)
    for label, token in _TOKEN_LINES[9:13]:
        doc.add_paragraph(f"{label}: {_mustache(token)}")

    doc.add_heading("4. Verification Checklist", level=1)
    table = doc.add_table(rows=4, cols=4)
    headers = ("Parameter", "Expected", "Observed", "Status")
    for idx, text in enumerate(headers):
        table.rows[0].cells[idx].text = text
    # Observed column references section-3 values; do not duplicate named tokens
    # (duplicate occurrences create CONTEXT_IDENTITY destinations under current contract).
    table.rows[1].cells[0].text = "Rated Power"
    table.rows[1].cells[1].text = "As specified"
    table.rows[1].cells[2].text = "(see Technical Parameters)"
    table.rows[1].cells[3].text = "PASS/FAIL"
    table.rows[2].cells[0].text = "Operating Voltage"
    table.rows[2].cells[1].text = "As specified"
    table.rows[2].cells[2].text = "(see Technical Parameters)"
    table.rows[2].cells[3].text = "PASS/FAIL"
    table.rows[3].cells[0].text = "Serial Number"
    table.rows[3].cells[1].text = "Matches plate"
    table.rows[3].cells[2].text = "(see Equipment Information)"
    table.rows[3].cells[3].text = "PASS/FAIL"

    doc.add_heading("5. Inspection Findings", level=1)
    # Static prose only — no narrative named token (avoids LLM_WORDING destinations).
    doc.add_paragraph(
        "Findings are recorded by the inspector after checklist completion. "
        "No free-form LLM destination is required for this structural fixture."
    )

    doc.add_heading("6. Approval Information", level=1)
    for label, token in _TOKEN_LINES[13:]:
        doc.add_paragraph(f"{label}: {_mustache(token)}")

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path


@pytest.fixture()
def no_network(monkeypatch: pytest.MonkeyPatch):
    """Block external provider/network sockets; allow loopback for TestClient."""
    original_connect = socket.socket.connect
    original_create = socket.create_connection

    def _is_loopback(address) -> bool:
        host = address[0] if isinstance(address, tuple) else str(address)
        return host in {"127.0.0.1", "::1", "localhost"}

    def deny_connect(self, address):
        if _is_loopback(address):
            return original_connect(self, address)
        raise AssertionError(f"live network forbidden: connect {address!r}")

    def deny_create(address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host in {"127.0.0.1", "::1", "localhost"}:
            return original_create(address, *args, **kwargs)
        raise AssertionError(f"live network forbidden: create_connection {address!r}")

    monkeypatch.setattr(socket.socket, "connect", deny_connect)
    monkeypatch.setattr(socket, "create_connection", deny_create)


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_network):
    monkeypatch.setenv("PROPOSAL_APP_DB_PATH", str(tmp_path / "structural_e2e.db"))
    monkeypatch.setenv("PROPOSAL_APP_SESSION_SECRET", "structural-e2e-secret")
    monkeypatch.setenv("PROPOSAL_APP_COOKIE_SECURE", "false")
    reset_settings_cache()
    reset_db_state()
    initialize_database()
    ensure_template_admin_schema()

    workspace = tmp_path / "tpl_workspace"
    registry = tmp_path / "isolated_registry"
    registry.mkdir()
    plans = tmp_path / "runtime_plans"
    plans.mkdir()

    monkeypatch.setattr(
        "proposal_ai_agent.application.services.template_admin_service.TEMPLATE_WORKSPACE_ROOT",
        workspace,
    )
    monkeypatch.setattr(
        "proposal_ai_agent.application.services.template_admin_service.REGISTRY_ROOT",
        registry,
    )
    monkeypatch.setattr(
        "proposal_ai_agent.application.services.template_admin_service.RUNTIME_PLANS_ROOT",
        plans,
    )
    yield {
        "tmp": tmp_path,
        "workspace": workspace,
        "registry": registry,
        "plans": plans,
    }
    reset_db_state()
    reset_settings_cache()


@pytest.fixture()
def users(isolated_env):
    return {
        "user": create_user(
            name="User", email="user@example.com", password="pass-user-1", role=Role.USER
        ),
        "admin": create_user(
            name="Admin", email="admin@example.com", password="pass-admin-1", role=Role.ADMIN
        ),
    }


def _login(client: TestClient, email: str, password: str) -> None:
    token=client.get('/api/auth/csrf').json()['csrf_token']
    response=client.post('/api/auth/login',json={'email':email,'password':password},headers={'X-CSRF-Token':token})
    assert response.status_code==200


def _confirm_all(admin, template_id: str, version: str) -> None:
    page = load_guided_review_page(template_id=template_id, version=version)
    for row in page.rows:
        update_guided_slot(
            actor=admin,
            template_id=template_id,
            version=version,
            slot_id=row.slot_id,
            required=True,
            confirm=True,
        )


def _audit_actions(entity_id: str) -> set[str]:
    conn = get_connection()
    rows = conn.execute(
        "SELECT action FROM audit_events WHERE entity_id = ?",
        (entity_id,),
    ).fetchall()
    out: set[str] = set()
    for row in rows:
        out.add(row["action"] if hasattr(row, "keys") else row[0])
    return out


def test_synthetic_docx_uses_supported_mustache_tokens(tmp_path: Path, no_network) -> None:
    path = build_equipment_inspection_docx(tmp_path / "equipment_inspection_report.docx")
    assert path.is_file()
    # Valid OOXML package
    assert path.read_bytes()[:2] == b"PK"
    matches = scan_docx_tokens(path)
    token_ids = {m.token_id for m in matches}
    expected = {token for _, token in _TOKEN_LINES}
    assert expected <= token_ids
    assert all(m.syntax == "MUSTACHE" for m in matches)
    # Not a pre-registered package id
    prod = TemplateRegistry(Path("template_registry").resolve())
    assert (TEMPLATE_ID, VERSION_V1) not in set(prod.list())


def test_structural_onboarding_e2e_upload_to_live_catalog(
    isolated_env, users, tmp_path: Path
) -> None:
    admin = users["admin"]
    registry_root = isolated_env["registry"]
    registry = TemplateRegistry(registry_root)

    # --- Upload ---
    docx = build_equipment_inspection_docx(tmp_path / "source_v1.docx")
    content = docx.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    uploaded = upload_template(
        actor=admin,
        display_name="Equipment Inspection Report",
        template_id=TEMPLATE_ID,
        version=VERSION_V1,
        filename="equipment_inspection_report.docx",
        content=content,
        registry=registry,
    )
    assert uploaded.status == "DRAFT"
    assert uploaded.template_id == TEMPLATE_ID
    assert uploaded.version == VERSION_V1
    assert uploaded.display_name == "Equipment Inspection Report"
    assert uploaded.sha256 == digest
    assert uploaded.size_bytes == len(content)
    assert uploaded.uploaded_by == admin.id
    assert uploaded.source_docx is not None and uploaded.source_docx.is_file()
    assert digest_file(uploaded.source_docx) == digest

    # DRAFT not selectable in New Proposal catalog
    live_before = TemplateService(registry=registry).list_approved()
    assert not any(item.template_id == TEMPLATE_ID for item in live_before)

    # --- Inspect ---
    inspected = inspect_template(
        actor=admin, template_id=TEMPLATE_ID, version=VERSION_V1
    )
    assert inspected.status in {"INSPECTED", "REVIEW_REQUIRED"}
    assert inspected.inspection_path and Path(inspected.inspection_path).is_file()
    assert inspected.findings_json
    assert inspected.status not in {"APPROVED", "ACTIVE"}

    # --- Guided review (USER denied / ADMIN ok) ---
    app = create_app()
    user_client = TestClient(app)
    _login(user_client, "user@example.com", "pass-user-1")
    assert (
        user_client.get(f"/api/admin/templates/{TEMPLATE_ID}/{VERSION_V1}/mapping").status_code
        == 403
    )

    admin_client = TestClient(app)
    _login(admin_client, "admin@example.com", "pass-admin-1")
    token=admin_client.get('/api/auth/me').json()['csrf_token']
    assert admin_client.post(f"/api/admin/templates/{TEMPLATE_ID}/{VERSION_V1}/start-review",headers={"X-CSRF-Token":token}).status_code==200
    review_page = admin_client.get(f"/api/admin/templates/{TEMPLATE_ID}/{VERSION_V1}/mapping")
    assert review_page.status_code == 200
    assert isinstance(review_page.json(), dict)

    seed_guided_review_from_named_tokens(
        actor=admin, template_id=TEMPLATE_ID, version=VERSION_V1
    )
    page = load_guided_review_page(template_id=TEMPLATE_ID, version=VERSION_V1)
    assert page.rows
    assert page.source_hash == digest
    assert page.hash_mismatch is False
    assert page.inspector_summary  # inspection context present

    # One safe correction + confirm all
    first = page.rows[0]
    update_guided_slot(
        actor=admin,
        template_id=TEMPLATE_ID,
        version=VERSION_V1,
        slot_id=first.slot_id,
        display_name=(first.display_name + " (confirmed)"),
        confirm=True,
    )
    _confirm_all(admin, TEMPLATE_ID, VERSION_V1)

    validation = validate_guided_review(
        actor=admin, template_id=TEMPLATE_ID, version=VERSION_V1
    )
    assert validation["ok"] is True
    assert validation["status"] == "VALID"

    saved = save_guided_review(
        actor=admin, template_id=TEMPLATE_ID, version=VERSION_V1
    )
    assert saved.source_template_hash == digest
    assert saved.template_id == TEMPLATE_ID
    assert saved.template_version == VERSION_V1
    record = get_template_record(TEMPLATE_ID, VERSION_V1)
    assert record is not None and record.review_path
    reloaded = load_guided_review_page(template_id=TEMPLATE_ID, version=VERSION_V1)
    assert reloaded.source_hash == digest
    assert any(r.confirmed for r in reloaded.rows)

    # --- Compile via existing TemplateCompiler.compile_review boundary ---
    compiled = compile_template(
        actor=admin,
        template_id=TEMPLATE_ID,
        version=VERSION_V1,
        registry_root=registry_root,
    )
    assert compiled.status == "COMPILED"
    package_dir = registry_root / TEMPLATE_ID / VERSION_V1
    assert (package_dir / "manifest.json").is_file()
    assert (package_dir / "template.docx").is_file()
    assert (package_dir / "bindings.json").is_file()
    draft_pkg = registry.load_isolated_draft(TEMPLATE_ID, VERSION_V1)
    assert draft_pkg.manifest.identity.template_hash == digest
    assert draft_pkg.manifest.identity.template_id == TEMPLATE_ID
    assert draft_pkg.bindings

    # --- Package validation ---
    validated = validate_template(
        actor=admin,
        template_id=TEMPLATE_ID,
        version=VERSION_V1,
        registry_root=registry_root,
    )
    assert validated["ok"] is True

    # --- Approve ---
    approved = approve_template(
        actor=admin,
        template_id=TEMPLATE_ID,
        version=VERSION_V1,
        registry_root=registry_root,
    )
    assert approved.status == "APPROVED"
    assert approved.lifecycle_status == "NOT_ACTIVATED"
    assert registry.lifecycle_status(TEMPLATE_ID, VERSION_V1) is LifecycleStatus.NOT_ACTIVATED
    catalog_before = TemplateService(registry=registry).list_approved()
    assert not any(item.template_id == TEMPLATE_ID for item in catalog_before)
    with pytest.raises(ApplicationException) as inactive:
        TemplateService(registry=registry).resolve_approved(TEMPLATE_ID, VERSION_V1)
    assert inactive.value.error.code == "PACKAGE_NOT_ACTIVE"
    loaded = registry.load(TEMPLATE_ID, VERSION_V1)
    assert loaded.manifest.identity.registration_status is RegistrationStatus.APPROVED
    assert loaded.manifest.identity.template_hash == digest

    # Immutability — cannot overwrite same version
    with pytest.raises(ApplicationException) as dup:
        compile_template(
            actor=admin,
            template_id=TEMPLATE_ID,
            version=VERSION_V1,
            registry_root=registry_root,
        )
    assert dup.value.error.code == "TEMPLATE_DUPLICATE"

    # --- Activate ---
    activated = activate_template(
        actor=admin,
        template_id=TEMPLATE_ID,
        version=VERSION_V1,
        registry_root=registry_root,
    )
    assert activated.status == "ACTIVE"
    assert registry.lifecycle_status(TEMPLATE_ID, VERSION_V1) is LifecycleStatus.ACTIVE

    catalog = TemplateService(registry=registry).list_approved()
    match = [item for item in catalog if item.template_id == TEMPLATE_ID]
    assert len(match) == 1
    assert match[0].version == VERSION_V1
    TemplateService(registry=registry).assert_selectable_for_new_proposal(
        TEMPLATE_ID, VERSION_V1
    )

    # --- Versioning 1.0.1 ---
    docx_v2 = build_equipment_inspection_docx(
        tmp_path / "source_v2.docx", variant="v1.0.1"
    )
    upload_template(
        actor=admin,
        display_name="Equipment Inspection Report",
        template_id=TEMPLATE_ID,
        version=VERSION_V2,
        filename="equipment_inspection_report_101.docx",
        content=docx_v2.read_bytes(),
        registry=registry,
    )
    inspect_template(actor=admin, template_id=TEMPLATE_ID, version=VERSION_V2)
    seed_guided_review_from_named_tokens(
        actor=admin, template_id=TEMPLATE_ID, version=VERSION_V2
    )
    _confirm_all(admin, TEMPLATE_ID, VERSION_V2)
    assert validate_guided_review(
        actor=admin, template_id=TEMPLATE_ID, version=VERSION_V2
    )["ok"]
    save_guided_review(actor=admin, template_id=TEMPLATE_ID, version=VERSION_V2)
    compile_template(
        actor=admin,
        template_id=TEMPLATE_ID,
        version=VERSION_V2,
        registry_root=registry_root,
    )
    validate_template(
        actor=admin,
        template_id=TEMPLATE_ID,
        version=VERSION_V2,
        registry_root=registry_root,
    )
    approve_template(
        actor=admin,
        template_id=TEMPLATE_ID,
        version=VERSION_V2,
        registry_root=registry_root,
    )
    activate_template(
        actor=admin,
        template_id=TEMPLATE_ID,
        version=VERSION_V2,
        registry_root=registry_root,
    )

    catalog2 = TemplateService(registry=registry).list_approved()
    tip = next(item for item in catalog2 if item.template_id == TEMPLATE_ID)
    assert tip.version == VERSION_V2
    # Historical 1.0.0 still loadable
    historical = registry.load(TEMPLATE_ID, VERSION_V1)
    assert historical.manifest.identity.template_version == VERSION_V1
    assert historical.manifest.identity.registration_status is RegistrationStatus.APPROVED

    # Production registry untouched
    prod = TemplateRegistry(Path("template_registry").resolve())
    assert (TEMPLATE_ID, VERSION_V1) not in set(prod.list())
    assert (TEMPLATE_ID, VERSION_V2) not in set(prod.list())

    # --- Audit ---
    actions_v1 = _audit_actions(f"{TEMPLATE_ID}/{VERSION_V1}")
    for required in (
        "TEMPLATE_UPLOAD",
        "TEMPLATE_INSPECT",
        "TEMPLATE_REVIEW_STARTED",
        "TEMPLATE_REVIEW_UPDATED",
        "TEMPLATE_REVIEW_VALIDATED",
        "TEMPLATE_REVIEW_SAVED",
        "TEMPLATE_COMPILE",
        "TEMPLATE_APPROVE",
        "TEMPLATE_ACTIVATE",
    ):
        assert required in actions_v1, f"missing audit action {required}"
