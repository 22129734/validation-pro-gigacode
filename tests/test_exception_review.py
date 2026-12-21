import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core.models import Evidence, EvidenceStatus, Exception as CaseException, Manifest, SourceFile, SourceLocation
from core.review import ReviewSet
from ui.exception_report import render_exception_queue


class ExceptionReviewTests(unittest.TestCase):
    def setUp(self):
        source = SourceFile("case", "scan.txt", "a" * 64, "text/plain")
        issue = CaseException("case", "VIN_MISSING", "scan.txt", "VIN отсутствует", source_ids=(source.id,))
        self.manifest = Manifest("case", "test/1", source_files=(source,), exceptions=(issue,))

    def test_html_shows_source_and_escapes_issue_text(self):
        report = render_exception_queue(self.manifest)
        self.assertIn("scan.txt", report)
        self.assertIn("VIN отсутствует", report)
        self.assertIn("Content-Security-Policy", report)
        self.assertNotIn("href=", report)

    def test_imports_only_decisions_for_this_manifest(self):
        issue = self.manifest.exceptions[0]
        decisions = ReviewSet.from_json(json.dumps({
            "schema_version": 1, "manifest_id": self.manifest.id,
            "decisions": [{"exception_id": issue.id, "action": "ACCEPT", "selected_value": "synthetic", "note": "checked"}],
        }), self.manifest)
        self.assertEqual(decisions.decisions[0].action, "ACCEPT")
        with self.assertRaises(ValueError):
            ReviewSet.from_json(json.dumps({"schema_version": 1, "manifest_id": "wrong", "decisions": []}), self.manifest)

    def test_cli_renders_template_and_validates_import(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            manifest_path = Path(temp) / "manifest.json"
            manifest_path.write_text(self.manifest.to_json(), encoding="utf-8")
            command = [sys.executable, "-B", "-E", "-S", "-m", "app", "review", str(manifest_path), "--format", "json"]
            result = subprocess.run(command, cwd=root, capture_output=True, encoding="utf-8", timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["manifest_id"], self.manifest.id)


if __name__ == "__main__":
    unittest.main()
