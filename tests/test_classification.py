import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from adapters.document_parse import parse_bytes
from core.classification import classify_parsed
from core.models import SourceFile, SourceLocation
from core.parsed_source import ParsedSource, ParsedUnit, ParseIssue
from synthetic_data.generate import generate


ROOT = Path(__file__).resolve().parents[1]


def _classify(text, path="sample.txt"):
    return classify_parsed(parse_bytes(text.encode(), "synthetic-classification", path))


class ClassificationTests(unittest.TestCase):
    def test_title_and_vehicle_field_classify_with_source_positions(self):
        examples = (
            ("Паспорт транспортного средства (ПТС)", "Модель: Учебная", "PTS"),
            ("Свидетельство о регистрации транспортного средства", "VIN: учебное значение", "STS"),
            ("Договор купли‑продажи автомобиля", "VIN позиции 1: учебное значение", "CONTRACT"),
        )
        for title, vehicle_field, kind in examples:
            with self.subTest(kind=kind):
                result = _classify(f"СИНТЕТИЧЕСКИЕ ДАННЫЕ\n{title}\n{vehicle_field}", "реестр.txt")
                self.assertEqual((result.kind, result.status), (kind, "CLASSIFIED"))
                candidate, = result.candidates
                self.assertTrue(candidate.supported)
                self.assertEqual([(ground.rule, ground.line) for ground in candidate.grounds], [
                    ("OPENING_TITLE", 2), ("VEHICLE_FIELD", 3),
                ])
                self.assertTrue(all(ground.location.source_id == result.source.id for ground in candidate.grounds))

    def test_xml_document_type_and_vehicle_element_are_structural(self):
        result = _classify('<document type="СТС"><vin>учебный идентификатор</vin></document>', "data.xml")
        self.assertEqual(result.kind, "STS")
        declaration, vehicle = result.candidates[0].grounds
        self.assertEqual((declaration.xml_path, declaration.attribute), (("document[1]",), "type"))
        self.assertEqual(vehicle.xml_path, ("document[1]", "vin[1]"))
        nested_note = _classify(
            "<document><notes><category>СТС</category></notes><vin>synthetic</vin></document>",
            "СТС.xml",
        )
        self.assertEqual(nested_note.kind, "UNKNOWN")
        self.assertFalse(nested_note.candidates)

    def test_keywords_quoted_titles_and_filenames_do_not_classify_a_note(self):
        for text in (
            "Памятка\nПТС, СТС, ДКП, реестр, VIN\nМодель: Учебная",
            "Памятка\nПаспорт транспортного средства (ПТС)\nVIN: учебное значение",
            "Ссылки на документы\nДоговор купли-продажи транспортного средства",
            "Описание ПТС и правила работы с реестром",
            "ПТС\nVIN: учебное значение",
            "«Паспорт транспортного средства»\nVIN: термин из памятки",
        ):
            with self.subTest(text=text):
                result = _classify(text, "ПТС.txt")
                self.assertEqual((result.kind, result.status), ("UNKNOWN", "REVIEW"))
                self.assertFalse(result.candidates)

    def test_heading_without_corroborating_fields_is_only_candidate(self):
        result = _classify("СИНТЕТИЧЕСКИЕ ДАННЫЕ\nПаспорт транспортного средства (ПТС)")
        self.assertEqual((result.kind, result.reason), ("UNKNOWN", "INSUFFICIENT_EVIDENCE"))
        self.assertEqual([(match.kind, match.supported) for match in result.candidates], [("PTS", False)])

    def test_conflicting_titles_keep_both_alternatives(self):
        first = "Паспорт транспортного средства (ПТС)\n"
        second = "Свидетельство о регистрации транспортного средства (СТС)\n"
        vehicle = "VIN: учебное значение\n"
        for text in (first + second + vehicle, first + vehicle + second + vehicle):
            with self.subTest(text=text):
                result = _classify(text)
                self.assertEqual((result.kind, result.reason), ("UNKNOWN", "CONFLICTING_TYPES"))
                self.assertEqual({candidate.kind for candidate in result.candidates}, {"PTS", "STS"})

    def test_registry_requires_headers_and_a_data_row(self):
        full = _classify("Маркер;Модель;VIN\nУчебный;Пример;000SYNTH000001001\n", "sample.txt")
        self.assertEqual(full.kind, "REGISTRY")
        self.assertEqual([(ground.row, ground.column) for ground in full.candidates[0].grounds], [
            (1, 3), (1, 2), (2, 3),
        ])
        for text, candidate in (
            ("Модель;VIN\n", True),
            ("Модель;VIN\nМодель;VIN\n", True),
            ("Тема;VIN в описании\nКлассификация;Учебная запись\n", False),
        ):
            with self.subTest(text=text):
                result = _classify(text, "реестр.csv")
                self.assertEqual(result.kind, "UNKNOWN")
                self.assertEqual(bool(result.candidates), candidate)

    def test_xlsx_registry_preserves_sheet_and_cell_origins(self):
        source = parse_bytes(b"synthetic", "case", "sample.txt").source
        cells = (("D4", "VIN"), ("E4", "Модель"), ("D5", "000SYNTH000001001"), ("E5", "Учебная"))
        units = tuple(ParsedUnit(SourceLocation(source.id, sheet="Список", cell=cell), value)
                      for cell, value in cells)
        result = classify_parsed(ParsedSource(source, "PARSED", "synthetic/1", units))
        self.assertEqual(result.kind, "REGISTRY")
        self.assertEqual([(item.location.sheet, item.location.cell) for item in result.candidates[0].grounds],
                         [("Список", "D4"), ("Список", "E4"), ("Список", "D5")])

    def test_split_pdf_title_uses_page_positions_and_partial_status(self):
        source = SourceFile("case", "sample.pdf", "a" * 64, "application/pdf")
        first = SourceLocation(source.id, page=1)
        second = SourceLocation(source.id, page=2)
        text = ParsedUnit(first, "Паспорт\nтранспортного средства\nVIN: учебное значение")
        complete = classify_parsed(ParsedSource(source, "PARSED", "synthetic/1", (text,)))
        self.assertEqual(complete.kind, "PTS")
        self.assertEqual([(item.location.page, item.line) for item in complete.candidates[0].grounds],
                         [(1, 1), (1, 2), (1, 3)])
        parsed = ParsedSource(source, "PARTIAL", "synthetic/1", (text,),
                              (ParseIssue("NO_TEXT_LAYER", "Synthetic blank page", second),))
        partial = classify_parsed(parsed)
        self.assertEqual((partial.kind, partial.reason), ("UNKNOWN", "PARTIAL_SOURCE"))
        self.assertEqual(partial.parser_issues[0].location.page, 2)
        another = ParsedUnit(second, "Свидетельство о регистрации транспортного средства\nVIN: учебное")
        mixed = classify_parsed(ParsedSource(source, "PARSED", "synthetic/1", (text, another)))
        self.assertEqual((mixed.kind, mixed.reason), ("UNKNOWN", "CONFLICTING_TYPES"))
        self.assertEqual(mixed.parser_version, "synthetic/1")

    def test_fixture_labels_match_all_three_case_sizes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve() / "fixtures"
            summary = generate(root)
            for case_id, _, _ in summary:
                bundle = root / case_id
                truth = json.loads((bundle / "truth.json").read_text(encoding="utf-8"))
                for doc in truth["documents"]:
                    with self.subTest(case_id=case_id, path=doc["path"]):
                        data = (bundle / "case" / doc["path"]).read_bytes()
                        result = classify_parsed(parse_bytes(data, case_id, doc["path"]))
                        expected = "UNKNOWN" if doc["document_type"] == "ARCHIVE" else doc["document_type"]
                        self.assertEqual(result.kind, expected)
                        self.assertEqual(result.source.sha256, doc["sha256"])


@unittest.skipUnless(os.name == "nt", "requires native Windows filesystem handles")
class ClassificationCliTests(unittest.TestCase):
    def test_cli_classifies_from_case_and_indicates_review(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp)
            document = case / "произвольное.txt"
            document.write_text("Паспорт транспортного средства\nМодель: Синтетическая", encoding="utf-8")
            note = case / "ПТС.txt"
            note.write_text("Памятка о ПТС", encoding="utf-8")
            for path, code, kind in ((document, 0, "PTS"), (note, 1, "UNKNOWN")):
                with self.subTest(path=path):
                    result = subprocess.run(
                        [sys.executable, "-B", "-E", "-S", "-m", "app", "classify", str(case),
                         path.name, "--case-id", "synthetic-cli"],
                        cwd=ROOT, capture_output=True, encoding="utf-8", timeout=10,
                    )
                    self.assertEqual(result.returncode, code, result.stderr or result.stdout)
                    self.assertEqual(json.loads(result.stdout)["kind"], kind)
