"""Authenticated RELEASED download through FastAPI with a test-only provider.

Proves the backend flow. It does not prove live Claude quality or a human
production sign-off. The provider never enters production routing.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from proposal_ai_agent.api.app import create_app
from proposal_ai_agent.api.deps import (
    get_artifact_service,
    get_job_service,
    get_proposal_service,
)
from proposal_ai_agent.application.auth.users import Role, create_user
from proposal_ai_agent.application.config import reset_settings_cache
from proposal_ai_agent.application.persistence.db import reset_db_state
from proposal_ai_agent.application.services.artifact_service import ArtifactService
from proposal_ai_agent.application.services.job_service import JobService
from proposal_ai_agent.application.services.ownership_service import create_owned_generation
from proposal_ai_agent.application.services.preflight_service import PreflightService
from proposal_ai_agent.application.services.proposal_service import ProposalService
from tests.helpers.destination_aware_offline_provider import (
    DestinationAwareOfflineProvider,
    _evidence_sentences,
)
from tests.helpers.shipping_released_facts import (
    PROPOSAL_TITLE,
    build_released_e2e_facts,
    facts_for_authenticated_submission,
)



def test_destination_aware_provider_assigns_distinct_evidence_sentences() -> None:
    provider = DestinationAwareOfflineProvider()
    contract = (
        "VERIFIED FACTS ONLY:\n"
        "- scope: Pay dues. Wait tide.\n"
        "AUTHORING CRAFT:\n"
        "- stay inside the evidence\n"
    )
    first = provider._destination_sentence("dest_a", contract)
    second = provider._destination_sentence("dest_b", contract)
    assert first != second
    assert {first, second} == set(_evidence_sentences(contract))
    assert "dest_a" not in first and "dest_b" not in second
    assert provider._destination_sentence("dest_a", contract) == first
    assert len(PROPOSAL_TITLE) < 40


def _csrf(client: TestClient) -> str:
    page = client.get("/")
    match = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page.text)
    if match is None:
        match = re.search(r'value="([^"]+)"[^>]*name="csrf_token"', page.text)
    assert match is not None
    return match.group(1)


def _login(client: TestClient, email: str) -> str:
    from tests.helpers.backend_session import authenticated_session
    return authenticated_session(client,email)


@pytest.fixture
def released_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "released_e2e"
    jobs_root = root / "jobs"
    jobs_root.mkdir(parents=True)
    monkeypatch.setenv("PROPOSAL_APP_DB_PATH", str(root / "app.db"))
    monkeypatch.setenv("PROPOSAL_APP_COOKIE_SECURE", "false")
    monkeypatch.setenv("APPLICATION_PROVIDER", "offline")
    reset_settings_cache()
    reset_db_state()
    import proposal_ai_agent.application.services.job_service as job_service_mod
    import proposal_ai_agent.application.services.proposal_human_review_service as review_mod

    monkeypatch.setattr(job_service_mod, "APPLICATION_JOBS_ROOT", jobs_root)
    monkeypatch.setattr(review_mod, "APPLICATION_JOBS_ROOT", jobs_root)
    get_job_service.cache_clear()
    get_proposal_service.cache_clear()
    jobs = JobService(
        jobs_root=jobs_root,
        provider_factory=DestinationAwareOfflineProvider,
        run_inline=True,
        provider_name="offline",
    )
    proposals = ProposalService(
        preflight_service=PreflightService(),
        job_service=jobs,
    )
    app = create_app()
    app.dependency_overrides[get_job_service] = lambda: jobs
    app.dependency_overrides[get_proposal_service] = lambda: proposals
    app.dependency_overrides[get_artifact_service] = lambda: ArtifactService(jobs)
    owner = create_user(
        name="Release owner",
        email="release-owner@example.test",
        password="test-pass-998",
        role=Role.USER,
    )
    other = create_user(
        name="Release other",
        email="release-other@example.test",
        password="test-pass-998",
        role=Role.USER,
    )
    try:
        yield app, jobs_root, owner, other
    finally:
        reset_db_state()
        reset_settings_cache()
        get_job_service.cache_clear()
        get_proposal_service.cache_clear()


def test_shipping_central_released_download_http(released_app) -> None:
    app, jobs_root, owner, other = released_app
    facts = build_released_e2e_facts()
    assert facts["provenance"]
    assert set(facts["provenance"].values()) == {"LEGACY_UNKNOWN"}
    submitted = facts_for_authenticated_submission(facts)
    assert "USER_SUPPLIED" not in submitted["provenance"].values()
    with TestClient(app) as anon:
        denied = anon.get("/api/proposals/job-does-not-exist/artifact")
        assert denied.status_code == 401
        assert denied.json()["code"] == "UNAUTHENTICATED"
    with TestClient(app) as client:
        token = _login(client, owner.email)
        created = client.post(
            "/api/proposals",
            json={
                "template_id": "shipping_policy_central",
                "template_version": "2.0.1",
                "structured_facts": submitted,
                "confirm_generate": True,
            },
            headers={"X-CSRF-Token": token},
        )
        assert created.status_code == 200, created.text[:1500]
        body = created.json()
        job_id = body["job_id"]
        assert body["status"] == "HUMAN_REVIEW_REQUIRED"
        engine = json.loads((jobs_root / job_id / "engine_result.json").read_text(encoding="utf-8"))
        usability = engine["document_usability"]
        assert usability["verdict"] == "PASS"
        assert not engine.get("machine_hard_block")
        assert engine["docx_acceptance"]["accepted"] is True
        assert not engine.get("failed_slot_ids")
        docx = jobs_root / job_id / "shipping_policy_central_2.0.1.docx"
        on_disk = hashlib.sha256(docx.read_bytes()).hexdigest()
        assert on_disk == engine["docx_acceptance"]["docx_sha256"]
        locked = client.get(f"/api/proposals/{job_id}/artifact")
        assert locked.status_code == 409
        assert locked.json()["code"] == "ARTIFACT_UNAVAILABLE"

        reject_id = uuid4().hex
        shutil.copytree(jobs_root / job_id, jobs_root / reject_id)
        reject_meta_path = jobs_root / reject_id / "meta.json"
        reject_meta = json.loads(reject_meta_path.read_text(encoding="utf-8"))
        reject_meta["job_id"] = reject_id
        reject_meta_path.write_text(json.dumps(reject_meta), encoding="utf-8")
        create_owned_generation(
            user_id=owner.id,
            template_id="shipping_policy_central",
            template_version="2.0.1",
            job_id=reject_id,
            provider="offline",
            model=None,
            title="Reject copy",
        )
        rejected = client.post(
            f"/proposals/{reject_id}/review/reject-document",
            data={"csrf_token": token, "reason": "Independent rejection"},
            follow_redirects=False,
        )
        assert rejected.status_code == 303
        assert "error=" not in rejected.headers.get("location", "")
        reject_status = client.get(f"/api/proposals/{reject_id}")
        assert reject_status.status_code == 200
        assert reject_status.json()["status"] == "REJECTED"
        reject_download = client.get(f"/api/proposals/{reject_id}/artifact")
        assert reject_download.status_code == 409

        approved = client.post(
            f"/proposals/{job_id}/review/approve-document",
            data={"csrf_token": token},
            follow_redirects=False,
        )
        assert approved.status_code == 303, approved.text[:500]
        assert "error=" not in approved.headers.get("location", "")
        released = client.get(f"/api/proposals/{job_id}")
        assert released.status_code == 200
        assert released.json()["status"] == "RELEASED"
        download = client.get(f"/api/proposals/{job_id}/artifact")
        assert download.status_code == 200
        assert hashlib.sha256(download.content).hexdigest() == on_disk

        snapshot = next((jobs_root / job_id / "released_revisions").rglob("*.docx"))
        payload = bytearray(snapshot.read_bytes())
        payload[-1] ^= 0xFF
        snapshot.write_bytes(payload)
        stale = client.get(f"/api/proposals/{job_id}/artifact")
        assert stale.status_code == 409
        assert stale.json()["code"] == "ARTIFACT_UNAVAILABLE"

    with TestClient(app) as stranger:
        _login(stranger, other.email)
        hidden = stranger.get(f"/api/proposals/{job_id}")
        hidden_file = stranger.get(f"/api/proposals/{job_id}/artifact")
        assert hidden.status_code == 404
        assert hidden.json()["code"] == "JOB_NOT_FOUND"
        assert hidden_file.status_code == 404
        assert hidden_file.json()["code"] == "JOB_NOT_FOUND"
