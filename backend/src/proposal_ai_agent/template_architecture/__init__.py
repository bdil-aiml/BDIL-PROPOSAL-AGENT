"""Registration-time compiled template intelligence and package-only runtime."""

from .models import *
from .registry import ImmutableTemplateError, TemplateRegistry
from .runtime import (
    FactSelection,
    FactSelector,
    MissingFactsResult,
    PromptCraftProfile,
    PromptEngine,
    PromptPolicy,
    PromptPreview,
    TemplateRuntime,
    prompt_craft_profile_for_slot,
)
from .generation import (
    CLOSING_TOKEN_RESERVE, GenerationValidationError, LocalGenerationResponse,
    LocalOllamaTextProvider, MINIMAL_VALUE_JSON_TOKEN_OVERHEAD, OutputEnvelope,
    PROSE_TOKENS_PER_WORD, TemplateGenerationService, derive_output_token_budget,
)
from .gemini import GeminiProviderError, GeminiTextProvider
from .anthropic import (
    AnthropicProviderError,
    AnthropicTextProvider,
    DEFAULT_ANTHROPIC_MODEL,
)
from .provider_contracts import (
    CompletionStatus, FailureDomain, ProviderFailure, ProviderFailureCategory,
    ProviderRequest, ProviderResponse, failure_domain,
)
from .provider_retry import ProviderRetryPolicy
from .validated_generation import ValidatedTemplateGenerationService
from .checkpoint import (
    BaseGenerationConfigurationMismatch, CheckpointStore, GenerationCheckpoint,
    GenerationJobStatus, ResumeConfigurationMismatch, ResumeFingerprint,
    SlotCheckpoint, SlotCheckpointStatus,
)
from .generation_job import CheckpointedGenerationJob
from .fingerprints import (
    RegenerationMode, SlotFingerprintStatus, SlotValueOrigin,
    classify_slot_fingerprint, generation_request_fingerprint,
    slot_generation_fingerprint,
)
from .quantitative_provenance import (
    ApprovedDerivationRule, DerivedClaimEvidence, QuantitativeAuthority,
    QuantitativeClaim, QuantitativeClaimEvidence,
    QuantitativeClaimProvenanceEngine, QuantitativeClaimType,
    QuantitativeEvidenceIndex, QuantitativeMatchStatus, QuantitativeOperator,
    QuantitativeValidationResult,
)
from .attempt_trace import load_attempt_events, replay_attempt_events
from .artifact_history import ArtifactHistoryStore, ArtifactVersionRecord
from .release_eligibility import ReleaseEligibility, evaluate_release_eligibility

__all__ = [
    "FactSelection", "FactSelector", "ImmutableTemplateError", "MissingFactsResult",
    "PromptCraftProfile", "PromptEngine", "PromptPolicy", "PromptPreview",
    "TemplateRegistry", "TemplateRuntime", "prompt_craft_profile_for_slot",
    "CLOSING_TOKEN_RESERVE", "GenerationValidationError", "LocalGenerationResponse",
    "LocalOllamaTextProvider", "MINIMAL_VALUE_JSON_TOKEN_OVERHEAD", "OutputEnvelope",
    "PROSE_TOKENS_PER_WORD", "TemplateGenerationService", "derive_output_token_budget",
    "GeminiProviderError", "GeminiTextProvider",
    "AnthropicProviderError", "AnthropicTextProvider", "DEFAULT_ANTHROPIC_MODEL",
    "ValidatedTemplateGenerationService",
    "CompletionStatus", "FailureDomain", "ProviderFailure",
    "ProviderFailureCategory", "ProviderRequest", "ProviderResponse",
    "ProviderRetryPolicy", "failure_domain",
    "CheckpointStore", "CheckpointedGenerationJob", "GenerationCheckpoint",
    "ResumeConfigurationMismatch", "ResumeFingerprint", "SlotCheckpoint",
    "SlotCheckpointStatus",
    "BaseGenerationConfigurationMismatch", "GenerationJobStatus",
    "RegenerationMode", "SlotFingerprintStatus", "SlotValueOrigin",
    "classify_slot_fingerprint", "generation_request_fingerprint",
    "slot_generation_fingerprint",
    "ApprovedDerivationRule", "DerivedClaimEvidence", "QuantitativeAuthority",
    "QuantitativeClaim", "QuantitativeClaimEvidence",
    "QuantitativeClaimProvenanceEngine", "QuantitativeClaimType",
    "QuantitativeEvidenceIndex", "QuantitativeMatchStatus",
    "QuantitativeOperator", "QuantitativeValidationResult",
    "load_attempt_events", "replay_attempt_events",
    "ArtifactHistoryStore", "ArtifactVersionRecord", "ReleaseEligibility",
    "evaluate_release_eligibility",
]
