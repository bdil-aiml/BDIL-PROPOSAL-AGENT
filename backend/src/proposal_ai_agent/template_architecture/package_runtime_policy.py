"""External runtime authority for registered template packages.

Historical packages remain on disk and hash-verified. They are not current
production templates. This policy does not mutate package bytes.
"""

from __future__ import annotations

from types import MappingProxyType


HISTORICAL_RUNTIME_PACKAGES = MappingProxyType({
    ("project_pru", "1.0.0"): "HISTORICAL",
    ("company_proposal", "1.0.0"): "HOLD",
})


class HistoricalPackageBlocked(ValueError):
    """Normal generation attempted to use a historical or HOLD package."""

    code = "HISTORICAL_PACKAGE_BLOCKED"

    def __init__(self, template_id: str, version: str, classification: str):
        self.template_id = template_id
        self.version = version
        self.classification = classification
        super().__init__(
            f"{self.code}: {template_id}/{version} is {classification} and is not "
            "a current production template; pass allow_historical_package for "
            "explicit regression access"
        )


def package_runtime_classification(template_id: str, version: str) -> str | None:
    return HISTORICAL_RUNTIME_PACKAGES.get((template_id, version))


def assert_runtime_package_allowed(
    template_id: str,
    version: str,
    *,
    allow_historical_package: bool = False,
) -> None:
    classification = package_runtime_classification(template_id, version)
    if classification is None or allow_historical_package:
        return
    raise HistoricalPackageBlocked(template_id, version, classification)


__all__ = [
    "HISTORICAL_RUNTIME_PACKAGES",
    "HistoricalPackageBlocked",
    "assert_runtime_package_allowed",
    "package_runtime_classification",
]
