"""Truthful Phase 2A/2B bridge accounting for the fixed-template pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class BridgeStatus(str, Enum):
    CONNECTED = "CONNECTED"
    PARTIAL = "PARTIAL"
    NOT_BUILT = "NOT_BUILT"
    NOT_WIRED = "NOT_WIRED"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class BridgeRecord:
    bridge_id: str
    boundary: str
    status: BridgeStatus


PHASE_2A_BRIDGE_STATUS = (
    BridgeRecord("B1", "User input -> normalized project", BridgeStatus.PARTIAL),
    BridgeRecord("B2", "Normalized project -> TemplateId", BridgeStatus.NOT_BUILT),
    BridgeRecord("B3", "TemplateSelection -> TemplateCatalog -> package", BridgeStatus.CONNECTED),
    BridgeRecord("B4", "Resolved template -> slot registry", BridgeStatus.CONNECTED),
    BridgeRecord("B5", "User facts + target slot -> PromptComposer", BridgeStatus.NOT_BUILT),
    BridgeRecord("B6", "PromptComposer -> provider", BridgeStatus.NOT_WIRED),
    BridgeRecord("B7", "Provider output -> slot-specific validation", BridgeStatus.NOT_BUILT),
    BridgeRecord("B8", "Validated slot values -> slot mapper", BridgeStatus.NOT_BUILT),
    BridgeRecord("B9", "Slot mapper -> replacement-only binding plan", BridgeStatus.NOT_BUILT),
    BridgeRecord("B10", "Binding plan -> CertifiedTemplateBinding", BridgeStatus.NOT_WIRED),
    BridgeRecord("B11", "CertifiedTemplateBinding -> working copy", BridgeStatus.NOT_WIRED),
    BridgeRecord(
        "B12", "Working copy -> structural validation/final DOCX", BridgeStatus.NOT_BUILT
    ),
)

PHASE_2B_BRIDGE_STATUS = (
    BridgeRecord("B1", "User input -> normalized project", BridgeStatus.CONNECTED),
    BridgeRecord("B2", "Normalized project -> TemplateId", BridgeStatus.CONNECTED),
    BridgeRecord("B3", "TemplateSelection -> TemplateCatalog -> package", BridgeStatus.CONNECTED),
    BridgeRecord("B4", "Resolved template -> slot registry", BridgeStatus.CONNECTED),
    BridgeRecord("B5", "User facts + target slot -> slot-aware composer", BridgeStatus.CONNECTED),
    BridgeRecord("B6", "Slot-aware composer -> slot provider", BridgeStatus.CONNECTED),
    BridgeRecord("B7", "Provider output -> slot validation", BridgeStatus.CONNECTED),
    BridgeRecord("B8", "Validated slot values -> slot mapper", BridgeStatus.NOT_BUILT),
    BridgeRecord("B9", "Slot mapper -> replacement-only binding plan", BridgeStatus.NOT_BUILT),
    BridgeRecord("B10", "Binding plan -> CertifiedTemplateBinding", BridgeStatus.NOT_WIRED),
    BridgeRecord("B11", "CertifiedTemplateBinding -> working copy", BridgeStatus.NOT_WIRED),
    BridgeRecord(
        "B12", "Working copy -> structural validation/final DOCX", BridgeStatus.NOT_BUILT
    ),
)

PHASE_2B1_BRIDGE_STATUS = (
    BridgeRecord("NL1", "Natural-language input -> understood facts", BridgeStatus.CONNECTED),
    BridgeRecord("NL2", "Template selection -> approved slots", BridgeStatus.CONNECTED),
    BridgeRecord("NL3", "Understood facts -> slot-aware prompts", BridgeStatus.CONNECTED),
    BridgeRecord("NL4", "Slot prompt -> abstract provider", BridgeStatus.CONNECTED),
    BridgeRecord("NL5", "Slot prompt -> real Ollama adapter", BridgeStatus.CONNECTED),
    BridgeRecord("NL6", "Provider output -> validation", BridgeStatus.CONNECTED),
    BridgeRecord(
        "NL7",
        "RetrievedContext -> safe authoring context",
        BridgeStatus.UNAVAILABLE,
    ),
    BridgeRecord("B8", "Validated slot values -> slot mapper", BridgeStatus.NOT_BUILT),
    BridgeRecord("B9", "Slot mapper -> replacement-only binding plan", BridgeStatus.NOT_BUILT),
    BridgeRecord("B10", "Binding plan -> CertifiedTemplateBinding", BridgeStatus.NOT_WIRED),
    BridgeRecord("B11", "CertifiedTemplateBinding -> working copy", BridgeStatus.NOT_WIRED),
    BridgeRecord(
        "B12", "Working copy -> structural validation/final DOCX", BridgeStatus.NOT_BUILT
    ),
)

PHASE_2C_BRIDGE_STATUS = (
    BridgeRecord("B1", "Natural-language input -> grounded facts", BridgeStatus.CONNECTED),
    BridgeRecord("B2", "Template selection", BridgeStatus.CONNECTED),
    BridgeRecord("B3", "TemplateSelection -> TemplateCatalog -> package", BridgeStatus.CONNECTED),
    BridgeRecord("B4", "Resolved template -> slot registry", BridgeStatus.CONNECTED),
    BridgeRecord("B5", "Grounded facts -> slot prompt", BridgeStatus.CONNECTED),
    BridgeRecord("B6", "Slot prompt -> provider adapters", BridgeStatus.CONNECTED),
    BridgeRecord("B7", "Provider output -> slot validation", BridgeStatus.CONNECTED),
    BridgeRecord("B8", "Validated slot values -> slot mapper", BridgeStatus.CONNECTED),
    BridgeRecord("B9", "Slot mapper -> replacement-only plan", BridgeStatus.CONNECTED),
    BridgeRecord("B10", "Binding plan -> fixed-template binding", BridgeStatus.CONNECTED),
    BridgeRecord("B11", "Binding -> mandatory working copy", BridgeStatus.CONNECTED),
    BridgeRecord(
        "B12", "Working copy -> structural validation/final certified DOCX",
        BridgeStatus.CONNECTED,
    ),
    BridgeRecord(
        "COMPANY_PROPOSAL", "Company Proposal publishing",
        BridgeStatus.CONNECTED,
    ),
)


__all__ = [
    "BridgeRecord", "BridgeStatus", "PHASE_2A_BRIDGE_STATUS", "PHASE_2B_BRIDGE_STATUS",
    "PHASE_2B1_BRIDGE_STATUS",
    "PHASE_2C_BRIDGE_STATUS",
]
