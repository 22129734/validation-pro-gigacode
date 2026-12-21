"""Escaped static HTML queue for manual exception review."""

from html import escape

from core.models import Manifest
from core.review import ReviewSet


def render_exception_queue(manifest: Manifest) -> str:
    sources = {item.id: item.relative_path for item in manifest.source_files}
    evidence = {item.id: item for item in manifest.evidence}
    rows = []
    for issue in manifest.exceptions:
        paths = ", ".join(sources.get(item, item) for item in issue.source_ids) or "—"
        alternatives = []
        for evidence_id in issue.evidence_ids:
            item = evidence.get(evidence_id)
            if item is not None:
                alternatives.extend(str(value) for value in item.alternatives)
        rows.append("<tr>" + "".join(
            f"<td>{escape(value)}</td>" for value in (
                issue.id, issue.code, issue.message, paths, ", ".join(alternatives) or "—",
            )
        ) + "</tr>")
    body = "\n".join(rows) or '<tr><td colspan="5">Исключений нет</td></tr>'
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'>
<title>Очередь исключений Validation Pro</title>
<style>body{{margin:0;background:#f5f7fa;color:#17273a;font:1rem/1.5 system-ui,sans-serif}}main{{max-width:90rem;margin:auto;padding:2rem}}table{{border-collapse:collapse;width:100%;table-layout:fixed}}th,td{{padding:.6rem;border-bottom:1px solid #dae2eb;text-align:left;vertical-align:top;overflow-wrap:anywhere}}th{{background:#e7eef6}}.wrap{{overflow-x:auto}}</style></head>
<body><main><h1>Очередь исключений</h1><p>Заявка: {escape(manifest.case_id)} · ID манифеста: {escape(manifest.id)}</p>
<div class="wrap"><table><thead><tr><th>ID</th><th>Код</th><th>Описание</th><th>Источники</th><th>Альтернативы</th></tr></thead><tbody>{body}</tbody></table></div>
</main></body></html>"""


def review_template(manifest: Manifest) -> str:
    return ReviewSet(manifest.id, tuple()).to_json()
