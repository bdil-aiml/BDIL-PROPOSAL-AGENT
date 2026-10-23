"""Map engine/application failures to user-facing messages (diagnostics stay in logs)."""

from __future__ import annotations

from typing import Any, Mapping

from ..contracts import ApplicationError


_CODE_MESSAGES: dict[str, str] = {
    "TEMPLATE_NOT_FOUND": "The selected template was not found.",
    "TEMPLATE_NOT_APPROVED": "Only approved templates can be used for generation.",
    "TEMPLATE_NOT_SELECTABLE": "This template version is not available for new proposals.",
    "HISTORICAL_PACKAGE_BLOCKED": "This template version is historical and cannot be used for generation.",
    "PACKAGE_RETIRED": "This template version has been retired and cannot be used for new work.",
    "PACKAGE_NOT_ACTIVE": "This approved template is not activated for production generation.",
    "PACKAGE_SCHEMA_UNSATISFIABLE": (
        "The approved template package failed an internal certification check. "
        "No document was generated."
    ),
    "COVERAGE_CONTRACT_UNSATISFIABLE": (
        "The approved template package failed a coverage certification check. "
        "No document was generated."
    ),
    "INPUT_INCOMPLETE": (
        "Generation could not continue because required project information is missing."
    ),
    "INVALID_PROJECT_FACTS": "The project input could not be understood as valid project facts.",
    "UNSUPPORTED_PROJECT_FACT": "The project input contains an unsupported field.",
    "GROUNDING_FAILURE": (
        "Generation stopped because proposed wording was not supported by project evidence."
    ),
    "UNSUPPORTED_ELABORATION": (
        "Generation stopped because proposed wording went beyond supported project evidence."
    ),
    "QUOTA_EXCEEDED": (
        "Generation could not start because the configured AI provider "
        "is currently unavailable or quota-limited.\n\n"
        "No changes were made to the approved template."
    ),
    "PROVIDER_FAILURE": (
        "Generation could not start because the configured AI provider "
        "is currently unavailable or quota-limited.\n\n"
        "No changes were made to the approved template."
    ),
    "SERVICE_UNAVAILABLE": "The generation service is temporarily unavailable.",
    "PUBLISH_FAILURE": "Generation finished but the Word document could not be published.",
    "JOB_NOT_FOUND": "The requested proposal job was not found.",
    "STALE_REVISION": "The document changed since this review was loaded. Reload it before editing.",
    "REVISION_NOT_FOUND": "That document revision is not available to restore.",
    "ARTIFACT_UNAVAILABLE": "A downloadable document is not available for this job yet.",
    "GENERATION_FAILED": "Proposal generation failed.",
    "UNAUTHENTICATED": "Authentication required.",
    "TEMPLATE_UPLOAD_INVALID": "The uploaded template file is not valid.",
    "TEMPLATE_UPLOAD_TOO_LARGE": "The uploaded template exceeds the size limit.",
    "TEMPLATE_DUPLICATE": "That template ID and version already exist.",
    "TEMPLATE_NOT_DRAFT": "This action is only available for draft templates.",
    "TEMPLATE_REVIEW_REQUIRED": "A TemplateReview artifact is required before compile/approval.",
    "TEMPLATE_VALIDATION_FAILED": "Template validation failed; the package remains non-selectable.",
    "TEMPLATE_DELETE_BLOCKED": "This template cannot be hard-deleted.",
    "TEMPLATE_RETIRE_BLOCKED": "This template cannot be retired right now.",
    "FORBIDDEN": "Administrator access required.",
    "NOT_FOUND": "The requested resource was not found.",
    "VALIDATION_ERROR": "The request could not be validated.",
    "LAST_ADMIN_PROTECTED": "The last active administrator cannot be removed or demoted.",
    "TABLE_ANCHOR_UNRESOLVED": (
        "A table was requested but no package-approved insertion anchor is available."
    ),
    "TABLE_ANCHOR_AMBIGUOUS": "Multiple package table anchors match this request.",
    "TABLE_TYPE_UNSUPPORTED": "The requested table type is not approved for this destination.",
    "TABLE_STYLE_FORBIDDEN": "Table appearance and placement are controlled by the template package.",
    "TABLE_VALUES_INCOMPLETE": "Table values are incomplete; missing cells are not invented.",
    "TABLE_COLUMNS_REQUIRED": "Required table columns or option headers were not provided.",
    "TABLE_COLUMNS_MISMATCH": "Request columns do not match the package-certified columns.",
    "TABLE_CAPACITY_EXCEEDED": "The requested table exceeds the package row or column capacity.",
    "TABLE_WIDTH_OVERFLOW": "The requested table cannot fit the certified page content width.",
    "TABLE_PAYLOAD_INVALID": "The table request payload is invalid.",
    "TABLE_REQUEST_DUPLICATE": "Duplicate table requests were supplied for the same section.",
    "TABLE_ASSEMBLY_REJECTED": "The certified table assembler rejected the request.",
}


def map_error(
    code: str,
    *,
    message: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> ApplicationError:
    return ApplicationError(
        code=code,
        message=message or _CODE_MESSAGES.get(code, "An unexpected application error occurred."),
        details=dict(details or {}),
    )


def map_engine_status(status: str | None) -> str:
    """Map a coarse engine result status string to an application error code."""

    if not status:
        return "GENERATION_FAILED"
    upper = status.upper()
    if "QUOTA" in upper:
        return "QUOTA_EXCEEDED"
    if "PROVIDER" in upper:
        return "PROVIDER_FAILURE"
    if "PUBLISH" in upper:
        return "PUBLISH_FAILURE"
    if "PACKAGE_SCHEMA" in upper:
        return "PACKAGE_SCHEMA_UNSATISFIABLE"
    if "COVERAGE" in upper:
        return "COVERAGE_CONTRACT_UNSATISFIABLE"
    if "MISSING_REQUIRED" in upper or "INPUT" in upper:
        return "INPUT_INCOMPLETE"
    if "GROUNDING" in upper:
        return "GROUNDING_FAILURE"
    if "UNSUPPORTED_ELABORATION" in upper:
        return "UNSUPPORTED_ELABORATION"
    return "GENERATION_FAILED"
