"""Generic local-only generation service over compiled slot contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from math import ceil
import json
from random import uniform
import re
from time import perf_counter, sleep
from typing import Any, Mapping, Protocol, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .models import ContentType, SlotContract
from .provider_contracts import (
    CompletionStatus,
    ProviderRequest,
    ProviderResponse,
)
from .provider_retry import (
    ProviderAttemptsExhausted,
    ProviderRetryPolicy,
    ProviderTransportError,
    RawProviderEnvelope,
)
from .provider_contracts import ProviderFailureCategory
from .runtime import PromptPreview, TemplateRuntime


class LocalTextProvider(Protocol):
    def generate_text(self, *, system_prompt: str, user_prompt: str) -> str: ...


@dataclass(frozen=True)
class LocalGenerationResponse:
    """Raw provider text plus Ollama's unmodified final timing counters."""

    raw_output: str
    metrics: Mapping[str, Any] = field(default_factory=dict)


class OutputEnvelope(str, Enum):
    PLAIN_TEXT = "PLAIN_TEXT"
    MINIMAL_VALUE_JSON = "MINIMAL_VALUE_JSON"


PROSE_TOKENS_PER_WORD = 1.8
CLOSING_TOKEN_RESERVE = 64
MINIMAL_VALUE_JSON_TOKEN_OVERHEAD = 24


def derive_output_token_budget(
    slot_contract: SlotContract,
    *,
    output_envelope: OutputEnvelope = OutputEnvelope.PLAIN_TEXT,
) -> int:
    """Cover maximum prose, optional envelope syntax, and a closing reserve."""

    if not isinstance(slot_contract, SlotContract):
        raise TypeError("slot_contract must be a compiled SlotContract")
    if not isinstance(output_envelope, OutputEnvelope):
        raise TypeError("output_envelope must be an OutputEnvelope")
    prose = ceil(slot_contract.length.max_words * PROSE_TOKENS_PER_WORD)
    envelope = (
        MINIMAL_VALUE_JSON_TOKEN_OVERHEAD
        if output_envelope is OutputEnvelope.MINIMAL_VALUE_JSON
        else 0
    )
    return max(128, prose + envelope + CLOSING_TOKEN_RESERVE)


def derive_block_visible_output_budget(
    slot_contracts: Sequence[SlotContract],
    *,
    max_output_tokens: int,
) -> int:
    """Visible max_tokens for one structured provider execution chunk.

    Callers must partition oversized logical blocks first so the estimated
    structured payload (destination prose + JSON envelope headroom) fits under
    both ``SAFE_PROVIDER_VISIBLE_OUTPUT_LIMIT`` and the certified plan ceiling.
    """

    from .provider_execution_chunking import estimate_structured_chunk_output_tokens

    slots = tuple(slot_contracts)
    if not slots:
        raise ValueError("block output budget requires at least one slot")
    if max_output_tokens <= 0:
        raise ValueError("max_output_tokens must be positive")
    content = sum(derive_output_token_budget(slot) + 32 for slot in slots)
    if content > max_output_tokens:
        raise ValueError("block exceeds certified runtime prompt/output budget")
    estimated = estimate_structured_chunk_output_tokens(slots)
    if estimated > max_output_tokens:
        raise ValueError("block exceeds certified runtime prompt/output budget")
    return estimated

