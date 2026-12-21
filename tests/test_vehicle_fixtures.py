import hashlib
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from adapters.document_parse import parse_bytes
from adapters.inventory import scan_case
from adapters.zip_access import inspect_zip
from synthetic_data.generate import CASE_SIZES, MARKER, generate


class VehicleFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        area = tempfile.TemporaryDirectory()
        cls.addClassCleanup(area.cleanup)
        cls.root = Path(area.name).resolve()
        cls.output = cls.root / "first"
        cls.summary = generate(cls.output)

    def test_sizes_and_document_labels_cover_each_fixture(self):
        self.assertEqual(self.summary, (
            ("synthetic-vehicles-001", 1, 12),
            ("synthetic-vehicles-010", 10, 30),
            ("synthetic-vehicles-100", 100, 210),
        ))
        all_vins = set()
        for case_id, size, count in self.summary:
            with self.subTest(case_id=case_id):
                case, truth = self.load_case(case_id)
                self.assertEqual(truth["case_id"], case_id)
                self.assertTrue(truth["synthetic"])
                self.assertEqual((truth["schema_version"], truth["asset_count"]), (1, size))
                ids = {vehicle["id"] for vehicle in truth["vehicles"]}
                vins = {vehicle["vin"] for vehicle in truth["vehicles"]}
                self.assertEqual((len(ids), len(vins)), (size, size))
                self.assertTrue(all(re.fullmatch(r"000SYNTH[0-9]{9}", vin) for vin in vins))
                self.assertTrue(vins.isdisjoint(all_vins))
                all_vins.update(vins)
                documents = {doc["path"]: doc for doc in truth["documents"]}
                paths = {path.relative_to(case).as_posix() for path in case.rglob("*") if path.is_file()}
                self.assertEqual(paths, documents.keys())
                self.assertEqual(len(documents), count)
                for doc in documents.values():
                    self.assertLessEqual(set(doc["asset_ids"]), ids)
                    if doc["link_expectation"] == "SHARED":
                        self.assertEqual(set(doc["asset_ids"]), ids)
                contract, = [doc for doc in documents.values() if doc["document_type"] == "CONTRACT"]
                self.assertEqual({observation["value"] for observation in contract["observations"]}, vins)
        self.assertEqual(len(all_vins), sum(CASE_SIZES))

    def test_exact_duplicates_versions_conflicts_and_label_only_negative(self):
        for case_id, size, _ in self.summary:
            with self.subTest(case_id=case_id):
                _, truth = self.load_case(case_id)
                docs = {doc["path"]: doc for doc in truth["documents"]}
                duplicate, = [doc for doc in docs.values() if "duplicate_of" in doc]
                version, = [doc for doc in docs.values() if "version_of" in doc]
                self.assertEqual(duplicate["sha256"], docs[duplicate["duplicate_of"]]["sha256"])
                self.assertNotEqual(version["sha256"], docs[version["version_of"]]["sha256"])
                review = {doc["review_reasons"][0]: doc for doc in docs.values() if "review_reasons" in doc}
                conflict = review["VIN_CONFLICT"]
                first, second = [item["value"] for item in conflict["observations"]]
                self.assertEqual(sum(a != b for a, b in zip(first, second)), 1)
                self.assertEqual(conflict["link_expectation"], "REVIEW")
                if size > 1:
                    self.assertEqual(second, truth["vehicles"][1]["vin"])
                missing = review["VIN_MISSING"]
                self.assertNotIn("vin", {item["field"] for item in missing["observations"]})
                negative = docs["Материалы/ДКП.txt"]
                self.assertEqual(negative["document_type"], "UNKNOWN")
                self.assertFalse(negative["asset_ids"])

    def test_parsers_match_the_ground_truth_for_all_files(self):
        for case_id, _, _ in self.summary:
            case, truth = self.load_case(case_id)
            for doc in truth["documents"]:
                with self.subTest(case_id=case_id, path=doc["path"]):
                    data = (case / doc["path"]).read_bytes()
                    result = parse_bytes(data, case_id, doc["path"])
                    self.assertEqual(result.status, doc["expected_parse"])
                    self.assertEqual(result.source.media_type, doc["media_type"])
                    self.assertEqual(result.source.sha256, doc["sha256"])
                    if "expected_parse_issue" in doc:
                        self.assertIn(doc["expected_parse_issue"], {issue.code for issue in result.issues})
                    if "archive_members" in doc:
                        members = inspect_zip(io.BytesIO(data))
                        self.assertEqual(
                            [{"path": item.path, "sha256": item.sha256} for item in members],
                            doc["archive_members"],
                        )
                    if result.status == "PARSED":
                        self.assertTrue(any(MARKER in item.text for item in result.units))
                    for observation in doc["observations"]:
                        self.check_observation(result, observation)

    @unittest.skipUnless(os.name == "nt", "requires native Windows filesystem handles")
    def test_inventory_matches_hashes_and_reports_corrupt_archives(self):
        for case_id, _, _ in self.summary:
            with self.subTest(case_id=case_id):
                case, truth = self.load_case(case_id)
                inventory = scan_case(case, case_id)
                by_path = {item.relative_path: item for item in inventory.source_files}
                self.assertEqual(by_path.keys(), {doc["path"] for doc in truth["documents"]})
                for doc in truth["documents"]:
                    source = by_path[doc["path"]]
                    self.assertEqual((source.sha256, source.media_type), (doc["sha256"], doc["media_type"]))
                expected = {
                    (doc["path"], doc["expected_inventory_issue"])
                    for doc in truth["documents"] if "expected_inventory_issue" in doc
                }
                self.assertEqual({(item.key, item.code) for item in inventory.exceptions}, expected)

    def test_generation_is_byte_for_byte_reproducible_and_refuses_existing_targets(self):
        other = self.root / "second"
        self.assertEqual(generate(other), self.summary)
        expected = self.snapshot(self.output)
        self.assertEqual(self.snapshot(other), expected)
        with self.assertRaises(FileExistsError):
            generate(self.output)
        self.assertEqual(self.snapshot(self.output), expected)

    def load_case(self, case_id):
        bundle = self.output / case_id
        return bundle / "case", json.loads((bundle / "truth.json").read_text(encoding="utf-8"))

    def check_observation(self, result, observation):
        position = observation["position"]
        matches = [
            unit for unit in result.units
            if all(getattr(unit, key) == (tuple(value) if key == "xml_path" else value)
                   for key, value in position.items())
        ]
        unit, = matches
        if result.source.media_type == "text/plain":
            value = unit.text.partition(": ")[2]
        else:
            value = unit.text
        self.assertEqual(value, observation["value"])
        self.assertEqual(unit.location.source_id, result.source.id)

    @staticmethod
    def snapshot(root):
        return {
            path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()
        }
