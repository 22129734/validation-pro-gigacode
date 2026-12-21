"""G1 end-to-end CLI workflow on a synthetic single-vehicle case."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
VIN = "000SYNTH000001001"
PTS = (
    "СИНТЕТИЧЕСКИЕ ДАННЫЕ\n"
    "ПАСПОРТ ТРАНСПОРТНОГО СРЕДСТВА (ПТС)\n"
    f"VIN: {VIN}\n"
    "Модель: Учебная\n"
)


def _run(*arguments, cwd):
    command = [sys.executable, "-B", "-E", "-S", "-m", "app", *arguments]
    return subprocess.run(command, cwd=cwd, capture_output=True, encoding="utf-8", timeout=20)


@unittest.skipUnless(os.name == "nt", "requires native Windows filesystem handles")
class G1WorkflowTests(unittest.TestCase):
    def test_scan_plan_review_publish_preserves_input(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp).resolve()
            source = case / "ПТС.txt"
            source.write_text(PTS, encoding="utf-8", newline="")
            before = hashlib.sha256(source.read_bytes()).hexdigest()

            scanned = _run("scan", str(case), "--case-id", "g1-synthetic", cwd=ROOT)
            self.assertEqual(scanned.returncode, 0, scanned.stderr or scanned.stdout)
            manifest = json.loads(scanned.stdout)
            self.assertEqual(len(manifest["source_files"]), 1)

            preview = _run(
                "plan", str(case), "--case-id", "g1-synthetic", "--format", "json", cwd=ROOT,
            )
            self.assertEqual(preview.returncode, 0, preview.stderr or preview.stdout)
            plan = json.loads(preview.stdout)
            self.assertEqual(plan["status"], "READY")

            review = _run(
                "plan", str(case), "--case-id", "g1-synthetic", "--format", "html", cwd=ROOT,
            )
            self.assertEqual(review.returncode, 0, review.stderr or review.stdout)
            self.assertIn(plan["id"], review.stdout)
            self.assertIn("Content-Security-Policy", review.stdout)

            published = _run(
                "publish", str(case), "--case-id", "g1-synthetic",
                "--plan-id", plan["id"], cwd=ROOT,
            )
            self.assertEqual(published.returncode, 0, published.stderr or published.stdout)
            result = json.loads(published.stdout)
            self.assertEqual(result["status"], "PUBLISHED")
            package = case / Path(result["package_path"])
            self.assertTrue(package.is_dir())
            self.assertTrue((package / "manifest.json").is_file())
            copies = [path for path in package.rglob("*") if path.is_file() and path.name != "manifest.json"]
            self.assertEqual(len(copies), 1)
            self.assertEqual(copies[0].read_bytes(), source.read_bytes())
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()
