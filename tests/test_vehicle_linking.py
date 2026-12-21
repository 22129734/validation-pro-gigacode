import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from adapters.document_parse import parse_bytes
from adapters.vehicle_case import link_case
from core.models import Manifest
from core.vehicle_extraction import extract_parsed
from core.vehicle_linking import link_vehicles
from synthetic_data.generate import generate


ROOT = Path(__file__).resolve().parents[1]
VIN_ONE = "000SYNTH000001001"
VIN_TWO = "000SYNTH000001002"
_PTS = "Паспорт транспортного средства (ПТС)\n"
_STS = "Свидетельство о регистрации транспортного средства (СТС)\n"
_CONTRACT = "Договор купли-продажи транспортных средств (ДКП)\n"


def _identity(prefix, vin, model="Учебная модель"):
    return f"{prefix}VIN: {vin}\nМодель: {model}"


def _inputs(files, case_id="synthetic-linking"):
    parsed = [parse_bytes(text.encode(), case_id, path) for path, text in files.items()]
    inventory = Manifest(case_id, "synthetic/1", source_files=tuple(item.source for item in parsed))
    return inventory, {item.source.id: extract_parsed(item) for item in parsed}


def _by_path(result):
    source_paths = {source.id: source.relative_path for source in result.sources}
    return {source_paths[item.document.source_ids[0]]: item for item in result.documents}


