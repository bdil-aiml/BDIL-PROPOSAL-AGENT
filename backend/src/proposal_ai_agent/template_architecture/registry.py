"""Filesystem registry for exact, immutable, approved template packages."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from .models import (
    BindingIR,
    RegistrationStatus,
    SemanticIR,
    SlotContract,
    StructuralIR,
    TemplateManifest,
    TemplatePackage,
    TemplateRequirements,
)


ARTIFACT_FILES = (
    "template.docx",
    "structural_ir.json",
    "semantic_ir.json",
    "slots.json",
    "bindings.json",
    "requirements.json",
)


class ImmutableTemplateError(RuntimeError):
    pass


def canonical_json(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def digest_bytes(value: bytes) -> str:
    return sha256(value).hexdigest()


def digest_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def manifest_package_hash(manifest_without_hash: dict[str, Any]) -> str:
    version = manifest_without_hash.get("package_hash_version", "1")
    if version == "1":
        return digest_bytes(canonical_json(manifest_without_hash))
    if version != "2":
        raise ValueError("unknown package hash version")
    content = dict(manifest_without_hash)
    identity = dict(content["identity"])
    identity.pop("registration_status", None)
    content["identity"] = identity
    return digest_bytes(canonical_json(content))


class TemplateRegistry:
    """Load packages only by (template_id, version), verifying every artifact."""

    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()

    def package_directory(self, template_id: str, version: str) -> Path:
        if not template_id or any(part in template_id for part in ("/", "\\", "..")):
            raise ValueError("invalid template_id")
        if not version or any(part in version for part in ("/", "\\", "..")):
            raise ValueError("invalid template version")
        target = (self.root / template_id / version).resolve()
        if self.root not in target.parents:
            raise ValueError("template package escaped registry root")
        return target

    def _load(self, template_id: str, version: str, *, required_status: RegistrationStatus) -> TemplatePackage:
        package_dir = self.package_directory(template_id, version)
        manifest_path = package_dir / "manifest.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(
                f"registered template package not found: {template_id}/{version}"
            )
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest = TemplateManifest.model_validate(manifest_data)
        identity = manifest.identity
        if identity.template_id != template_id or identity.template_version != version:
            raise ImmutableTemplateError("manifest identity does not match registry coordinates")
        if identity.registration_status is not required_status:
            raise ImmutableTemplateError(
                f"template package status must be {required_status.value}: "
                f"{identity.registration_status.value}"
            )
        if set(manifest.artifact_hashes) != set(ARTIFACT_FILES):
            raise ImmutableTemplateError("manifest artifact set is incomplete")
        for filename, expected in manifest.artifact_hashes.items():
            path = package_dir / filename
            if not path.is_file() or digest_file(path) != expected:
                raise ImmutableTemplateError(f"approved template artifact changed: {filename}")
        if digest_file(package_dir / "template.docx") != identity.template_hash:
            raise ImmutableTemplateError("registered DOCX hash differs from template identity")
        unsigned = dict(manifest_data)
        supplied_package_hash = unsigned.pop("package_hash", None)
        if supplied_package_hash != manifest_package_hash(unsigned):
            raise ImmutableTemplateError("template manifest integrity check failed")
        if manifest.selector_resolution is not None:
            from .selector_resolution import load_and_verify_decision, resolve_decision_path

            decision = resolve_decision_path(
                self.root.parent, manifest.selector_resolution.decision_path
            )
            if not decision.is_file():
                raise ImmutableTemplateError("selector-resolution decision is missing")
            try:
                load_and_verify_decision(
                    decision, manifest.selector_resolution.decision_hash
                )
            except (OSError, ValueError, json.JSONDecodeError) as error:
                raise ImmutableTemplateError(str(error)) from error
        if manifest.coverage_resolution is not None:
            from .selector_resolution import load_and_verify_decision, resolve_decision_path

            decision = resolve_decision_path(
                self.root.parent, manifest.coverage_resolution.decision_path
            )
            if not decision.is_file():
                raise ImmutableTemplateError("coverage-resolution decision is missing")
            try:
                load_and_verify_decision(
                    decision, manifest.coverage_resolution.decision_hash
                )
            except (OSError, ValueError, json.JSONDecodeError) as error:
                raise ImmutableTemplateError(str(error)) from error
        return TemplatePackage(
            manifest=manifest,
            structural_ir=StructuralIR.model_validate_json(
                (package_dir / "structural_ir.json").read_text(encoding="utf-8")
            ),
            semantic_ir=SemanticIR.model_validate_json(
                (package_dir / "semantic_ir.json").read_text(encoding="utf-8")
            ),
            slot_contracts=tuple(
                SlotContract.model_validate(item)
                for item in json.loads((package_dir / "slots.json").read_text(encoding="utf-8"))
            ),
            bindings=tuple(
                BindingIR.model_validate(item)
                for item in json.loads((package_dir / "bindings.json").read_text(encoding="utf-8"))
            ),
            requirements=TemplateRequirements.model_validate_json(
                (package_dir / "requirements.json").read_text(encoding="utf-8")
            ),
            package_directory=str(package_dir),
        )

    def load(self, template_id: str, version: str) -> TemplatePackage:
        """Load only an immutable APPROVED package for production runtime use."""

        return self._load(template_id, version, required_status=RegistrationStatus.APPROVED)

    def load_isolated_draft(self, template_id: str, version: str) -> TemplatePackage:
        """Admin/test-only loader for a hash-verified isolated DRAFT package.

        Production runtime continues to call :meth:`load` and therefore cannot
        select a draft package.
        """

        return self._load(template_id, version, required_status=RegistrationStatus.DRAFT)

    def list(self) -> tuple[tuple[str, str], ...]:
        if not self.root.is_dir():
            return ()
        found: list[tuple[str, str]] = []
        for manifest in self.root.glob("*/*/manifest.json"):
            template_id = manifest.parent.parent.name
            if template_id.startswith("_"):
                # Reserved registry sidecars (e.g. _lifecycle) are not packages.
                continue
            found.append((template_id, manifest.parent.name))
        return tuple(sorted(found))

    def retire(
        self,
        template_id: str,
        version: str,
        *,
        actor: str,
        reason: str,
        recorded_at: str | None = None,
    ):
        """Retire an APPROVED package; artifacts and hashes stay immutable."""

        from .package_lifecycle import retire_package

        return retire_package(
            self,
            template_id,
            version,
            actor=actor,
            reason=reason,
            recorded_at=recorded_at,
        )

    def lifecycle_status(self, template_id: str, version: str):
        from .package_lifecycle import package_lifecycle_status

        return package_lifecycle_status(self, template_id, version)

    def lifecycle_history(self, template_id: str, version: str):
        from .package_lifecycle import lifecycle_store_for

        return lifecycle_store_for(self).history_for(template_id, version)

    def assert_active_for_new_job(
        self,
        template_id: str,
        version: str,
        *,
        allow_retired_package: bool = False,
    ) -> None:
        from .package_lifecycle import assert_active_for_new_job

        assert_active_for_new_job(
            self,
            template_id,
            version,
            allow_retired_package=allow_retired_package,
        )


__all__ = [
    "ARTIFACT_FILES", "ImmutableTemplateError", "TemplateRegistry", "canonical_json",
    "digest_bytes", "digest_file", "manifest_package_hash",
]
