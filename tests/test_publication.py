import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from adapters.publish_case import publish_plan
from adapters.grouping_case import plan_case
from core.grouping_plan import build_grouping_plan
from core.publication import rejected_confirmation
from synthetic_data.generate import generate


ROOT = Path(__file__).resolve().parents[1]
VIN = "000SYNTH000001001"
PTS = f"Паспорт транспортного средства (ПТС)\nVIN: {VIN}\nМодель: Учебная"


def _snapshot(path):
    return {file.relative_to(path).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in path.rglob("*") if file.is_file()}


class PublicationTests(unittest.TestCase):
    def test_confirmation_mismatch_and_unready_plan_do_not_write(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp)
            (case / "sample.txt").write_text(PTS, encoding="utf-8")
            plan = plan_case(case, "synthetic")
            self.assertEqual(plan.status, "READY")
            before = _snapshot(case)
            rejected = publish_plan(case, "synthetic", plan, confirmation="wrong")
            self.assertEqual((rejected.status, rejected.blockers), ("REJECTED", ("PLAN_CONFIRMATION_MISMATCH",)))
            self.assertEqual(_snapshot(case), before)
            blocked = rejected_confirmation(plan, "PLAN_NOT_READY")
            self.assertEqual(blocked.status, "REJECTED")

    def test_publishes_to_new_version_and_preserves_input_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp)
            source = case / "sample.txt"
            source.write_text(PTS, encoding="utf-8")
            plan = plan_case(case, "synthetic")
            before = _snapshot(case)
            result = publish_plan(case, "synthetic", plan, confirmation=plan.id)
            self.assertEqual(result.status, "PUBLISHED", result.blockers)
            package = case / Path(result.package_path)
            self.assertTrue(package.is_dir())
            copied = [path for path in package.rglob("*") if path.is_file() and path.name != "manifest.json"]
            self.assertEqual(len(copied), 1)
            self.assertEqual(copied[0].read_bytes(), source.read_bytes())
            self.assertEqual(_snapshot(case).get("sample.txt"), before["sample.txt"])
            self.assertTrue((package / "manifest.json").is_file())
            self.assertFalse(any(path.name.startswith(".staging_") for path in package.parent.iterdir()))

    def test_plan_changes_after_input_edit_and_publication_refuses_it(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp)
            source = case / "sample.txt"
            source.write_text(PTS, encoding="utf-8")
            plan = plan_case(case, "synthetic")
            source.write_text(PTS + "\nРедакция: 2", encoding="utf-8")
            result = publish_plan(case, "synthetic", plan, confirmation=plan.id)
            self.assertEqual((result.status, result.blockers), ("REJECTED", ("PLAN_CHANGED",)))
            self.assertFalse((case / "Результат_обработки").exists())

    def test_publish_failure_removes_only_own_staging_and_keeps_inputs(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp)
            source = case / "sample.txt"
            source.write_text(PTS, encoding="utf-8")
            plan = plan_case(case, "synthetic")
            before = _snapshot(case)
            with patch("adapters.publish_case._copy_verified", side_effect=OSError("synthetic failure")):
                result = publish_plan(case, "synthetic", plan, confirmation=plan.id)
            self.assertEqual(result.status, "INCOMPLETE")
            self.assertIn("PUBLICATION_FAILED", result.blockers)
            self.assertEqual(_snapshot(case), before)
            result_root = case / "Результат_обработки"
            self.assertFalse(result_root.exists() and any(result_root.iterdir()))

    def test_existing_version_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp)
            (case / "sample.txt").write_text(PTS, encoding="utf-8")
            plan = plan_case(case, "synthetic")
            package = case / Path(plan.package_path)
            package.mkdir(parents=True)
            sentinel = package / "sentinel.txt"
            sentinel.write_bytes(b"synthetic sentinel")
            result = publish_plan(case, "synthetic", plan, confirmation=plan.id)
            self.assertEqual(result.status, "REJECTED")
            self.assertEqual(sentinel.read_bytes(), b"synthetic sentinel")

    def test_cli_returns_a_machine_readable_publication_result(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp)
            (case / "sample.txt").write_text(PTS, encoding="utf-8")
            command = [sys.executable, "-B", "-E", "-S", "-m", "app"]
            preview = subprocess.run(
                [*command, "plan", str(case), "--case-id", "synthetic", "--format", "json"],
                cwd=ROOT, capture_output=True, encoding="utf-8", timeout=15,
            )
            plan = json.loads(preview.stdout)
            published = subprocess.run(
                [*command, "publish", str(case), "--case-id", "synthetic", "--plan-id", plan["id"]],
                cwd=ROOT, capture_output=True, encoding="utf-8", timeout=15,
            )
            self.assertEqual(published.returncode, 0, published.stderr or published.stdout)
            self.assertEqual(json.loads(published.stdout)["status"], "PUBLISHED")


@unittest.skipUnless(os.name == "nt", "requires native Windows filesystem handles")
class SyntheticPublicationTests(unittest.TestCase):
    def test_unready_fixture_never_publishes_hold_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve() / "fixtures"
            case_id, _, _ = generate(root)[1]
            case = root / case_id / "case"
            plan = plan_case(case, case_id)
            self.assertEqual(plan.status, "REVIEW")
            result = publish_plan(case, case_id, plan, confirmation=plan.id)
            self.assertEqual(result.status, "REJECTED")
            self.assertFalse((case / "Результат_обработки").exists())
