"""Test-only offline provider that keeps each destination on its own evidence sentence.

The production offline double copies every verified surface into every destination.
Sibling slots that share one fact path then render the same paragraph, and
usability hard-fails that repetition. This provider still reads only the
selected evidence already rendered into the destination contract. It assigns
each destination_ref a different evidence sentence when the contract contains
more than one, and it never copies the routing ref into the prose.

Scalar prompts stay on the parent copy-through path. Production provider
routing does not construct this class.
"""
from __future__ import annotations

import json
import re

from proposal_ai_agent.template_architecture.e0_offline_fixtures import (
    DeterministicStructuredOfflineProvider,
)
from proposal_ai_agent.template_architecture.provider_contracts import (
    CompletionStatus,
    ProviderResponse,
)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


class DestinationAwareOfflineProvider(DeterministicStructuredOfflineProvider):
    """Deterministic narrative provider with per-destination evidence selection."""

    provider_id = "destination_aware_offline"
    model = "structured-grounded-destination-v1"

    def __init__(self) -> None:
        super().__init__()
        self._assigned: dict[tuple[str, ...], dict[str, str]] = {}

    def generate(self, request: object) -> ProviderResponse:
        self.requests.append(request)
        if getattr(request, "response_schema", None) is not None:
            envelope = json.loads(request.user_prompt)
            text = json.dumps(
                {
                    "results": [
                        {
                            "destination_ref": item["destination_ref"],
                            "content": self._destination_sentence(
                                str(item["destination_ref"]),
                                str(item["narrative_contract"]),
                            ),
                        }
                        for item in envelope["destinations"]
                    ]
                },
                ensure_ascii=False,
            )
        else:
            text = self._grounded_content(getattr(request, "user_prompt", "") or "")
        return ProviderResponse(
            text=text,
            completion_status=CompletionStatus.COMPLETE,
            stop_reason=CompletionStatus.COMPLETE,
            provider_attempts=1,
            provider=self.provider_id,
            model=self.model,
        )

    def _destination_sentence(self, destination_ref: str, contract: str) -> str:
        sentences = _evidence_sentences(contract)
        if not sentences:
            return self._grounded_content(contract)
        pool = tuple(sentences)
        assigned = self._assigned.setdefault(pool, {})
        cached = assigned.get(destination_ref)
        if cached is not None:
            return cached
        used = set(assigned.values())
        chosen = next((item for item in pool if item not in used), pool[0])
        assigned[destination_ref] = chosen
        return chosen


def _evidence_sentences(contract: str) -> list[str]:
    """Split verified-fact surfaces into the sentences the contract already contains."""
    sentences: list[str] = []
    capture = False
    for line in contract.splitlines():
        if line.startswith("VERIFIED FACTS ONLY:"):
            capture = True
            continue
        if capture and line.startswith("AUTHORING CRAFT:"):
            break
        if capture and line.startswith("- ") and ": " in line:
            value = line[2:].split(": ", 1)[1].strip()
            if not value or value == "None supplied":
                continue
            try:
                decoded = json.loads(value)
            except json.JSONDecodeError:
                decoded = value
            for surface in DeterministicStructuredOfflineProvider._fact_surfaces(decoded):
                for part in _SENTENCE_SPLIT.split(surface.strip()):
                    text = part.strip()
                    if text:
                        sentences.append(text)
    return list(dict.fromkeys(sentences))
