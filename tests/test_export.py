import csv
import io
import json
import unittest

from core.export import cards_html, registry_csv, registry_json
from core.models import Exception as CaseException, Manifest, SourceFile


class ExportTests(unittest.TestCase):
    def setUp(self):
        source = SourceFile("case", "=unsafe.txt", "a" * 64, "text/plain")
        issue = CaseException("case", "REVIEW", "=unsafe.txt", "<script>alert(1)</script>", source_ids=(source.id,))
        self.manifest = Manifest("case", "test/1", source_files=(source,), exceptions=(issue,))

    def test_csv_neutralizes_formula_values(self):
        rows = list(csv.reader(io.StringIO(registry_csv(self.manifest))))
        self.assertEqual(rows[1][3], "'=unsafe.txt")
        self.assertEqual(rows[2][6], "<script>alert(1)</script>")

    def test_json_and_html_escape_or_structure_user_values(self):
        exported = json.loads(registry_json(self.manifest))
        self.assertEqual(exported["manifest_id"], self.manifest.id)
        report = cards_html(self.manifest)
        self.assertIn("&lt;script&gt;", report)
        self.assertNotIn("<script>", report)


if __name__ == "__main__":
    unittest.main()