@dataclass
class LocalOllamaTextProvider:
    model: str = "ministral-3:14b"
    base_url: str = "http://localhost:11434"
    timeout: int = 300
    temperature: float = 0.0
    seed: int | None = None
    retry_policy: ProviderRetryPolicy = field(default_factory=ProviderRetryPolicy)
    sleeper: Any = field(default=sleep, repr=False)
    jitter: Any = field(default=uniform, repr=False)
    attempt_observer: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        parsed = urlparse(self.base_url)
        if parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("compiled-template generation permits only a local Ollama endpoint")
        if self.seed is not None and self.seed < 0:
            raise ValueError("seed must be non-negative")

    def generate_text(self, *, system_prompt: str, user_prompt: str) -> str:
        response = self.generate_response(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            output_token_budget=None,
        )
        if not response.raw_output.strip():
            raise ValueError("local Ollama returned no narrative text")
        return response.raw_output.strip()

    @property
    def provider_id(self) -> str:
        return "ollama"

    @property
    def execution_policy_version(self) -> str:
        return "ollama_execution_policy_v1"

    def generation_fingerprint_settings(self) -> dict[str, Any]:
        return {
            "temperature": float(self.temperature),
            "seed": self.seed,
            "stream": False,
            "think": False,
        }

    @staticmethod
    def derive_provider_execution_budget(visible_output_budget: int) -> int:
        """Ollama receives the visible content budget without Gemini headroom."""

        if visible_output_budget <= 0:
            raise ValueError("visible_output_budget must be positive")
        return visible_output_budget

    def generate(self, provider_request: ProviderRequest) -> ProviderResponse:
        if not isinstance(provider_request, ProviderRequest):
            raise TypeError("provider_request must be a ProviderRequest")
        execution_budget = self.derive_provider_execution_budget(
            provider_request.visible_output_budget
        )
        options: dict[str, Any] = {
            "temperature": float(self.temperature),
            "num_predict": execution_budget,
        }
        if self.seed is not None:
            options["seed"] = int(self.seed)
        payload = {
            "model": self.model,
            "system": provider_request.system_prompt,
            "prompt": provider_request.user_prompt,
            "stream": False,
            "think": False,
            "options": options,
        }
        if getattr(provider_request, "response_schema", None) is not None:
            payload["format"] = provider_request.response_schema
        body = json.dumps(payload).encode("utf-8")
        request = Request(
            self.base_url.rstrip("/") + "/api/generate",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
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
        if not isinstance(envelope, dict):
            return self._malformed_response(
                attempts, duration, provider_request.visible_output_budget,
                execution_budget,
            )
        text = envelope.get("response")
        if not isinstance(text, str):
            return self._malformed_response(
                attempts, duration, provider_request.visible_output_budget,
                execution_budget,
            )
        raw_reason = envelope.get("done_reason")
        normalized = self._normalize_completion(raw_reason, text)
        metric_names = (
            "prompt_eval_count", "eval_count", "load_duration",
            "prompt_eval_duration", "eval_duration", "total_duration", "done_reason",
        )
        metrics = {name: envelope.get(name) for name in metric_names}
        metrics.update({
            "visible_output_budget": provider_request.visible_output_budget,
            "provider_execution_budget": execution_budget,
        })
        return ProviderResponse(
            text=text,
            completion_status=normalized,
            stop_reason=normalized,
            input_tokens=_nonnegative_int(envelope.get("prompt_eval_count")),
            visible_output_tokens=_nonnegative_int(envelope.get("eval_count")),
            provider_attempts=attempts,
            provider=self.provider_id,
            model=self.model,
            raw_finish_reason=raw_reason if isinstance(raw_reason, str) else None,
            request_duration_seconds=duration,
            metrics=metrics,
        )

    def generate_response(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        output_token_budget: int | None,
    ) -> LocalGenerationResponse:
        """Compatibility wrapper around the provider-neutral request contract."""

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
            raise RuntimeError("local Ollama provider request failed")
        if response.completion_status is CompletionStatus.MALFORMED_RESPONSE:
            raise ValueError("local Ollama returned a malformed response envelope")
        metrics = dict(response.metrics)
        metrics.update({
            "completion_status": response.completion_status.value,
            "provider_attempts": response.provider_attempts,
        })
        return LocalGenerationResponse(raw_output=response.text, metrics=metrics)

    def _request_json_once(self, request: Request, before_parse: Any = None) -> Any:
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
                if before_parse is not None:
                    before_parse(raw)
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = None
                return RawProviderEnvelope(
                    raw_text=raw,
                    parsed=parsed,
                    persisted_before_parse=before_parse is not None,
                )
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

    @staticmethod
    def _normalize_completion(raw_reason: Any, text: str) -> CompletionStatus:
        reason = str(raw_reason or "").casefold().strip()
        if reason in {"length", "max_tokens", "token_limit", "num_predict"}:
            return CompletionStatus.TRUNCATED_OUTPUT
        if reason in {"context_length", "context_limit"}:
            return CompletionStatus.CONTEXT_LIMIT
        if not text.strip():
            return CompletionStatus.EMPTY_OUTPUT
        if reason in {"", "stop"}:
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
        retry_after_seconds=_retry_after_seconds(error),
        raw_response=_read_http_error_body(error),
    )


def _read_http_error_body(error: HTTPError) -> str | None:
    try:
        body = error.read(2_000_001)
    except (AttributeError, OSError):
        return None
    if not body:
        return None
    return body.decode("utf-8", errors="replace")


class GenerationValidationError(ValueError):
    pass


