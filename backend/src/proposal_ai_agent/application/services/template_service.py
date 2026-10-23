"""Resolve approved, runtime-selectable templates via TemplateRegistry."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from proposal_ai_agent.template_architecture.models import RegistrationStatus
from proposal_ai_agent.template_architecture.package_lifecycle import (
    LifecycleStatus,
    PackageLifecycleError,
    PackageLifecycleStore,
    PackageRetiredError,
)
from proposal_ai_agent.template_architecture.package_runtime_policy import (
    HistoricalPackageBlocked,
    assert_runtime_package_allowed,
    package_runtime_classification,
)
from proposal_ai_agent.template_architecture.registry import TemplateRegistry

from ..contracts import TemplateDetail, TemplateSummary
from ..paths import REGISTRY_ROOT
from .exceptions import raise_app_error

logger = logging.getLogger(__name__)

_VERSION_TOKEN = re.compile(r"(\d+|\D+)")


def _display_name(template_id: str) -> str:
    return template_id.replace("_", " ").title()


def version_sort_key(version: str) -> tuple:
    """Generic version ordering for catalog 'latest' selection (not hardcoded IDs)."""
    tokens: list[tuple[int, int | str]] = []
    for piece in _VERSION_TOKEN.findall(version or ""):
        if piece.isdigit():
            tokens.append((0, int(piece)))
        else:
            tokens.append((1, piece.casefold()))
    return tuple(tokens)


@dataclass(frozen=True)
class RegistryVersionRow:
    template_id: str
    version: str
    display_name: str
    registration_status: str | None
    lifecycle_status: str
    selectable: bool
    skip_reason: str | None


class TemplateService:
    def __init__(self, registry: TemplateRegistry | None = None) -> None:
        self.registry = registry or TemplateRegistry(REGISTRY_ROOT)

    def list_approved(self) -> list[TemplateSummary]:
        """Live catalog: one latest APPROVED + ACTIVE selectable version per template_id."""
        candidates: dict[str, list[TemplateSummary]] = {}
        for template_id, version in self.registry.list():
            try:
                if package_runtime_classification(template_id, version) is not None:
                    continue
                package = self.registry.load(template_id, version)
                if package.manifest.identity.registration_status is not RegistrationStatus.APPROVED:
                    continue
                lifecycle = self.registry.lifecycle_status(template_id, version)
                if lifecycle is not LifecycleStatus.ACTIVE:
                    continue
                candidates.setdefault(template_id, []).append(
                    TemplateSummary(
                        template_id=template_id,
                        version=version,
                        display_name=_display_name(template_id),
                        status="APPROVED",
                    )
                )
            except Exception as error:  # noqa: BLE001 — list must not break on one bad package
                logger.warning(
                    "skipping unloadable template %s/%s: %s",
                    template_id,
                    version,
                    error,
                )

        results: list[TemplateSummary] = []
        for template_id in sorted(candidates):
            versions = candidates[template_id]
            latest = max(versions, key=lambda item: version_sort_key(item.version))
            results.append(latest)
        return results

    def assert_selectable_for_new_proposal(
        self, template_id: str, version: str
    ) -> TemplateSummary:
        """Creation guard: accept only the live-catalog entry for ``template_id``.

        Reuses :meth:`list_approved` — does not re-implement latest selection.
        Existing/pinned proposal loads must NOT call this method.
        """
        catalog = self.list_approved()
        for item in catalog:
            if item.template_id == template_id and item.version == version:
                return item
        live = next((item for item in catalog if item.template_id == template_id), None)
        raise_app_error(
            "TEMPLATE_NOT_SELECTABLE",
            details={
                "template_id": template_id,
                "template_version": version,
                "live_version": live.version if live else None,
                "reason": "not_in_live_catalog",
            },
        )

    def list_registry_inventory(self) -> list[RegistryVersionRow]:
        """Read-only admin inventory of every registry version (no mutations)."""
        rows: list[RegistryVersionRow] = []
        for template_id, version in self.registry.list():
            display = _display_name(template_id)
            try:
                historical = package_runtime_classification(template_id, version)
                package = self.registry.load(template_id, version)
                registration = package.manifest.identity.registration_status.value
                lifecycle = self.registry.lifecycle_status(template_id, version)
                selectable = (
                    historical is None
                    and package.manifest.identity.registration_status
                    is RegistrationStatus.APPROVED
                    and lifecycle is LifecycleStatus.ACTIVE
                )
                reason = None
                if historical is not None:
                    reason = f"runtime_policy:{historical}"
                elif package.manifest.identity.registration_status is not RegistrationStatus.APPROVED:
                    reason = f"registration:{registration}"
                elif lifecycle is not LifecycleStatus.ACTIVE:
                    reason = f"lifecycle:{lifecycle.value}"
                rows.append(
                    RegistryVersionRow(
                        template_id=template_id,
                        version=version,
                        display_name=display,
                        registration_status=registration,
                        lifecycle_status=lifecycle.value,
                        selectable=selectable,
                        skip_reason=reason,
                    )
                )
            except Exception as error:  # noqa: BLE001
                draft = None
                try:
                    draft = self.registry.load_isolated_draft(template_id, version)
                except Exception:
                    draft = None
                if draft is not None:
                    registration = draft.manifest.identity.registration_status.value
                    current = PackageLifecycleStore(self.registry.root).current(
                        template_id, version
                    )
                    rows.append(
                        RegistryVersionRow(
                            template_id=template_id,
                            version=version,
                            display_name=display,
                            registration_status=registration,
                            lifecycle_status=current.status.value if current is not None else "ABSENT",
                            selectable=False,
                            skip_reason=(
                                f"unloadable:{str(error)[:160]}"
                                if registration == RegistrationStatus.APPROVED.value
                                else f"registration:{registration}"
                            ),
                        )
                    )
                    continue
                logger.warning(
                    "inventory skip unloadable %s/%s: %s",
                    template_id,
                    version,
                    error,
                )
                rows.append(
                    RegistryVersionRow(
                        template_id=template_id,
                        version=version,
                        display_name=display,
                        registration_status=None,
                        lifecycle_status="UNKNOWN",
                        selectable=False,
                        skip_reason=f"unloadable:{str(error)[:160]}",
                    )
                )
        rows.sort(key=lambda r: (r.template_id, version_sort_key(r.version)))
        return rows

    def resolve_approved(self, template_id: str, version: str) -> TemplateDetail:
        """Approve + active gate for package load (including pinned existing jobs).

        Does NOT enforce live-catalog latest. New proposal creation must call
        :meth:`assert_selectable_for_new_proposal` separately.
        """
        try:
            assert_runtime_package_allowed(template_id, version)
        except HistoricalPackageBlocked as error:
            raise_app_error(
                "HISTORICAL_PACKAGE_BLOCKED",
                details={
                    "template_id": template_id,
                    "template_version": version,
                    "classification": error.classification,
                },
            )

        try:
            package = self.registry.load(template_id, version)
        except FileNotFoundError:
            raise_app_error(
                "TEMPLATE_NOT_FOUND",
                details={"template_id": template_id, "template_version": version},
            )
        except Exception as error:
            if "APPROVED" in str(error).upper() or "DRAFT" in str(error).upper():
                raise_app_error(
                    "TEMPLATE_NOT_APPROVED",
                    details={"template_id": template_id, "template_version": version},
                )
            raise_app_error(
                "TEMPLATE_NOT_SELECTABLE",
                details={
                    "template_id": template_id,
                    "template_version": version,
                    "reason": str(error)[:240],
                },
            )

        try:
            self.registry.assert_active_for_new_job(template_id, version)
        except PackageRetiredError as error:
            raise_app_error(
                "PACKAGE_RETIRED",
                details={
                    "template_id": template_id,
                    "template_version": version,
                    "reason": str(error)[:240],
                },
            )
        except PackageLifecycleError as error:
            raise_app_error(
                error.code,
                message="This approved template is not activated for production generation.",
                details={
                    "template_id": template_id,
                    "template_version": version,
                    "reason": str(error)[:240],
                },
            )

        identity = package.manifest.identity
        return TemplateDetail(
            template_id=identity.template_id,
            version=identity.template_version,
            display_name=_display_name(identity.template_id),
            status="APPROVED",
            registration_status=identity.registration_status.value,
            human_review_status=(
                identity.human_review_status.value
                if identity.human_review_status is not None
                else None
            ),
            slot_count=len(package.slot_contracts),
        )

    def load_package(self, template_id: str, version: str):
        """Load an APPROVED+ACTIVE package (pinned versions allowed for existing jobs)."""
        self.resolve_approved(template_id, version)
        return self.registry.load(template_id, version)

    def load_historical_package(self, template_id: str, version: str):
        """Load a pinned historical version for existing proposals (not catalog)."""
        return self.registry.load(template_id, version)
