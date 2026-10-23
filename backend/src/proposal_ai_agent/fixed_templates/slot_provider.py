"""Narrow provider port for one fixed-template slot value."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .generation_contracts import ProviderPayload, SlotPromptPackage


@runtime_checkable
class FixedTemplateSlotProvider(Protocol):
    @property
    def provider_name(self) -> str:
        ...

    def generate_slot(self, prompt: SlotPromptPackage) -> ProviderPayload:
        ...


__all__ = ["FixedTemplateSlotProvider"]
