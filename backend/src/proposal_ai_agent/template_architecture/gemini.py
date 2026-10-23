"""Provider-neutral Gemini adapter with one bounded application retry owner."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from random import uniform
from time import perf_counter, sleep
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from .generation import LocalGenerationResponse
from .models import ContentType
from .provider_contracts import (
    CompletionStatus,
    ProviderFailureCategory,
    ProviderRequest,
    ProviderResponse,
)
from .provider_retry import (
    ProviderAttemptsExhausted,
    ProviderRetryPolicy,
    ProviderTransportError,
    RawProviderEnvelope,
)
from .request_governor import RequestRateGovernor


GEMINI_TEST_EXECUTION_BUDGET = 8192


class GeminiProviderError(RuntimeError):
    """Safe compatibility error whose message never contains keys or prompts."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass
class GeminiTextProvider:
    """Send rendered prompts through Gemini's REST API.

    The adapter uses urllib, which has no automatic retry facility. Therefore
    ``ProviderRetryPolicy`` is the sole retry owner and its three-attempt limit
    is the effective external-attempt limit.
    """

    model: str = "gemini-3.7-flash"
    api_key: str | None = field(default=None, repr=False)
    base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    timeout: int = 180
    retry_policy: ProviderRetryPolicy = field(default_factory=ProviderRetryPolicy)
    rate_governor: RequestRateGovernor = field(default_factory=RequestRateGovernor)
    sleeper: Any = field(default=sleep, repr=False)
    jitter: Any = field(default=uniform, repr=False)
    attempt_observer: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.api_key = self.api_key or os.getenv("GEMINI_API_KEY")
        if not self.api_key:
            raise GeminiProviderError(
                "GEMINI_AUTHENTICATION_ERROR", "GEMINI_API_KEY is not available"
            )
        self.model = self.model.removeprefix("models/").strip()
        if not self.model:
            raise ValueError("Gemini model must be non-empty")
        self.base_url = self.base_url.rstrip("/")
        if not self.base_url.startswith("https://"):
            raise ValueError("Gemini base_url must use HTTPS")
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")

    @property
    def provider_id(self) -> str:
        return "gemini"

    @property
    def execution_policy_version(self) -> str:
        return "gemini_execution_policy_v3"

    def generation_fingerprint_settings(self) -> dict[str, Any]:
        return {
            "sampling_policy": "model_default",
            "response_mime_type": "text/plain",
            "thinking_level": "low",
            "include_thoughts": False,
            "output_budget_policy": "fixed_8192_provider_execution_ceiling",
        }

    @staticmethod
    def derive_provider_execution_budget(visible_output_budget: int) -> int:
        """Use the temporary Gemini test ceiling without changing visible limits."""

        if visible_output_budget <= 0:
            raise ValueError("visible_output_budget must be positive")
        return GEMINI_TEST_EXECUTION_BUDGET

    def generate_text(self, *, system_prompt: str, user_prompt: str) -> str:
        response = self.generate_response(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            output_token_budget=None,
        )
        if not response.raw_output.strip():
            raise GeminiProviderError("MALFORMED_PROVIDER_RESPONSE", "Gemini returned no text")
        return response.raw_output.strip()

    def generate(self, provider_request: ProviderRequest) -> ProviderResponse:
        if not isinstance(provider_request, ProviderRequest):
            raise TypeError("provider_request must be a ProviderRequest")
        execution_budget = self.derive_provider_execution_budget(
            provider_request.visible_output_budget
        )
        generation_config: dict[str, Any] = {
            "responseMimeType": "text/plain",
            "thinkingConfig": {"thinkingLevel": "low", "includeThoughts": False},
            "maxOutputTokens": execution_budget,
        }
        if getattr(provider_request, "response_schema", None) is not None:
            generation_config["responseMimeType"] = "application/json"
            generation_config["responseSchema"] = provider_request.response_schema
        payload = {
            "systemInstruction": {"parts": [{"text": provider_request.system_prompt}]},
            "contents": [{
                "role": "user",
                "parts": [{"text": provider_request.user_prompt}],
            }],
            "generationConfig": generation_config,
        }
        request = Request(
            f"{self.base_url}/models/{quote(self.model, safe='')}:generateContent",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self.api_key or "",
            },
            method="POST",
        )
        # Pace logical calls below Free-tier RPM; transport retries still honor Retry-After.
        self.rate_governor.wait_before_logical_call(self.sleeper)
        started = perf_counter()
        observe = (
            (lambda item: self.attempt_observer({
                **dict(item), "provider_request_payload": payload,
            }))
            if self.attempt_observer is not None
            else None
        )
        attempt_number = 0

        def operation():
            nonlocal attempt_number
            attempt_number += 1
            return self._request_json_once(
                request,
                before_parse=(
                    lambda raw: observe({
                        "attempt_number": attempt_number,
                        "transport_outcome": "RESPONSE_RECEIVED",
                        "raw_provider_response": raw,
                        "provider_request_payload": payload,
                    })
                    if observe is not None
                    else None
                ),
            )
        try:
            envelope, attempts = self.retry_policy.execute(
                operation,
                sleeper=self.sleeper,
                jitter=self.jitter,
                on_attempt=observe,
                max_attempts=provider_request.max_provider_attempts,
            )
        except ProviderAttemptsExhausted as error:
            return ProviderResponse(
                text="",
                completion_status=CompletionStatus.PROVIDER_FAILURE,
                stop_reason=CompletionStatus.PROVIDER_FAILURE,
                provider_attempts=error.failure.attempts,
                provider=self.provider_id,
                model=self.model,
                request_duration_seconds=round(perf_counter() - started, 6),
                provider_failure=error.failure,
                metrics={
                    "visible_output_budget": provider_request.visible_output_budget,
                    "provider_execution_budget": execution_budget,
                },
            )
        duration = round(perf_counter() - started, 6)
        envelope = envelope.parsed if isinstance(envelope, RawProviderEnvelope) else envelope
        return self._parse_response(
            envelope=envelope,
            attempts=attempts,
            duration=duration,
            visible_budget=provider_request.visible_output_budget,
            execution_budget=execution_budget,
        )

    def generate_response(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        output_token_budget: int | None,
    ) -> LocalGenerationResponse:
        """Compatibility wrapper around :meth:`generate`."""

        response = self.generate(ProviderRequest(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            visible_output_budget=output_token_budget or 256,
            content_type=ContentType.NARRATIVE,
            template_id="diagnostic",
            template_version="1.0.0",
            slot_id="diagnostic",
        ))
        if response.completion_status is CompletionStatus.PROVIDER_FAILURE:
            assert response.provider_failure is not None
            legacy_code = {
                ProviderFailureCategory.AUTH_ERROR: "GEMINI_AUTHENTICATION_ERROR",
                ProviderFailureCategory.RATE_LIMITED: "GEMINI_RATE_LIMITED",
                ProviderFailureCategory.TIMEOUT: "GEMINI_PROVIDER_TIMEOUT",
            }.get(response.provider_failure.category, "GEMINI_PROVIDER_ERROR")
            status = response.provider_failure.status_code
            suffix = f" HTTP {status}" if status is not None else ""
            raise GeminiProviderError(legacy_code, f"Gemini API request failed{suffix}")
        if response.completion_status is CompletionStatus.MALFORMED_RESPONSE:
            raise GeminiProviderError(
                "MALFORMED_PROVIDER_RESPONSE",
                "Gemini response contained no valid text candidate",
            )
        metrics = dict(response.metrics)
        metrics.update({
            "completion_status": response.completion_status.value,
            "provider_attempts": response.provider_attempts,
        })
        return LocalGenerationResponse(raw_output=response.text, metrics=metrics)

    def smoke_test(self) -> dict[str, Any]:
        response = self.generate_response(
            system_prompt="Return a short connectivity acknowledgement only.",
            user_prompt="Reply with exactly OK.",
            output_token_budget=32,
        )
        if not response.raw_output.strip():
            raise GeminiProviderError("GEMINI_SMOKE_FAILED", "smoke response was empty")
        return {
            "status": "PASS",
            "provider": self.provider_id,
            "model": self.model,
            "response_parsed": True,
            "metrics": dict(response.metrics),
        }

    def _request_json_once(self, request: Request, before_parse: Any = None) -> Any:
        try:
            with urlopen(request, timeout=self.timeout) as response:
                body = response.read(2_000_001)
        except HTTPError as error:
            raise _transport_error_from_http(error) from error
        except TimeoutError as error:
            raise ProviderTransportError(
                category=ProviderFailureCategory.TIMEOUT,
                code=ProviderFailureCategory.TIMEOUT.value,
                retryable=True,
            ) from error
        except (URLError, OSError) as error:
            raise ProviderTransportError(
                category=ProviderFailureCategory.SERVICE_UNAVAILABLE,
                code=ProviderFailureCategory.SERVICE_UNAVAILABLE.value,
                retryable=True,
            ) from error
        oversized = len(body) > 2_000_000
        raw = body.decode("utf-8", errors="replace")
        if before_parse is not None:
            before_parse(raw)
        try:
            parsed = None if oversized else json.loads(raw)
        except ValueError:
            parsed = None
        return RawProviderEnvelope(
            raw_text=raw,
            parsed=parsed,
            persisted_before_parse=before_parse is not None,
        )

    def _parse_response(
        self,
        *,
        envelope: Any,
        attempts: int,
        duration: float,
        visible_budget: int,
        execution_budget: int,
    ) -> ProviderResponse:
        if not isinstance(envelope, dict):
            return self._malformed_response(
                attempts, duration, visible_budget, execution_budget
            )
        candidates = envelope.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            prompt_feedback = envelope.get("promptFeedback")
            block_reason = (
                prompt_feedback.get("blockReason")
                if isinstance(prompt_feedback, dict)
                else None
            )
            if not isinstance(block_reason, str) or not block_reason:
                return self._malformed_response(
                    attempts, duration, visible_budget, execution_budget
                )
            finish_reason = block_reason
            text = ""
            normalized = CompletionStatus.CONTENT_FILTERED
        else:
            candidate = candidates[0]
            if not isinstance(candidate, dict):
                return self._malformed_response(
                    attempts, duration, visible_budget, execution_budget
                )
            finish_reason = candidate.get("finishReason")
            content = candidate.get("content", {})
            parts = content.get("parts", []) if isinstance(content, dict) else None
            if not isinstance(parts, list):
                return self._malformed_response(
                    attempts, duration, visible_budget, execution_budget
                )
            texts: list[str] = []
            for part in parts:
                if not isinstance(part, dict) or part.get("thought", False):
                    continue
                value = part.get("text", "")
                if not isinstance(value, str):
                    return self._malformed_response(
                        attempts, duration, visible_budget, execution_budget
                    )
                texts.append(value)
            text = "".join(texts)
            normalized = self._normalize_completion(finish_reason, text)
        usage = envelope.get("usageMetadata", {})
        usage = usage if isinstance(usage, dict) else {}
        metrics = {
            "provider": self.provider_id,
            "model": self.model,
            "prompt_token_count": usage.get("promptTokenCount"),
            "candidate_token_count": usage.get("candidatesTokenCount"),
            "thoughts_token_count": usage.get("thoughtsTokenCount"),
            "cached_token_count": usage.get("cachedContentTokenCount"),
            "total_token_count": usage.get("totalTokenCount"),
            "finish_reason": finish_reason,
            "done_reason": (
                "length"
                if normalized is CompletionStatus.TRUNCATED_OUTPUT
                else "stop"
            ),
            "request_duration_seconds": duration,
            "visible_output_budget": visible_budget,
            "provider_execution_budget": execution_budget,
        }
        return ProviderResponse(
            text=text,
            completion_status=normalized,
            stop_reason=normalized,
            input_tokens=_nonnegative_int(usage.get("promptTokenCount")),
            visible_output_tokens=_nonnegative_int(usage.get("candidatesTokenCount")),
            reasoning_or_thinking_tokens=_nonnegative_int(usage.get("thoughtsTokenCount")),
            provider_attempts=attempts,
            provider=self.provider_id,
            model=self.model,
            raw_finish_reason=(finish_reason if isinstance(finish_reason, str) else None),
            request_duration_seconds=duration,
            metrics=metrics,
        )

    @staticmethod
    def _normalize_completion(finish_reason: Any, text: str) -> CompletionStatus:
        reason = str(finish_reason or "").upper().strip()
        if reason == "MAX_TOKENS":
            return CompletionStatus.TRUNCATED_OUTPUT
        if reason in {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}:
            return CompletionStatus.CONTENT_FILTERED
        if reason in {"CONTEXT_LIMIT", "CONTEXT_LENGTH"}:
            return CompletionStatus.CONTEXT_LIMIT
        if reason in {"MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"}:
            return CompletionStatus.MALFORMED_RESPONSE
        if not text.strip():
            return CompletionStatus.EMPTY_OUTPUT
        if reason in {"", "STOP"}:
            return CompletionStatus.COMPLETE
        return CompletionStatus.PROVIDER_REFUSAL

    def _malformed_response(
        self, attempts: int, duration: float, visible_budget: int,
        execution_budget: int,
    ) -> ProviderResponse:
        return ProviderResponse(
            text="",
            completion_status=CompletionStatus.MALFORMED_RESPONSE,
            stop_reason=CompletionStatus.MALFORMED_RESPONSE,
            provider_attempts=attempts,
            provider=self.provider_id,
            model=self.model,
            request_duration_seconds=duration,
            metrics={
                "visible_output_budget": visible_budget,
                "provider_execution_budget": execution_budget,
            },
        )


