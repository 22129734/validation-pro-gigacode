import os
import platform
import sys
from html import escape
from importlib.util import find_spec

from adapters.ocr import tesseract_availability


def collect_diagnostics() -> list[tuple[str, str]]:
    cpu_count = os.cpu_count()
    return [
        ("Python", f"{platform.python_implementation()} {platform.python_version()}"),
        ("Platform", f"{sys.platform} ({platform.machine() or 'unknown architecture'})"),
        ("Logical CPUs", str(cpu_count) if cpu_count is not None else "Unknown"),
        ("pip module", "Detected" if find_spec("pip") is not None else "Not detected"),
        ("Case folder access", "Not checked"),
        ("Loopback server", "Not checked"),
        ("OCR adapters", _ocr_summary()),
    ]


def _ocr_summary() -> str:
    result = tesseract_availability()
    if result.status == "AVAILABLE":
        return f"Tesseract {result.version or 'available'}"
    return f"Tesseract unavailable ({result.detail or 'unknown reason'})"


def render_html(rows: list[tuple[str, str]]) -> str:
    items = "\n".join(
        f"    <tr><th scope=\"row\">{escape(label)}</th><td>{escape(value)}</td></tr>"
        for label, value in rows
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Validation Pro diagnostics</title>
  <style>
    body {{ font: 1rem/1.5 system-ui, sans-serif; margin: 2rem auto; max-width: 46rem; padding: 0 1rem; }}
    table {{ border-collapse: collapse; width: 100%; }}
    th, td {{ border-bottom: 1px solid #aaa; padding: .6rem; text-align: left; }}
  </style>
</head>
<body>
  <main>
    <h1>Validation Pro diagnostics</h1>
    <p>These observations describe the environment that ran the command.</p>
    <table aria-label="Local environment">
{items}
    </table>
  </main>
</body>
</html>"""
