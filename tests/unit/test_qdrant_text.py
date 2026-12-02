from types import SimpleNamespace

import pytest

from scripts.load_qdrant import read_owl_jsonl
from src.chetah.service import search_v1, search_v2
from src.core.settings import settings
from src.owl.service import OwlService
from src.retrieval.chetah_documents import report_document, summary_document
from src.retrieval.qdrant_store import (
    CHETAH_SOURCE_REPORT,
    CHETAH_SOURCE_SUMMARY,
    QdrantStore,
    QdrantUnavailableError,
    chetah_point_id,
)


class Hit:
    def __init__(self, payload, score=0.4, point_id="abc"):
        self.payload = payload
        self.score = score
        self.id = point_id


class Response:
    def __init__(self, points):
        self.points = points


class RecordingClient:
    def __init__(self, exists=False, payload_schema=None, points=None, vector_size=4):
        self.exists = exists
        self.payload_schema = {} if payload_schema is None else payload_schema
        self.points = points or []
        self.vector_size = vector_size
        self.calls = []

    def collection_exists(self, name):
        self.calls.append(("exists", name))
        return self.exists

    def create_collection(self, **kwargs):
        self.calls.append(("create", kwargs))
        self.exists = True

    def get_collection(self, name):
        self.calls.append(("get", name))
        schema = self.payload_schema
        size = self.vector_size

        class Vectors:
            def __init__(self):
                self.size = size

        class Params:
            vectors = Vectors()

        class Config:
            params = Params()

        class Info:
            def __init__(self):
                self.payload_schema = schema
                self.config = Config()

        return Info()

    def create_payload_index(self, **kwargs):
        self.calls.append(("index", kwargs["field_name"], kwargs["field_schema"]))

    def query_points(self, **kwargs):
        self.calls.append(("query", kwargs))
        return Response(self.points)


def test_summary_and_report_documents_keep_title_and_body_apart():
    row = SimpleNamespace(
        Title="Shelter note",
        Date="2020-01-01",
        URL="http://example.test/shelter",
        cluster="camp",
        summary="Tents after the flood.",
    )
    summary = summary_document(row)
    assert summary is not None
    assert summary["id"] == chetah_point_id("summary", "http://example.test/shelter")
    assert summary["payload"]["title"] == "Shelter note"
    assert summary["payload"]["body"] == "Tents after the flood."
    assert summary["payload"]["source"] == CHETAH_SOURCE_SUMMARY
    assert "Tents after the flood." in summary["payload"]["summary_full"]

    report = report_document(
        "7",
        {
            "report_title": ["2 0 1 9", "Flood response"],
            "cleaned_text_content": "The river rose.",
            "summary": "Short",
            "organization_name": "Relief org",
        },
    )
    assert report is not None
    assert report["id"] == chetah_point_id("report", "7")
    assert report["id"] != summary["id"]
    assert report["payload"]["title"] == "2 0 1 9 Flood response"
    assert report["payload"]["body"] == "The river rose."
    assert report["payload"]["report_title"] == ["2 0 1 9", "Flood response"]
    assert report["payload"]["source"] == CHETAH_SOURCE_REPORT


def test_blank_seed_rows_are_skipped():
    assert summary_document(SimpleNamespace(Title=" ", Date="", URL="", cluster="", summary="")) is None
    assert report_document("1", {"report_title": [], "cleaned_text_content": "  ", "summary": ""}) is None


def test_chetah_search_fuses_title_and_body_with_the_title_weighted_higher(monkeypatch):
    monkeypatch.setattr(settings, "CHETAH_COLLECTION", "chetah_reports")
    client = RecordingClient(
        points=[Hit({"title": "Shelter note", "body": "secret", "source": "summary", "link": "http://example.test"})]
    )
    rows = QdrantStore(client).search_chetah("flood", CHETAH_SOURCE_SUMMARY)
    query = client.calls[-1][1]
    assert query["collection_name"] == "chetah_reports"
    assert [prefetch.using for prefetch in query["prefetch"]] == ["title", "body"]
    assert query["query"].rrf.weights == [2.0, 1.0]
    assert query["prefetch"][0].filter.must[0].key == "source"
    assert query["prefetch"][0].filter.must[0].match.value == "summary"
    assert rows == [{"title": "Shelter note", "link": "http://example.test"}]


def test_ensure_chetah_collection_creates_bm25_indexes_for_title_and_body():
    from qdrant_client.http import models

    client = RecordingClient()
    QdrantStore(client).ensure_chetah_collection()
    created = client.calls[1][1]
    assert created["vectors_config"] == {}
    indexed = {call[1]: call[2] for call in client.calls if call[0] == "index"}
    assert set(indexed) == {"title", "body", "source"}
    assert indexed["title"].scoring.type == models.TextScoringType.BM25
    assert indexed["body"].stemmer.language == models.SnowballLanguage.ENGLISH
    assert indexed["source"] == models.PayloadSchemaType.KEYWORD


def test_ensure_chetah_collection_leaves_existing_indexes_alone():
    client = RecordingClient(exists=True, payload_schema={"title": object(), "body": object(), "source": object()})
    QdrantStore(client).ensure_chetah_collection()
    assert [call[0] for call in client.calls] == ["exists", "get"]