class VehicleLinkingTests(unittest.TestCase):
    def test_exact_vins_create_separate_assets_for_similar_vehicles(self):
        files = {
            "first.txt": _identity(_PTS, VIN_ONE),
            "second.txt": _identity(_STS, VIN_TWO),
            "copy.txt": _identity(_STS, VIN_ONE),
        }
        inventory, records = _inputs(files)
        result = link_vehicles(inventory, records)
        self.assertEqual(result.status, "LINKED")
        assets = {asset.key: asset for asset in result.assets}
        self.assertEqual(set(assets), {VIN_ONE, VIN_TWO})
        documents = _by_path(result)
        self.assertEqual({name: document.links[0].asset_id for name, document in documents.items()}, {
            "first.txt": assets[VIN_ONE].id, "copy.txt": assets[VIN_ONE].id, "second.txt": assets[VIN_TWO].id,
        })
        self.assertEqual(len(assets[VIN_ONE].document_ids), 2)
        for document in documents.values():
            obs_ids = {observation.id for observation in document.observations}
            self.assertLessEqual(set(document.links[0].vin_observation_ids), obs_ids)
        self.assertEqual(link_vehicles(*_inputs(dict(reversed(list(files.items()))))).to_json(), result.to_json())
        self.assertNotEqual(link_vehicles(*_inputs(files, "other-case")).assets[0].id, result.assets[0].id)

    def test_shared_contract_has_one_link_per_position_and_never_uses_prefix(self):
        files = {
            "registry.csv": f"Код ТС;Модель;VIN\n0001;Учебная модель;{VIN_ONE}\n0002;Учебная модель;{VIN_TWO}",
            "contract.txt": (f"{_CONTRACT}VIN позиции 1: {VIN_ONE}\nVIN позиции 2: {VIN_TWO}"
                             f"\nVIN позиции 3: {VIN_ONE[:-1]}"),
            "unlisted.txt": _identity(_PTS, VIN_ONE[:-1] + "3"),
        }
        result = link_vehicles(*_inputs(files))
        assets = {asset.key: asset.id for asset in result.assets}
        documents = _by_path(result)
        shared = documents["contract.txt"]
        self.assertEqual(shared.status, "PARTIAL")
        self.assertEqual([(link.scope.contract_position, link.asset_id) for link in shared.links], [
            (1, assets[VIN_ONE]), (2, assets[VIN_TWO]),
        ])
        self.assertEqual([(issue.scope.contract_position, issue.code) for issue in shared.issues],
                         [(3, "VIN_PARTIAL")])
        self.assertFalse(documents["unlisted.txt"].links)
        self.assertEqual(documents["unlisted.txt"].issues[0].code, "VIN_NOT_IN_REGISTRY")

    def test_conflicting_titles_and_ungrouped_vin_stay_unlinked(self):
        files = {
            "primary.txt": _identity(_PTS, VIN_ONE),
            "mixed.txt": f"{_PTS}{_STS}VIN: {VIN_ONE}",
            "ambiguous.txt": f"{_CONTRACT}VIN: {VIN_ONE}\nVIN: {VIN_TWO}",
            "unknown.txt": "Памятка. Учебная модель.",
        }
        result = link_vehicles(*_inputs(files))
        documents = _by_path(result)
        self.assertEqual([asset.key for asset in result.assets], [VIN_ONE])
        for path, code in (("mixed.txt", "CONFLICTING_TYPES"), ("ambiguous.txt", "VIN_CONFLICT"),
                           ("unknown.txt", "INSUFFICIENT_EVIDENCE")):
            with self.subTest(path=path):
                self.assertFalse(documents[path].links)
                self.assertIn(code, {issue.code for issue in documents[path].issues})

    def test_duplicate_vin_rows_and_reused_registry_codes_do_not_seed_assets(self):
        for rows in (
            f"0001;Учебная;{VIN_ONE}\n0002;Учебная;{VIN_ONE}",
            f"0001;Учебная;{VIN_ONE}\n0001;Учебная;{VIN_TWO}",
            f"0001;Учебная;{VIN_ONE}\n0002;;{VIN_ONE}",
            f"0001;Учебная;{VIN_ONE}\n0001;;{VIN_TWO}",
        ):
            with self.subTest(rows=rows):
                files = {"registry.csv": f"Код ТС;Модель;VIN\n{rows}", "primary.txt": _identity(_PTS, VIN_ONE)}
                result = link_vehicles(*_inputs(files))
                self.assertFalse(result.assets)
                self.assertTrue(all(not doc.links for doc in result.documents))
                self.assertIn("AMBIGUOUS_VIN", {issue.code for item in result.documents for issue in item.issues})

    def test_conflicting_registry_row_withholds_the_claimed_vins(self):
        files = {
            "registry.csv": (f"Код ТС;Модель;VIN;VIN номер\n0001;Учебная;{VIN_ONE};{VIN_ONE}\n"
                             f"0002;Учебная;{VIN_ONE};{VIN_TWO}"),
            "primary.txt": _identity(_PTS, VIN_ONE, "Учебная"),
        }
        result = link_vehicles(*_inputs(files))
        self.assertFalse(result.assets)
        self.assertFalse(_by_path(result)["primary.txt"].links)
        self.assertEqual(_by_path(result)["primary.txt"].issues[0].code, "AMBIGUOUS_VIN")

    def test_exact_vin_with_incompatible_identity_fields_stays_in_review(self):
        files = {
            "registry.csv": f"VIN;Модель\n{VIN_ONE};Исходная",
            "mismatch.txt": _identity(_PTS, VIN_ONE, "Другая"),
        }
        result = link_vehicles(*_inputs(files))
        mismatch = _by_path(result)["mismatch.txt"]
        self.assertFalse(mismatch.links)
        issue, = mismatch.issues
        self.assertEqual(issue.code, "IDENTITY_DETAILS_CONFLICT")
        self.assertEqual(issue.candidate_asset_ids, (result.assets[0].id,))
        self.assertEqual(len(issue.observation_ids), 2)
        ambiguous = link_vehicles(*_inputs({
            "first.txt": _identity(_PTS, VIN_ONE, "Первая"),
            "second.txt": _identity(_STS, VIN_ONE, "Вторая"),
        }))
        self.assertFalse(ambiguous.assets)

    def test_conflict_between_documents_when_registry_omits_the_field(self):
        files = {
            "registry.csv": f"VIN;Модель\n{VIN_ONE};Учебная модель",
            "first.txt": _identity(_PTS, VIN_ONE) + "\nГод выпуска: 2020",
            "second.txt": _identity(_STS, VIN_ONE) + "\nГод выпуска: 2021",
            "contract.txt": f"{_CONTRACT}VIN позиции 1: {VIN_ONE}",
        }
        result = link_vehicles(*_inputs(files))
        documents = _by_path(result)
        self.assertEqual(len(result.assets), 1)
        self.assertEqual(result.status, "REVIEW")
        for path in ("first.txt", "second.txt"):
            self.assertFalse(documents[path].links)
            self.assertEqual(documents[path].issues[0].code, "CROSS_DOCUMENT_CONFLICT")
        self.assertTrue(documents["registry.csv"].links)
        self.assertTrue(documents["contract.txt"].links)

    def test_contract_cannot_create_an_asset_without_an_identity_source(self):
        result = link_vehicles(*_inputs({"contract.txt": f"{_CONTRACT}VIN позиции 1: {VIN_ONE}"}))
        self.assertFalse(result.assets)
        self.assertFalse(result.documents[0].links)
        self.assertEqual(result.documents[0].issues[0].code, "NO_IDENTITY_SOURCE")

    def test_incomplete_registry_does_not_authorize_fallback_assets(self):
        for registry in ("VIN;Модель\n", "VIN;Модель\n;Учебная модель"):
            result = link_vehicles(*_inputs({
                "registry.csv": registry,
                "primary.txt": _identity(_PTS, VIN_ONE),
            }))
            self.assertFalse(result.assets)
            primary = _by_path(result)["primary.txt"]
            self.assertFalse(primary.links)
            self.assertEqual(primary.issues[0].code, "VIN_NOT_IN_REGISTRY")

    def test_extraction_from_another_case_blocks_automatic_links(self):
        files = {"primary.txt": _identity(_PTS, VIN_ONE)}
        inventory, records = _inputs(files)
        _, foreign = _inputs(files, "foreign")
        source_id, = records
        value, = foreign.values()
        linkage = link_vehicles(inventory, {source_id: value})
        self.assertFalse(linkage.assets)
        self.assertIn("SOURCE_MISMATCH", {issue.code for issue in linkage.documents[0].issues})
        with self.assertRaisesRegex(ValueError, "outside"):
            link_vehicles(inventory, foreign)


