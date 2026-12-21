import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from adapters.document_parse import parse_bytes
from core.models import EvidenceStatus, SourceFile, SourceLocation
from core.parsed_source import ParsedSource, ParsedUnit, ParseIssue
from core.vehicle_extraction import extract_parsed
from synthetic_data.generate import generate


ROOT = Path(__file__).resolve().parents[1]
VIN_ONE = "000SYNTH000001001"
VIN_TWO = "000SYNTH000001002"
_PTS = "Паспорт транспортного средства (ПТС)\n"
_CONTRACT = "Договор купли-продажи транспортных средств (ДКП)\n"


def _extract(text, path="sample.txt"):
    parsed = parse_bytes(text.encode(), "synthetic-extraction", path)
    return extract_parsed(parsed)


class VehicleExtractionTests(unittest.TestCase):
    def test_extracts_observed_fields_and_exact_positions(self):
        row = f"VIN:   {VIN_ONE}  "
        text = _PTS + f"{row}\nМарка: Учебная\nГод выпуска: 2020\nНомер ПТС: 00042"
        result = _extract(text)
        self.assertEqual((result.kind, result.status), ("PTS", "EXTRACTED"))
        fields = {item.name: item for item in result.observations}
        self.assertEqual({name: item.normalized for name, item in fields.items()}, {
            "vin": VIN_ONE, "make": "Учебная", "year": "2020", "pts_number": "00042",
        })
        vin = fields["vin"]
        position = vin.position
        self.assertEqual(position.line, 2)
        self.assertEqual(row[position.start:position.end], vin.original)
        self.assertEqual(vin.position.location.source_id, result.source.id)
        self.assertEqual(len(result.issues), 0)
        self.assertEqual(_extract(text).observations, result.observations)

    def test_vin_syntax_never_repairs_invalid_or_incomplete_characters(self):
        variants = (
            (VIN_ONE[:-1] + "O", "VIN_INVALID", EvidenceStatus.UNREADABLE),
            (VIN_ONE[:-1] + "I", "VIN_INVALID", EvidenceStatus.UNREADABLE),
            (VIN_ONE[:-1] + "Q", "VIN_INVALID", EvidenceStatus.UNREADABLE),
            (VIN_ONE.replace("H", "Н"), "VIN_INVALID", EvidenceStatus.UNREADABLE),
            (VIN_ONE.lower(), "VIN_INVALID", EvidenceStatus.UNREADABLE),
            (VIN_ONE[:8] + " " + VIN_ONE[8:], "VIN_INVALID", EvidenceStatus.UNREADABLE),
            (VIN_ONE + "0", "VIN_INVALID", EvidenceStatus.UNREADABLE),
            (VIN_ONE[:12], "VIN_PARTIAL", EvidenceStatus.PARTIAL),
        )
        for value, code, status in variants:
            with self.subTest(value=value):
                result = _extract(f"{_PTS}VIN: {value}")
                vin, = result.observations
                self.assertEqual((vin.original, vin.normalized, vin.status), (value, None, status))
                self.assertEqual(result.status, "REVIEW")
                self.assertEqual(result.issues[0].code, code)
                self.assertEqual(result.issues[0].observation_ids, (vin.id,))

    def test_missing_vin_is_explicit_with_or_without_a_visible_label(self):
        for body in ("Модель: Учебная", "Модель: Учебная\nVIN: отсутствует", "Модель: Учебная\nVIN:"):
            with self.subTest(body=body):
                result = _extract(_PTS + body)
                self.assertEqual((result.status, result.issues[0].code), ("REVIEW", "VIN_MISSING"))
                self.assertFalse(any(item.normalized for item in result.observations if item.name == "vin"))
        declared_absence = _extract(f"{_PTS}VIN: {VIN_ONE}\nVIN: отсутствует")
        self.assertEqual({issue.code for issue in declared_absence.issues}, {"VIN_MISSING", "VIN_CONFLICT"})
        self.assertIsNone(declared_absence.observations[0].normalized)

    def test_explicit_missing_non_vin_field_is_reviewed(self):
        result = _extract(f"{_PTS}VIN: {VIN_ONE}\nМодель: нет данных")
        self.assertEqual(result.status, "REVIEW")
        self.assertEqual([(issue.field_name, issue.code) for issue in result.issues], [("model", "FIELD_MISSING")])

    def test_conflicting_observations_are_retained_without_a_selected_value(self):
        result = _extract(f"{_PTS}VIN: {VIN_ONE}\nVIN: {VIN_TWO}\nМодель: А\nМодель: Б")
        self.assertEqual(result.status, "REVIEW")
        self.assertEqual([item.code for item in result.issues], ["VIN_CONFLICT", "FIELD_CONFLICT"])
        self.assertEqual([item.original for item in result.observations], [VIN_ONE, VIN_TWO, "А", "Б"])
        self.assertTrue(all(item.normalized is None for item in result.observations))
        vin_ids = tuple(item.id for item in result.observations if item.name == "vin")
        self.assertEqual(result.issues[0].observation_ids, vin_ids)
        self.assertEqual(len(set(vin_ids)), 2)
        self.assertTrue(all(item.status is EvidenceStatus.CONFLICT for item in result.observations))
        duplicate = _extract(f"{_PTS}VIN: {VIN_ONE}\nVIN: {VIN_ONE}")
        self.assertEqual(duplicate.status, "EXTRACTED")
        self.assertEqual(len({item.id for item in duplicate.observations}), 2)

    def test_invalid_claim_never_keeps_the_other_vin_usable(self):
        invalid = VIN_ONE[:-1] + "O"
        result = _extract(f"{_PTS}VIN: {VIN_ONE}\nVIN: {invalid}")
        self.assertEqual({item.code for item in result.issues}, {"VIN_CONFLICT", "VIN_INVALID"})
        first, second = result.observations
        self.assertEqual((first.status, second.status), (EvidenceStatus.CONFLICT, EvidenceStatus.UNREADABLE))
        self.assertEqual((first.normalized, second.normalized), (None, None))

    def test_contract_positions_are_distinct_and_ungrouped_values_conflict(self):
        explicit = _extract(f"{_CONTRACT}VIN позиции 1: {VIN_ONE}\nVIN позиции 2: {VIN_TWO}")
        self.assertEqual(explicit.status, "EXTRACTED")
        self.assertEqual([(item.scope.contract_position, item.normalized) for item in explicit.observations],
                         [(1, VIN_ONE), (2, VIN_TWO)])
        ambiguous = _extract(f"{_CONTRACT}VIN: {VIN_ONE}\nVIN: {VIN_TWO}")
        self.assertEqual((ambiguous.status, ambiguous.issues[0].code), ("REVIEW", "VIN_CONFLICT"))
        signed = _extract(f"{_CONTRACT}VIN позиции 1: {VIN_ONE}\nVIN позиции -1: {VIN_TWO}")
        self.assertEqual((signed.status, signed.issues[0].code), ("REVIEW", "CONTRACT_POSITION_INVALID"))
        valid, unresolved = signed.observations
        self.assertEqual((valid.scope.contract_position, valid.normalized), (1, VIN_ONE))
        self.assertEqual(unresolved.scope.unresolved_contract_position, "-1")
        self.assertIsNone(unresolved.normalized)

    def test_registry_isolates_rows_but_reports_missing_and_in_row_conflicts(self):
        text = f"Маркер;Модель;VIN;VIN номер\nУчебный;Один;{VIN_ONE};\nУчебный;Два;;\nУчебный;Три;{VIN_ONE};{VIN_TWO}"
        result = _extract(text, "registry.csv")
        issues = {(issue.scope.row, issue.code) for issue in result.issues}
        self.assertEqual(issues, {(2, "VIN_MISSING"), (3, "VIN_MISSING"), (4, "VIN_CONFLICT")})
        vins = [item for item in result.observations if item.name == "vin" and item.original]
        self.assertEqual([(item.position.row, item.position.column, item.normalized) for item in vins],
                         [(2, 3, VIN_ONE), (4, 3, None), (4, 4, None)])

    def test_registry_uses_new_column_order_after_a_repeated_header(self):
        result = _extract(f"VIN;Модель\n{VIN_ONE};Учебная\nМодель;VIN\nДругая;{VIN_TWO}", "registry.csv")
        self.assertEqual(result.status, "EXTRACTED")
        vins = [item for item in result.observations if item.name == "vin"]
        self.assertEqual([(item.scope.row, item.position.column, item.normalized) for item in vins],
                         [(2, 1, VIN_ONE), (4, 2, VIN_TWO)])
        partial_label = _extract(f"VIN;VIN номер;Модель\nVIN;{VIN_ONE};Учебная", "registry.csv")
        self.assertEqual([item.original for item in partial_label.observations if item.name == "vin"],
                         ["VIN", VIN_ONE])
        self.assertEqual({issue.code for issue in partial_label.issues}, {"VIN_INVALID", "VIN_CONFLICT"})

    def test_xml_and_xlsx_keep_exact_source_context(self):
        result = _extract(
            f'<document type="СТС"><vin>{VIN_ONE}</vin><model>Учебная</model><notes>'
            f'<vin>{VIN_TWO}</vin></notes></document>',
            "registration.xml",
        )
        vin, = [item for item in result.observations if item.name == "vin"]
        self.assertEqual(vin.normalized, VIN_ONE)
        self.assertEqual(vin.position.xml_path, ("document[1]", "vin[1]"))
        self.assertEqual((vin.position.start, vin.position.end), (0, 17))
        source = SourceFile("case", "sample.xlsx", "a" * 64, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        cells = (("D4", "VIN"), ("E4", "Модель"), ("D5", VIN_ONE), ("E5", "Учебная"))
        units = tuple(ParsedUnit(SourceLocation(source.id, sheet="Список", cell=cell), value)
                      for cell, value in cells)
        xlsx = extract_parsed(ParsedSource(source, "PARSED", "synthetic/1", units))
        cell, = [item for item in xlsx.observations if item.name == "vin"]
        self.assertEqual((cell.position.location.sheet, cell.position.location.cell), ("Список", "D5"))
        self.assertEqual((cell.scope.sheet, cell.scope.row), ("Список", 5))

    def test_partial_pdf_retains_positions_but_requires_review(self):
        source = SourceFile("case", "sample.pdf", "a" * 64, "application/pdf")
        first = SourceLocation(source.id, page=1)
        second = SourceLocation(source.id, page=2)
        text = _PTS + f"VIN: {VIN_ONE}\n"
        parsed = ParsedSource(source, "PARTIAL", "synthetic/1", (ParsedUnit(first, text),),
                              (ParseIssue("NO_TEXT_LAYER", "Synthetic blank page", second),))
        result = extract_parsed(parsed)
        vin, = result.observations
        self.assertEqual((result.kind, result.status, result.issues[0].code),
                         ("UNKNOWN", "REVIEW", "PARTIAL_SOURCE"))
        self.assertEqual((vin.position.location.page, vin.position.line), (1, 2))
        self.assertEqual(text[vin.position.start:vin.position.end], VIN_ONE)
        self.assertEqual(result.parser_issues[0].location.page, 2)

    def test_matches_all_observations_in_vehicle_fixtures(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve() / "fixtures"
            for case_id, _, _ in generate(root):
                bundle = root / case_id
                truth = json.loads((bundle / "truth.json").read_text(encoding="utf-8"))
                for doc in truth["documents"]:
                    with self.subTest(case_id=case_id, path=doc["path"]):
                        data = (bundle / "case" / doc["path"]).read_bytes()
                        result = extract_parsed(parse_bytes(data, case_id, doc["path"]))
                        self.assertEqual(len(result.observations), len(doc["observations"]))
                        self.assertEqual({issue.code for issue in result.issues if issue.field_name},
                                         set(doc.get("review_reasons", ())))
                        for item in doc["observations"]:
                            observed, = [
                                obs for obs in result.observations
                                if obs.name == item["field"]
                                and all(getattr(obs.position, key) == (tuple(value) if key == "xml_path" else value)
                                        for key, value in item["position"].items())
                            ]
                            self.assertEqual(observed.original, item["value"])
                            self.assertEqual(observed.position.location.source_id, result.source.id)


@unittest.skipUnless(os.name == "nt", "requires native Windows filesystem handles")
class ExtractionCliTests(unittest.TestCase):
    def test_cli_emits_review_for_conflicting_vin(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp)
            path = case / "произвольное.txt"
            path.write_text(_PTS + f"VIN: {VIN_ONE}\nVIN: {VIN_TWO}", encoding="utf-8")
            completion = subprocess.run(
                [sys.executable, "-B", "-E", "-S", "-m", "app", "extract", str(case),
                 path.name, "--case-id", "synthetic-cli"],
                cwd=ROOT, capture_output=True, encoding="utf-8", timeout=10,
            )
            self.assertEqual(completion.returncode, 1, completion.stderr)
            report = json.loads(completion.stdout)
            self.assertEqual(report["status"], "REVIEW")
            self.assertEqual(report["issues"][0]["code"], "VIN_CONFLICT")
            self.assertEqual([item["original"] for item in report["observations"]], [VIN_ONE, VIN_TWO])
