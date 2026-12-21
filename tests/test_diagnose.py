import platform
import subprocess
import sys
import unittest
from pathlib import Path

from app.diagnostics import render_html


ROOT = Path(__file__).resolve().parents[1]


class DiagnoseTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", "-E", "-S", "-X", "utf8", "-m", "app", *args],
            cwd=ROOT,
            capture_output=True,
            encoding="utf-8",
            timeout=10,
        )

    def test_text_diagnosis_without_site_packages(self):
        result = self.run_cli("diagnose")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        expected_python = f"{platform.python_implementation()} {platform.python_version()}"
        self.assertIn(f"Python: {expected_python}", result.stdout)
        self.assertIn("Case folder access: Not checked", result.stdout)
        self.assertIn("OCR adapters: Tesseract", result.stdout)

    def test_static_html_diagnosis_without_site_packages(self):
        result = self.run_cli("diagnose", "--format", "html")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("<!doctype html>"))
        self.assertIn('<meta charset="utf-8">', result.stdout)
        self.assertIn("<title>Validation Pro diagnostics</title>", result.stdout)
        self.assertIn(f"{platform.python_implementation()} {platform.python_version()}", result.stdout)
        self.assertIn("Loopback server</th><td>Not checked", result.stdout)
        self.assertNotIn("<script", result.stdout)
        self.assertNotIn("https://", result.stdout)

    def test_html_escapes_diagnostic_values(self):
        report = render_html([("<label>", '<script>&"example"</script>')])
        self.assertIn("&lt;label&gt;", report)
        self.assertIn("&lt;script&gt;&amp;&quot;example&quot;&lt;/script&gt;", report)
        self.assertNotIn("<script>", report)

    def test_rejects_unknown_output_format(self):
        result = self.run_cli("diagnose", "--format", "xml")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("invalid choice", result.stderr)
