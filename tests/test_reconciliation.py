import unittest

from core.models import Document, Evidence, EvidenceStatus, Manifest, SourceFile, SourceLocation
from core.reconciliation import reconcile_field


class ReconciliationTests(unittest.TestCase):
    def _manifest(self, values):
        source = SourceFile("case", "doc.txt", "a" * 64, "text/plain")
        document = Document((source.id,), "PTS", "test/1")
        evidence = tuple(Evidence(document.id, "VIN", SourceLocation(source.id, page=index), "OCR", "1", original=value, normalized=value, status=EvidenceStatus.EXTRACTED) for index, value in enumerate(values, 1))
        return Manifest("case", "test/1", source_files=(source,), documents=(document,), evidence=evidence)

    def test_conflict_keeps_all_values_and_sources_in_manager_draft(self):
        result = reconcile_field(self._manifest(("VIN-A", "VIN-B")), "VIN")
        self.assertEqual((result.status, result.value, set(result.alternatives)), ("CONFLICT", None, {"VIN-A", "VIN-B"}))
        self.assertTrue(all(evidence_id in result.manager_draft() for evidence_id in result.evidence_ids))

    def test_single_value_passes_and_missing_is_unknown(self):
        self.assertEqual(reconcile_field(self._manifest(("VIN-A",)), "VIN").status, "PASS")
        self.assertEqual(reconcile_field(self._manifest(("VIN-A",)), "MODEL").status, "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
