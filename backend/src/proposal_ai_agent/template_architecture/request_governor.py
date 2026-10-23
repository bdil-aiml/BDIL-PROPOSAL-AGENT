"""Generic logical-call pacing for provider transports.

Complements Retry-After handling inside ProviderRetryPolicy: this governor
paces *logical* provider calls (first-pass / repair), not transport attempts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from time import monotonic, sleep
from typing import Any, Callable

from pydantic import Field

from .models import FrozenModel
from .provider_contracts import (
    CompletionStatus,
    ProviderFailureCategory,
    ProviderRequest,
    ProviderResponse,
)


@dataclass
class RequestRateGovernor:
    """Configurable minimum interval between logical provider operations."""

    min_interval_seconds: float = 0.0
    _last_call_at: float | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.min_interval_seconds < 0:
            raise ValueError("min_interval_seconds must be non-negative")

    def wait_before_logical_call(
        self,
        sleeper: Callable[[float], None] = sleep,
        *,
        now: Callable[[], float] = monotonic,
    ) -> float:
        """Block until the configured interval has elapsed. Returns slept seconds."""

        if self.min_interval_seconds <= 0:
            self._last_call_at = now()
            return 0.0
        current = now()
        waited = 0.0
        if self._last_call_at is not None:
            elapsed = current - self._last_call_at
            remaining = self.min_interval_seconds - elapsed
            if remaining > 0:
                sleeper(remaining)
                waited = remaining
        self._last_call_at = now()
        return waited


class ProviderBudgetState(FrozenModel):
    """Durable provider-call accounting for one generation job."""

    max_attempts_per_job: int = Field(ge=1)
    logical_calls: int = Field(default=0, ge=0)
    actual_attempts: int = Field(default=0, ge=0)
    execution_window: int = Field(default=1, ge=1)
    window_logical_calls: int = Field(default=0, ge=0)
    window_attempts: int = Field(default=0, ge=0)
    consecutive_availability_failures: int = Field(default=0, ge=0)
    availability_failure_threshold: int = Field(default=3, ge=2)
    circuit_open: bool = False
    circuit_break_reason: str | None = None
    last_retry_reason: str | None = None

    @property
    def remaining_attempts(self) -> int:
        return max(self.max_attempts_per_job - self.window_attempts, 0)


@dataclass
class ProviderRequestBudgetGuard:
    """Provider-neutral cumulative attempt budget and availability circuit."""

    state: ProviderBudgetState
    on_state_change: Callable[[ProviderBudgetState, dict[str, Any]], None] | None = None
    _observed_attempts_this_call: int = field(default=0, init=False, repr=False)

    _AVAILABILITY_FAILURES = frozenset({
        ProviderFailureCategory.RATE_LIMITED,
        ProviderFailureCategory.TIMEOUT,
        ProviderFailureCategory.SERVICE_UNAVAILABLE,
        ProviderFailureCategory.PROVIDER_INTERNAL_ERROR,
    })

    def reset_for_explicit_resume(self) -> None:
        """A new invocation may probe recovery while retaining cumulative usage."""

        previous = self.state.circuit_break_reason
        self._replace(
            execution_window=self.state.execution_window + 1,
            window_logical_calls=0,
            window_attempts=0,
            circuit_open=False,
            circuit_break_reason=None,
            consecutive_availability_failures=0,
            event={
                "action": "CIRCUIT_RESET_ON_RESUME",
                "previous_reason": previous,
            },
        )

    def prepare(self, request: ProviderRequest) -> tuple[ProviderRequest | None, dict[str, Any]]:
        if self.state.circuit_open:
            return None, self._decision("BLOCK", self.state.circuit_break_reason or "PROVIDER_CIRCUIT_OPEN")
        remaining = self.state.remaining_attempts
        if remaining == 0:
            self._replace(
                circuit_open=True,
                circuit_break_reason="REQUEST_BUDGET_EXCEEDED",
                event={"action": "CIRCUIT_OPEN", "reason": "REQUEST_BUDGET_EXCEEDED"},
            )
            return None, self._decision("BLOCK", "REQUEST_BUDGET_EXCEEDED")
        per_call_limit = min(3, remaining)
        self._observed_attempts_this_call = 0
        self._replace(
            logical_calls=self.state.logical_calls + 1,
            window_logical_calls=self.state.window_logical_calls + 1,
            event={
                "action": "ALLOW",
                "reason": "WITHIN_REQUEST_BUDGET",
                "max_attempts_for_call": per_call_limit,
            },
        )
        return request.model_copy(update={"max_provider_attempts": per_call_limit}), self._decision(
            "ALLOW", "WITHIN_REQUEST_BUDGET", max_attempts_for_call=per_call_limit
        )

    def observe_transport_attempt(self, item: dict[str, Any]) -> None:
        """Durably charge an observed attempt before downstream processing."""

        attempt_number = item.get("attempt_number")
        if not isinstance(attempt_number, int) or attempt_number <= self._observed_attempts_this_call:
            return
        increment = attempt_number - self._observed_attempts_this_call
        self._observed_attempts_this_call = attempt_number
        self._replace(
            actual_attempts=self.state.actual_attempts + increment,
            window_attempts=min(
                self.state.window_attempts + increment,
                self.state.max_attempts_per_job,
            ),
            last_retry_reason=(
                str(item.get("failure_code"))
                if item.get("failure_code")
                else self.state.last_retry_reason
            ),
            event={
                "action": "TRANSPORT_ATTEMPT",
                "reason": item.get("failure_code") or item.get("transport_outcome"),
                "attempt_number": attempt_number,
            },
        )

    def complete(self, response: ProviderResponse) -> dict[str, Any]:
        failure = response.provider_failure
        unobserved = max(
            response.provider_attempts - self._observed_attempts_this_call, 0
        )
        actual = self.state.actual_attempts + unobserved
        window_attempts = min(
            self.state.window_attempts + unobserved,
            self.state.max_attempts_per_job,
        )
        consecutive = self.state.consecutive_availability_failures
        circuit_open = self.state.circuit_open
        circuit_reason = self.state.circuit_break_reason
        retry_reason = (
            failure.code if failure is not None else self.state.last_retry_reason
        )

        if failure is None:
            consecutive = 0
        elif failure.category is ProviderFailureCategory.QUOTA_EXCEEDED:
            consecutive = 0
            circuit_open = True
            circuit_reason = "QUOTA_EXCEEDED"
        elif failure.category in self._AVAILABILITY_FAILURES:
            consecutive += 1
            if consecutive >= self.state.availability_failure_threshold:
                circuit_open = True
                circuit_reason = "PROVIDER_AVAILABILITY_CIRCUIT_OPEN"
        else:
            consecutive = 0

        self._replace(
            actual_attempts=actual,
            window_attempts=window_attempts,
            consecutive_availability_failures=consecutive,
            circuit_open=circuit_open,
            circuit_break_reason=circuit_reason,
            last_retry_reason=retry_reason,
            event={
                "action": "COMPLETE",
                "reason": circuit_reason or retry_reason or "RESPONSE_RECEIVED",
                "attempts_consumed": response.provider_attempts,
            },
        )
        return self._decision(
            "CIRCUIT_OPEN" if circuit_open else "COMPLETE",
            circuit_reason or retry_reason or "RESPONSE_RECEIVED",
            attempts_consumed=response.provider_attempts,
        )

    def blocked_response(self) -> ProviderResponse:
        reason = self.state.circuit_break_reason or "PROVIDER_CIRCUIT_OPEN"
        category = (
            ProviderFailureCategory.REQUEST_BUDGET_EXCEEDED
            if reason == "REQUEST_BUDGET_EXCEEDED"
            else ProviderFailureCategory.PROVIDER_CIRCUIT_OPEN
        )
        return ProviderResponse(
            text="",
            completion_status=CompletionStatus.PROVIDER_FAILURE,
            stop_reason=CompletionStatus.PROVIDER_FAILURE,
            provider_attempts=0,
            provider="request_budget_guard",
            model="not_called",
            provider_failure={
                "category": category,
                "code": reason,
                "retryable": False,
                "attempts": 0,
            },
            metrics={"provider_call_blocked": True},
        )

    def _replace(self, *, event: dict[str, Any], **updates: Any) -> None:
        self.state = self.state.model_copy(update=updates)
        if self.on_state_change is not None:
            self.on_state_change(self.state, {**event, **self._snapshot()})

    def _decision(self, action: str, reason: str, **extra: Any) -> dict[str, Any]:
        return {"action": action, "reason": reason, **self._snapshot(), **extra}

    def _snapshot(self) -> dict[str, Any]:
        return {
            **self.state.model_dump(mode="json"),
            "remaining_attempts": self.state.remaining_attempts,
        }


__all__ = [
    "ProviderBudgetState", "ProviderRequestBudgetGuard", "RequestRateGovernor"
]
