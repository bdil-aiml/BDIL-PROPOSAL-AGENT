"""Manifest-bound catalog for independently certified fixed-template packages."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re
from types import MappingProxyType
from typing import Mapping

from .contracts import SlotRegistry, TemplateDescriptor


MANIFEST_SCHEMA_VERSION = "1.0"
REQUIRED_ARTIFACTS = frozenset({
    "outline", "template_schema", "slot_registry", "destination_map",
    "mutation_policy", "authoring_reference_policy", "validation_policy",
})


class TemplateCatalogError(RuntimeError):
    """A certified package cannot be registered or resolved safely."""


class TemplateKey(str):
    """Open, validated template identity used by manifests and the catalog."""

    def __new__(cls, value: str) -> "TemplateKey":
        normalized = str(value).strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", normalized):
            raise ValueError("template key must be lower snake case")
        return str.__new__(cls, normalized)


class TemplateVersion(str):
    def __new__(cls, value: str) -> "TemplateVersion":
        normalized = str(value).strip()
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", normalized):
            raise ValueError("template version must be semantic x.y.z")
        return str.__new__(cls, normalized)


@dataclass(frozen=True)
class TemplateSelection:
    template_key: TemplateKey
    template_version: TemplateVersion | None = None

    @classmethod
    def create(cls, key: str, version: str | None = None) -> "TemplateSelection":
        return cls(TemplateKey(key), TemplateVersion(version) if version else None)


class TemplateCapability(str, Enum):
    REPLACE_EXISTING_TEXT = "REPLACE_EXISTING_TEXT"
    FILL_EXISTING_EMPTY_PARAGRAPH = "FILL_EXISTING_EMPTY_PARAGRAPH"
    FILL_TABLE_CELL = "FILL_TABLE_CELL"
    FILL_INLINE_PLACEHOLDER = "FILL_INLINE_PLACEHOLDER"
    CLONE_CERTIFIED_ROW = "CLONE_CERTIFIED_ROW"
    CLONE_CERTIFIED_COMPONENT = "CLONE_CERTIFIED_COMPONENT"
    PRESERVE_STATIC_VISUAL = "PRESERVE_STATIC_VISUAL"
    JUSTIFY_NARRATIVE = "JUSTIFY_NARRATIVE"
    ALLOW_NATURAL_REFLOW = "ALLOW_NATURAL_REFLOW"
    FAIL_ON_VISUAL_OVERFLOW = "FAIL_ON_VISUAL_OVERFLOW"
    STATIC_ASSET_ONLY = "STATIC_ASSET_ONLY"
    MANUAL_DIAGRAM_ONLY = "MANUAL_DIAGRAM_ONLY"


class TemplateCertificationStatus(str, Enum):
    CERTIFIED = "CERTIFIED"
    DRAFT = "DRAFT"
    REVOKED = "REVOKED"


@dataclass(frozen=True)
class CertificationArtifact:
    artifact_id: str
    sha256: str

    def __post_init__(self) -> None:
        if not self.artifact_id.strip():
            raise ValueError("artifact ID must be non-empty")
        _validate_sha(self.sha256, "artifact")


@dataclass(frozen=True)
class TemplateManifest:
    template_key: TemplateKey
    template_version: TemplateVersion
    document_type: str
    source_path: PurePosixPath
    source_sha256: str
    manifest_schema_version: str
    artifacts: tuple[CertificationArtifact, ...]
    capabilities: frozenset[TemplateCapability]
    certification_status: TemplateCertificationStatus
    certification_timestamp: datetime

    def __post_init__(self) -> None:
        if self.manifest_schema_version != MANIFEST_SCHEMA_VERSION:
            raise ValueError("unknown manifest schema version")
        if not self.document_type.strip():
            raise ValueError("document type must be non-empty")
        if self.source_path.is_absolute() or ".." in self.source_path.parts:
            raise ValueError("manifest source path must be safe and repository-relative")
        if self.source_path.suffix.lower() != ".docx":
            raise ValueError("manifest source must be a DOCX")
        _validate_sha(self.source_sha256, "source")
        if self.certification_timestamp.tzinfo is None:
            raise ValueError("certification timestamp must be timezone-aware")
        artifact_ids = tuple(item.artifact_id for item in self.artifacts)
        if len(artifact_ids) != len(set(artifact_ids)):
            raise ValueError("certification artifact IDs must be unique")
        if not REQUIRED_ARTIFACTS.issubset(artifact_ids):
            raise ValueError("certification package is missing required artifacts")
        if not self.capabilities or any(
            not isinstance(item, TemplateCapability) for item in self.capabilities
        ):
            raise ValueError("manifest contains unsupported capabilities")


@dataclass(frozen=True)
class CertifiedTemplatePackage:
    manifest: TemplateManifest
    descriptor: TemplateDescriptor
    slot_registry: SlotRegistry
    artifact_payloads: Mapping[str, bytes]
    outline_policy: Mapping[str, str] = MappingProxyType({})

    def validate(self) -> None:
        manifest = self.manifest
        descriptor = self.descriptor
        descriptor_key = getattr(descriptor.template_id, "value", str(descriptor.template_id))
        registry_key = getattr(
            self.slot_registry.template_id, "value", str(self.slot_registry.template_id)
        )
        if str(manifest.template_key) != descriptor_key:
            raise TemplateCatalogError("manifest/descriptor template identity mismatch")
        if str(manifest.template_version) != descriptor.version:
            raise TemplateCatalogError("manifest/descriptor version mismatch")
        if manifest.source_path != descriptor.source_path:
            raise TemplateCatalogError("manifest/descriptor source path mismatch")
        if manifest.source_sha256.lower() != descriptor.sha256.lower():
            raise TemplateCatalogError("manifest/descriptor source hash mismatch")
        if registry_key != descriptor_key:
            raise TemplateCatalogError("slot registry belongs to another template")
        if self.slot_registry.template_version != descriptor.version:
            raise TemplateCatalogError("slot registry version mismatch")
        if self.slot_registry.template_sha256.lower() != descriptor.sha256.lower():
            raise TemplateCatalogError("slot registry source hash mismatch")
        declared = {item.artifact_id: item.sha256.lower() for item in manifest.artifacts}
        if set(declared) != set(self.artifact_payloads):
            raise TemplateCatalogError("certification artifact set is incomplete")
        for artifact_id, payload in self.artifact_payloads.items():
            if sha256(payload).hexdigest() != declared[artifact_id]:
                raise TemplateCatalogError(
                    f"certification artifact hash mismatch: {artifact_id}"
                )
        required_capabilities = {
            slot.allowed_operation.value.replace("FILL_EXISTING_EMPTY_TABLE_CELL", "FILL_TABLE_CELL")
            for slot in self.slot_registry.slots
        }
        declared_capabilities = {item.value for item in manifest.capabilities}
        if not required_capabilities.issubset(declared_capabilities):
            raise TemplateCatalogError("slot registry uses an undeclared capability")
        if manifest.certification_status is not TemplateCertificationStatus.CERTIFIED:
            raise TemplateCatalogError("template package is not certified")
        if any(
            not str(key).strip() or not str(value).strip()
            for key, value in self.outline_policy.items()
        ):
            raise TemplateCatalogError("outline policy entries must be non-empty")


class TemplateCatalog:
    """Version-aware registry with no built-in template-name branches or default."""

    def __init__(self, packages: tuple[CertifiedTemplatePackage, ...] = ()) -> None:
        self._packages: dict[tuple[TemplateKey, TemplateVersion], CertifiedTemplatePackage] = {}
        for package in packages:
            self.register(package)

    def register(self, package: CertifiedTemplatePackage) -> None:
        if not isinstance(package, CertifiedTemplatePackage):
            raise TypeError("catalog accepts only CertifiedTemplatePackage")
        package.validate()
        pair = (package.manifest.template_key, package.manifest.template_version)
        if pair in self._packages:
            raise TemplateCatalogError("duplicate template key/version registration")
        self._packages[pair] = package

    def resolve(
        self, selection: TemplateSelection, *, repository_root: Path | None = None,
    ) -> CertifiedTemplatePackage:
        if not isinstance(selection, TemplateSelection):
            raise TypeError("template selection must be explicit")
        matches = [
            package for (key, version), package in self._packages.items()
            if key == selection.template_key
            and (selection.template_version is None or version == selection.template_version)
        ]
        if not matches:
            raise TemplateCatalogError("unknown template selection")
        if len(matches) != 1:
            raise TemplateCatalogError("ambiguous template version selection")
        package = matches[0]
        package.validate()
        if repository_root is not None:
            root = Path(repository_root).resolve()
            source = (root / Path(*package.manifest.source_path.parts)).resolve()
            if not source.is_relative_to(root):
                raise TemplateCatalogError("manifest source path escapes repository root")
            if not source.is_file():
                raise TemplateCatalogError("manifest source file is missing")
            if _file_sha256(source) != package.manifest.source_sha256.upper():
                raise TemplateCatalogError("manifest source hash mismatch")
        return package

    @property
    def packages(self) -> Mapping[tuple[TemplateKey, TemplateVersion], CertifiedTemplatePackage]:
        return MappingProxyType(dict(self._packages))


def artifact(artifact_id: str, payload: bytes) -> CertificationArtifact:
    return CertificationArtifact(artifact_id, sha256(payload).hexdigest())


def _file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def _validate_sha(value: str, label: str) -> None:
    if len(value) != 64 or any(character not in "0123456789abcdefABCDEF" for character in value):
        raise ValueError(f"{label} SHA-256 must contain exactly 64 hexadecimal digits")


__all__ = [
    "CertificationArtifact", "CertifiedTemplatePackage", "MANIFEST_SCHEMA_VERSION",
    "TemplateCapability", "TemplateCatalog", "TemplateCatalogError",
    "TemplateCertificationStatus", "TemplateKey", "TemplateManifest",
    "TemplateSelection", "TemplateVersion", "artifact",
]
