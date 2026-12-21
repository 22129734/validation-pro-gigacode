import tempfile
import unittest
from pathlib import Path

from scripts.pilot_check import prepare_pilot


class PilotCheckTests(unittest.TestCase):
    def test_synthetic_absolute_case_can_be_ready_without_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            report = prepare_pilot(Path(temp), synthetic=True)
            self.assertEqual(report["status"], "READY")
            self.assertEqual(report["publish"], "MANUAL_CONFIRMATION_REQUIRED")

    def test_non_synthetic_pilot_is_blocked(self):
        with tempfile.TemporaryDirectory() as temp:
            report = prepare_pilot(Path(temp), synthetic=False)
            self.assertEqual(report["status"], "BLOCKED")
            self.assertIn("SYNTHETIC_FLAG_REQUIRED", report["findings"])


if __name__ == "__main__":
    unittest.main()
