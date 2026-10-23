"""Fail-closed bridge from retrieval results to bounded authoring context."""

from __future__ import annotations

from collections.abc import Mapping
from pydantic import BaseModel, ConfigDict

from proposal_ai_agent.proposal_generation.retrieval_context import RetrievedContext

from .generation_contracts import AuthoringReference
from .authoring_length import AuthoringLengthMetadata


class AuthoringContextRejection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reference_id: str
    reason: str


class AuthoringContextAdaptation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    available: bool
    references: tuple[AuthoringReference, ...]
    rejected: tuple[AuthoringContextRejection, ...]
    status_message: str


class RetrievedAuthoringContextAdapter:
    """Accept only chunks whose payload explicitly proves authoring safety."""

    def adapt(
        self,
        contexts: tuple[RetrievedContext, ...],
        *,
        maximum_references: int = 3,
    ) -> AuthoringContextAdaptation:
        if maximum_references <= 0:
            raise ValueError("maximum_references must be positive")
        if any(not isinstance(context, RetrievedContext) for context in contexts):
            raise TypeError("contexts must contain RetrievedContext values")
        accepted: list[AuthoringReference] = []
        rejected: list[AuthoringContextRejection] = []
        for context in contexts:
            for reference in context.style_references:
                metadata = reference.metadata
                reason = None
                if metadata.get("document_role") != "REFERENCE_KNOWLEDGE":
                    reason = "metadata does not prove REFERENCE_KNOWLEDGE role"
                elif metadata.get("context_kind") != "AUTHORING_CONTEXT":
                    reason = "metadata does not prove AUTHORING_CONTEXT classification"
                elif reference.reference_type != "authoring":
                    reason = "reference is not typed as authoring context"
                elif len(reference.content) > 2000:
                    reason = "authoring reference exceeds the bounded content limit"
                elif len(accepted) >= maximum_references:
                    reason = "authoring reference exceeds the bounded reference count"
                if reason is not None:
                    rejected.append(
                        AuthoringContextRejection(
                            reference_id=reference.reference_id,
                            reason=reason,
                        )
                    )
                    continue
                accepted.append(
                    AuthoringReference(
                        reference_id=reference.reference_id,
                        document_role="REFERENCE_KNOWLEDGE",
                        context_kind="AUTHORING_CONTEXT",
                        content=reference.content,
                        length_metadata=(
                            AuthoringLengthMetadata.from_index_payload(
                                metadata["authoring_length_metadata"]
                            )
                            if isinstance(metadata.get("authoring_length_metadata"), Mapping)
                            else None
                        ),
                    )
                )
            for reference in context.technical_references + context.blueprint_references:
                rejected.append(
                    AuthoringContextRejection(
                        reference_id=reference.reference_id,
                        reason="technical/blueprint references are not permitted authoring context",
                    )
                )
        available = bool(accepted)
        message = (
            "Verified bounded authoring context is available."
            if available
            else "AUTHORING_CONTEXT unavailable: retrieval metadata did not prove authoring safety."
        )
        return AuthoringContextAdaptation(
            available=available,
            references=tuple(accepted),
            rejected=tuple(rejected),
            status_message=message,
        )


__all__ = [
    "AuthoringContextAdaptation",
    "AuthoringContextRejection",
    "RetrievedAuthoringContextAdapter",
]