class TemplateGenerationService:
    def __init__(self, runtime: TemplateRuntime, provider: LocalTextProvider | None = None):
        self.runtime = runtime
        self.provider = provider

    def generate_slot(
        self, template_id: str, version: str, slot_id: str, facts: Mapping[str, Any]
    ) -> dict[str, Any]:
        package = self.runtime.load_package(template_id, version)
        slot = package.slot(slot_id)
        preview = self.runtime.preview_prompt(template_id, version, slot_id, facts)
        if preview.status != "READY":
            return {
                "status": "MISSING_REQUIRED_FACTS", "template_id": template_id,
                "template_version": version, "slot_id": slot_id,
                "missing": list(preview.missing_facts),
            }
        binding = package.binding(slot.binding_id)
        if binding.value_owner in {"USER_FACT", "APPLICATION_OWNED"}:
            if len(preview.selected_facts) != 1:
                raise GenerationValidationError(
                    "non-LLM slots require one exact selected fact"
                )
            raw = next(iter(preview.selected_facts.values()))
            value = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
            origin = binding.value_owner
        else:
            if self.provider is None:
                raise RuntimeError("a local text provider is required for LLM_WORDING slots")
            value = self.provider.generate_text(
                system_prompt=preview.system_prompt or "",
                user_prompt=preview.user_prompt or "",
            )
            origin = "LOCAL_LLM"
        value = self._validate(
            slot, preview, value, value_owner=binding.value_owner
        )
        return {
            "status": "VALIDATED", "template_id": template_id,
            "template_version": version, "slot_id": slot_id,
            "value": value, "origin": origin,
        }

    @staticmethod
    def _validate(
        slot,
        preview: PromptPreview,
        value: str,
        *,
        value_owner: str | None = None,
    ) -> str:
        from .quantitative_provenance import QuantitativeClaimProvenanceEngine

        normalized = value.strip().replace("\r\n", "\n")
        if not normalized:
            raise GenerationValidationError("generated value is empty")
        if normalized.startswith(("#", "- ", "* ", "```", "{")):
            raise GenerationValidationError("generated value contains forbidden presentation syntax")
        # Trusted direct facts are schema/provenance-owned. Quantity/grounding
        # engines apply only to LLM narrative wording — not to USER_FACT or
        # APPLICATION_OWNED values that already are the destination evidence.
        if value_owner in {"USER_FACT", "APPLICATION_OWNED"}:
            return normalized
        words = len(normalized.split())
        if slot.content_type is ContentType.NARRATIVE:
            paragraphs = len(tuple(part for part in normalized.split("\n\n") if part.strip()))
            if not slot.length.min_words <= words <= slot.length.max_words:
                raise GenerationValidationError("generated value violates slot word contract")
            if not slot.paragraphs.min <= paragraphs <= slot.paragraphs.max:
                raise GenerationValidationError("generated value violates slot paragraph contract")
        selected_text = json.dumps(preview.selected_facts, ensure_ascii=False)
        if slot.content_type is ContentType.NARRATIVE or value_owner == "LLM_WORDING":
            quantitative = QuantitativeClaimProvenanceEngine().validate(
                narrative=normalized,
                selected_facts=preview.selected_facts,
                slot=slot,
            )
            if not quantitative.passed:
                raise GenerationValidationError("generated value introduced an unsupported quantity")
            if re.search(r"\b(?:certified|compliant|qualified)\b", normalized, re.IGNORECASE) and not re.search(
                r"\b(?:certified|compliant|qualified)\b", selected_text, re.IGNORECASE
            ):
                raise GenerationValidationError("generated value introduced an unsupported assurance claim")
        return normalized


def __getattr__(name: str):
    # Backward-compatible re-exports of centralized JSON headroom constants.
    if name in {
        "BLOCK_JSON_FIXED_OVERHEAD_TOKENS",
        "BLOCK_JSON_PER_DESTINATION_OVERHEAD_TOKENS",
    }:
        from . import provider_execution_chunking as _chunking

        return getattr(_chunking, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "BLOCK_JSON_FIXED_OVERHEAD_TOKENS",
    "BLOCK_JSON_PER_DESTINATION_OVERHEAD_TOKENS",
    "CLOSING_TOKEN_RESERVE",
    "GenerationValidationError",
    "LocalGenerationResponse",
    "LocalOllamaTextProvider",
    "LocalTextProvider",
    "MINIMAL_VALUE_JSON_TOKEN_OVERHEAD",
    "OutputEnvelope",
    "PROSE_TOKENS_PER_WORD",
    "TemplateGenerationService",
    "derive_block_visible_output_budget",
    "derive_output_token_budget",
]
