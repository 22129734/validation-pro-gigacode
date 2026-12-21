"""Static, escaped HTML preview of a grouping plan."""

from html import escape

from core.grouping_plan import GroupingPlan


_STATUSES = {"READY": "План готов", "REVIEW": "Требуется проверка", "BLOCKED": "План заблокирован"}
_ACTIONS = {"COPY": "Копия", "DUPLICATE": "Точный дубль", "HOLD": "На проверку"}
_REASONS = {
    "OUTPUT_ROOT_UNSAFE": "Имя или тип папки результатов небезопасны",
    "OUTPUT_VERSION_EXISTS": "Каталог этой версии уже занят",
    "OUTPUT_PATH_UNVERIFIED": "Расположение папки результатов не удалось проверить",
    "INVENTORY_INCOMPLETE": "Инвентарь заявки не удалось полностью подтвердить",
    "DESTINATION_TOO_LONG": "Путь назначения превышает допустимую длину",
    "NO_DOCUMENTS": "В заявке нет доступных исходных файлов",
    "ZIP_REJECTED": "Архив не прошёл проверку",
    "VIN_CONFLICT": "Исходники содержат противоречащие VIN",
    "VIN_MISSING": "VIN отсутствует",
    "FORMAT_UNSUPPORTED": "Формат не поддерживается",
    "PARSE_ERROR": "Файл не удалось разобрать",
    "UNSAFE_EXTENSION": "Расширение не соответствует разрешённому формату копии",
}


def _reason(code: str) -> str:
    return _REASONS.get(code, code)


def render_grouping_plan(plan: GroupingPlan) -> str:
    assets = {asset.id: asset.key for asset in plan.assets}
    sources = {item.source_id: item.source_path for item in plan.entries}
    rows = []
    for item in plan.entries:
        notes = [_reason(code) for code in item.reasons]
        if item.duplicate_of is not None:
            notes.append(f"Экземпляр в плане — {sources.get(item.duplicate_of, item.duplicate_of)}")
        elif item.same_content_as is not None:
            notes.append(f"Те же байты у файла {sources.get(item.same_content_as, item.same_content_as)}")
        vins = ", ".join(assets.get(key, key) for key in item.asset_ids) or "—"
        cells = (
            item.source_path, _ACTIONS[item.action], item.category, item.destination or "—",
            vins, ". ".join(notes) or "—",
        )
        rows.append("<tr>" + "".join(f"<td>{escape(value)}</td>" for value in cells) + "</tr>")
    blockers = "".join(f"<li>{escape(_reason(code))}</li>" for code in plan.blockers)
    if blockers:
        blockers = f'<section><h2>Блокирующие замечания</h2><ul>{blockers}</ul></section>'
    issues = "".join(
        f"<li><span>{escape(item.key)}</span> — {escape(_reason(item.code))}. {escape(item.message)}</li>"
        for item in plan.inventory_issues
    )
    if issues:
        issues = f'<section><h2>Исключения инвентаризации</h2><ul>{issues}</ul></section>'
    counts = {action: sum(item.action == action for item in plan.entries) for action in _ACTIONS}
    body = "\n".join(rows) or '<tr><td colspan="6">Входных файлов для плана нет</td></tr>'
    return f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>План группировки Validation Pro</title>
<style>
body {{ margin: 0; background: #f5f7fa; color: #17273a; font: 1rem/1.5 system-ui, sans-serif; }}
main {{ max-width: 90rem; margin: auto; padding: 2rem clamp(1rem, 3vw, 3rem); }}
h1 {{ margin: 0 0 .4rem; font-size: clamp(1.6rem, 3vw, 2.4rem); }}
h2 {{ font-size: 1.15rem; margin: 0 0 .7rem; }}
section {{ margin: 1.25rem 0; padding: 1rem; background: white; border: 1px solid #d5dee9; border-radius: .4rem; }}
dl {{ display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: .3rem .9rem; margin: .8rem 0; }}
dt {{ font-weight: 650; }}
dd {{ margin: 0; overflow-wrap: anywhere; }}
ul {{ margin: 0; padding-left: 1.25rem; overflow-wrap: anywhere; }}
.table-wrap {{ overflow-x: auto; }}
table {{ border-collapse: collapse; width: 100%; min-width: 47rem; table-layout: fixed; font-size: .9rem; }}
th, td {{ padding: .6rem .5rem; border-bottom: 1px solid #dae2eb; text-align: left; vertical-align: top; overflow-wrap: anywhere; }}
th {{ background: #e7eef6; }}
tbody tr:nth-child(even) {{ background: #f7f9fc; }}
th:nth-child(2) {{ width: 6rem; }}
</style>
</head>
<body>
<main>
<h1>План группировки</h1>
<p>{escape(_STATUSES[plan.status])} · Копии {counts['COPY']} · Дубли {counts['DUPLICATE']} · На проверку {counts['HOLD']}</p>
<dl>
<dt>Заявка</dt><dd>{escape(plan.case_id)}</dd>
<dt>Папка версии</dt><dd>{escape(plan.package_path)}</dd>
<dt>ID плана</dt><dd>{escape(plan.id)}</dd>
</dl>
{blockers}
{issues}
<section>
<h2>Входные файлы</h2>
<div class="table-wrap">
<table>
<thead><tr><th scope="col">Источник</th><th scope="col">Действие</th><th scope="col">Группа</th>
<th scope="col">Назначение</th><th scope="col">VIN</th><th scope="col">Замечание</th></tr></thead>
<tbody>{body}</tbody>
</table>
</div>
</section>
</main>
</body>
</html>"""
