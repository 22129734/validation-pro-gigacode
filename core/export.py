"""Safe tabular and card exports for a manifest."""

from __future__ import annotations

import csv
import io
import json
from html import escape

from .models import Manifest


def _cell(value) -> str:
    text = "" if value is None else str(value)
    if text[:1] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def registry_csv(manifest: Manifest) -> str:
    return _safe_csv(manifest)


def _safe_csv(manifest: Manifest) -> str:
    rows = [("record_type", "record_id", "case_id", "path", "status", "code", "message")]
    rows.extend(("source", item.id, item.case_id, item.relative_path, "", "", "") for item in manifest.source_files)
    rows.extend(("exception", item.id, item.case_id, item.key, "REVIEW", item.code, item.message) for item in manifest.exceptions)
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    for row in rows:
        writer.writerow(tuple(_cell(value) for value in row))
    return output.getvalue()


def registry_json(manifest: Manifest) -> str:
    return json.dumps({"schema_version": 1, "manifest_id": manifest.id, "records": [
        {"record_type": "source", "record_id": item.id, "case_id": item.case_id, "path": item.relative_path}
        for item in manifest.source_files
    ] + [
        {"record_type": "exception", "record_id": item.id, "case_id": item.case_id, "path": item.key,
         "status": "REVIEW", "code": item.code, "message": item.message}
        for item in manifest.exceptions
    ]}, ensure_ascii=False, sort_keys=True, indent=2)


def cards_html(manifest: Manifest) -> str:
    cards = []
    for item in manifest.source_files:
        cards.append(f"<article><h2>Источник</h2><dl><dt>ID</dt><dd>{escape(item.id)}</dd><dt>Путь</dt><dd>{escape(item.relative_path)}</dd><dt>Формат</dt><dd>{escape(item.media_type)}</dd></dl></article>")
    for item in manifest.exceptions:
        cards.append(f"<article><h2>Исключение</h2><dl><dt>ID</dt><dd>{escape(item.id)}</dd><dt>Код</dt><dd>{escape(item.code)}</dd><dt>Источник</dt><dd>{escape(item.key)}</dd><dt>Описание</dt><dd>{escape(item.message)}</dd></dl></article>")
    return "<!doctype html><html lang=\"ru\"><head><meta charset=\"utf-8\"><meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\"><title>Карточки Validation Pro</title></head><body><main><h1>Карточки заявки</h1>" + "".join(cards) + "</main></body></html>"
