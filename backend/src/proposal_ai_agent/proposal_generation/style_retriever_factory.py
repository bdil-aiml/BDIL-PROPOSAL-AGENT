"""Construct the existing approved retrieval stack only when explicitly enabled.

No collection inspection or network calls occur during construction. Missing
configuration returns the established facts-only fallback.

Supports either URL Qdrant (STYLE_QDRANT_URL) or local path storage
(STYLE_QDRANT_PATH). The two modes are mutually exclusive.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Any


@dataclass(frozen=True, slots=True)
class StyleRetrieverBuildResult:
    """Factory outcome: optional retriever plus observable diagnostic."""

    retriever: Any | None
    diagnostic: str | None
    index_identity: dict[str, Any] | None = None


def build_approved_style_retriever() -> StyleRetrieverBuildResult:
    """Build StyleRetriever when Style-RAG env is complete; never raises for missing env."""

    collection = os.environ.get("STYLE_QDRANT_COLLECTION", "").strip()
    embedding_model = os.environ.get("STYLE_EMBEDDING_MODEL", "").strip()
    embedding_dim = os.environ.get("STYLE_EMBEDDING_DIMENSION", "").strip()
    ollama_url = os.environ.get("STYLE_OLLAMA_URL", "").strip()
    qdrant_url = os.environ.get("STYLE_QDRANT_URL", "").strip()
    qdrant_path = os.environ.get("STYLE_QDRANT_PATH", "").strip()
    if not all((collection, embedding_model, embedding_dim, ollama_url)):
        return StyleRetrieverBuildResult(
            retriever=None,
            diagnostic="STYLE_RAG_UNAVAILABLE:missing_env",
            index_identity=None,
        )
    if bool(qdrant_url) == bool(qdrant_path):
        return StyleRetrieverBuildResult(
            retriever=None,
            diagnostic="STYLE_RAG_UNAVAILABLE:qdrant_endpoint_ambiguous",
            index_identity=None,
        )
    from qdrant_client import QdrantClient
    from proposal_ai_agent.indexing.collection_manager import CollectionManager
    from proposal_ai_agent.online.benchmarks import BenchmarkProfile, BenchmarkRegistry
    from proposal_ai_agent.online.contracts import SearchScope
    from proposal_ai_agent.online.engines import QueryEngine
    from proposal_ai_agent.online.providers.embedding import OllamaEmbeddingProvider
    from proposal_ai_agent.online.repositories import QdrantVectorRepository
    from .retrieval_request_builder import ProposalRetrievalRequestBuilder
    from .retrievers.qdrant import QdrantProposalRetriever
    from .style_retrieval import StyleRetriever

    try:
        dimension = int(embedding_dim)
        if dimension <= 0:
            return StyleRetrieverBuildResult(
                retriever=None,
                diagnostic="STYLE_RAG_UNAVAILABLE:invalid_embedding_dimension",
                index_identity=None,
            )
        index_identity = {
            "collection": collection,
            "embedding_model": embedding_model,
            "embedding_dimension": dimension,
            "collection_schema_version": CollectionManager.SCHEMA_VERSION,
            "qdrant_mode": "path" if qdrant_path else "url",
        }
        engine = QueryEngine(
            registry=BenchmarkRegistry(
                (
                    BenchmarkProfile(
                        intent_id="PROPOSAL_RETRIEVAL",
                        required_parameters=("question",),
                        optional_parameters=(),
                        is_default=True,
                    ),
                )
            ),
            embedding_provider=OllamaEmbeddingProvider(embedding_model, ollama_url, 60),
            embedding_dimension=dimension,
            embedding_model_id=embedding_model,
        )
        if qdrant_path:
            client = QdrantClient(path=qdrant_path)
        else:
            client = QdrantClient(url=qdrant_url, timeout=30, check_compatibility=False)
        retriever = StyleRetriever(
            QdrantProposalRetriever(
                ProposalRetrievalRequestBuilder(
                    engine, search_scope=SearchScope(collection=collection)
                ),
                QdrantVectorRepository(client, collection, 30),
            ),
            index_identity=index_identity,
        )
        return StyleRetrieverBuildResult(
            retriever=retriever,
            diagnostic=None,
            index_identity=index_identity,
        )
    except (ValueError, TypeError, OSError) as error:
        return StyleRetrieverBuildResult(
            retriever=None,
            diagnostic=f"STYLE_RAG_UNAVAILABLE:{type(error).__name__}:{error}",
            index_identity=None,
        )


def create_approved_style_retriever():
    """Backward-compatible factory: retriever or None (facts-only).

    Last build diagnostic/index identity are attached as function attributes for
    CLI/ops observability without changing the return contract.
    """

    result = build_approved_style_retriever()
    create_approved_style_retriever.last_diagnostic = result.diagnostic
    create_approved_style_retriever.last_index_identity = result.index_identity
    return result.retriever


create_approved_style_retriever.last_diagnostic = None
create_approved_style_retriever.last_index_identity = None
