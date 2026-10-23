"""Qdrant collection and point conversion helpers."""

from __future__ import annotations

import json
from typing import Any

from qdrant_client.models import Distance, PointStruct, VectorParams

from ..config import IndexingConfig
from ..models import IndexPoint


_DISTANCE_BY_NAME = {
    "cosine": Distance.COSINE,
    "euclid": Distance.EUCLID,
    "dot": Distance.DOT,
}


def collection_vector_params(config: IndexingConfig) -> VectorParams:
    """Convert application collection settings to Qdrant vector parameters."""
    return VectorParams(
        size=config.vector_dimensions,
        distance=_DISTANCE_BY_NAME[config.distance],
    )


def payload_to_plain_json(payload: Any) -> dict[str, Any]:
    """Return a plain JSON-compatible dict safe for local Qdrant persistence."""
    return json.loads(json.dumps(payload))


def point_to_qdrant(point: IndexPoint) -> PointStruct:
    """Convert a database-neutral point to Qdrant's point representation."""
    return PointStruct(
        id=point.id,
        vector=list(point.vector),
        payload=payload_to_plain_json(point.payload),
    )