@unittest.skipUnless(os.name == "nt", "requires native Windows filesystem handles")
class LinkCaseTests(unittest.TestCase):
    def test_links_all_fixture_sizes_to_ground_truth(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve() / "fixtures"
            for case_id, size, _ in generate(root):
                with self.subTest(size=size):
                    bundle = root / case_id
                    truth = json.loads((bundle / "truth.json").read_text(encoding="utf-8"))
                    expected_vins = {vehicle["id"]: vehicle["vin"] for vehicle in truth["vehicles"]}
                    result = link_case(bundle / "case", case_id)
                    self.assertEqual(result.status, "REVIEW")
                    self.assertEqual(len(result.assets), size)
                    vin_by_id = {asset.id: asset.key for asset in result.assets}
                    by_path = _by_path(result)
                    for doc in truth["documents"]:
                        actual_vins = {vin_by_id[link.asset_id] for link in by_path[doc["path"]].links}
                        expected = (
                            {expected_vins[item] for item in doc["asset_ids"]}
                            if doc["link_expectation"] in {"SHARED", "INDIVIDUAL"} else set()
                        )
                        self.assertEqual(actual_vins, expected, doc["path"])

    def test_change_between_inventory_and_parsing_prevents_automatic_links(self):
        from adapters.inventory import scan_open_case

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source = root / "primary.txt"
            source.write_text(_identity(_PTS, VIN_ONE), encoding="utf-8")
            (root / "second.txt").write_text(_identity(_STS, VIN_TWO), encoding="utf-8")

            for new_content, code in ((_identity(_PTS, VIN_TWO), "ENTRY_CHANGED"),
                                      ("synthetic" * 50, "INPUT_UNREADABLE")):
                with self.subTest(code=code):
                    source.write_text(_identity(_PTS, VIN_ONE), encoding="utf-8")

                    def scan_then_change(case, case_id):
                        snapshot = scan_open_case(case, case_id)
                        source.write_text(new_content, encoding="utf-8")
                        return snapshot

                    with (
                        patch("adapters.vehicle_case.scan_open_case", side_effect=scan_then_change),
                        patch("adapters.document_parse.MAX_BYTES", 250),
                    ):
                        result = link_case(root, "synthetic-race")
                    self.assertFalse(result.assets)
                    self.assertTrue(all(not item.links for item in result.documents))
                    self.assertIn("INVENTORY_INCOMPLETE", result.case_issues)
                    self.assertIn(code, {issue.code for issue in _by_path(result)["primary.txt"].issues})

    def test_cli_returns_link_report_for_selected_case(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp).resolve()
            (case / "primary.txt").write_text(_identity(_PTS, VIN_ONE), encoding="utf-8")
            complete = subprocess.run(
                [sys.executable, "-B", "-E", "-S", "-m", "app", "link", str(case),
                 "--case-id", "synthetic-cli"],
                cwd=ROOT, capture_output=True, encoding="utf-8", timeout=10,
            )
            self.assertEqual(complete.returncode, 0, complete.stderr or complete.stdout)
            result = json.loads(complete.stdout)
            asset, = result["assets"]
            self.assertEqual(asset["key"], VIN_ONE)
            self.assertEqual(result["documents"][0]["links"][0]["asset_id"], asset["id"])

    @unittest.skipUnless(
        os.environ.get("VALIDATION_PRO_TEST_LOOPBACK_UNC") == "1",
        "requires opt-in and an existing Windows localhost share",
    )
    def test_unc_linking_matches_the_local_result(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "outputs", prefix="vp-link-unc-") as temp:
            case = Path(temp)
            (case / "primary.txt").write_text(_identity(_PTS, VIN_ONE), encoding="utf-8")
            unc = f"\\\\localhost\\{case.drive[0]}$\\{case.relative_to(case.anchor)}"
            remote = link_case(unc, "synthetic-unc")
            self.assertEqual(remote.status, "LINKED")
            self.assertEqual(remote.to_json(), link_case(case, "synthetic-unc").to_json())
