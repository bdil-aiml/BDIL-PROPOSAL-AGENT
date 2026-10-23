"""Integration gaps: retained optional fact paths, activation, and preflight."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from docx import Document

from proposal_ai_agent.application.auth.users import (
    ApprovalStatus,
    Role,
    UserRecord,
    create_user,
)
from proposal_ai_agent.application.config import reset_settings_cache
from proposal_ai_agent.application.persistence.db import initialize_database, reset_db_state
from proposal_ai_agent.application.services.template_admin_service import (
    ensure_template_admin_schema,
)
from proposal_ai_agent.application.contract_form import accepted_extra_roots
from proposal_ai_agent.application.contracts import ProposalCreateRequest
from proposal_ai_agent.application.services.exceptions import ApplicationException
from proposal_ai_agent.application.services.guided_review_service import (
    save_guided_review,
    seed_guided_review_from_named_tokens,
    update_guided_slot,
    validate_guided_review,
)
from proposal_ai_agent.application.services.job_service import JobService
from proposal_ai_agent.application.services.preflight_service import PreflightService
from proposal_ai_agent.application.services.proposal_service import ProposalService
from proposal_ai_agent.application.services.template_admin_service import (
    compile_template,
    upload_template,
)
from proposal_ai_agent.application.services.template_service import TemplateService
from proposal_ai_agent.template_architecture.certification_gates import (
    evaluate_input_completeness,
)
from proposal_ai_agent.template_architecture.models import RegistrationStatus
from proposal_ai_agent.template_architecture.package_lifecycle import (
    LifecycleStatus,
    PackageLifecycleStore,
    assert_active_for_new_job,
)
from proposal_ai_agent.template_architecture.publisher import publish_docx_operations
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.runtime import FactSelector

QA_REGISTRY = Path(r"C:\bdil_qa_watch_cycle\registry")


@pytest.fixture()
def app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PROPOSAL_APP_DB_PATH", str(tmp_path / "reg.db"))
    monkeypatch.setenv("PROPOSAL_APP_SESSION_SECRET", "gap-secret")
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


def test_legacy_package_without_lifecycle_file_stays_active(tmp_path: Path) -> None:
    assert PackageLifecycleStore(tmp_path).status("project_pru", "2.0.9") is LifecycleStatus.ACTIVE


def test_marking_optional_keeps_declared_fact_path_and_publishes(app_env: Path) -> None:
    admin = create_user(
        name="Admin", email="gap-admin@example.test", password="pass-reg-1", role=Role.ADMIN
    )
    document = Document()
    document.add_heading("Annex", level=1)
    document.add_paragraph("{{ annex_note }}")
    document.add_paragraph("Fixed trailer")
    document.add_paragraph("{{ project_name }}")
    source = app_env / "annex.docx"
    document.save(source)
    registry = TemplateRegistry(app_env / "registry")
    upload_template(
        actor=admin,
        display_name="Annex",
        template_id="annex_note_report",
        version="0.1.0",
        filename="annex.docx",
        content=source.read_bytes(),
        registry=registry,
    )
    seed_guided_review_from_named_tokens(
        actor=admin, template_id="annex_note_report", version="0.1.0"
    )
    update_guided_slot(
        actor=admin,
        template_id="annex_note_report",
        version="0.1.0",
        slot_id="project_name",
        required=True,
        confirm=True,
    )
    update_guided_slot(
        actor=admin,
        template_id="annex_note_report",
        version="0.1.0",
        slot_id="annex_note",
        required=False,
        required_facts="",
        confirm=True,
    )
    review = validate_guided_review(
        actor=admin, template_id="annex_note_report", version="0.1.0"
    )
    assert review["ok"] is True, review["findings"]
    save_guided_review(actor=admin, template_id="annex_note_report", version="0.1.0")
    compile_template(
        actor=admin,
        template_id="annex_note_report",
        version="0.1.0",
        registry_root=registry.root,
    )
    package = registry.load_isolated_draft("annex_note_report", "0.1.0")
    annex = package.slot("annex_note")
    project = package.slot("project_name")
    assert annex.required is False
    assert annex.required_facts == ("annex_note",)
    assert project.required_facts == ("project_name",)
    assert "annex_note" in accepted_extra_roots(package)
    assert "not_a_declared_root" not in accepted_extra_roots(package)

    selector = FactSelector()
    supplied = selector.select(
        annex, {"project_name": "Harbour Watch", "annex_note": "Night tide annex."}
    )
    assert supplied.selected["annex_note"] == "Night tide annex."
    omitted = selector.select(annex, {"project_name": "Harbour Watch"})
    assert omitted.action == "BLANK"
    assert omitted.selected == {}
    gate = evaluate_input_completeness(package, {"annex_note": "Night tide annex."})
    assert "project_name" in gate["gate_2"]["missing_by_slot"]

    template = registry.root / "annex_note_report" / "0.1.0" / "template.docx"

    def published(name: str, annex_value: str) -> bytes:
        output = app_env / name
        publish_docx_operations(
            template,
            output,
            (
                (package.binding(project.binding_id), "Harbour Watch"),
                (package.binding(annex.binding_id), annex_value),
            ),
        )
        return ZipFile(output).read("word/document.xml")

    retained = published("retained.docx", supplied.selected["annex_note"])
    removed = published("omitted.docx", "")
    assert b"Night tide annex." in retained
    assert b"annex_note" not in removed
    assert b"Night tide annex." not in removed
    assert b"Fixed trailer" in removed and b"Harbour Watch" in removed


def test_not_activated_package_is_excluded_from_generation(tmp_path: Path) -> None:
    assert LifecycleStatus.NOT_ACTIVATED.value == "NOT_ACTIVATED"
    store = PackageLifecycleStore(tmp_path)
    from proposal_ai_agent.template_architecture.package_lifecycle import (
        PackageLifecycleRecord,
        utc_now_iso,
    )

    store.append(
        PackageLifecycleRecord(
            event_id="evt-not-active",
            template_id="harbour_watch_cycle",
            template_version="0.1.0",
            status=LifecycleStatus.NOT_ACTIVATED,
            package_hash="a" * 64,
            template_hash="b" * 64,
            recorded_at=utc_now_iso(),
            actor="qa-signoff@example.test",
            reason="approved and awaiting activation",
        )
    )
    assert store.status("harbour_watch_cycle", "0.1.0") is LifecycleStatus.NOT_ACTIVATED

    class _Registry:
        root = tmp_path

        def list(self):
            return [("harbour_watch_cycle", "0.1.0"), ("project_pru", "2.0.9")]

        def load(self, template_id, version):
            return SimpleNamespace(
                manifest=SimpleNamespace(
                    identity=SimpleNamespace(
                        registration_status=RegistrationStatus.APPROVED,
                        template_id=template_id,
                        template_version=version,
                    )
                )
            )

        def lifecycle_status(self, template_id, version):
            if template_id == "project_pru":
                return LifecycleStatus.ACTIVE
            return store.status(template_id, version)

    catalog = TemplateService(_Registry()).list_approved()
    assert [item.template_id for item in catalog] == ["project_pru"]
    with pytest.raises(Exception, match="NOT_ACTIVATED|not active|PACKAGE_NOT_ACTIVE"):
        assert_active_for_new_job(_Registry(), "harbour_watch_cycle", "0.1.0")


def test_invalid_repeat_input_stops_before_provider(tmp_path: Path) -> None:
    if not (QA_REGISTRY / "harbour_watch_cycle" / "0.1.0" / "manifest.json").is_file():
        pytest.skip("isolated harbour_watch_cycle QA package is not present")
    calls = {"count": 0}

    def provider_factory():
        calls["count"] += 1
        raise AssertionError("provider must not be constructed")

    templates = TemplateService(TemplateRegistry(QA_REGISTRY))
    preflight = PreflightService(templates)
    jobs = JobService(
        jobs_root=tmp_path / "jobs",
        template_service=templates,
        preflight_service=preflight,
        provider_factory=provider_factory,
        run_inline=True,
    )
    service = ProposalService(preflight_service=preflight, job_service=jobs)
    owner = UserRecord(
        id="qa-user",
        name="QA",
        email="qa@example.test",
        role=Role.ADMIN,
        approval_status=ApprovalStatus.APPROVED,
        is_active=True,
        created_at="2026-10-21T00:00:00Z",
        updated_at="2026-10-21T00:00:00Z",
        last_login_at=None,
        password_hash="x",
    )
    evidence = "The harbour cycle recorded calm water and two staffed watches."
    base = {"project_name": "Harbour Watch", "watch_cycle_evidence": evidence}
    rows = [
        {"watch_id": f"W{index:02d}", "mark": f"Mark{index:02d}"}
        for index in range(1, 14)
    ]
    cases = {
        "rows_13": {**base, "watches": rows},
        "missing": dict(base),
        "invalid": {**base, "watches": "not-a-list"},
        "undeclared": {**base, "watches": rows[:1], "not_a_declared_root": "no"},
    }
    for name, facts in cases.items():
        with pytest.raises(ApplicationException) as caught:
            service.create(
                ProposalCreateRequest(
                    template_id="harbour_watch_cycle",
                    template_version="0.1.0",
                    structured_facts=facts,
                ),
                owner=owner,
            )
        assert calls["count"] == 0, name
        assert caught.value.error.code in {"INPUT_INCOMPLETE", "INVALID_PROJECT_FACTS"}, name


def test_approved_family_slots_keep_their_fact_paths() -> None:
    registry = TemplateRegistry(Path("template_registry"))
    expected = {
        ("project_pru", "2.0.9"): {
            "t1_document_number": True,
            "t1_issue": True,
            "t1_revision": True,
            "t1_date": True,
            "t0_document_no": True,
        },
        ("shipping_policy_central", "2.0.1"): {"investment_total": True},
        ("shipping_policy_state", "2.0.1"): {"investment_total": True},
        ("technical_proposal", "2.0.1"): {"document_id": True, "version_number": True},
    }
    for (template_id, version), slots in expected.items():
        package = registry.load(template_id, version)
        for slot_id, has_application_value in slots.items():
            slot = package.slot(slot_id)
            assert slot.required_facts == ()
            assert (slot.application_value is not None) is has_application_value
            assert slot.required is True
            assert slot.omission_policy == "NEEDS_INPUT"
