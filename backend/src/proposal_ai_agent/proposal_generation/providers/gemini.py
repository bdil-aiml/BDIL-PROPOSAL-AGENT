"""Gemini adapter for schema-constrained fixed-template slot generation."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from math import ceil
from time import perf_counter
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from proposal_ai_agent.fixed_templates.contracts import template_identity_value
from proposal_ai_agent.fixed_templates.generation_contracts import (
    NarrativeSlotValueResponse,
    SlotPromptPackage,
    SlotValueResponse,
)

from ..prompt_composer import SectionPromptPackage
from ..transport_contract import ProposalResponse
from .provider import ProposalGenerationError, ProposalProviderUnavailableError


_FLASH_PREFERENCES = (
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.1-flash",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
)


@dataclass
class ProposalGeminiAdapter:
    """Use an account-available Gemini Flash model through the REST API."""

    model: str | None = None
    api_key: str | None = None
    base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    timeout: int = 120
    temperature: float = 0.0
    _selected_model: str | None = field(default=None, init=False, repr=False)
    _provider_metadata: Mapping[str, Any] | None = field(default=None, init=False, repr=False)
    generation_metrics: list[dict[str, Any]] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        self.api_key = self.api_key or os.getenv("GEMINI_API_KEY")
        if not self.api_key:
            raise ProposalProviderUnavailableError("GEMINI_API_KEY is not available to this process")
        self.base_url = self.base_url.rstrip("/")
        if not self.base_url.startswith("https://"):
            raise ValueError("Gemini base_url must use HTTPS")
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")
        if self.model:
            self.model = self.model.removeprefix("models/")

    @property
    def provider_name(self) -> str:
        return "gemini"

    @property
    def model_name(self) -> str:
        return self._selected_model or self.model or "AUTO_FLASH"

    @property
    def provider_metadata(self) -> Mapping[str, Any]:
        return dict(self._provider_metadata or {})

    def generate(self, prompt: SectionPromptPackage) -> ProposalResponse:
        raise ProposalGenerationError(
            "Gemini whole-proposal generation is disabled; use certified slot generation"
        )

    def list_generate_content_models(self) -> tuple[str, ...]:
        """Return models actually exposed to this API key for generateContent."""

        request = Request(
            f"{self.base_url}/models?{urlencode({'pageSize': 1000})}",
            headers=self._headers(),
            method="GET",
        )
        envelope = self._request_json(request)
        models = []
        for item in envelope.get("models", ()):
            if not isinstance(item, dict):
                continue
            methods = item.get("supportedGenerationMethods", ())
            name = item.get("baseModelId") or item.get("name")
            if isinstance(name, str) and "generateContent" in methods:
                models.append(name.removeprefix("models/"))
        return tuple(dict.fromkeys(models))

    def select_model(self) -> str:
        if self._selected_model is not None:
            return self._selected_model
        available = self.list_generate_content_models()
        if self.model:
            if self.model not in available:
                raise ProposalProviderUnavailableError(
                    f"configured Gemini model is unavailable to this account: {self.model}"
                )
            selected = self.model
        else:
            flash = [
                name for name in available
                if "gemini" in name.casefold()
                and "flash" in name.casefold()
                and not any(marker in name.casefold() for marker in (
                    "image", "live", "tts", "audio"
                ))
            ]
            selected = next((name for name in _FLASH_PREFERENCES if name in flash), None)
            if selected is None:
                stable = [name for name in flash if "preview" not in name.casefold()]
                selected = (stable or flash or [None])[0]
            if selected is None:
                raise ProposalProviderUnavailableError(
                    "no account-available Gemini Flash model supports generateContent"
                )
        self._selected_model = selected
        return selected

    def generate_slot(self, prompt: SlotPromptPackage) -> dict[str, Any]:
        if not isinstance(prompt, SlotPromptPackage):
            raise TypeError("prompt must be a SlotPromptPackage")
        if prompt.expected_output_model not in {
            SlotValueResponse, NarrativeSlotValueResponse
        }:
            raise TypeError("unsupported fixed-template response contract")

        model = self.select_model()
        schema = {
            "type": "object",
            "properties": {
                "value": {
                    "type": "string",
                    "description": (
                        "Plain-text value for the single certified template slot. "
                        "Narrative paragraphs use exactly two newline characters."
                    ),
                }
            },
            "required": ["value"],
            "additionalProperties": False,
        }
        payload = {
            "systemInstruction": {"parts": [{"text": prompt.system_prompt}]},
            "contents": [{
                "role": "user",
                "parts": [{"text": prompt.user_prompt}],
            }],
            "generationConfig": {
                "temperature": float(self.temperature),
                "maxOutputTokens": self._slot_max_output_tokens(prompt),
                "responseMimeType": "application/json",
                "responseJsonSchema": schema,
                "thinkingConfig": self._thinking_config(model),
            },
        }
        request = Request(
            f"{self.base_url}/models/{model}:generateContent",
            data=json.dumps(payload).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        started = perf_counter()
        envelope = self._request_json(request)
        duration = perf_counter() - started
        try:
            candidate = envelope["candidates"][0]
            parts = candidate["content"]["parts"]
            response_text = "".join(
                part.get("text", "") for part in parts if isinstance(part, dict)
            )
            structured = json.loads(response_text)
        except (KeyError, IndexError, TypeError, ValueError) as error:
            try:
                if envelope["candidates"][0].get("finishReason") == "MAX_TOKENS":
                    raise ProposalGenerationError("PROVIDER_OUTPUT_TRUNCATED") from error
            except (KeyError, IndexError, TypeError):
                pass
            raise ProposalGenerationError("PROVIDER_SCHEMA_VIOLATION") from error
        if not isinstance(structured, dict) or not isinstance(structured.get("value"), str):
            raise ProposalGenerationError("PROVIDER_SCHEMA_VIOLATION")

        if prompt.expected_output_model is NarrativeSlotValueResponse:
            structured["value"] = self._paragraphize_narrative(
                structured["value"], prompt.target_paragraphs
            )
        identity = {
            "request_id": str(prompt.request_id),
            "template_id": template_identity_value(prompt.template_id),
            "template_version": prompt.template_version,
            "template_hash": prompt.template_hash,
            "slot_id": prompt.slot_id,
        }
        structured.update(identity)
        try:
            validated = prompt.expected_output_model.model_validate(structured)
        except ValueError as error:
            raise ProposalGenerationError("PROVIDER_SCHEMA_VIOLATION") from error

        value = validated.value
        usage = envelope.get("usageMetadata", {})
        metric = {
            "slot_id": prompt.slot_id,
            "provider": self.provider_name,
            "model": model,
            "request_duration_seconds": round(duration, 3),
            "prompt_token_count": usage.get("promptTokenCount"),
            "candidate_token_count": usage.get("candidatesTokenCount"),
            "total_token_count": usage.get("totalTokenCount"),
            "finish_reason": candidate.get("finishReason"),
            "word_count": len(value.split()),
            "paragraph_count": len(value.split("\n\n")),
        }
        self.generation_metrics.append(metric)
        self._provider_metadata = metric
        return validated.model_dump(mode="json")

    def _request_json(self, request: Request) -> dict[str, Any]:
        try:
            with urlopen(request, timeout=self.timeout) as response:
                if response.getcode() != 200:
                    raise ProposalProviderUnavailableError("Gemini API request failed")
                body = response.read(2_000_001)
        except TimeoutError as error:
            raise ProposalProviderUnavailableError("Gemini API request timed out") from error
        except HTTPError as error:
            raise ProposalProviderUnavailableError(
                f"Gemini API returned HTTP {error.code}"
            ) from error
        except (URLError, OSError) as error:
            raise ProposalProviderUnavailableError("Gemini API request failed") from error
        if len(body) > 2_000_000:
            raise ProposalGenerationError("PROVIDER_RESPONSE_TOO_LARGE")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeError) as error:
            raise ProposalGenerationError("Gemini API returned invalid JSON") from error
        if not isinstance(payload, dict):
            raise ProposalGenerationError("Gemini API returned an invalid envelope")
        return payload

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key or "",
        }

    @staticmethod
    def _slot_max_output_tokens(prompt: SlotPromptPackage) -> int:
        maximum_words = prompt.acceptable_word_count_max or 160
        return max(512, min(2048, ceil(maximum_words * 2.2) + 384))

    @staticmethod
    def _thinking_config(model: str) -> dict[str, Any]:
        """Use the lowest supported reasoning setting for deterministic slot prose."""

        if re.match(r"^gemini-3(?:\.|-)", model):
            return {"thinkingLevel": "minimal"}
        if model.startswith("gemini-2.5-"):
            return {"thinkingBudget": 0}
        return {"thinkingBudget": 0}

    @staticmethod
    def _paragraphize_narrative(value: str, target_paragraphs: int) -> str:
        existing = [part.strip() for part in value.replace("\r", "").split("\n\n") if part.strip()]
        if len(existing) == target_paragraphs:
            return "\n\n".join(existing)
        flattened = " ".join(value.split())
        sentences = [
            item.strip() for item in re.split(r"(?<=[.!?])\s+", flattened)
            if item.strip()
        ]
        units = sentences if len(sentences) >= target_paragraphs else flattened.split()
        if len(units) < target_paragraphs:
            return flattened
        base, remainder = divmod(len(units), target_paragraphs)
        paragraphs = []
        cursor = 0
        for index in range(target_paragraphs):
            size = base + (1 if index < remainder else 0)
            paragraphs.append(" ".join(units[cursor:cursor + size]))
            cursor += size
        return "\n\n".join(paragraphs)


__all__ = ["ProposalGeminiAdapter"]
