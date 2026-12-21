import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path, PurePosixPath

from adapters.document_parse import parse_bytes
from adapters.grouping_case import plan_case
from core.grouping_plan import build_grouping_plan
from core.models import Asset, Manifest
from core.vehicle_extraction import extract_parsed
from core.vehicle_linking import link_vehicles
from core.windows_names import RESULT_DIRECTORY, valid_output_component, windows_name_key
from synthetic_data.generate import generate
from ui.grouping_report import render_grouping_plan


ROOT = Path(__file__).resolve().parents[1]
VIN = "000SYNTH000001001"
PTS = f"Паспорт транспортного средства (ПТС)\nVIN: {VIN}\nМодель: Учебная"


def _linkage(files):
    case = "synthetic-plan"
    parsed = [parse_bytes(text.encode(), case, path) for path, text in files.items()]
    inventory = Manifest(case, "synthetic/1", source_files=tuple(item.source for item in parsed))
    return link_vehicles(inventory, {item.source.id: extract_parsed(item) for item in parsed})


def _rows(plan):
    return {entry.source_path: entry for entry in plan.entries}


def _snapshot(path):
    return {file.relative_to(path).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in path.rglob("*") if file.is_file()}


class GroupingPlanTests(unittest.TestCase):
    def test_preserves_extensions_versions_and_exact_duplicates(self):
        files = {"first.TXT": PTS, "copy/another.txt": PTS, "version.txt": PTS + "\nРедакция: 2"}
        plan = build_grouping_plan(_linkage(files))
        entries = _rows(plan)
        first = entries["copy/another.txt"]
        second = entries["version.txt"]
        duplicate = entries["first.TXT"]
        self.assertEqual(plan.status, "READY")
        self.assertTrue(first.destination.endswith(f"/ТС_{VIN}/ПТС.txt"))
        self.assertTrue(second.destination.endswith(f"/ТС_{VIN}/ПТС_002.txt"))
        self.assertEqual((duplicate.action, duplicate.duplicate_of), ("DUPLICATE", first.source_id))
        self.assertIsNone(duplicate.destination)
        self.assertNotEqual(first.sha256, second.sha256)
        reversed_files = dict(reversed(list(files.items())))
        self.assertEqual(plan.to_json(), build_grouping_plan(_linkage(reversed_files)).to_json())

    def test_case_insensitive_collisions_keep_each_original_suffix(self):
        plan = build_grouping_plan(_linkage({"a.TXT": PTS, "b.txt": PTS + "\nРедакция: 2"}))
        first, second = plan.entries
        self.assertTrue(first.destination.endswith("/ПТС.TXT"))
        self.assertTrue(second.destination.endswith("/ПТС_002.txt"))
        keys = {tuple(map(windows_name_key, row.destination.split("/"))) for row in plan.entries}
        self.assertEqual(len(keys), 2)

    def test_unsafe_extension_is_held_even_if_the_content_matches_a_copy(self):
        plan = build_grouping_plan(_linkage({"a.cmd": PTS, "valid.txt": PTS}))
        unsafe, safe = plan.entries
        self.assertEqual(plan.status, "REVIEW")
        self.assertEqual((unsafe.action, unsafe.reasons), ("HOLD", ("UNSAFE_EXTENSION",)))
        self.assertIsNone(unsafe.destination)
        self.assertEqual(unsafe.same_content_as, safe.source_id)
        self.assertEqual(safe.action, "COPY")
        self.assertEqual(unsafe.sha256, safe.sha256)

    def test_windows_syntax_and_untrusted_asset_cannot_set_destination(self):
        for name in ("..", "CON.txt", "LPT¹.txt", "x:stream", "part\\other", "name.", " name", "x／y"):
            with self.subTest(name=name):
                self.assertFalse(valid_output_component(name))
        self.assertEqual(windows_name_key("ПТС.TXT"), windows_name_key("птс.txt"))
        linkage = _linkage({"sample.txt": PTS})
        bad = Asset(linkage.case_id, "../unsafe", "VEHICLE")
        doc, = linkage.documents
        plan = build_grouping_plan(replace(
            linkage, assets=(bad,), documents=(replace(doc, links=(replace(doc.links[0], asset_id=bad.id),)),),
        ))
        self.assertIsNone(plan.entries[0].destination)
        self.assertIn("UNSAFE_LINK_TARGET", plan.entries[0].reasons)
        limited = build_grouping_plan(linkage, max_relative_units=10)
        self.assertEqual(limited.status, "BLOCKED")
        self.assertIsNone(limited.entries[0].destination)
        self.assertIn("DESTINATION_TOO_LONG", limited.blockers)

    def test_html_escapes_all_user_text_and_has_no_raw_source_links(self):
        plan = build_grouping_plan(_linkage({"sample.txt": PTS}))
        entry = replace(plan.entries[0], source_path="<script>& synthetic.txt")
        report = render_grouping_plan(replace(plan, case_id='"<sample>"', entries=(entry,)))
        self.assertIn("&lt;script&gt;&amp; synthetic.txt", report)
        self.assertIn("&quot;&lt;sample&gt;&quot;", report)
        self.assertNotIn("<script>", report)
        self.assertNotIn("href=", report)
        self.assertIn("Content-Security-Policy", report)


