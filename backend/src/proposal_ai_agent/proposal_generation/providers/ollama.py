"""Ollama adapter for structured proposal transport responses."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from math import ceil
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..prompt_composer import SectionPromptPackage
from ..transport_contract import ProposalResponse
from .provider import ProposalGenerationError, ProposalProviderUnavailableError
from proposal_ai_agent.fixed_templates.generation_contracts import (
    NarrativeSlotValueResponse,
    SlotPromptPackage,
    SlotValueResponse,
)
from proposal_ai_agent.fixed_templates.contracts import template_identity_value


def _environment_positive_int(name: str, default: int) -> int:
    """Read a positive integer runtime setting without changing adapter callers."""
    value = int(os.getenv(name, str(default)))
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


@dataclass
class ProposalOllamaAdapter:
    """Map a complete proposal prompt to Ollama's structured JSON response."""

    base_url: str = "http://localhost:11434/api"
    model: str = field(default_factory=lambda: os.getenv("BDIL_PROPOSAL_OLLAMA_MODEL", os.getenv("BDIL_OLLAMA_MODEL", "qwen2.5:3b")))
    timeout: int = field(default_factory=lambda: _environment_positive_int("BDIL_PROPOSAL_OLLAMA_TIMEOUT", 300))
    temperature: float = 0.0
    num_predict: int = field(default_factory=lambda: _environment_positive_int("BDIL_PROPOSAL_NUM_PREDICT", 1200))
    _provider_metadata: Mapping[str, Any] | None = None
    generation_metrics: list[dict[str, Any]] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.base_url, str) or not self.base_url.strip():
            raise ValueError("base_url must be a non-empty string")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("model must be a non-empty string")
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")
        if self.num_predict <= 0:
            raise ValueError("num_predict must be positive")
        normalized_base_url = self.base_url.rstrip("/")
        self.base_url = normalized_base_url if normalized_base_url.endswith("/api") else f"{normalized_base_url}/api"

    @property
    def provider_name(self) -> str:
        return "ollama"

    @property
    def model_name(self) -> str:
        return self.model

    @property
    def provider_metadata(self) -> Mapping[str, Any]:
        return dict(self._provider_metadata or {})

    def generate(self, prompt: SectionPromptPackage) -> ProposalResponse:
        """Request and parse exactly one ``ProposalResponse`` transport object."""
        if not isinstance(prompt, SectionPromptPackage):
            raise TypeError("prompt must be a SectionPromptPackage")
        payload = {
            "model": self.model,
            "system": prompt.system_prompt,
            "prompt": prompt.user_prompt,
            "format": self._planned_response_schema(prompt),
            "stream": False,
            "keep_alive": -1,
            "options": {"temperature": float(self.temperature), "num_predict": int(self.num_predict)},
        }
        request = Request(
            f"{self.base_url}/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                status_code = response.getcode()
                raw_body = response.read().decode("utf-8")
        except HTTPError as error:
            raise ProposalProviderUnavailableError(f"ollama returned HTTP {error.code}") from error
        except URLError as error:
            raise ProposalProviderUnavailableError("ollama connection failed") from error
        except OSError as error:
            raise ProposalProviderUnavailableError("ollama request failed") from error
        if status_code != 200:
            raise ProposalProviderUnavailableError(f"ollama returned HTTP {status_code}")
        try:
            envelope = json.loads(raw_body)
        except ValueError as error:
            raise ProposalGenerationError("ollama returned invalid JSON") from error
        if not isinstance(envelope, dict) or not isinstance(envelope.get("response"), str):
            raise ProposalGenerationError("ollama response missing structured proposal payload")
        try:
            structured_payload = json.loads(envelope["response"])
            if not isinstance(structured_payload, dict):
                raise ValueError("structured proposal payload must be an object")
            # proposal_id is application-owned correlation metadata derived from
            # ProjectModel.source_request_id.  The model authors proposal content;
            # it never owns, invents, or overrides this identifier.
            structured_payload["proposal_id"] = prompt.proposal_id
            return ProposalResponse.model_validate(structured_payload)
        except ValueError as error:
            raise ProposalGenerationError("ollama returned an invalid ProposalResponse") from error

    def generate_slot(self, prompt: SlotPromptPackage) -> dict[str, Any]:
        """Generate one schema-constrained certified fixed-template slot value."""
        if not isinstance(prompt, SlotPromptPackage):
            raise TypeError("prompt must be a SlotPromptPackage")
        identity = {
            "request_id": str(prompt.request_id),
            "template_id": template_identity_value(prompt.template_id),
            "template_version": prompt.template_version,
            "template_hash": prompt.template_hash,
            "slot_id": prompt.slot_id,
        }
        expected_model = prompt.expected_output_model
        if expected_model not in {SlotValueResponse, NarrativeSlotValueResponse}:
            raise TypeError(
                "prompt.expected_output_model must be SlotValueResponse or NarrativeSlotValueResponse"
            )
        schema = expected_model.model_json_schema()
        for field_name, value in identity.items():
            schema["properties"][field_name]["const"] = value
        value_schema = schema["properties"]["value"]
        if prompt.acceptable_word_count_min is not None:
            value_schema["minLength"] = prompt.acceptable_word_count_min * 4
        if prompt.acceptable_word_count_max is not None:
            value_schema["maxLength"] = prompt.acceptable_word_count_max * 10
        structured = self._request_structured(
            system=prompt.system_prompt,
            user_prompt=prompt.user_prompt,
            schema=schema,
            num_predict=self._slot_num_predict(prompt),
        )
        if expected_model is NarrativeSlotValueResponse and isinstance(
            structured.get("value"), str
        ):
            structured["value"] = self._paragraphize_narrative(
                structured["value"], prompt.target_paragraphs
            )
        if self.generation_metrics:
            generated_value = structured.get("value")
            self.generation_metrics[-1].update({
                "slot_id": prompt.slot_id,
                "value": generated_value,
                "word_count": (
                    len(generated_value.split()) if isinstance(generated_value, str) else None
                ),
                "paragraph_count": (
                    len(generated_value.split("\n\n")) if isinstance(generated_value, str) else None
                ),
            })
        # Identity is application-owned. Any model attempt to change it is
        # rejected before this injection by the const schema where supported;
        # it is never accepted as authoritative metadata.
        structured.update(identity)
        try:
            return expected_model.model_validate(structured).model_dump(mode="json")
        except ValueError as error:
            raise ProposalGenerationError("PROVIDER_SCHEMA_VIOLATION") from error

    @staticmethod
    def _paragraphize_narrative(value: str, target_paragraphs: int) -> str:
        """Apply the requested DOCX paragraph shape without changing model words."""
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
            separator = " "
            paragraphs.append(separator.join(units[cursor:cursor + size]))
            cursor += size
        return "\n\n".join(paragraphs)

    @staticmethod
    def _slot_num_predict(prompt: SlotPromptPackage) -> int:
        maximum_words = prompt.acceptable_word_count_max or 160
        return max(256, min(800, ceil(maximum_words * 1.8) + 160))

    def _request_structured(
        self, *, system: str, user_prompt: str, schema: dict[str, Any],
        num_predict: int | None = None,
    ) -> dict[str, Any]:
        if len(system) + len(user_prompt) > 120_000:
            raise ProposalGenerationError("PROVIDER_RESPONSE_TOO_LARGE")
        payload = {
            "model": self.model,
            "system": system,
            "prompt": user_prompt,
            "format": schema,
            "stream": False,
            "think": False,
            "keep_alive": -1,
            "options": {
                "temperature": float(self.temperature),
                "num_predict": int(num_predict or self.num_predict),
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
                if response.getcode() != 200:
                    raise ProposalProviderUnavailableError("PROVIDER_UNAVAILABLE")
                raw_body = response.read(2_000_001)
        except TimeoutError as error:
            raise ProposalProviderUnavailableError("PROVIDER_TIMEOUT") from error
        except HTTPError as error:
            raise ProposalProviderUnavailableError("PROVIDER_UNAVAILABLE") from error
        except URLError as error:
            raise ProposalProviderUnavailableError("PROVIDER_UNAVAILABLE") from error
        except OSError as error:
            raise ProposalProviderUnavailableError("PROVIDER_UNAVAILABLE") from error
        if len(raw_body) > 2_000_000:
            raise ProposalGenerationError("PROVIDER_RESPONSE_TOO_LARGE")
        try:
            envelope = json.loads(raw_body.decode("utf-8"))
            response_text = envelope["response"]
            structured = json.loads(response_text)
        except (KeyError, TypeError, ValueError, UnicodeError) as error:
            raise ProposalGenerationError("PROVIDER_SCHEMA_VIOLATION") from error
        if not isinstance(structured, dict):
            raise ProposalGenerationError("PROVIDER_SCHEMA_VIOLATION")
        metric_names = (
            "prompt_eval_count", "eval_count", "total_duration", "done_reason",
            "load_duration", "prompt_eval_duration", "eval_duration",
        )
        metric = {name: envelope.get(name) for name in metric_names}
        self.generation_metrics.append(metric)
        self._provider_metadata = metric
        return structured

    @staticmethod
    def _planned_response_schema(prompt: SectionPromptPackage) -> dict[str, Any]:
        """Constrain the existing transport schema to the canonical flat section plan."""
        schema = ProposalResponse.model_json_schema()
        sections = schema["properties"]["sections"]
        section_reference = {"$ref": "#/$defs/SectionResponse"}
        sections.pop("default", None)
        sections["minItems"] = len(prompt.planned_section_ids)
        sections["maxItems"] = len(prompt.planned_section_ids)
        sections["items"] = section_reference
        required = schema.setdefault("required", [])
        if "sections" not in required:
            required.append("sections")
        schema["properties"]["proposal_id"]["const"] = prompt.proposal_id
        schema["$defs"]["SectionResponse"]["properties"]["section_id"]["enum"] = list(
            prompt.planned_section_ids
        )
        section_children = schema["$defs"]["SectionResponse"]["properties"]["children"]
        section_children.pop("default", None)
        section_children["maxItems"] = 0
        return schema
