import unittest
from pathlib import Path

from scripts.transfer_manifest import eligible_files


class HandoverTests(unittest.TestCase):
    def test_required_handover_documents_exist(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("HANDOVER.md", "DEPLOYMENT.md", "SECURITY.md", "docs/SBOM.json"):
            self.assertTrue((root / name).is_file(), name)

    def test_transfer_manifest_excludes_runtime_secrets_and_artifacts(self):
        with self.subTest("repository files"):
            root = Path(__file__).resolve().parents[1]
            files = eligible_files(root)
            self.assertFalse(any(part in {".git", ".codex", "prompts", "models", "weights", "cache", "outputs"} for path in files for part in Path(path).parts))
            self.assertNotIn("VALIDATION_PRO_CODEX_START.md", files)


if __name__ == "__main__":
    unittest.main()
