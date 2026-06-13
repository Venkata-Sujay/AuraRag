"""Qdrant wrapper — same client API whether running embedded-local (dev) or
against a free Qdrant Cloud cluster (deployed); only QDRANT_URL changes.
"""
from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchValue,
    PointStruct,
    VectorParams,
)

from . import config

_client: QdrantClient | None = None


# Payload fields used in filters. Qdrant server/cloud rejects a filter on any
# field without a keyword index (HTTP 400); embedded mode tolerates their absence.
# Creating an existing index is a no-op, so we ensure them on every startup —
# which also back-fills collections that were created before this fix.
_INDEXED_FIELDS = ("scope", "owner_id", "doc_id")


def client() -> QdrantClient:
    global _client
    if _client is None:
        if config.QDRANT_URL:
            _client = QdrantClient(url=config.QDRANT_URL, api_key=config.QDRANT_API_KEY or None)
        else:
            # NOTE: embedded mode locks its directory — single process only.
            _client = QdrantClient(path=str(config.DATA_DIR / "qdrant"))
        if not _client.collection_exists(config.QDRANT_COLLECTION):
            _client.create_collection(
                config.QDRANT_COLLECTION,
                vectors_config=VectorParams(size=config.EMBED_DIM, distance=Distance.COSINE),
            )
        for field in _INDEXED_FIELDS:
            try:
                _client.create_payload_index(
                    config.QDRANT_COLLECTION, field_name=field, field_schema="keyword"
                )
            except Exception:
                pass  # already indexed — fine
    return _client


def _scope_filter(mode: str, owner_id: str) -> Filter:
    is_public = FieldCondition(key="scope", match=MatchValue(value="public"))
    is_mine = Filter(must=[
        FieldCondition(key="scope", match=MatchValue(value="private")),
        FieldCondition(key="owner_id", match=MatchValue(value=owner_id)),
    ])
    if mode == "public":
        return Filter(must=[is_public])
    if mode == "vault":
        return is_mine
    return Filter(should=[is_public, is_mine])  # vault_plus


def upsert(points: list[tuple[str, list[float], dict]]):
    client().upsert(
        config.QDRANT_COLLECTION,
        points=[PointStruct(id=pid, vector=vec, payload=payload) for pid, vec, payload in points],
    )


def search(vector: list[float], mode: str, owner_id: str, limit: int = 20) -> list[dict]:
    res = client().query_points(
        config.QDRANT_COLLECTION,
        query=vector,
        query_filter=_scope_filter(mode, owner_id),
        limit=limit,
        with_payload=True,
    )
    return [dict(p.payload, score=p.score) for p in res.points]


def delete_doc(doc_id: str):
    client().delete(
        config.QDRANT_COLLECTION,
        points_selector=FilterSelector(
            filter=Filter(must=[FieldCondition(key="doc_id", match=MatchValue(value=doc_id))])
        ),
    )


def count() -> int:
    return client().count(config.QDRANT_COLLECTION).count


def scroll_all():
    """Yield (point_id, payload) for every point — used to rehydrate SQLite."""
    offset = None
    while True:
        points, offset = client().scroll(
            config.QDRANT_COLLECTION, limit=256, offset=offset,
            with_payload=True, with_vectors=False,
        )
        for p in points:
            yield p.id, p.payload or {}
        if offset is None:
            break
