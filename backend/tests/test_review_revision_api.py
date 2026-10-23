"""Preview, manual slot edit, and released rollback do not call a provider."""

from hashlib import sha256
from unittest.mock import MagicMock

import pytest
from docx import Document

from proposal_ai_agent.application.services.exceptions import ApplicationException
from proposal_ai_agent.application.services.proposal_human_review_service import (
    ProposalHumanReviewService,
    _content_hash,
)
from proposal_ai_agent.template_architecture.checkpoint import (
    CheckpointStore,
    GenerationCheckpoint,
    GenerationJobStatus,
    ResumeFingerprint,
    SlotCheckpoint,
    SlotCheckpointStatus,
)
from proposal_ai_agent.template_architecture.fingerprints import (
    SlotFingerprintStatus,
    SlotValueOrigin,
)
from proposal_ai_agent.template_architecture.publisher import TemplatePublisher
from proposal_ai_agent.template_architecture.revision_model import record_release_revision


def _service(tmp_path, provider):
    return ProposalHumanReviewService(
        job_service=MagicMock(),
        template_service=MagicMock(),
        jobs_root=tmp_path,
        provider_factory=provider,
    )


def _checkpoint(job_dir, job_id: str) -> str:
    purpose = SlotCheckpoint(
        slot_id="purpose_narrative",
        status=SlotCheckpointStatus.VALIDATED,
        origin=SlotValueOrigin.GENERATED,
        slot_generation_fingerprint="c" * 64,
        fingerprint_status=SlotFingerprintStatus.CLEAN_REUSABLE,
        accepted_value="original purpose",
        word_count=2,
        paragraph_count=1,
        initial_validation="PASS",
        final_validation="PASS",
    )
    other = purpose.model_copy(
        update={"slot_id": "scope_narrative", "accepted_value": "unchanged scope"}
    )
    checkpoint = GenerationCheckpoint(
        generation_id=job_id,
        job_status=GenerationJobStatus.COMPLETED,
        fingerprint=ResumeFingerprint(
            template_id="project_pru",
            template_version="2.0.9",
            template_hash="a" * 64,
            input_hash="b" * 64,
            prompt_policy_version="1",
            provider="offline",
            model="offline",
        ),
        slots={purpose.slot_id: purpose, other.slot_id: other},
    )
    CheckpointStore(job_dir / "checkpoints").save_atomic(checkpoint, require_absent=True)
    return _content_hash(purpose.accepted_value)


def test_preview_reads_the_published_docx(tmp_path):
    job_id = "a" * 32
    job = tmp_path / job_id
    job.mkdir()
    document = Document()
    document.add_heading("Executive Summary", level=1)
    document.add_paragraph("Published body")
    document.save(job / "proposal.docx")
    (job / "meta.json").write_text(
        '{"template_id":"project_pru","template_version":"2.0.9","document_name":"proposal.docx","status":"HUMAN_REVIEW_REQUIRED"}',
        encoding="utf-8",
    )
    preview = _service(tmp_path, lambda: (_ for _ in ()).throw(AssertionError("provider"))).document_preview(job_id)
    assert preview["source"] == "published_docx"
    assert preview["headings"] == [{"style": "Heading1", "text": "Executive Summary"}]
    assert preview["document_sha256"] == sha256((job / "proposal.docx").read_bytes()).hexdigest()


def test_manual_edit_republishes_one_slot_without_a_provider(tmp_path, monkeypatch):
    job_id = "b" * 32
    job = tmp_path / job_id
    job.mkdir()
    (job / "proposal.docx").write_bytes(b"original-docx")
    (job / "meta.json").write_text(
        '{"template_id":"project_pru","template_version":"2.0.9","document_name":"proposal.docx","status":"HUMAN_REVIEW_REQUIRED"}',
        encoding="utf-8",
    )
    (job / "human_review_state.json").write_text(
        '{"slots":{"purpose_narrative":{"slot_id":"purpose_narrative","disposition":"PENDING","revision_number":1},"scope_narrative":{"slot_id":"scope_narrative","disposition":"APPROVED","revision_number":1}}}',
        encoding="utf-8",
    )
    expected = _checkpoint(job, job_id)
    calls = {"publish": 0}

    def publish(self, *, template_id, version, validated_content, output_path, **_kwargs):
        calls["publish"] += 1
        assert validated_content["purpose_narrative"] == "corrected purpose"
        assert validated_content["scope_narrative"] == "unchanged scope"
        output_path.write_bytes(b"republished-docx")
        return {"status": "PUBLISHED"}

    monkeypatch.setattr(TemplatePublisher, "publish", publish)
    result = _service(
        tmp_path, lambda: (_ for _ in ()).throw(AssertionError("provider"))
    ).apply_manual_slot_text(
        job_id,
        "purpose_narrative",
        text="corrected purpose",
        expected_content_hash=expected,
        reviewer="reviewer@example.test",
    )
    assert calls["publish"] == 1
    assert result["provider_calls"] == 0
    assert (job / "proposal.docx").read_bytes() == b"republished-docx"
    assert result["unaffected_content_hashes"]["scope_narrative"] == _content_hash("unchanged scope")
    assert (job / "manual_revisions" / result["revision_id"] / "proposal.docx").read_bytes() == b"original-docx"


def test_stale_manual_edit_does_not_replace_the_document(tmp_path):
    job_id = "c" * 32
    job = tmp_path / job_id
    job.mkdir()
    (job / "proposal.docx").write_bytes(b"original-docx")
    (job / "meta.json").write_text(
        '{"template_id":"project_pru","template_version":"2.0.9","document_name":"proposal.docx","status":"HUMAN_REVIEW_REQUIRED"}',
        encoding="utf-8",
    )
    (job / "human_review_state.json").write_text(
        '{"slots":{"purpose_narrative":{"slot_id":"purpose_narrative"}}}',
        encoding="utf-8",
    )
    _checkpoint(job, job_id)
    with pytest.raises(ApplicationException) as captured:
        _service(tmp_path, lambda: (_ for _ in ()).throw(AssertionError("provider"))).apply_manual_slot_text(
            job_id,
            "purpose_narrative",
            text="corrected purpose",
            expected_content_hash="d" * 64,
            reviewer="reviewer@example.test",
        )
    assert captured.value.error.code == "STALE_REVISION"
    assert (job / "proposal.docx").read_bytes() == b"original-docx"


def test_rollback_restores_released_bytes_and_keeps_the_snapshot(tmp_path):
    job_id = "d" * 32
    job = tmp_path / job_id
    job.mkdir()
    document = job / "proposal.docx"
    document.write_bytes(b"released-bytes")
    (job / "meta.json").write_text(
        '{"template_id":"project_pru","template_version":"2.0.9","document_name":"proposal.docx","status":"RELEASED"}',
        encoding="utf-8",
    )
    recorded = record_release_revision(
        job, document_name="proposal.docx", document_sha256=sha256(b"released-bytes").hexdigest(), approval_record_id=None
    )
    document.write_bytes(b"later-draft")
    restored = _service(
        tmp_path, lambda: (_ for _ in ()).throw(AssertionError("provider"))
    ).rollback_released_revision(
        job_id,
        recorded["revision_id"],
        expected_document_sha256=sha256(b"later-draft").hexdigest(),
        reviewer="reviewer@example.test",
    )
    assert document.read_bytes() == b"released-bytes"
    snapshot = job / "released_revisions" / recorded["revision_id"] / "proposal.docx"
    assert snapshot.read_bytes() == b"released-bytes"
    assert restored["provider_calls"] == 0
