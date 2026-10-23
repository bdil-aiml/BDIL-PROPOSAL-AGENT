"""Content-addressed history for published DOCX artifacts and acceptance evidence."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
from typing import Any, Mapping
from uuid import uuid4

from pydantic import Field

from .models import FrozenModel
from .registry import digest_file


class ArtifactVersionRecord(FrozenModel):
    event_id: str = Field(min_length=1)
    document_sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    canonical_document_path: str
    archived_document_path: str
    published_at: str
    generation_id: str | None = None
    template_id: str | None = None
    template_version: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


class ArtifactHistoryStore:
    """Append-only publication history with a mutable canonical pointer."""

    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        self.events_path = self.root / "publication_events.jsonl"

    @classmethod
    def for_document(cls, document_path: Path | str) -> "ArtifactHistoryStore":
        return cls(Path(document_path).resolve().parent / "artifact_history")

    def version_directory(self, document_sha256: str) -> Path:
        return self.root / document_sha256.casefold()

    def current_pointer_path(self, document_path: Path | str) -> Path:
        name = Path(document_path).name
        return self.root / f"current.{name}.json"

    def capture(
        self,
        document_path: Path | str,
        *,
        generation_id: str | None = None,
        template_id: str | None = None,
        template_version: str | None = None,
    ) -> ArtifactVersionRecord:
        source = Path(document_path).resolve()
        if not source.is_file():
            raise FileNotFoundError(source)
        document_sha256 = digest_file(source)
        version_dir = self.version_directory(document_sha256)
        version_dir.mkdir(parents=True, exist_ok=True)
        archived = version_dir / "document.docx"
        if archived.is_file():
            if digest_file(archived) != document_sha256:
                raise RuntimeError("archived artifact bytes do not match artifact identity")
        else:
            temporary = version_dir / f"document.{uuid4().hex}.tmp"
            shutil.copyfile(source, temporary)
            if digest_file(temporary) != document_sha256:
                temporary.unlink(missing_ok=True)
                raise RuntimeError("artifact changed while being archived")
            temporary.replace(archived)
        record = ArtifactVersionRecord(
            event_id=uuid4().hex,
            document_sha256=document_sha256,
            canonical_document_path=str(source),
            archived_document_path=str(archived),
            published_at=_utc_now(),
            generation_id=generation_id,
            template_id=template_id,
            template_version=template_version,
        )
        self.root.mkdir(parents=True, exist_ok=True)
        with self.events_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record.as_dict(), sort_keys=True) + "\n")
            handle.flush()
        pointer = self.current_pointer_path(source)
        temporary_pointer = pointer.with_name(pointer.name + f".{uuid4().hex}.tmp")
        temporary_pointer.write_text(
            json.dumps(record.as_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary_pointer.replace(pointer)
        return record

    def attach_acceptance(self, acceptance_report_path: Path | str) -> Path:
        source = Path(acceptance_report_path).resolve()
        payload = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(payload, Mapping):
            raise ValueError("acceptance report must be a JSON object")
        document_sha256 = str(
            payload.get("document_sha256") or payload.get("docx_sha256") or ""
        ).casefold()
        archived = self.version_directory(document_sha256) / "document.docx"
        if not archived.is_file() or digest_file(archived) != document_sha256:
            raise ValueError("acceptance report has no matching archived artifact")
        evidence_dir = archived.parent / "acceptance"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        report_sha256 = digest_file(source)
        # Keep Windows paths below legacy MAX_PATH even under long run IDs. The
        # pointer retains the complete digest and collisions fail closed below.
        target = evidence_dir / f"{report_sha256[:16]}.json"
        if not target.is_file():
            shutil.copyfile(source, target)
        elif digest_file(target) != report_sha256:
            raise RuntimeError("archived acceptance evidence was mutated")
        pointer = archived.parent / "current_acceptance.json"
        pointer.write_text(
            json.dumps(
                {
                    "document_sha256": document_sha256,
                    "acceptance_report_sha256": report_sha256,
                    "acceptance_report_path": str(target),
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        return target

    def current(self, document_path: Path | str) -> ArtifactVersionRecord | None:
        pointer = self.current_pointer_path(document_path)
        if not pointer.is_file():
            return None
        return ArtifactVersionRecord.model_validate_json(
            pointer.read_text(encoding="utf-8")
        )

    def is_current(self, document_path: Path | str, document_sha256: str) -> bool:
        record = self.current(document_path)
        if record is None or record.document_sha256.casefold() != document_sha256.casefold():
            return False
        archived = Path(record.archived_document_path)
        return archived.is_file() and digest_file(archived) == document_sha256.casefold()

    def history(self) -> tuple[ArtifactVersionRecord, ...]:
        if not self.events_path.is_file():
            return ()
        return tuple(
            ArtifactVersionRecord.model_validate(json.loads(line))
            for line in self.events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )


__all__ = ["ArtifactHistoryStore", "ArtifactVersionRecord"]
