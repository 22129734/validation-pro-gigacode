import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from adapters._parse_common import ParseFailure
from adapters._parse_pdf import pdf_version
from adapters.document_parse import parse_bytes
from adapters.inventory import scan_case


ROOT = Path(__file__).resolve().parents[1]


def _pdf_ready():
    try:
        pdf_version()
    except ParseFailure:
        return False
    return True


def _synthetic_pdf():
    stream = b"BT /F1 12 Tf 12 50 Td (Synthetic text) Tj ET"
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources << >> >>",
    )
    result = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, content in enumerate(objects, 1):
        offsets.append(len(result))
        result.extend(b"%d 0 obj\n%s\nendobj\n" % (index, content))
    xref = len(result)
    result.extend(b"xref\n0 %d\n0000000000 65535 f \n" % (len(offsets) + 1))
    for offset in offsets:
        result.extend(b"%010d 00000 n \n" % offset)
    result.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(offsets) + 1, xref,
    ))
    return bytes(result)


class DocumentParserTests(unittest.TestCase):
    def test_txt_preserves_original_text_and_line_numbers(self):
        data = "  Синтетика  \r\n\r\n00042".encode("utf-16")
        result = parse_bytes(data, "case-1", r"Папка\text.txt")
        self.assertEqual(result.status, "PARSED")
        self.assertEqual(result.source.relative_path, "Папка/text.txt")
        self.assertEqual(result.source.sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual([(unit.line, unit.text) for unit in result.units], [
            (1, "  Синтетика  "), (3, "00042"),
        ])
        self.assertTrue(all(unit.location.source_id == result.source.id for unit in result.units))

    def test_csv_preserves_multiline_values_and_cell_positions(self):
        data = 'id;description\r\n00042;"first\r\nsecond"\r\n00043;other'.encode()
        result = parse_bytes(data, "case-1", "data.csv")
        self.assertEqual(result.status, "PARSED")
        self.assertEqual([(item.row, item.column, item.line, item.text) for item in result.units[2:]], [
            (2, 1, 2, "00042"), (2, 2, 2, "first\r\nsecond"),
            (3, 1, 4, "00043"), (3, 2, 4, "other"),
        ])
        one_column = parse_bytes(b'"surname, name"\n"branch; department"\n', "case-1", "data.csv")
        self.assertEqual([unit.text for unit in one_column.units], ["surname, name", "branch; department"])

    def test_unreliable_csv_dialects_are_reported(self):
        for data in (b'a,b;c\n1,2;3', b'a;b\n1\n', b'a;b\n1;"incomplete'):
            with self.subTest(data=data):
                result = parse_bytes(data, "case-1", "data.csv")
                self.assertEqual(result.status, "UNREADABLE")
                self.assertIn(result.issues[0].code, {"CSV_DIALECT", "PARSE_ERROR"})
                self.assertFalse(result.units)

    def test_xml_with_namespaces_tracks_attributes_siblings_and_mixed_text(self):
        data = b'<a xmlns="urn:synthetic"><b id="00042">start<c/>end &amp; tail</b><b>second</b></a>'
        result = parse_bytes(data, "case-1", "data.xml")
        self.assertEqual(result.status, "PARSED")
        original, first, last, sibling = result.units
        self.assertEqual((original.attribute, original.text), ("id", "00042"))
        self.assertEqual(last.xml_path, ("{urn:synthetic}a[1]", "{urn:synthetic}b[1]"))
        self.assertEqual((first.segment, last.segment, last.text), (1, 2, "end & tail"))
        self.assertEqual(sibling.xml_path[-1], "{urn:synthetic}b[2]")

    def test_xml_rejects_doctype_bad_encoding_and_deep_structure(self):
        for data, code in (
            (b"<!DOCTYPE record><record>synthetic</record>", "XML_DTD_FORBIDDEN"),
            (b'<?xml version="1.0" encoding="synthetic-unknown"?><record/>', "PARSE_ERROR"),
            (b"<node>" * 65 + b"</node>" * 65, "LIMIT_EXCEEDED"),
            (b"<good>value</wrong>", "PARSE_ERROR"),
        ):
            with self.subTest(code=code):
                result = parse_bytes(data, "case-1", "data.xml")
                self.assertEqual(result.status, "UNREADABLE")
                self.assertIsNotNone(result.source)
                self.assertEqual(result.issues[0].code, code)
                self.assertFalse(result.units)

    def test_reports_binary_and_input_limits_with_explicit_status(self):
        binary = parse_bytes(b"\x89PNG\r\n\x1a\n", "case-1", "photo.png")
        self.assertEqual((binary.status, binary.issues[0].code), ("UNSUPPORTED", "FORMAT_UNSUPPORTED"))
        self.assertEqual(binary.source.media_type, "image/png")
        with patch("adapters.document_parse.MAX_BYTES", 8):
            limited = parse_bytes(b"synthetic description", "case-1", "data.txt")
        self.assertEqual((limited.status, limited.issues[0].code), ("UNREADABLE", "LIMIT_EXCEEDED"))

    def test_pdf_version_gate_and_worker_errors_preserve_source(self):
        pdf = _synthetic_pdf()
        with patch("adapters._parse_pdf.version", return_value="6.14.2"):
            result = parse_bytes(pdf, "case-1", "data.pdf")
        self.assertEqual((result.status, result.issues[0].code), ("UNSUPPORTED", "ADAPTER_UNAVAILABLE"))
        with (
            patch("adapters._parse_pdf.pdf_version", return_value="7.4.0"),
            patch("adapters._parse_pdf.subprocess.run", side_effect=OSError),
        ):
            result = parse_bytes(pdf, "case-1", "data.pdf")
        self.assertEqual(result.issues[0].code, "ADAPTER_UNAVAILABLE")
        for response in (b"error text", b'{"pages":[123]}'):
            with (
                patch("adapters._parse_pdf.pdf_version", return_value="7.4.0"),
                patch("adapters._parse_pdf.subprocess.run",
                      return_value=subprocess.CompletedProcess([], 0, stdout=response)),
            ):
                result = parse_bytes(pdf, "case-1", "data.pdf")
            self.assertEqual(result.issues[0].code, "PARSE_ERROR")
            self.assertEqual(result.source.sha256, hashlib.sha256(pdf).hexdigest())

    @unittest.skipUnless(_pdf_ready(), "requires local pypdf 7.4.0 or later")
    def test_pdf_pages_retain_locations_and_blank_page_is_reported(self):
        result = parse_bytes(_synthetic_pdf(), "case-1", "data.pdf")
        self.assertEqual(result.status, "PARTIAL", result.issues)
        extracted, = result.units
        self.assertIn("Synthetic text", extracted.text)
        self.assertEqual(extracted.location.page, 1)
        issue, = result.issues
        self.assertEqual((issue.code, issue.location.page), ("NO_TEXT_LAYER", 2))

    @unittest.skipUnless(find_spec("openpyxl") and find_spec("defusedxml"), "XLSX adapters absent")
    def test_xlsx_preserves_coordinates_and_skips_formula_cells(self):
        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Реестр"
        sheet["B2"] = "00042"
        sheet["D4"] = "=1+1"
        stream = io.BytesIO()
        workbook.save(stream)
        workbook.close()
        result = parse_bytes(stream.getvalue(), "case-1", "data.xlsx")
        self.assertEqual(result.status, "PARTIAL", result.issues)
        unit, = result.units
        self.assertEqual((unit.location.sheet, unit.location.cell, unit.text), ("Реестр", "B2", "00042"))
        issue, = result.issues
        self.assertEqual((issue.code, issue.location.cell), ("FORMULA_SKIPPED", "D4"))

    @unittest.skipUnless(find_spec("openpyxl") and find_spec("defusedxml"), "XLSX adapters absent")
    def test_xlsx_rejects_sparse_coordinates_before_loading_a_workbook(self):
        from openpyxl import Workbook

        workbook = Workbook()
        workbook.active["A6000"] = "synthetic"
        stream = io.BytesIO()
        workbook.save(stream)
        workbook.close()
        with patch("openpyxl.load_workbook", side_effect=AssertionError("preflight must reject")):
            result = parse_bytes(stream.getvalue(), "case-1", "data.xlsx")
        self.assertEqual((result.status, result.issues[0].code), ("UNREADABLE", "LIMIT_EXCEEDED"))


@unittest.skipUnless(os.name == "nt", "requires native Windows filesystem handles")
class DocumentCliTests(unittest.TestCase):
    def test_parse_json_matches_inventory_source_id(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp)
            path = case / "реестр.csv"
            original = b"id;name\n00042;synthetic"
            path.write_bytes(original)
            inventory = scan_case(case, "synthetic-cli")
            command = [sys.executable, "-B", "-E", "-S", "-m", "app", "parse", str(case)]
            run = subprocess.run(
                [*command, path.name, "--case-id", "synthetic-cli"],
                cwd=ROOT, capture_output=True, encoding="utf-8", timeout=10,
            )
            self.assertEqual(run.returncode, 0, run.stderr or run.stdout)
            result = json.loads(run.stdout)
            self.assertEqual(result["source"]["id"], inventory.source_files[0].id)
            self.assertEqual(result["units"][2]["text"], "00042")
            self.assertEqual(path.read_bytes(), original)
            missing = subprocess.run(
                [*command, "missing.txt", "--case-id", "synthetic-cli"],
                cwd=ROOT, capture_output=True, encoding="utf-8", timeout=10,
            )
            self.assertEqual(missing.returncode, 1)
            self.assertEqual(json.loads(missing.stdout)["issues"][0]["code"], "INPUT_UNREADABLE")
