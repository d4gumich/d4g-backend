"""Qdrant collections for Owl and Chetah.

Owl is one dense cosine collection stored as float32. TurboQuant and the turbo
datatypes stay off until a counted export does not fit. career_rag is not
touched here.

Chetah is one payload collection. The title and the body are separate text
fields, each with a BM25 index. A query searches both and fuses the lists with
weighted reciprocal rank fusion, title first. The API sends the question
string. It does not read the Chetah dataset files.
"""

from __future__ import annotations

import uuid
from typing import Any

from src.core.settings import settings

CHETAH_SOURCE_SUMMARY = "summary"
CHETAH_SOURCE_REPORT = "report"
CHETAH_TITLE = "title"
CHETAH_BODY = "body"
TITLE_WEIGHT = 2.0
BODY_WEIGHT = 1.0
SCHEMA_VERSION = 1
_PREFETCH_LIMIT = 20

_CHETAH_NAMESPACE = uuid.UUID("c3a1e5b2-7d44-5f18-9a60-2b8e4d17c091")


class QdrantUnavailableError(RuntimeError):
    """The cluster cannot serve this search. Callers turn this into HTTP 503."""


def backend_name(value: object, default: str) -> str:
    """Return a backend name. Non-strings, including test doubles, use the default."""
    if not isinstance(value, str) or not value.strip():
        return default
    return value.strip().lower()


def chetah_point_id(source: str, key: str) -> str:
    return str(uuid.uuid5(_CHETAH_NAMESPACE, f"{source}:{key}"))


def _bm25_text_index() -> Any:
    from qdrant_client.http import models

    return models.TextIndexParams(
        type=models.TextIndexType.TEXT,
        tokenizer=models.TokenizerType.WORD,
        lowercase=True,
        stopwords=models.Language.ENGLISH,
        stemmer=models.SnowballParams(type=models.Snowball.SNOWBALL, language=models.SnowballLanguage.ENGLISH),
        scoring=models.TextScoringParams(type=models.TextScoringType.BM25),
    )


class QdrantStore:
    def __init__(self, client: Any | None = None) -> None:
        self.client = client if client is not None else make_client()

    def ensure_chetah_collection(self) -> None:
        from qdrant_client.http import models

        name = settings.CHETAH_COLLECTION
        if not self.client.collection_exists(name):
            self.client.create_collection(collection_name=name, vectors_config={})
        existing = set(self.client.get_collection(name).payload_schema or {})
        for field in (CHETAH_TITLE, CHETAH_BODY):
            if field not in existing:
                self.client.create_payload_index(
                    collection_name=name,
                    field_name=field,
                    field_schema=_bm25_text_index(),
                )
        if "source" not in existing:
            self.client.create_payload_index(
                collection_name=name,
                field_name="source",
                field_schema=models.PayloadSchemaType.KEYWORD,
            )

    def ensure_owl_collection(self, size: int) -> None:
        from qdrant_client.http import models

        name = settings.OWL_COLLECTION
        if self.client.collection_exists(name):
            current = _vector_size(self.client.get_collection(name))
            if current != size:
                raise QdrantUnavailableError(f"{name} holds {current}-d vectors and the export is {size}-d.")
            return
        self.client.create_collection(
            collection_name=name,
            vectors_config=models.VectorParams(size=size, distance=models.Distance.COSINE),
        )

    def owl_vector_size(self) -> int:
        if settings.OWL_VECTOR_SIZE:
            return int(settings.OWL_VECTOR_SIZE)
        try:
            info = self.client.get_collection(settings.OWL_COLLECTION)
        except Exception as exc:
            raise QdrantUnavailableError("Owl search is unavailable.") from exc
        size = _vector_size(info)
        if not size:
            raise QdrantUnavailableError("Owl search is unavailable.")
        return size

    def upsert(self, collection_name: str, points: list[Any], batch_size: int = 64) -> int:
        written = 0
        for start in range(0, len(points), batch_size):
            batch = points[start : start + batch_size]
            self.client.upsert(collection_name=collection_name, points=batch, wait=True)
            written += len(batch)
        return written

    def search_chetah(self, query: str, source: str, limit: int = 10) -> list[dict[str, Any]]:
        from qdrant_client.http import models

        text = query.strip()
        if not text:
            return []
        source_filter = models.Filter(must=[models.FieldCondition(key="source", match=models.MatchValue(value=source))])
        try:
            response = self.client.query_points(
                collection_name=settings.CHETAH_COLLECTION,
                prefetch=[
                    models.Prefetch(
                        query=models.TextQuery(text=text),
                        using=CHETAH_TITLE,
                        filter=source_filter,
                        limit=_PREFETCH_LIMIT,
                    ),
                    models.Prefetch(
                        query=models.TextQuery(text=text),
                        using=CHETAH_BODY,
                        filter=source_filter,
                        limit=_PREFETCH_LIMIT,
                    ),
                ],
                query=models.RrfQuery(rrf=models.Rrf(weights=[TITLE_WEIGHT, BODY_WEIGHT])),
                limit=limit,
                with_payload=True,
            )
        except QdrantUnavailableError:
            raise
        except Exception as exc:
            raise QdrantUnavailableError("Chetah search is unavailable.") from exc
        return [_public_payload(hit.payload) for hit in response.points]

    def search_owl(self, vector: list[float], limit: int) -> list[dict[str, Any]]:
        try:
            response = self.client.query_points(
                collection_name=settings.OWL_COLLECTION,
                query=vector,
                limit=limit,
                with_payload=True,
            )
        except Exception as exc:
            raise QdrantUnavailableError("Owl search is unavailable.") from exc
        rows = []
        for hit in response.points:
            row = dict(hit.payload or {})
            row.pop("embedding", None)
            row.pop("schema_version", None)
            if hit.id is not None:
                row.setdefault("uuid", str(hit.id))
            if hit.score is not None:
                row["similarity"] = float(hit.score)
            rows.append(row)
        return rows


def _vector_size(info: Any) -> int | None:
    vectors = info.config.params.vectors
    if vectors is None:
        return None
    if isinstance(vectors, dict):
        if not vectors:
            return None
        vectors = next(iter(vectors.values()))
    size = getattr(vectors, "size", None)
    return int(size) if size else None


def _public_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    row = dict(payload or {})
    row.pop("schema_version", None)
    row.pop("body", None)
    row.pop("source", None)
    return row


def make_client() -> Any:
    from qdrant_client import QdrantClient

    if not settings.QDRANT_URL:
        raise QdrantUnavailableError("QDRANT_URL is not set")
    return QdrantClient(url=settings.QDRANT_URL, api_key=settings.QDRANT_API_KEY, timeout=10)


_shared_store: QdrantStore | None = None


def get_store() -> QdrantStore:
    """One client per process. The first call reads QDRANT_URL."""
    global _shared_store
    if _shared_store is None:
        _shared_store = QdrantStore()
    return _shared_store
