"""Architecture certification vs content-quality certification distinction."""

from __future__ import annotations

from enum import Enum
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field

from .destination_readiness import GenerationMode, ReadinessAssessment
from .document_usability import DocumentUsabilityReport, UsabilityVerdict


class CertificationKind(str, Enum):
    ARCHITECTURE_CERTIFICATION = "ARCHITECTURE_CERTIFICATION"
    CONTENT_QUALITY_CERTIFICATION = "CONTENT_QUALITY_CERTIFICATION"


class CertificationReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: CertificationKind
    claims_content_quality: bool
    generation_mode: GenerationMode
    readiness_ok: bool
    usability_verdict: str | None = None
    notes: tuple[str, ...] = ()
    artifact_sha256: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def architecture_certification_report(
    *,
    readiness: ReadinessAssessment | None = None,
    notes: tuple[str, ...] = (),
    artifact_sha256: str | None = None,
) -> CertificationReport:
    """Architecture certification may use synthetic fixtures.

    It proves provider/grounding/RAG/bindings/retry/checkpoint/review/DOCX
    mechanics. It MUST NOT claim proposal content quality.
    """
    ready = True if readiness is None else readiness.can_execute_provider
    return CertificationReport(
        kind=CertificationKind.ARCHITECTURE_CERTIFICATION,
        claims_content_quality=False,
        generation_mode="ARCHITECTURE_CERTIFICATION",
        readiness_ok=ready,
        notes=notes
        or (
            "Architecture certification does not certify proposal content quality.",
        ),
        artifact_sha256=artifact_sha256,
    )


def content_quality_certification_report(
    *,
    readiness: ReadinessAssessment,
    usability: DocumentUsabilityReport,
    artifact_sha256: str,
    human_reading_recorded: bool,
    notes: tuple[str, ...] = (),
) -> CertificationReport:
    """Content quality requires realistic user evidence + usability PASS + human reading."""
    ok = (
        readiness.generation_mode == "PRODUCTION"
        and readiness.evidence_ready
        and usability.verdict is UsabilityVerdict.PASS
        and human_reading_recorded
        and bool(artifact_sha256)
    )
    extra: list[str] = list(notes)
    if readiness.generation_mode != "PRODUCTION":
        extra.append("CONTENT_CERT_REQUIRES_PRODUCTION_MODE")
    if not readiness.evidence_ready:
        extra.append("CONTENT_CERT_EVIDENCE_NOT_READY")
    if usability.verdict is not UsabilityVerdict.PASS:
        extra.append(f"CONTENT_CERT_USABILITY_{usability.verdict.value}")
    if not human_reading_recorded:
        extra.append("CONTENT_CERT_HUMAN_READING_REQUIRED")
    return CertificationReport(
        kind=CertificationKind.CONTENT_QUALITY_CERTIFICATION,
        claims_content_quality=ok,
        generation_mode="PRODUCTION",
        readiness_ok=ok,
        usability_verdict=usability.verdict.value,
        notes=tuple(extra)
        or ("Content quality certification bound to exact artifact hash.",),
        artifact_sha256=artifact_sha256,
    )


def resolve_generation_mode(
    *,
    explicit: GenerationMode | str | None = None,
    architecture_certification: bool = False,
    facts: Mapping[str, Any] | None = None,
) -> GenerationMode:
    if explicit in ("PRODUCTION", "ARCHITECTURE_CERTIFICATION"):
        return explicit  # type: ignore[return-value]
    if architecture_certification:
        return "ARCHITECTURE_CERTIFICATION"
    # Offline architecture suites stamp CERTIFICATION_FIXTURE on every leaf via
    # known builders. Detect that shape so mechanical tests keep working without
    # silently authorizing fixtures on the application production path (which
    # always passes generation_mode="PRODUCTION").
    if isinstance(facts, Mapping):
        provenance = facts.get("provenance")
        if isinstance(provenance, Mapping) and provenance:
            from .evidence_provenance import EvidenceOrigin, parse_legacy_label

            origins = [
                parse_legacy_label(str(key), value).origin
                for key, value in provenance.items()
            ]
            if origins and all(
                origin is EvidenceOrigin.CERTIFICATION_FIXTURE for origin in origins
            ):
                return "ARCHITECTURE_CERTIFICATION"
    return "PRODUCTION"


__all__ = [
    "CertificationKind",
    "CertificationReport",
    "architecture_certification_report",
    "content_quality_certification_report",
    "resolve_generation_mode",
]
