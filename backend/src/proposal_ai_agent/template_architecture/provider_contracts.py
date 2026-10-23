"""Provider-neutral generation contracts and failure taxonomy."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import Field, model_validator

from .models import ContentType, FrozenModel


class CompletionStatus(str, Enum):
    COMPLETE = "COMPLETE"
    TRUNCATED_OUTPUT = "TRUNCATED_OUTPUT"
    PROVIDER_REFUSAL = "PROVIDER_REFUSAL"
    PROVIDER_FAILURE = "PROVIDER_FAILURE"
    CONTENT_FILTERED = "CONTENT_FILTERED"
    CONTEXT_LIMIT = "CONTEXT_LIMIT"
    EMPTY_OUTPUT = "EMPTY_OUTPUT"
    MALFORMED_RESPONSE = "MALFORMED_RESPONSE"


class FailureDomain(str, Enum):
    INPUT_FAILURE = "INPUT_FAILURE"
    PROVIDER_FAILURE = "PROVIDER_FAILURE"
    GENERATION_FAILURE = "GENERATION_FAILURE"
    CONTENT_FAILURE = "CONTENT_FAILURE"
    PUBLISH_FAILURE = "PUBLISH_FAILURE"


class ProviderFailureCategory(str, Enum):
    AUTH_ERROR = "AUTH_ERROR"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    RATE_LIMITED = "RATE_LIMITED"
    TIMEOUT = "TIMEOUT"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    PROVIDER_INTERNAL_ERROR = "PROVIDER_INTERNAL_ERROR"
    NON_RETRYABLE_PROVIDER_ERROR = "NON_RETRYABLE_PROVIDER_ERROR"
    REQUEST_BUDGET_EXCEEDED = "REQUEST_BUDGET_EXCEEDED"
    PROVIDER_CIRCUIT_OPEN = "PROVIDER_CIRCUIT_OPEN"


class ProviderRequest(FrozenModel):
    system_prompt: str = Field(min_length=1)
    user_prompt: str = Field(min_length=1)
    visible_output_budget: int = Field(gt=0)
    content_type: ContentType
    template_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    template_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    slot_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    # A job guard may narrow the provider's normal per-call retry ceiling so
    # the final logical call cannot overshoot the cumulative job budget.
    max_provider_attempts: int | None = Field(default=None, ge=1, le=3)


class StructuredProviderRequest(ProviderRequest):
    """Optional provider-neutral transport shape; no evidence or pipeline objects."""
    response_schema: dict[str, Any]


class ProviderFailure(FrozenModel):
    category: ProviderFailureCategory
    code: str = Field(min_length=1)
    retryable: bool
    attempts: int = Field(ge=0, le=3)
    status_code: int | None = Field(default=None, ge=100, le=599)
    # Safe Anthropic/provider diagnostics — never keys or auth headers.
    error_class: str | None = Field(default=None, max_length=128)
    error_type: str | None = Field(default=None, max_length=128)
    error_message: str | None = Field(default=None, max_length=2000)
    request_id: str | None = Field(default=None, max_length=256)
    retry_after_seconds: float | None = Field(default=None, ge=0)


class ProviderResponse(FrozenModel):
    text: str
    completion_status: CompletionStatus
    stop_reason: CompletionStatus
    input_tokens: int | None = Field(default=None, ge=0)
    visible_output_tokens: int | None = Field(default=None, ge=0)
    reasoning_or_thinking_tokens: int | None = Field(default=None, ge=0)
    provider_attempts: int = Field(ge=0, le=3)
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    raw_finish_reason: str | None = None
    request_duration_seconds: float | None = Field(default=None, ge=0)
    provider_failure: ProviderFailure | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_failure_shape(self) -> "ProviderResponse":
        failed = self.completion_status is CompletionStatus.PROVIDER_FAILURE
        if failed != (self.provider_failure is not None):
            raise ValueError("provider failure details must match completion status")
        if self.stop_reason != self.completion_status:
            raise ValueError("normalized stop reason must match completion status")
        if self.provider_failure and self.provider_failure.attempts != self.provider_attempts:
            raise ValueError("provider failure attempt count is inconsistent")
        if self.provider_attempts == 0 and (
            self.provider_failure is None
            or self.provider_failure.category not in {
                ProviderFailureCategory.REQUEST_BUDGET_EXCEEDED,
                ProviderFailureCategory.PROVIDER_CIRCUIT_OPEN,
            }
        ):
            raise ValueError("zero attempts are valid only for a pre-transport budget block")
        return self


_FAILURE_DOMAIN_BY_CODE = {
    "MISSING_REQUIRED_FACTS": FailureDomain.INPUT_FAILURE,
    "AUTH_ERROR": FailureDomain.PROVIDER_FAILURE,
    "QUOTA_EXCEEDED": FailureDomain.PROVIDER_FAILURE,
    "RATE_LIMITED": FailureDomain.PROVIDER_FAILURE,
    "TIMEOUT": FailureDomain.PROVIDER_FAILURE,
    "SERVICE_UNAVAILABLE": FailureDomain.PROVIDER_FAILURE,
    "PROVIDER_INTERNAL_ERROR": FailureDomain.PROVIDER_FAILURE,
    "NON_RETRYABLE_PROVIDER_ERROR": FailureDomain.PROVIDER_FAILURE,
    "REQUEST_BUDGET_EXCEEDED": FailureDomain.PROVIDER_FAILURE,
    "PROVIDER_CIRCUIT_OPEN": FailureDomain.PROVIDER_FAILURE,
    "TRUNCATED_OUTPUT": FailureDomain.GENERATION_FAILURE,
    "EMPTY_OUTPUT": FailureDomain.GENERATION_FAILURE,
    "MALFORMED_PROVIDER_RESPONSE": FailureDomain.GENERATION_FAILURE,
    "WORD_COUNT_BELOW_MINIMUM": FailureDomain.CONTENT_FAILURE,
    "WORD_COUNT_ABOVE_MAXIMUM": FailureDomain.CONTENT_FAILURE,
    "PARAGRAPH_COUNT_MISMATCH": FailureDomain.CONTENT_FAILURE,
    "MISSING_REQUIRED_COVERAGE": FailureDomain.CONTENT_FAILURE,
    "GROUNDING_FAILURE": FailureDomain.CONTENT_FAILURE,
    "FACTUAL_AUTHORITY_FAILURE": FailureDomain.CONTENT_FAILURE,
    "UNSUPPORTED_QUANTITY": FailureDomain.CONTENT_FAILURE,
    "UNSUPPORTED_ASSURANCE": FailureDomain.CONTENT_FAILURE,
    "BINDING_FAILURE": FailureDomain.PUBLISH_FAILURE,
    "DOCX_INTEGRITY_FAILURE": FailureDomain.PUBLISH_FAILURE,
}


def failure_domain(code: str) -> FailureDomain:
    return _FAILURE_DOMAIN_BY_CODE.get(
        code.split(":", 1)[0], FailureDomain.CONTENT_FAILURE
    )


__all__ = [
    "CompletionStatus", "FailureDomain", "ProviderFailure",
    "ProviderFailureCategory", "ProviderRequest", "StructuredProviderRequest", "ProviderResponse",
    "failure_domain",
]
