"""Real Ollama structured-output adapters for the fixed-template boundary."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic import ValidationError

from .generation_contracts import (
    NarrativeSlotValueResponse,
    ProviderPayload,
    SlotPromptPackage,
    SlotValueResponse,
)
from .input_understanding import (
    InputUnderstandingPrompt,
    InputUnderstandingResponse,
)
from .contracts import template_identity_value


class FixedTemplateProviderError(RuntimeError):
    pass


class FixedTemplateProviderUnavailableError(FixedTemplateProviderError):
    pass


class FixedTemplateModelUnavailableError(FixedTemplateProviderUnavailableError):
    pass


class FixedTemplateProviderResponseError(FixedTemplateProviderError):
    pass


def _configured_model() -> str:
    for name in (
        "BDIL_FIXED_TEMPLATE_OLLAMA_MODEL",
        "BDIL_PROPOSAL_OLLAMA_MODEL",
        "BDIL_OLLAMA_MODEL",
    ):
        value = os.getenv(name)
        if value and value.strip():
            return value.strip()
    raise ValueError(
        "configure BDIL_FIXED_TEMPLATE_OLLAMA_MODEL or pass model explicitly"
    )


@dataclass
class _OllamaStructuredTransport:
    base_url: str = field(
        default_factory=lambda: os.getenv(
            "BDIL_FIXED_TEMPLATE_OLLAMA_BASE_URL", "http://localhost:11434/api"
        )
    )
    model: str | None = None
    timeout: int = field(
        default_factory=lambda: int(os.getenv("BDIL_FIXED_TEMPLATE_OLLAMA_TIMEOUT", "300"))
    )
    temperature: float = 0.0
    num_predict: int = field(
        default_factory=lambda: int(os.getenv("BDIL_FIXED_TEMPLATE_NUM_PREDICT", "1200"))
    )

    def __post_init__(self) -> None:
        if not isinstance(self.base_url, str) or not self.base_url.strip():
            raise ValueError("base_url must be a non-empty string")
        self.model = self.model.strip() if isinstance(self.model, str) else _configured_model()
        if not self.model:
            raise ValueError("model must be a non-empty string")
        if self.timeout <= 0 or self.num_predict <= 0:
            raise ValueError("timeout and num_predict must be positive")
        if self.temperature < 0:
            raise ValueError("temperature cannot be negative")
        normalized = self.base_url.rstrip("/")
        self.base_url = normalized if normalized.endswith("/api") else f"{normalized}/api"

    def request(self, *, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "system": system,
            "prompt": prompt,
            "format": schema,
            "stream": False,
            "options": {
                "temperature": float(self.temperature),
                "num_predict": int(self.num_predict),
            },
        }
        request = Request(
            f"{self.base_url}/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                status = response.getcode()
                body = response.read().decode("utf-8")
        except HTTPError as error:
            detail = self._http_error_detail(error)
            if error.code == 404 or "model" in detail.casefold() and "not found" in detail.casefold():
                raise FixedTemplateModelUnavailableError(
                    f"configured Ollama model is unavailable: {self.model}"
                ) from error
            raise FixedTemplateProviderUnavailableError(
                f"Ollama returned HTTP {error.code}: {detail}"
            ) from error
        except (URLError, TimeoutError) as error:
            raise FixedTemplateProviderUnavailableError("Ollama connection or timeout failed") from error
        except OSError as error:
            raise FixedTemplateProviderUnavailableError("Ollama request failed") from error
        if status != 200:
            raise FixedTemplateProviderUnavailableError(f"Ollama returned HTTP {status}")
        try:
            envelope = json.loads(body)
        except ValueError as error:
            raise FixedTemplateProviderResponseError("Ollama returned invalid envelope JSON") from error
        if isinstance(envelope, dict) and isinstance(envelope.get("error"), str):
            if "model" in envelope["error"].casefold():
                raise FixedTemplateModelUnavailableError(envelope["error"])
            raise FixedTemplateProviderUnavailableError(envelope["error"])
        if not isinstance(envelope, dict) or not isinstance(envelope.get("response"), str):
            raise FixedTemplateProviderResponseError(
                "Ollama response is missing its structured response string"
            )
        try:
            structured = json.loads(envelope["response"])
        except ValueError as error:
            raise FixedTemplateProviderResponseError(
                "Ollama returned invalid structured JSON"
            ) from error
        if not isinstance(structured, dict):
            raise FixedTemplateProviderResponseError(
                "Ollama structured response must be a JSON object"
            )
        return structured

    def health_check(self) -> bool:
        request = Request(f"{self.base_url}/tags", method="GET")
        try:
            with urlopen(request, timeout=min(float(self.timeout), 2.0)) as response:
                return response.getcode() == 200
        except (HTTPError, URLError, TimeoutError, OSError):
            return False

    def model_available(self) -> bool:
        request = Request(f"{self.base_url}/tags", method="GET")
        try:
            with urlopen(request, timeout=min(float(self.timeout), 2.0)) as response:
                body = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            return False
        names = {
            item.get("name")
            for item in body.get("models", ())
            if isinstance(item, dict)
        } if isinstance(body, dict) else set()
        return self.model in names

    @staticmethod
    def _http_error_detail(error: HTTPError) -> str:
        try:
            return error.read().decode("utf-8") or "no response detail"
        except Exception:
            return "no response detail"


def _identity_schema(
    model: type[InputUnderstandingResponse]
    | type[SlotValueResponse]
    | type[NarrativeSlotValueResponse],
    identities: dict[str, Any],
) -> dict[str, Any]:
    schema = model.model_json_schema()
    for field_name, value in identities.items():
        schema["properties"][field_name]["const"] = value
    return schema


@dataclass
class OllamaInputUnderstandingProvider:
    base_url: str = field(
        default_factory=lambda: os.getenv(
            "BDIL_FIXED_TEMPLATE_OLLAMA_BASE_URL", "http://localhost:11434/api"
        )
    )
    model: str | None = None
    timeout: int = 300
    temperature: float = 0.0
    num_predict: int = 1200

    def __post_init__(self) -> None:
        self._transport = _OllamaStructuredTransport(
            base_url=self.base_url,
            model=self.model,
            timeout=self.timeout,
            temperature=self.temperature,
            num_predict=self.num_predict,
        )
        self.model = self._transport.model
        self.base_url = self._transport.base_url

    @property
    def provider_name(self) -> str:
        return "ollama-input-understanding"

    def understand(self, prompt: InputUnderstandingPrompt) -> ProviderPayload:
        if not isinstance(prompt, InputUnderstandingPrompt):
            raise TypeError("prompt must be an InputUnderstandingPrompt")
        identity = {
            "request_id": str(prompt.request_id),
            "template_id": template_identity_value(prompt.template_id),
            "template_version": prompt.template_version,
            "template_hash": prompt.template_hash,
        }
        structured = self._transport.request(
            system=prompt.system_prompt,
            prompt=prompt.user_prompt,
            schema=_identity_schema(InputUnderstandingResponse, identity),
        )
        structured.update(identity)
        try:
            return InputUnderstandingResponse.model_validate(structured).model_dump(mode="json")
        except ValidationError as error:
            raise FixedTemplateProviderResponseError(
                "Ollama returned an invalid InputUnderstandingResponse"
            ) from error

    def health_check(self) -> bool:
        return self._transport.health_check()

    def model_available(self) -> bool:
        return self._transport.model_available()


@dataclass
class OllamaFixedTemplateSlotProvider:
    base_url: str = field(
        default_factory=lambda: os.getenv(
            "BDIL_FIXED_TEMPLATE_OLLAMA_BASE_URL", "http://localhost:11434/api"
        )
    )
    model: str | None = None
    timeout: int = 300
    temperature: float = 0.0
    num_predict: int = 600

    def __post_init__(self) -> None:
        self._transport = _OllamaStructuredTransport(
            base_url=self.base_url,
            model=self.model,
            timeout=self.timeout,
            temperature=self.temperature,
            num_predict=self.num_predict,
        )
        self.model = self._transport.model
        self.base_url = self._transport.base_url

    @property
    def provider_name(self) -> str:
        return "ollama-fixed-template-slot"

    def generate_slot(self, prompt: SlotPromptPackage) -> ProviderPayload:
        if not isinstance(prompt, SlotPromptPackage):
            raise TypeError("prompt must be a SlotPromptPackage")
        expected_model = prompt.expected_output_model
        if expected_model not in {SlotValueResponse, NarrativeSlotValueResponse}:
            raise TypeError(
                "prompt.expected_output_model must be SlotValueResponse or NarrativeSlotValueResponse"
            )
        identity = {
            "request_id": str(prompt.request_id),
            "template_id": template_identity_value(prompt.template_id),
            "template_version": prompt.template_version,
            "template_hash": prompt.template_hash,
            "slot_id": prompt.slot_id,
        }
        structured = self._transport.request(
            system=prompt.system_prompt,
            prompt=prompt.user_prompt,
            schema=_identity_schema(expected_model, identity),
        )
        if "value" in structured and isinstance(structured["value"], str):
            structured["value"] = structured["value"].strip()
        structured.update(identity)
        try:
            return expected_model.model_validate(structured).model_dump(mode="json")
        except ValidationError as error:
            raise FixedTemplateProviderResponseError(
                f"Ollama returned an invalid {expected_model.__name__}"
            ) from error

    def health_check(self) -> bool:
        return self._transport.health_check()

    def model_available(self) -> bool:
        return self._transport.model_available()


__all__ = [
    "FixedTemplateModelUnavailableError",
    "FixedTemplateProviderError",
    "FixedTemplateProviderResponseError",
    "FixedTemplateProviderUnavailableError",
    "OllamaFixedTemplateSlotProvider",
    "OllamaInputUnderstandingProvider",
]