def _nonnegative_int(value: Any) -> int | None:
    return value if isinstance(value, int) and value >= 0 else None


def _retry_after_seconds(error: HTTPError) -> float | None:
    value = error.headers.get("Retry-After") if error.headers is not None else None
    try:
        parsed = float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
    return parsed if parsed is not None and parsed >= 0 else None


def _transport_error_from_http(error: HTTPError) -> ProviderTransportError:
    status = error.code
    raw_response = _read_http_error_body(error)
    if status in {401, 403}:
        category = ProviderFailureCategory.AUTH_ERROR
        retryable = False
    elif status == 429:
        if _is_quota_exhaustion(raw_response):
            category = ProviderFailureCategory.QUOTA_EXCEEDED
            retryable = False
        else:
            category = ProviderFailureCategory.RATE_LIMITED
            retryable = True
    elif status == 408:
        category = ProviderFailureCategory.TIMEOUT
        retryable = True
    elif status == 500:
        category = ProviderFailureCategory.PROVIDER_INTERNAL_ERROR
        retryable = True
    elif status in {502, 503, 504}:
        category = ProviderFailureCategory.SERVICE_UNAVAILABLE
        retryable = True
    else:
        category = ProviderFailureCategory.NON_RETRYABLE_PROVIDER_ERROR
        retryable = False
    retry_after = _retry_after_seconds(error)
    # Free-tier RPM windows often omit Retry-After; default a full minute so
    # bounded retries pause instead of burning the remaining quota immediately.
    if category is ProviderFailureCategory.RATE_LIMITED and retry_after is None:
        retry_after = 60.0
    return ProviderTransportError(
        category=category,
        code=category.value,
        retryable=retryable,
        status_code=status,
        retry_after_seconds=retry_after,
        raw_response=raw_response,
    )


def _is_quota_exhaustion(raw_response: str | None) -> bool:
    """Classify only explicit provider quota exhaustion as non-transient."""

    if not raw_response:
        return False
    text = raw_response.casefold()
    quota_markers = (
        "quota_exceeded",
        "quota exceeded",
        "exceeded your current quota",
        "perdayperproject",
        "per day per project",
    )
    return any(marker in text for marker in quota_markers)


def _read_http_error_body(error: HTTPError) -> str | None:
    try:
        body = error.read(2_000_001)
    except (AttributeError, OSError):
        return None
    if not body:
        return None
    return body.decode("utf-8", errors="replace")


__all__ = [
    "GEMINI_TEST_EXECUTION_BUDGET", "GeminiProviderError", "GeminiTextProvider",
]
