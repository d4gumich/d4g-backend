"""Build Chetah points from the on-disk seed.

The loader reads these files once. Search does not. A summary point is one
clustered CSV row. A report point is one doc_table record. Both carry a title
field and a body field so the BM25 indexes have text to score.
"""

from __future__ import annotations

from typing import Any

from src.retrieval.qdrant_store import (
    CHETAH_BODY,
    CHETAH_SOURCE_REPORT,
    CHETAH_SOURCE_SUMMARY,
    CHETAH_TITLE,
    SCHEMA_VERSION,
    chetah_point_id,
)


def _text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _title_text(value: object) -> str:
    if isinstance(value, list):
        return " ".join(_text(part) for part in value if _text(part))
    return _text(value)


def summary_document(row: Any) -> dict[str, Any] | None:
    title = _text(getattr(row, "Title", None))
    body = _text(getattr(row, "summary", None))
    link = _text(getattr(row, "URL", None))
    if not title and not body:
        return None
    key = link or title
    payload = {
        CHETAH_TITLE: title,
        CHETAH_BODY: body,
        "date": _text(getattr(row, "Date", None)),
        "link": link,
        "cluster": _text(getattr(row, "cluster", None)),
        "summary_short": body[:450],
        "summary_full": body,
        "source": CHETAH_SOURCE_SUMMARY,
        "schema_version": SCHEMA_VERSION,
    }
    return {"id": chetah_point_id(CHETAH_SOURCE_SUMMARY, key), "payload": payload}


def report_document(doc_id: object, record: dict[str, Any]) -> dict[str, Any] | None:
    title = _title_text(record.get("report_title"))
    body = _text(record.get("cleaned_text_content")) or _text(record.get("summary"))
    if not title and not body:
        return None
    payload = dict(record)
    payload[CHETAH_TITLE] = title
    payload[CHETAH_BODY] = body
    payload["source"] = CHETAH_SOURCE_REPORT
    payload["schema_version"] = SCHEMA_VERSION
    return {"id": chetah_point_id(CHETAH_SOURCE_REPORT, str(doc_id)), "payload": payload}


def load_chetah_documents() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read the CSV and doc_table.json. Does not open Qdrant."""
    import json
    from pathlib import Path

    import pandas as pd

    from src.core.settings import settings

    root = Path(__file__).resolve().parents[2]
    frame = pd.read_csv(root / settings.CHETAH_DATASET_PATH)
    summaries = []
    for row in frame.itertuples(index=False):
        document = summary_document(row)
        if document is not None:
            summaries.append(document)
    with (root / settings.CHETAH_DOC_PATH).open(encoding="utf-8") as handle:
        docs = json.load(handle)
    reports = []
    for doc_id, record in docs.items():
        document = report_document(doc_id, record)
        if document is not None:
            reports.append(document)
    return summaries, reports