@unittest.skipUnless(os.name == "nt", "requires native Windows filesystem handles")
class CaseGroupingTests(unittest.TestCase):
    def test_grouping_plan_covers_synthetic_cases_and_never_writes_to_them(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve() / "fixtures"
            for case_id, size, count in generate(root):
                with self.subTest(size=size):
                    bundle = root / case_id
                    case = bundle / "case"
                    truth = json.loads((bundle / "truth.json").read_text(encoding="utf-8"))
                    before = _snapshot(case)
                    plan = plan_case(case, case_id)
                    self.assertEqual(plan.status, "REVIEW")
                    self.assertEqual((len(plan.entries), len(plan.assets)), (count, size))
                    self.assertEqual(_snapshot(case), before)
                    self.assertFalse((case / RESULT_DIRECTORY).exists())
                    paths = set()
                    entries = _rows(plan)
                    for doc in truth["documents"]:
                        entry = entries[doc["path"]]
                        self.assertEqual(entry.sha256, doc["sha256"])
                        if entry.action == "COPY":
                            parts = PurePosixPath(entry.destination).parts
                            self.assertEqual(len(parts), 4)
                            self.assertEqual(parts[:2], PurePosixPath(plan.package_path).parts)
                            self.assertEqual(PurePosixPath(entry.destination).suffix,
                                             PurePosixPath(entry.source_path).suffix)
                            key = tuple(map(windows_name_key, parts))
                            self.assertNotIn(key, paths)
                            paths.add(key)
                        else:
                            self.assertIsNone(entry.destination)
                    self.assertEqual(entries["Общие/соглашение.txt"].category, "Общие_документы")
                    self.assertEqual(len(entries["Общие/соглашение.txt"].asset_ids), size)
                    self.assertEqual(entries["Материалы/копия.txt"].action, "DUPLICATE")
                    self.assertEqual(entries["Материалы/проверка-a.txt"].action, "HOLD")
                    self.assertEqual(entries["Архивы/фрагмент.zip"].reasons, ("ZIP_REJECTED",))

    def test_existing_version_is_blocked_but_unrelated_version_is_allowed(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp).resolve()
            (case / "sample.txt").write_text(PTS, encoding="utf-8")
            initial = plan_case(case, "synthetic")
            root = case / RESULT_DIRECTORY
            (root / "версия_другая").mkdir(parents=True)
            self.assertEqual(initial.to_json(), plan_case(case, "synthetic").to_json())
            version = PurePosixPath(initial.package_path).name.upper()
            (root / version).mkdir()
            blocked = plan_case(case, "synthetic")
            self.assertEqual(blocked.status, "BLOCKED")
            self.assertIn("OUTPUT_VERSION_EXISTS", blocked.blockers)
            self.assertIsNone(blocked.entries[0].destination)
            self.assertNotEqual(initial.id, blocked.id)

    def test_result_root_junction_is_blocked_without_following_it(self):
        with tempfile.TemporaryDirectory() as temp:
            area = Path(temp).resolve()
            case = area / "case"
            outside = area / "outside"
            case.mkdir()
            outside.mkdir()
            (case / "sample.txt").write_text(PTS, encoding="utf-8")
            marker = outside / "sentinel.txt"
            marker.write_bytes(b"synthetic outside")
            junction = case / RESULT_DIRECTORY
            command = subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
                capture_output=True, timeout=10,
            )
            self.assertEqual(command.returncode, 0, (command.stdout, command.stderr))
            try:
                blocked = plan_case(case, "synthetic")
                self.assertEqual(blocked.status, "BLOCKED")
                self.assertIn("OUTPUT_ROOT_UNSAFE", blocked.blockers)
                self.assertTrue(all(entry.destination is None for entry in blocked.entries))
                self.assertEqual(list(outside.iterdir()), [marker])
                self.assertEqual(marker.read_bytes(), b"synthetic outside")
            finally:
                junction.rmdir()

    def test_cli_json_and_html_share_the_same_plan_id(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp).resolve()
            (case / "sample.txt").write_text(PTS, encoding="utf-8")
            command = [sys.executable, "-B", "-E", "-S", "-m", "app", "plan", str(case),
                       "--case-id", "synthetic"]
            values = {}
            for output_format in ("json", "html"):
                result = subprocess.run(
                    [*command, "--format", output_format], cwd=ROOT, capture_output=True,
                    encoding="utf-8", timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
                values[output_format] = result.stdout
            plan = json.loads(values["json"])
            self.assertIn(plan["id"], values["html"])
            self.assertIn(plan["entries"][0]["destination"], values["html"])
            self.assertFalse((case / RESULT_DIRECTORY).exists())
