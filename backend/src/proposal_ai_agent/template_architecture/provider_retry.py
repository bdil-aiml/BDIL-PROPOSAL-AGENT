"""Single-owner bounded retry policy for provider transport attempts."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from random import uniform
from time import sleep
from typing import Any, Callable, TypeVar

from .provider_contracts import ProviderFailure, ProviderFailureCategory


T = TypeVar("T")


class ProviderTransportError(RuntimeError):
    def __init__(
        self,
        *,
        category: ProviderFailureCategory,
        code: str,
        retryable: bool,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        raw_response: str | None = None,
        error_class: str | None = None,
        error_type: str | None = None,
        error_message: str | None = None,
        request_id: str | None = None,
    ):
        super().__init__(code)
        self.category = category
        self.code = code
        self.retryable = retryable
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.raw_response = raw_response
        self.error_class = error_class
        self.error_type = error_type
        self.error_message = error_message
        self.request_id = request_id


class ProviderAttemptsExhausted(RuntimeError):
    def __init__(self, failure: ProviderFailure):
        super().__init__(failure.code)
        self.failure = failure


@dataclass(frozen=True)
class RawProviderEnvelope:
    """Exact response body paired with provider-level JSON decoding."""

    raw_text: str
    parsed: Any
    persisted_before_parse: bool = False


@dataclass(frozen=True)
class ProviderRetryPolicy:
    max_attempts: int = 3
    base_delay_seconds: float = 1.0
    jitter_seconds: float = 0.25
    max_delay_seconds: float = 60.0

    def __post_init__(self) -> None:
        if not 1 <= self.max_attempts <= 3:
            raise ValueError("max_attempts must be between one and three")
        if any(not isfinite(value) or value < 0 for value in
               (self.base_delay_seconds, self.jitter_seconds, self.max_delay_seconds)):
            raise ValueError("retry delays must be non-negative")

    def execute(
        self,
        operation: Callable[[], T],
        *,
        sleeper: Callable[[float], None] = sleep,
        jitter: Callable[[float, float], float] = uniform,
        on_attempt: Callable[[dict[str, Any]], None] | None = None,
        max_attempts: int | None = None,
    ) -> tuple[T, int]:
        effective_max = self.max_attempts if max_attempts is None else min(
            self.max_attempts, max_attempts
        )
        if not 1 <= effective_max <= 3:
            raise ValueError("effective max_attempts must be between one and three")
        for attempt in range(1, effective_max + 1):
            try:
                result = operation()
                if on_attempt is not None and not getattr(
                    result, "persisted_before_parse", False
                ):
                    on_attempt({
                        "attempt_number": attempt,
                        "transport_outcome": "RESPONSE_RECEIVED",
                        "raw_provider_response": getattr(result, "raw_text", result),
                    })
                return result, attempt
            except ProviderTransportError as error:
                if on_attempt is not None:
                    on_attempt({
                        "attempt_number": attempt,
                        "transport_outcome": "TRANSPORT_FAILURE",
                        "raw_provider_response": error.raw_response,
                        "failure_category": error.category.value,
                        "failure_code": error.code,
                        "retryable": error.retryable,
                        "status_code": error.status_code,
                        "error_class": error.error_class,
                        "error_type": error.error_type,
                        "error_message": error.error_message,
                        "request_id": error.request_id,
                        "retry_after_seconds": error.retry_after_seconds,
                    })
                failure = ProviderFailure(
                        category=error.category,
                        code=error.code,
                        retryable=error.retryable,
                        attempts=attempt,
                        status_code=error.status_code,
                        error_class=error.error_class,
                        error_type=error.error_type,
                        error_message=error.error_message,
                        request_id=error.request_id,
                        retry_after_seconds=error.retry_after_seconds,
                    )
                if not error.retryable or attempt == effective_max:
                    raise ProviderAttemptsExhausted(failure) from error
                exponential = self.base_delay_seconds * (2 ** (attempt - 1))
                delay = exponential + jitter(0.0, self.jitter_seconds)
                if error.retry_after_seconds is not None:
                    delay = max(delay, error.retry_after_seconds)
                # Do not retry earlier than the provider requests. If its wait
                # exceeds our budget (or is non-finite), return a classified
                # failure instead of holding a worker indefinitely.
                if not isfinite(delay) or delay > self.max_delay_seconds:
                    raise ProviderAttemptsExhausted(failure) from error
                sleeper(delay)
        raise AssertionError("retry loop must return or raise")


__all__ = [
    "ProviderAttemptsExhausted", "ProviderRetryPolicy", "ProviderTransportError",
    "RawProviderEnvelope",
]
