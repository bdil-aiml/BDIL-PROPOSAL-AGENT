"""Generic post-publish DOCX acceptance (Phase 3).

Runs after TemplatePublisher without redesigning binder/publisher or touching
validator/severity logic. Machine acceptance only — human approval is separate.

Flow: publish → structural audit → render check → acceptance result

The original generated DOCX is never modified. Findings and the DOCX SHA-256
are persisted beside the artifact.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any, Mapping, Sequence
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from .models import FrozenModel, TemplatePackage
from .named_token import is_allowed_package_part, scan_docx_tokens
from .placeholder_audit import audit_residual_placeholders
from .registry import digest_file


POLICY_ID = "docx_acceptance_policy_v1"
POLICY_VERSION = "2"

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_REQUIRED_PARTS = (
    "[Content_Types].xml",
    "_rels/.rels",
    "word/document.xml",
)
_GENERATION_FAILED_MARKER = "GENERATION_FAILED:"


class AcceptanceStatus:
    PASS = "PASS"
    FAIL = "FAIL"
    PASS_RENDER_UNAVAILABLE = "PASS_RENDER_UNAVAILABLE"


class CurrentArtifactAcceptanceState:
    """Hash-bound acceptance state for the document that exists now."""

    ACCEPTED = "ACCEPTED"
    FAILED = "FAILED"
    STALE = "STALE"
    NOT_EVALUATED = "NOT_EVALUATED"


class CheckStatus:
    PASS = "PASS"
    FAIL = "FAIL"
    UNAVAILABLE = "UNAVAILABLE"
    SKIPPED = "SKIPPED"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str
    findings: tuple[str, ...] = ()
    details: Mapping[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "status": self.status,
            "findings": list(self.findings),
        }
        if self.details is not None:
            payload["details"] = dict(self.details)
        return payload


class DocxAcceptanceReport(FrozenModel):
    policy_id: str = POLICY_ID
    policy_version: str = POLICY_VERSION
    status: str
    accepted: bool
    docx_path: str
    docx_sha256: str
    source_template_sha256: str | None = None
    report_path: str | None = None
    package_integrity: dict[str, Any] = {}
    binding_audit: dict[str, Any] = {}
    placeholder_audit: dict[str, Any] = {}
    protected_content: dict[str, Any] = {}
    content_presence: dict[str, Any] = {}
    render_check: dict[str, Any] = {}
    blocking_findings: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class CurrentArtifactAcceptance(FrozenModel):
    state: str
    accepted: bool
    document_sha256: str | None = None
    acceptance_document_sha256: str | None = None
    acceptance_status: str | None = None
    acceptance_report_path: str | None = None
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def project_current_artifact_acceptance(
    docx_path: Path | str | None,
    *,
    acceptance_report: Mapping[str, Any] | None = None,
    acceptance_report_path: Path | str | None = None,
    evaluated_for_current_result: bool = True,
) -> CurrentArtifactAcceptance:
    """Project acceptance for the current bytes, failing closed on stale state.

    ``evaluated_for_current_result`` prevents an incomplete/review result from
    inheriting a matching report left by an earlier result. The report must
    also exist on disk; an in-memory success flag is not acceptance evidence.
    """

    path = Path(docx_path).resolve() if docx_path else None
    if path is None or not path.is_file():
        return CurrentArtifactAcceptance(
            state=CurrentArtifactAcceptanceState.NOT_EVALUATED,
            accepted=False,
            reason="CURRENT_DOCUMENT_MISSING",
        )

    current_sha = digest_file(path)
    report_hint = acceptance_report if isinstance(acceptance_report, Mapping) else {}
    target_value = acceptance_report_path or report_hint.get("report_path")
    target = (
        Path(str(target_value)).resolve()
        if target_value
        else path.with_name(path.name + ".acceptance.json")
    )
    if not target.is_file():
        return CurrentArtifactAcceptance(
            state=CurrentArtifactAcceptanceState.NOT_EVALUATED,
            accepted=False,
            document_sha256=current_sha,
            acceptance_report_path=str(target),
            reason="ACCEPTANCE_REPORT_MISSING",
        )

    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return CurrentArtifactAcceptance(
            state=CurrentArtifactAcceptanceState.FAILED,
            accepted=False,
            document_sha256=current_sha,
            acceptance_report_path=str(target),
            reason="ACCEPTANCE_REPORT_INVALID",
        )
    if not isinstance(payload, Mapping):
        return CurrentArtifactAcceptance(
            state=CurrentArtifactAcceptanceState.FAILED,
            accepted=False,
            document_sha256=current_sha,
            acceptance_report_path=str(target),
            reason="ACCEPTANCE_REPORT_INVALID",
        )

    report_sha_value = payload.get("document_sha256", payload.get("docx_sha256"))
    report_sha = str(report_sha_value) if report_sha_value else None
    report_status_value = payload.get("status")
    report_status = str(report_status_value) if report_status_value else None
    common = {
        "document_sha256": current_sha,
        "acceptance_document_sha256": report_sha,
        "acceptance_status": report_status,
        "acceptance_report_path": str(target),
    }
    if not report_sha or report_sha != current_sha:
        return CurrentArtifactAcceptance(
            state=CurrentArtifactAcceptanceState.STALE,
            accepted=False,
            reason="ACCEPTANCE_DOCUMENT_HASH_MISMATCH",
            **common,
        )
    if not evaluated_for_current_result:
        return CurrentArtifactAcceptance(
            state=CurrentArtifactAcceptanceState.NOT_EVALUATED,
            accepted=False,
            reason="ACCEPTANCE_NOT_EVALUATED_FOR_CURRENT_RESULT",
            **common,
        )

    # Release-facing acceptance is DOCX/OOXML + optional render diagnostics.
    # LibreOffice is NOT part of the acceptance contract. Microsoft Word is the
    # authoritative field/layout renderer. Historical PASS_RENDER_UNAVAILABLE
    # reports (LibreOffice absent) remain accepted when accepted=true.
    accepted_statuses = {
        AcceptanceStatus.PASS,
        AcceptanceStatus.PASS_RENDER_UNAVAILABLE,
    }
    report_pass = report_status in accepted_statuses
    if payload.get("accepted") is True and report_pass:
        return CurrentArtifactAcceptance(
            state=CurrentArtifactAcceptanceState.ACCEPTED,
            accepted=True,
            reason=(
                "MATCHING_HASH_ACCEPTANCE_PASS"
                if report_status == AcceptanceStatus.PASS
                else "MATCHING_HASH_ACCEPTANCE_PASS_RENDER_OPTIONAL"
            ),
            **common,
        )
    return CurrentArtifactAcceptance(
        state=CurrentArtifactAcceptanceState.FAILED,
        accepted=False,
        reason="MATCHING_HASH_ACCEPTANCE_FAILED",
        **common,
    )


def _finding(code: str, detail: str | None = None) -> str:
    return code if not detail else f"{code}:{detail}"


def check_package_integrity(path: Path) -> CheckResult:
    findings: list[str] = []
    details: dict[str, Any] = {"parts": [], "parsed_xml_parts": []}
    try:
        with ZipFile(path) as archive:
            names = list(archive.namelist())
            details["parts"] = names
            for required in _REQUIRED_PARTS:
                if required not in names:
                    findings.append(_finding("MISSING_REQUIRED_PART", required))
            for name in names:
                if name.endswith("/"):
                    continue
                try:
                    payload = archive.read(name)
                except Exception as error:  # noqa: BLE001 - surface as integrity finding
                    findings.append(_finding("UNREADABLE_PART", f"{name}:{type(error).__name__}"))
                    continue
                if name.endswith(".xml") or name.endswith(".rels"):
                    try:
                        ET.fromstring(payload)
                        details["parsed_xml_parts"].append(name)
                    except ET.ParseError:
                        findings.append(_finding("MALFORMED_OOXML_PART", name))
    except BadZipFile:
        return CheckResult(
            name="package_integrity",
            status=CheckStatus.FAIL,
            findings=(_finding("DOCX_ZIP_INVALID"),),
        )
    except OSError as error:
        return CheckResult(
            name="package_integrity",
            status=CheckStatus.FAIL,
            findings=(_finding("DOCX_UNREADABLE", type(error).__name__),),
        )
    status = CheckStatus.FAIL if findings else CheckStatus.PASS
    return CheckResult(
        name="package_integrity",
        status=status,
        findings=tuple(findings),
        details=details,
    )


def _certified_token_ids(package: TemplatePackage | None) -> tuple[str, ...]:
    if package is None:
        return ()
    ids: list[str] = []
    for binding in package.bindings:
        token = binding.locator.get("token_id")
        if isinstance(token, str) and token:
            ids.append(token)
    return tuple(dict.fromkeys(ids))


def check_binding_resolution(
    path: Path,
    *,
    package: TemplatePackage | None = None,
    certified_token_ids: Sequence[str] | None = None,
) -> CheckResult:
    token_ids = tuple(certified_token_ids or _certified_token_ids(package))
    leftovers = scan_docx_tokens(path)
    findings: list[str] = []
    if leftovers:
        sample = ",".join(sorted({item.token_id for item in leftovers})[:12])
        findings.append(_finding("UNRESOLVED_NAMED_TOKENS", sample))
    if token_ids:
        # Binding-resolution requires that certified destination tokens are gone.
        remaining = {
            item.token_id for item in leftovers if item.token_id in set(token_ids)
        }
        if remaining:
            findings.append(
                _finding("UNRESOLVED_CERTIFIED_BINDINGS", ",".join(sorted(remaining)[:12]))
            )
    return CheckResult(
        name="binding_audit",
        status=CheckStatus.FAIL if findings else CheckStatus.PASS,
        findings=tuple(findings),
        details={
            "certified_token_count": len(token_ids),
            "remaining_named_token_count": len(leftovers),
            "remaining_named_tokens": [
                {"token_id": item.token_id, "part": item.package_part}
                for item in leftovers[:50]
            ],
        },
    )


def check_placeholders(
    path: Path,
    *,
    package: TemplatePackage | None = None,
    certified_token_ids: Sequence[str] | None = None,
) -> CheckResult:
    token_ids = tuple(certified_token_ids or _certified_token_ids(package))
    audit = audit_residual_placeholders(path, certified_ids=token_ids)
    findings: list[str] = []
    if audit["counts"].get("CERTIFIED", 0):
        findings.append(
            _finding("RESIDUAL_CERTIFIED_PLACEHOLDERS", str(audit["counts"]["CERTIFIED"]))
        )
    if audit["counts"].get("UNKNOWN", 0):
        findings.append(
            _finding("RESIDUAL_UNKNOWN_PLACEHOLDERS", str(audit["counts"]["UNKNOWN"]))
        )
    return CheckResult(
        name="placeholder_audit",
        status=CheckStatus.FAIL if findings else CheckStatus.PASS,
        findings=tuple(findings),
        details=audit,
    )


def check_protected_content(
    path: Path,
    *,
    source_template: Path | None = None,
    writable_parts: Sequence[str] | None = None,
) -> CheckResult:
    findings: list[str] = []
    details: dict[str, Any] = {}
    if source_template is not None and source_template.is_file():
        if writable_parts is None:
            with ZipFile(path) as archive:
                writable = frozenset(
                    name for name in archive.namelist() if is_allowed_package_part(name)
                )
        else:
            writable = frozenset(writable_parts)
        before: dict[str, str] = {}
        after: dict[str, str] = {}
        with ZipFile(source_template) as source_zip, ZipFile(path) as output_zip:
            for name in source_zip.namelist():
                if name in writable or name.endswith("/"):
                    continue
                before[name] = sha256(source_zip.read(name)).hexdigest()
            for name in output_zip.namelist():
                if name in writable or name.endswith("/"):
                    continue
                after[name] = sha256(output_zip.read(name)).hexdigest()
        for name, digest in before.items():
            if name not in after:
                findings.append(_finding("PROTECTED_PART_REMOVED", name))
            elif after[name] != digest:
                findings.append(_finding("PROTECTED_PART_CORRUPTED", name))
        details["compared_protected_parts"] = len(before)
    with ZipFile(path) as archive:
        blob = b"".join(
            archive.read(name)
            for name in archive.namelist()
            if is_allowed_package_part(name)
        )
    text = blob.decode("utf-8", errors="replace")
    marker_present = _GENERATION_FAILED_MARKER in text
    if marker_present:
        findings.append(_finding("GENERATION_FAILED_MARKER_PRESENT"))
    details["generation_failed_marker_present"] = marker_present
    return CheckResult(
        name="protected_content",
        status=CheckStatus.FAIL if findings else CheckStatus.PASS,
        findings=tuple(findings),
        details=details,
    )


def check_content_presence(path: Path) -> CheckResult:
    """Deterministic non-blank / non-truncated OOXML presence checks."""

    findings: list[str] = []
    texts: list[str] = []
    with ZipFile(path) as archive:
        for name in archive.namelist():
            if not is_allowed_package_part(name):
                continue
            root = ET.fromstring(archive.read(name))
            for node in root.iter(_W + "t"):
                value = (node.text or "").strip()
                if value:
                    texts.append(value)
    joined = " ".join(texts)
    details = {
        "non_empty_text_node_count": len(texts),
        "visible_character_count": len(joined),
    }
    if not texts:
        findings.append(_finding("BLANK_DOCUMENT_NO_VISIBLE_TEXT"))
    # Deterministic truncation marker used by incomplete review publish paths.
    if any(item.startswith(_GENERATION_FAILED_MARKER) for item in texts):
        findings.append(_finding("TRUNCATED_OR_INCOMPLETE_GENERATION_MARKER"))
    return CheckResult(
        name="content_presence",
        status=CheckStatus.FAIL if findings else CheckStatus.PASS,
        findings=tuple(findings),
        details=details,
    )


def _discover_soffice() -> str | None:
    env = os.environ.get("LIBREOFFICE_PATH") or os.environ.get("SOFFICE_PATH")
    if env and Path(env).is_file():
        return env
    found = shutil.which("soffice") or shutil.which("soffice.exe")
    if found:
        return found
    candidates = (
        Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
        Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
        Path("/usr/bin/soffice"),
        Path("/usr/lib/libreoffice/program/soffice"),
        Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
    )
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def _convert_docx_to_pdf(docx_path: Path, output_dir: Path) -> tuple[Path | None, str | None]:
    soffice = _discover_soffice()
    if soffice is None:
        return None, "LIBREOFFICE_UNAVAILABLE"
    command = [
        soffice,
        "--headless",
        "--nologo",
        "--nolockcheck",
        "--nodefault",
        "--norestore",
        "--convert-to",
        "pdf",
        "--outdir",
        str(output_dir),
        str(docx_path),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"LIBREOFFICE_EXEC_FAILED:{type(error).__name__}"
    pdf_path = output_dir / f"{docx_path.stem}.pdf"
    if completed.returncode != 0 or not pdf_path.is_file():
        detail = (completed.stderr or completed.stdout or "").strip()[:240]
        return None, f"LIBREOFFICE_CONVERT_FAILED:{detail or completed.returncode}"
    return pdf_path, None


def check_render(path: Path, *, work_dir: Path | None = None) -> CheckResult:
    """Optional LibreOffice DOCX→PDF diagnostic (non-authoritative).

    Microsoft Word is the authoritative renderer for production QA.
    LibreOffice absence must never fail acceptance when ``require_render`` is
    false. This check remains available as an optional cross-renderer probe.
    """

    findings: list[str] = []
    details: dict[str, Any] = {}
    temp_root: tempfile.TemporaryDirectory[str] | None = None
    try:
        if work_dir is None:
            temp_root = tempfile.TemporaryDirectory(prefix="docx_accept_render_")
            out_dir = Path(temp_root.name)
        else:
            out_dir = Path(work_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
        pdf_path, error = _convert_docx_to_pdf(path, out_dir)
        if error == "LIBREOFFICE_UNAVAILABLE":
            return CheckResult(
                name="render_check",
                status=CheckStatus.UNAVAILABLE,
                findings=(),
                details={"reason": error},
            )
        if error or pdf_path is None:
            return CheckResult(
                name="render_check",
                status=CheckStatus.FAIL,
                findings=(_finding("RENDER_CONVERSION_FAILED", error or "UNKNOWN"),),
                details={"reason": error},
            )
        details["pdf_path"] = str(pdf_path)
        details["pdf_sha256"] = digest_file(pdf_path)
        try:
            import fitz
        except ImportError:
            return CheckResult(
                name="render_check",
                status=CheckStatus.UNAVAILABLE,
                findings=(),
                details={**details, "reason": "PYMUPDF_UNAVAILABLE"},
            )
        document = fitz.open(pdf_path)
        try:
            page_count = len(document)
            blank_pages = [
                index + 1
                for index, page in enumerate(document)
                if not (page.get_text() or "").strip()
            ]
            # Render one pixmap per page as an existence/renderability probe only.
            image_count = 0
            for index, page in enumerate(document):
                pix = page.get_pixmap(matrix=fitz.Matrix(1, 1), alpha=False)
                image_path = out_dir / f"page_{index + 1:03d}.png"
                pix.save(str(image_path))
                image_count += 1
            details.update(
                {
                    "page_count": page_count,
                    "blank_pages": blank_pages,
                    "image_count": image_count,
                }
            )
            if page_count < 1:
                findings.append(_finding("RENDER_MISSING_PAGES"))
            if blank_pages and len(blank_pages) == page_count:
                findings.append(_finding("RENDER_ALL_PAGES_BLANK"))
            elif blank_pages:
                findings.append(
                    _finding("RENDER_BLANK_PAGES", ",".join(str(p) for p in blank_pages[:12]))
                )
        finally:
            document.close()
    finally:
        if temp_root is not None:
            temp_root.cleanup()
    return CheckResult(
        name="render_check",
        status=CheckStatus.FAIL if findings else CheckStatus.PASS,
        findings=tuple(findings),
        details=details,
    )


def accept_published_docx(
    docx_path: Path | str,
    *,
    package: TemplatePackage | None = None,
    source_template: Path | str | None = None,
    certified_token_ids: Sequence[str] | None = None,
    writable_parts: Sequence[str] | None = None,
    report_path: Path | str | None = None,
    render_work_dir: Path | str | None = None,
    require_render: bool = False,
) -> DocxAcceptanceReport:
    """Accept a published DOCX. Never mutates the input document."""

    path = Path(docx_path).resolve()
    source = Path(source_template).resolve() if source_template else None
    if package is not None and source is None:
        candidate = Path(package.package_directory) / "template.docx"
        if candidate.is_file():
            source = candidate.resolve()
    if writable_parts is None and package is not None:
        writable_parts = tuple(
            dict.fromkeys(binding.package_part for binding in package.bindings)
        )

    original_sha = digest_file(path) if path.is_file() else ""
    source_sha = digest_file(source) if source and source.is_file() else None

    checks = [
        check_package_integrity(path),
        check_binding_resolution(
            path, package=package, certified_token_ids=certified_token_ids
        ),
        check_placeholders(
            path, package=package, certified_token_ids=certified_token_ids
        ),
        check_protected_content(
            path, source_template=source, writable_parts=writable_parts
        ),
        check_content_presence(path),
        check_render(
            path,
            work_dir=Path(render_work_dir) if render_work_dir else None,
        ),
    ]
    by_name = {item.name: item for item in checks}
    blocking = [
        finding
        for item in checks
        if item.status == CheckStatus.FAIL
        for finding in item.findings
    ]
    render = by_name["render_check"]
    structural_failed = any(
        item.status == CheckStatus.FAIL and item.name != "render_check"
        for item in checks
    )
    if structural_failed or render.status == CheckStatus.FAIL:
        status = AcceptanceStatus.FAIL
        accepted = False
    elif render.status == CheckStatus.UNAVAILABLE:
        if require_render:
            status = AcceptanceStatus.FAIL
            accepted = False
            blocking = [*blocking, _finding("RENDER_REQUIRED_BUT_UNAVAILABLE")]
        else:
            # LibreOffice is optional and not part of the acceptance contract.
            # Structural OOXML PASS is sufficient; Word owns field/layout QA.
            status = AcceptanceStatus.PASS
            accepted = True
    else:
        status = AcceptanceStatus.PASS
        accepted = True

    # Integrity: original bytes must be unchanged by acceptance itself.
    post_sha = digest_file(path)
    if post_sha != original_sha:
        status = AcceptanceStatus.FAIL
        accepted = False
        blocking = [*blocking, _finding("DOCX_MUTATED_DURING_ACCEPTANCE")]

    report = DocxAcceptanceReport(
        status=status,
        accepted=accepted,
        docx_path=str(path),
        docx_sha256=original_sha,
        source_template_sha256=source_sha,
        package_integrity=by_name["package_integrity"].as_dict(),
        binding_audit=by_name["binding_audit"].as_dict(),
        placeholder_audit=by_name["placeholder_audit"].as_dict(),
        protected_content=by_name["protected_content"].as_dict(),
        content_presence=by_name["content_presence"].as_dict(),
        render_check=render.as_dict(),
        blocking_findings=tuple(blocking),
    )

    target = Path(report_path) if report_path else path.with_name(
        path.name + ".acceptance.json"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = report.as_dict()
    payload["report_path"] = str(target.resolve())
    target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return DocxAcceptanceReport.model_validate(payload)


__all__ = [
    "AcceptanceStatus",
    "CurrentArtifactAcceptance",
    "CurrentArtifactAcceptanceState",
    "CheckResult",
    "CheckStatus",
    "DocxAcceptanceReport",
    "POLICY_ID",
    "POLICY_VERSION",
    "accept_published_docx",
    "check_binding_resolution",
    "check_content_presence",
    "check_package_integrity",
    "check_placeholders",
    "check_protected_content",
    "check_render",
    "project_current_artifact_acceptance",
]
