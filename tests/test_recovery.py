import json
import tempfile
import unittest
from pathlib import Path

from core.recovery import inspect_staging, rollback_staging
from core.windows_names import RESULT_DIRECTORY


class RecoveryTests(unittest.TestCase):
    def test_inspects_and_rolls_back_only_owned_staging(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result_root = root / RESULT_DIRECTORY
            owned = result_root / ".staging_owned"
            foreign = result_root / ".staging_foreign"
            owned.mkdir(parents=True)
            foreign.mkdir()
            (owned / "manifest.json").write_text(json.dumps({"id": "plan-1"}), encoding="utf-8")
            (foreign / "manifest.json").write_text(json.dumps({"id": "plan-2"}), encoding="utf-8")
            self.assertEqual([item.plan_id for item in inspect_staging(root)], ["plan-2", "plan-1"])
            self.assertFalse(rollback_staging(root, ".staging_foreign", plan_id="plan-1"))
            self.assertTrue(rollback_staging(root, ".staging_owned", plan_id="plan-1"))
            self.assertTrue(foreign.exists())

    def test_rejects_path_traversal_and_unreadable_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / RESULT_DIRECTORY / ".staging_bad"
            target.mkdir(parents=True)
            self.assertEqual(inspect_staging(root)[0].status, "UNREADABLE")
            self.assertFalse(rollback_staging(root, "../outside", plan_id="x"))


if __name__ == "__main__":
    unittest.main()