def test_search_v1_qdrant_does_not_open_the_csv(monkeypatch):
    monkeypatch.setattr(settings, "CHETAH_BACKEND", "qdrant")

    def boom():
        raise AssertionError("csv loaded")

    monkeypatch.setattr("src.chetah.service.get_chetah_v1_data", boom)
    client = RecordingClient(points=[Hit({"title": "Shelter note", "summary_full": "Tents", "body": "Tents"})])
    monkeypatch.setattr("src.retrieval.qdrant_store.get_store", lambda: QdrantStore(client))
    assert search_v1("flood") == [{"title": "Shelter note", "summary_full": "Tents"}]


def test_search_v2_qdrant_returns_the_report_record(monkeypatch):
    monkeypatch.setattr(settings, "CHETAH_BACKEND", "qdrant")

    def boom():
        raise AssertionError("index loaded")

    monkeypatch.setattr("src.chetah.service.get_chetah_v2_data", boom)
    client = RecordingClient(
        points=[
            Hit({"report_title": ["Flood response"], "summary": "Short", "body": "The river rose.", "source": "report"})
        ]
    )
    monkeypatch.setattr("src.retrieval.qdrant_store.get_store", lambda: QdrantStore(client))
    assert search_v2("flood") == [{"report_title": ["Flood response"], "summary": "Short"}]
    assert client.calls[-1][1]["prefetch"][0].filter.must[0].match.value == "report"


def test_search_v1_qdrant_failure_does_not_fall_back_to_files(monkeypatch):
    monkeypatch.setattr(settings, "CHETAH_BACKEND", "qdrant")

    def boom():
        raise AssertionError("csv loaded")

    monkeypatch.setattr("src.chetah.service.get_chetah_v1_data", boom)

    class Broken:
        def search_chetah(self, *args, **kwargs):
            raise RuntimeError("cluster down")

    def broken_store():
        return Broken()

    monkeypatch.setattr("src.retrieval.qdrant_store.get_store", broken_store)
    with pytest.raises(QdrantUnavailableError):
        search_v1("flood")


def test_missing_qdrant_url_is_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "QDRANT_URL", None)
    monkeypatch.setattr("src.retrieval.qdrant_store._shared_store", None)
    with pytest.raises(QdrantUnavailableError):
        QdrantStore()


def test_owl_collection_is_float32_cosine_and_rejects_a_size_change():
    from qdrant_client.http import models

    client = RecordingClient()
    store = QdrantStore(client)
    store.ensure_owl_collection(4)
    params = client.calls[1][1]["vectors_config"]
    assert params.size == 4
    assert params.distance == models.Distance.COSINE
    assert params.datatype is None
    client.exists = True
    client.vector_size = 8
    with pytest.raises(QdrantUnavailableError):
        store.ensure_owl_collection(4)


async def test_ask_owl_qdrant_skips_postgres_and_reembeds_when_the_size_differs(monkeypatch):
    monkeypatch.setattr(settings, "OWL_BACKEND", "qdrant")
    monkeypatch.setattr(
        "src.owl.service.psycopg.connect", lambda **kwargs: (_ for _ in ()).throw(AssertionError("postgres"))
    )
    calls = []

    class Store:
        def owl_vector_size(self):
            return 2

        def search_owl(self, vector, limit):
            calls.append(vector)
            return [{"uuid": "abc", "title": "T", "combined_details": "c", "similarity": 1}]

    def store():
        return Store()

    monkeypatch.setattr("src.retrieval.qdrant_store.get_store", store)
    service = OwlService()

    async def embed(text, api_key=None, output_dimensionality=None):
        calls.append(output_dimensionality)
        if output_dimensionality == 2:
            return [3.0, 4.0]
        return [1.0, 0.0, 0.0]

    monkeypatch.setattr(service, "_get_gemini_embedding", embed)
    monkeypatch.setattr(service, "_call_gemini_safe", lambda *args, **kwargs: "answered")
    result = await service.ask_owl("help", api_key="k")
    assert calls[0] is None
    assert calls[1] == 2
    assert calls[2] == pytest.approx([0.6, 0.8])
    assert result["gemini"]["answer"] == "answered"
    assert result["data"][0]["uuid"] == "abc"


def test_read_owl_jsonl_strips_embeddings_and_rejects_mixed_sizes(tmp_path):
    path = tmp_path / "owl.jsonl"
    path.write_text(
        "\n".join(
            [
                '{"id": "a", "vector": [0.1, 0.2], "payload": {"title": "T", "embedding": [9]}}',
                "",
            ]
        ),
        encoding="utf-8",
    )
    size, points = read_owl_jsonl(path)
    assert size == 2
    assert points[0].payload["title"] == "T"
    assert "embedding" not in points[0].payload
    mismatch = tmp_path / "bad.jsonl"
    mismatch.write_text('{"id": 1, "vector": [1]}\n{"id": 2, "vector": [1, 2]}\n', encoding="utf-8")
    with pytest.raises(ValueError):
        read_owl_jsonl(mismatch)
