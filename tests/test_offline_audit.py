import tempfile
import unittest
from pathlib import Path

from core.offline_audit import audit_runtime_tree


class OfflineAuditTests(unittest.TestCase):
    def test_project_runtime_has_no_forbidden_network_clients(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(audit_runtime_tree(root), ())

    def test_reports_forbidden_client_in_runtime_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "core").mkdir()
            (root / "core" / "bad.py").write_text("import requests\n", encoding="utf-8")
            self.assertEqual(audit_runtime_tree(root), ("core/bad.py:requests",))


if __name__ == "__main__":
    unittest.main()
