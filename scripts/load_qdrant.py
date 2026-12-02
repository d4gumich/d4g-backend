"""Load Owl and Chetah collections into Qdrant.

Creates chetah_reports and owl_reports when asked. career_rag is not modified.
Owl vectors stay float32. This script does not enable TurboQuant.

Chetah points come from the CSV and doc_table.json. The running API does not
read those files after this load. Owl points come from a local JSONL export.
This script does not connect to Postgres and does not print the cluster URL
or the API key. One object per line:

    {"id": "<uuid-or-integer>", "vector": [0.1, 0.2], "payload": {"title": "Report"}}

The first vector's length is the collection size. A later line with a
different length stops the load. Leave OWL_BACKEND and CHETAH_BACKEND at
their defaults until the load has succeeded.

    uv run python scripts/load_qdrant.py --chetah
    uv run python scripts/load_qdrant.py --owl-jsonl exports/owl.jsonl

Rerunning replaces points with the same ids. Take a Qdrant snapshot after the
load. The free cluster can be deleted after a long idle period, and the
snapshot is the rebuild source.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def read_owl_jsonl(path: Path) -> tuple[int, list]:
    from qdrant_client.http import models

    from src.retrieval.qdrant_store import SCHEMA_VERSION

    points = []
    size: int | None = None
    for line_number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        record = json.loads(raw)
        vector = record.get("vector")
        if not isinstance(vector, list) or not vector:
            raise ValueError(f"{path}:{line_number} is missing a vector")
        if size is None:
            size = len(vector)
        elif len(vector) != size:
            raise ValueError(f"{path}:{line_number} has {len(vector)} dimensions, expected {size}")
        payload = dict(record.get("payload") or {})
        payload.pop("embedding", None)
        payload["schema_version"] = SCHEMA_VERSION
        point_id = record.get("id")
        if point_id is None:
            point_id = str(uuid.uuid4())
        points.append(
            models.PointStruct(
                id=point_id if isinstance(point_id, int) else str(point_id), vector=vector, payload=payload
            )
        )
    if size is None:
        raise ValueError(f"{path} has no vectors")
    return size, points


def chetah_points(documents: list[dict]) -> list:
    from qdrant_client.http import models

    return [models.PointStruct(id=document["id"], payload=document["payload"]) for document in documents]


def main(argv: list[str] | None = None) -> int:
    from src.core.settings import settings
    from src.retrieval.chetah_documents import load_chetah_documents
    from src.retrieval.qdrant_store import QdrantStore

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chetah", action="store_true", help="Load the Chetah seed into chetah_reports")
    parser.add_argument("--owl-jsonl", type=Path, help="Load an Owl JSONL export into owl_reports")
    args = parser.parse_args(argv)
    if not args.chetah and args.owl_jsonl is None:
        parser.error("Pass --chetah, --owl-jsonl, or both.")

    store = QdrantStore()
    if args.owl_jsonl is not None:
        size, points = read_owl_jsonl(args.owl_jsonl)
        store.ensure_owl_collection(size)
        written = store.upsert(settings.OWL_COLLECTION, points, batch_size=32)
        print(f"{settings.OWL_COLLECTION}: {written} points, {size} dimensions")
    if args.chetah:
        summaries, reports = load_chetah_documents()
        store.ensure_chetah_collection()
        summary_n = store.upsert(settings.CHETAH_COLLECTION, chetah_points(summaries))
        report_n = store.upsert(settings.CHETAH_COLLECTION, chetah_points(reports))
        print(f"{settings.CHETAH_COLLECTION}: {summary_n} summary points, {report_n} report points")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
