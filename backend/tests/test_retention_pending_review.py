"""Retention must keep pending human reviews and released records still inside the retention window."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from proposal_ai_agent.application.auth.users import Role, create_user
from proposal_ai_agent.application.config import reset_settings_cache
from proposal_ai_agent.application.persistence.db import (
    initialize_database,
    reset_db_state,
    transaction,
)
from proposal_ai_agent.application.services.cleanup_service import run_cleanup
from proposal_ai_agent.application.services.ownership_service import create_owned_generation
from proposal_ai_agent.application.services.template_admin_service import (
    ensure_template_admin_schema,
)


@pytest.fixture()
def app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PROPOSAL_APP_DB_PATH", str(tmp_path / "retention.db"))
    monkeypatch.setenv("PROPOSAL_APP_SESSION_SECRET", "test-retention-secret")
    monkeypatch.setenv("PROPOSAL_APP_COOKIE_SECURE", "false")
    monkeypatch.setenv("TEMP_RETENTION_HOURS", "1")
    monkeypatch.setenv("ARTIFACT_RETENTION_DAYS", "1")
    reset_settings_cache()
    reset_db_state()
    initialize_database()
    ensure_template_admin_schema()
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    monkeypatch.setattr(
        "proposal_ai_agent.application.services.cleanup_service.APPLICATION_JOBS_ROOT",
        jobs,
    )
    temp_uploads = tmp_path / "temp_uploads"
    temp_uploads.mkdir()
    monkeypatch.setattr(
        "proposal_ai_agent.application.services.cleanup_service.TEMP_UPLOADS_ROOT",
        temp_uploads,
    )
    yield tmp_path
    reset_db_state()
    reset_settings_cache()


def _insert_artifact(
    job_id: str, proposal_id: str, user_id: str, path: Path, created: str, expires: str | None
) -> None:
    path.write_text("artifact", encoding="utf-8")
    with transaction() as conn:
        conn.execute(
            """
            INSERT INTO artifacts (
                id, job_id, proposal_id, user_id, artifact_type,
                storage_key, sha256, file_size, created_at, expires_at, deleted_at
            ) VALUES (?, ?, ?, ?, 'docx', ?, 'abc', 8, ?, ?, NULL)
            """,
            (f"art-{job_id}", job_id, proposal_id, user_id, str(path), created, expires),
        )


def test_cleanup_preserves_pending_review_and_in_window_released(app_env: Path) -> None:
    user = create_user(
        name="Reviewer", email="reviewer@example.test", password="test-password-123", role=Role.USER
    )
    old = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    recent = datetime.now(timezone.utc).isoformat()
    jobs = app_env / "jobs"

    review_proposal, review_job = create_owned_generation(
        user_id=user.id,
        template_id="project_pru",
        template_version="2.0.9",
        job_id="reviewjob",
        provider="offline",
    )
    failed_proposal, failed_job = create_owned_generation(
        user_id=user.id,
        template_id="project_pru",
        template_version="2.0.9",
        job_id="failedjob",
        provider="offline",
    )
    released_proposal, released_job = create_owned_generation(
        user_id=user.id,
        template_id="project_pru",
        template_version="2.0.9",
        job_id="releasedjob",
        provider="offline",
    )
    with transaction() as conn:
        conn.execute("UPDATE generation_jobs SET status = 'FAILED', created_at = ? WHERE id = ?", (old, failed_job.id))
        conn.execute("UPDATE generation_jobs SET status = 'FAILED', created_at = ? WHERE id = ?", (old, review_job.id))
        conn.execute(
            "UPDATE generation_jobs SET status = 'RELEASED', created_at = ? WHERE id = ?",
            (recent, released_job.id),
        )

    review_dir = jobs / review_job.id
    (review_dir / "checkpoints").mkdir(parents=True)
    (review_dir / "checkpoints" / "state.json").write_text("{}", encoding="utf-8")
    (review_dir / "meta.json").write_text(
        json.dumps({"status": "HUMAN_REVIEW_REQUIRED"}), encoding="utf-8"
    )
    failed_dir = jobs / failed_job.id
    (failed_dir / "checkpoints").mkdir(parents=True)
    (failed_dir / "checkpoints" / "state.json").write_text("{}", encoding="utf-8")
    released_dir = jobs / released_job.id
    (released_dir / "checkpoints").mkdir(parents=True)
    (released_dir / "checkpoints" / "state.json").write_text("{}", encoding="utf-8")

    review_file = app_env / "review.docx"
    failed_file = app_env / "failed.docx"
    released_file = app_env / "released.docx"
    _insert_artifact(review_job.id, review_proposal.id, user.id, review_file, old, old)
    _insert_artifact(failed_job.id, failed_proposal.id, user.id, failed_file, old, old)
    _insert_artifact(released_job.id, released_proposal.id, user.id, released_file, recent, None)

    plan = run_cleanup(dry_run=False, actor_user_id=user.id)

    assert review_file.is_file()
    assert (review_dir / "checkpoints" / "state.json").is_file()
    assert any(f"job_open:{review_job.id}" in item for item in plan.would_preserve)
    assert not failed_file.is_file()
    assert not (failed_dir / "checkpoints").exists()
    assert released_file.is_file()
    assert (released_dir / "checkpoints" / "state.json").is_file()
    assert any(f"job_released_retained:{released_job.id}" in item for item in plan.would_preserve)
