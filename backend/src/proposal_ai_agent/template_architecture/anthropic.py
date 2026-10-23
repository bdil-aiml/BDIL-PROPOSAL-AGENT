"""Anthropic Messages adapter (provider-neutral ProviderRequest/Response).

Paid ``POST /v1/messages`` generation is gated behind explicit authorization.
``count_tokens`` (``POST /v1/messages/count_tokens``) is always available when
an API key is present — it is free of inference charges.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import re
from random import uniform
from time import perf_counter, sleep
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .generation import LocalGenerationResponse
from .models import ContentType
from .provider_contracts import (
    CompletionStatus,
    ProviderFailureCategory,
    ProviderRequest,
    ProviderResponse,
    StructuredProviderRequest,
)
from .provider_retry import (
    ProviderAttemptsExhausted,
    ProviderRetryPolicy,
    ProviderTransportError,
    RawProviderEnvelope,
)
from .anthropic_prompt_cache import apply_prompt_cache_to_messages_body
from .request_governor import RequestRateGovernor


ANTHROPIC_API_VERSION = "2023-06-01"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5"

class AnthropicProviderError(RuntimeError):
    """Safe compatibility error whose message never contains keys or prompts."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass
class AnthropicTextProvider:
    """Send rendered prompts through Anthropic's Messages API.

    Generation requires ``ANTHROPIC_GENERATION_AUTHORIZED=1`` (or
    ``generation_authorized=True``) so accidental spend is blocked by default.
    Token counting does not require that flag.
    """

    model: str = DEFAULT_ANTHROPIC_MODEL
    api_key: str | None = field(default=None, repr=False)
    workspace_id: str | None = field(default=None, repr=False)
    base_url: str = "https://api.anthropic.com"
    timeout: int = 180
    generation_authorized: bool = False
    retry_policy: ProviderRetryPolicy = field(default_factory=ProviderRetryPolicy)
    rate_governor: RequestRateGovernor = field(default_factory=RequestRateGovernor)
    prompt_cache_enabled: bool = False
    sleeper: Any = field(default=sleep, repr=False)
    jitter: Any = field(default=uniform, repr=False)
    attempt_observer: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.api_key = self.api_key or os.getenv("ANTHROPIC_API_KEY")
        if not self.api_key:
            raise AnthropicProviderError(
                "ANTHROPIC_AUTHENTICATION_ERROR",
                "ANTHROPIC_API_KEY is not available",
            )
        # Optional org multi-workspace routing. Never hardcode a workspace id.
        # Empty / whitespace means omit anthropic-workspace-id (workspace-scoped keys).
        if self.workspace_id is None:
            raw_ws = os.getenv("ANTHROPIC_WORKSPACE_ID")
            self.workspace_id = (raw_ws or "").strip() or None
        else:
            self.workspace_id = str(self.workspace_id).strip() or None
        self.model = self.model.strip()
        if not self.model:
            raise ValueError("Anthropic model must be non-empty")
        self.base_url = self.base_url.rstrip("/")
        if not self.base_url.startswith("https://"):
            raise ValueError("Anthropic base_url must use HTTPS")
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")
        if not self.generation_authorized:
            flag = (os.getenv("ANTHROPIC_GENERATION_AUTHORIZED") or "").strip().lower()
            self.generation_authorized = flag in {"1", "true", "yes", "on"}
        if not self.prompt_cache_enabled:
            cache_flag = (os.getenv("APPLICATION_ENABLE_PROMPT_CACHE") or "").strip().lower()
            self.prompt_cache_enabled = cache_flag in {"1", "true", "yes", "on"}

    @property
    def provider_id(self) -> str:
        return "anthropic"

    @property
    def execution_policy_version(self) -> str:
        return "anthropic_execution_policy_v1"

    def generation_fingerprint_settings(self) -> dict[str, Any]:
        return {
            "sampling_policy": "model_default",
            "response_mime_type": "text/plain_or_json_schema",
            "output_budget_policy": "visible_output_budget_as_max_tokens",
            "generation_gate": "ANTHROPIC_GENERATION_AUTHORIZED",
        }

    @staticmethod
    def derive_provider_execution_budget(visible_output_budget: int) -> int:
        if visible_output_budget <= 0:
            raise ValueError("visible_output_budget must be positive")
        return visible_output_budget

    def build_messages_body(self, provider_request: ProviderRequest) -> dict[str, Any]:
        """Exact Messages body used for generate and count_tokens (minus max_tokens)."""

        if not isinstance(provider_request, ProviderRequest):
            raise TypeError("provider_request must be a ProviderRequest")
        body: dict[str, Any] = {
            "model": self.model,
            "system": provider_request.system_prompt,
            "messages": [
                {"role": "user", "content": provider_request.user_prompt},
            ],
        }
        schema = getattr(provider_request, "response_schema", None)
        if schema is not None:
            body["output_config"] = {
                "format": {
                    "type": "json_schema",
                    # Anthropic structured outputs require additionalProperties:false
                    # on every object node; shared BLOCK_RESPONSE_SCHEMA stays unchanged.
                    "schema": _anthropic_compatible_json_schema(schema),
                }
            }
        return apply_prompt_cache_to_messages_body(
            body,
            cache_enabled=bool(self.prompt_cache_enabled),
        )

    def count_tokens(self, provider_request: ProviderRequest) -> dict[str, Any]:
        """Call ``POST /v1/messages/count_tokens`` (no inference)."""

        body = self.build_messages_body(provider_request)
        request = Request(
            f"{self.base_url}/v1/messages/count_tokens",
            data=json.dumps(body).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        envelope = self._request_json_once(request)
        parsed = envelope.parsed if isinstance(envelope, RawProviderEnvelope) else envelope
        if not isinstance(parsed, dict) or not isinstance(parsed.get("input_tokens"), int):
            raise AnthropicProviderError(
                "ANTHROPIC_TOKEN_COUNT_FAILED",
                "count_tokens response missing input_tokens",
            )
        return {
            "input_tokens": parsed["input_tokens"],
            "model": self.model,
            "provider": self.provider_id,
            "raw": parsed,
        }

    def generate(self, provider_request: ProviderRequest) -> ProviderResponse:
        if not self.generation_authorized:
            raise AnthropicProviderError(
                "ANTHROPIC_GENERATION_NOT_AUTHORIZED",
                "Paid Messages generation is blocked until ANTHROPIC_GENERATION_AUTHORIZED=1",
            )
        if not isinstance(provider_request, ProviderRequest):
            raise TypeError("provider_request must be a ProviderRequest")
        execution_budget = self.derive_provider_execution_budget(
            provider_request.visible_output_budget
        )
        body = self.build_messages_body(provider_request)
        body["max_tokens"] = execution_budget
        request = Request(
            f"{self.base_url}/v1/messages",
            data=json.dumps(body).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        self.rate_governor.wait_before_logical_call(self.sleeper)
        started = perf_counter()
        observe = (
            (
                lambda item: self.attempt_observer(
                    {**dict(item), "provider_request_payload": body}
                )
            )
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
                    (
                        lambda raw: observe(
                            {
                                "attempt_number": attempt_number,
                                "transport_outcome": "RESPONSE_RECEIVED",
                                "raw_provider_response": raw,
                                "provider_request_payload": body,
                            }
                        )
                    )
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

    def generate_text(self, *, system_prompt: str, user_prompt: str) -> str:
        response = self.generate_response(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            output_token_budget=None,
        )
        if not response.raw_output.strip():
            raise AnthropicProviderError(
                "MALFORMED_PROVIDER_RESPONSE", "Anthropic returned no text"
            )
        return response.raw_output.strip()

    def generate_response(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        output_token_budget: int | None,
    ) -> LocalGenerationResponse:
        response = self.generate(
            ProviderRequest(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                visible_output_budget=output_token_budget or 256,
                content_type=ContentType.NARRATIVE,
                template_id="diagnostic",
                template_version="1.0.0",
                slot_id="diagnostic",
            )
        )
        if response.completion_status is CompletionStatus.PROVIDER_FAILURE:
            assert response.provider_failure is not None
            legacy_code = {
                ProviderFailureCategory.AUTH_ERROR: "ANTHROPIC_AUTHENTICATION_ERROR",
                ProviderFailureCategory.RATE_LIMITED: "ANTHROPIC_RATE_LIMITED",
                ProviderFailureCategory.TIMEOUT: "ANTHROPIC_PROVIDER_TIMEOUT",
            }.get(
                response.provider_failure.category,
                "ANTHROPIC_PROVIDER_ERROR",
            )
            status = response.provider_failure.status_code
            suffix = f" HTTP {status}" if status is not None else ""
            detail = response.provider_failure.error_type or response.provider_failure.error_message
            if detail:
                suffix = f"{suffix}: {detail}" if suffix else f": {detail}"
            raise AnthropicProviderError(legacy_code, f"Anthropic API request failed{suffix}")
        if response.completion_status is CompletionStatus.MALFORMED_RESPONSE:
            raise AnthropicProviderError(
                "MALFORMED_PROVIDER_RESPONSE",
                "Anthropic response contained no valid text content",
            )
        metrics = dict(response.metrics)
        metrics.update(
            {
                "completion_status": response.completion_status.value,
                "provider_attempts": response.provider_attempts,
            }
        )
        return LocalGenerationResponse(raw_output=response.text, metrics=metrics)

    def _headers(self) -> dict[str, str]:
        """Common headers for Messages and count_tokens requests.

        When ``ANTHROPIC_WORKSPACE_ID`` (or constructor ``workspace_id``) is set,
        emit ``anthropic-workspace-id`` so org-scoped API keys can target one
        workspace. Workspace-scoped keys leave the env unset and omit the header.
        Never log these headers from call sites — they include ``x-api-key``.
        """

        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key or "",
            "anthropic-version": ANTHROPIC_API_VERSION,
        }
        if self.workspace_id:
            headers["anthropic-workspace-id"] = self.workspace_id
        return headers

    def _request_json_once(self, request: Request, before_parse: Any = None) -> Any:
        paid = request.full_url.rstrip('/').endswith('/v1/messages')
        admission = None
        request_id = None
        if paid:
            from proposal_ai_agent.application.live_testing_budget import admit_provider_request
            admission = admit_provider_request(json.loads(request.data), self.api_key or '')
        try:
            with urlopen(request, timeout=self.timeout) as response:
                body = response.read(2_000_001)
                headers = getattr(response, 'headers', {})
                request_id = headers.get('request-id') if headers else None
        except HTTPError as error:
            if admission is not None:
                admission.reject(error.headers.get('request-id') if error.headers else None)
            raise _transport_error_from_http(error) from error
        except TimeoutError as error:
            raise ProviderTransportError(
                category=ProviderFailureCategory.TIMEOUT,
                code=ProviderFailureCategory.TIMEOUT.value,
                retryable=not paid,
            ) from error
        except (URLError, OSError) as error:
            raise ProviderTransportError(
                category=ProviderFailureCategory.SERVICE_UNAVAILABLE,
                code=ProviderFailureCategory.SERVICE_UNAVAILABLE.value,
                retryable=not paid,
            ) from error
        oversized = len(body) > 2_000_000
        raw = body.decode("utf-8", errors="replace")
        if before_parse is not None:
            before_parse(raw)
        try:
            parsed = None if oversized else json.loads(raw)
        except ValueError:
            parsed = None
        if admission is not None:
            message_id = parsed.get('id') if isinstance(parsed, dict) else None
            admission.finish(parsed, request_id or message_id)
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
        stop_reason = envelope.get("stop_reason")
        content = envelope.get("content")
        if not isinstance(content, list):
            return self._malformed_response(
                attempts, duration, visible_budget, execution_budget
            )
        texts: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                return self._malformed_response(
                    attempts, duration, visible_budget, execution_budget
                )
            if block.get("type") != "text":
                continue
            value = block.get("text", "")
            if not isinstance(value, str):
                return self._malformed_response(
                    attempts, duration, visible_budget, execution_budget
                )
            texts.append(value)
        text = "".join(texts)
        normalized = self._normalize_completion(stop_reason, text)
        usage = envelope.get("usage", {})
        usage = usage if isinstance(usage, dict) else {}
        cache_creation = usage.get("cache_creation")
        cache_5m = None
        cache_1h = None
        if isinstance(cache_creation, dict):
            cache_5m = cache_creation.get("ephemeral_5m_input_tokens")
            cache_1h = cache_creation.get("ephemeral_1h_input_tokens")
            # Preserve nested object for accounting without secrets.
            metrics_cache_creation = {
                "ephemeral_5m_input_tokens": cache_5m,
                "ephemeral_1h_input_tokens": cache_1h,
            }
        else:
            metrics_cache_creation = None
        # Prefer Anthropic message id when present. Do not mint a local UUID:
        # that would invent an exactly-once identity that does not survive
        # process restart. Missing ids fall back to v1 job:slot:ordinal only.
        response_id = envelope.get("id")
        has_anthropic_id = isinstance(response_id, str) and bool(response_id.strip())
        # Non-streaming Messages responses carry final usage; streaming callers
        # must set usage_finalized=False until message_stop.
        usage_finalized = bool(usage) and stop_reason is not None
        metrics = {
            "provider": self.provider_id,
            "model": self.model,
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
            "cache_creation_5m_input_tokens": cache_5m,
            "cache_creation_1h_input_tokens": cache_1h,
            "cache_creation": metrics_cache_creation,
            "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
            "stop_reason": stop_reason if isinstance(stop_reason, str) else None,
            "usage_finalized": usage_finalized,
            "request_duration_seconds": duration,
            "visible_output_budget": visible_budget,
            "provider_execution_budget": execution_budget,
        }
        if has_anthropic_id:
            metrics["provider_request_id"] = response_id.strip()
        return ProviderResponse(
            text=text,
            completion_status=normalized,
            stop_reason=normalized,
            input_tokens=_nonnegative_int(usage.get("input_tokens")),
            visible_output_tokens=_nonnegative_int(usage.get("output_tokens")),
            reasoning_or_thinking_tokens=None,
            provider_attempts=attempts,
            provider=self.provider_id,
            model=self.model,
            raw_finish_reason=(stop_reason if isinstance(stop_reason, str) else None),
            request_duration_seconds=duration,
            metrics=metrics,
        )

    @staticmethod
    def _normalize_completion(stop_reason: Any, text: str) -> CompletionStatus:
        reason = str(stop_reason or "").strip().lower()
        if reason == "max_tokens":
            return CompletionStatus.TRUNCATED_OUTPUT
        if reason in {"refusal"}:
            return CompletionStatus.PROVIDER_REFUSAL
        if not text.strip():
            return CompletionStatus.EMPTY_OUTPUT
        if reason in {"", "end_turn", "stop_sequence", "tool_use"}:
            return CompletionStatus.COMPLETE
        return CompletionStatus.PROVIDER_REFUSAL

    def _malformed_response(
        self,
        attempts: int,
        duration: float,
        visible_budget: int,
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


def _sanitize_provider_diagnostic_text(value: Any, *, limit: int = 2000) -> str | None:
    """Keep human-readable provider error text; never persist secrets."""

    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    # Redact Anthropic-looking secrets if they ever appear in error bodies.
    text = re.sub(r"sk-ant-[A-Za-z0-9_-]+", "[REDACTED_API_KEY]", text)
    lowered = text.casefold()
    if "x-api-key" in lowered or "authorization:" in lowered:
        text = "[REDACTED_PROVIDER_SECRET_FRAGMENT]"
    return text[:limit]


def _request_id_from_http(error: HTTPError, payload: dict[str, Any] | None) -> str | None:
    headers = error.headers
    if headers is not None:
        for key in ("request-id", "x-request-id"):
            raw = headers.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()[:256]
    if isinstance(payload, dict):
        for key in ("request_id", "requestId"):
            raw = payload.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()[:256]
    return None


def _parse_anthropic_error_diagnostics(
    error: HTTPError,
    raw_response: str | None,
) -> dict[str, Any]:
    """Extract safe Anthropic error diagnostics from HTTPError + body."""

    payload: dict[str, Any] | None = None
    if raw_response:
        try:
            parsed = json.loads(raw_response)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            payload = parsed
    error_obj = payload.get("error") if isinstance(payload, dict) else None
    error_obj = error_obj if isinstance(error_obj, dict) else {}
    error_type = error_obj.get("type") or (payload or {}).get("type")
    error_message = error_obj.get("message") or (payload or {}).get("message")
    if not isinstance(error_message, str):
        error_message = None
    if error_message is None and raw_response and not payload:
        error_message = raw_response[:500]
    return {
        "error_class": type(error).__name__,
        "error_type": _sanitize_provider_diagnostic_text(error_type, limit=128),
        "error_message": _sanitize_provider_diagnostic_text(error_message),
        "request_id": _request_id_from_http(error, payload),
        "retry_after_seconds": _retry_after_seconds(error),
    }


def _anthropic_compatible_json_schema(schema: Any) -> Any:
    """Return a deep copy of ``schema`` that satisfies Anthropic json_schema rules.

    Anthropic requires every ``\"type\": \"object\"`` node to set
    ``additionalProperties`` explicitly (typically ``false``). Shared response
    schemas used across providers may omit that field; normalize only at the
    Anthropic wire boundary so Gemini/other providers keep their own shapes.
    """

    if isinstance(schema, dict):
        out = {key: _anthropic_compatible_json_schema(value) for key, value in schema.items()}
        if out.get("type") == "object" and "additionalProperties" not in out:
            out["additionalProperties"] = False
        return out
    if isinstance(schema, list):
        return [_anthropic_compatible_json_schema(item) for item in schema]
    return schema


def _transport_error_from_http(error: HTTPError) -> ProviderTransportError:
    status = error.code
    raw_response = _read_http_error_body(error)
    diagnostics = _parse_anthropic_error_diagnostics(error, raw_response)
    if status in {401, 403}:
        category = ProviderFailureCategory.AUTH_ERROR
        retryable = False
    elif status == 429:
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
    return ProviderTransportError(
        category=category,
        code=category.value,
        retryable=retryable,
        status_code=status,
        retry_after_seconds=diagnostics["retry_after_seconds"],
        raw_response=raw_response,
        error_class=diagnostics["error_class"],
        error_type=diagnostics["error_type"],
        error_message=diagnostics["error_message"],
        request_id=diagnostics["request_id"],
    )


def _read_http_error_body(error: HTTPError) -> str | None:
    try:
        body = error.read(2_000_001)
    except (AttributeError, OSError):
        return None
    if not body:
        return None
    return body.decode("utf-8", errors="replace")


__all__ = [
    "ANTHROPIC_API_VERSION",
    "DEFAULT_ANTHROPIC_MODEL",
    "AnthropicProviderError",
    "AnthropicTextProvider",
]
