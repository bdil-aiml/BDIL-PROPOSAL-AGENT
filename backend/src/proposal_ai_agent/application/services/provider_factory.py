"""Injectable provider factory for the application layer (offline-first)."""

from __future__ import annotations

import os
from typing import Any, Protocol


class TextProvider(Protocol):
    def generate(self, provider_request: Any) -> Any: ...


def configured_provider_name(*, provider_name: str | None = None) -> str:
    name = (provider_name or os.environ.get("APPLICATION_PROVIDER") or "offline").strip().lower()
    if name in {"offline", "deterministic", "e0"}:
        return "offline"
    if name in {"gemini", "ollama", "anthropic", "claude"}:
        return "anthropic" if name == "claude" else name
    return name


def create_application_provider(*, provider_name: str | None = None) -> TextProvider:
    """Return the configured text provider.

    Default is the existing deterministic offline provider so the vertical
    slice does not depend on Gemini quota. Set APPLICATION_PROVIDER=gemini
    (or pass provider_name) to use the existing GeminiTextProvider.
    APPLICATION_PROVIDER=anthropic uses AnthropicTextProvider (generation
    still requires ANTHROPIC_GENERATION_AUTHORIZED=1).
    """

    name = configured_provider_name(provider_name=provider_name)
    if name == "offline":
        from proposal_ai_agent.template_architecture.e0_offline_fixtures import (
            DeterministicStructuredOfflineProvider,
        )

        return DeterministicStructuredOfflineProvider()
    if name == "gemini":
        from proposal_ai_agent.template_architecture.gemini import GeminiTextProvider

        return GeminiTextProvider(model=os.environ.get("APPLICATION_GEMINI_MODEL") or "gemini-3.7-flash")
    if name == "anthropic":
        from proposal_ai_agent.template_architecture.anthropic import (
            DEFAULT_ANTHROPIC_MODEL,
            AnthropicTextProvider,
        )

        return AnthropicTextProvider(
            model=os.environ.get("APPLICATION_ANTHROPIC_MODEL") or DEFAULT_ANTHROPIC_MODEL
        )
    if name == "ollama":
        from proposal_ai_agent.template_architecture.generation import LocalOllamaTextProvider

        return LocalOllamaTextProvider(model=os.environ.get("APPLICATION_OLLAMA_MODEL") or "ministral-3:14b")
    raise ValueError(f"unsupported APPLICATION_PROVIDER: {name}")
