import hashlib
import io
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from adapters._file_types import detect_type
from adapters.case_access import CaseDirectory
from adapters.inventory import ScanLimits, scan_case
from core.models import Manifest


ROOT = Path(__file__).resolve().parents[1]


class FormatTests(unittest.TestCase):
    def test_detects_required_text_and_image_signatures(self):
        examples = (
            (b"%PDF-1.7\n", "application/pdf"),
            ("Синтетический текст".encode(), "text/plain"),
            ("Синтетический текст".encode("utf-16"), "text/plain"),
            (b"id;name\n001;synthetic\n", "text/csv"),
            (b"<?xml version='1.0'?><synthetic/>", "application/xml"),
            (b"<!doctype html><html></html>", "text/html"),
            (b"\xff\xd8\xff", "image/jpeg"),
            (b"\x89PNG\r\n\x1a\n", "image/png"),
            (b"II*\x00", "image/tiff"),
            (b"MM\x00*", "image/tiff"),
            (struct.pack("<2sIHHI", b"BM", 15, 0, 0, 14) + b"\0", "image/bmp"),
            (b"RIFF\x10\x00\x00\x00WEBPVP8 ", "image/webp"),
            (b"\xff\x01\x00", None),
        )
        for content, expected in examples:
            with self.subTest(expected=expected, prefix=content[:12]):
                self.assertEqual(detect_type(io.BytesIO(content), len(content)), expected)

    def test_ooxml_is_identified_without_opening_zip_members(self):
        examples = (
            (("word/document.xml",), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            (("xl/workbook.xml",), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            (("other.txt",), "application/zip"),
            (("word/document.xml", "word/vbaProject.bin"), "application/zip"),
        )
        for parts, expected in examples:
            with self.subTest(parts=parts):
                source = io.BytesIO()
                with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    for part in ("[Content_Types].xml", "_rels/.rels", *parts):
                        archive.writestr(part, b"<synthetic/>")
                source.seek(0)
                with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("ZIP data opened")):
                    self.assertEqual(detect_type(source, len(source.getbuffer())), expected)

    def test_does_not_inspect_large_or_malformed_zip_directories(self):
        source = io.BytesIO()
        with zipfile.ZipFile(source, "w") as archive:
            for entry in ("[Content_Types].xml", "_rels/.rels", "word/document.xml"):
                archive.writestr(entry, b"<synthetic/>")
        original = source.getvalue()
        for data in (original[:-1], original[:30]):
            with self.subTest(size=len(data)):
                self.assertEqual(detect_type(io.BytesIO(data), len(data)), "application/zip")
        with patch("adapters._file_types._MAX_ZIP_DIRECTORY", 1):
            self.assertEqual(detect_type(io.BytesIO(original), len(original)), "application/zip")


@unittest.skipUnless(os.name == "nt", "requires native Windows filesystem handles")
class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.case = self.base / "Заявка"
        self.case.mkdir()

    def _fixture(self):
        nested = self.case / "Документы"
        nested.mkdir()
        output = self.case / "РЕЗУЛЬТАТ_ОБРАБОТКИ" / "version"
        output.mkdir(parents=True)
        (output / "generated.txt").write_bytes(b"generated")
        misleading = nested / "идентификаторы.pdf"
        data = b"id;name\n00001;synthetic\n"
        misleading.write_bytes(data)
        (self.case / "data.bin").write_bytes(b"\x00\x01\xff")
        return misleading, data

    def test_inventory_is_stable_and_uses_content_not_extension(self):
        misleading, data = self._fixture()
        before = misleading.stat()
        inventory = scan_case(self.case, "synthetic")
        self.assertEqual(inventory.to_json(), scan_case(self.case, "synthetic").to_json())
        records = {record.relative_path: record for record in inventory.source_files}
        self.assertEqual(set(records), {"Документы/идентификаторы.pdf", "data.bin"})
        found = records["Документы/идентификаторы.pdf"]
        self.assertEqual(found.media_type, "text/csv")
        self.assertEqual(found.sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual(records["data.bin"].media_type, "application/octet-stream")
        self.assertEqual([issue.code for issue in inventory.exceptions], ["UNKNOWN_FORMAT"])
        self.assertEqual(inventory.exceptions[0].source_ids, (records["data.bin"].id,))
        self.assertEqual(misleading.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(misleading.read_bytes(), data)

    def test_hashes_files_larger_than_one_chunk_and_accepts_empty_directory(self):
        (self.case / "empty").mkdir()
        data = b"synthetic description\n" * 120_000
        (self.case / "large.txt").write_bytes(data)
        inventory = scan_case(self.case, "synthetic")
        self.assertFalse(inventory.exceptions)
        self.assertEqual(inventory.source_files[0].sha256, hashlib.sha256(data).hexdigest())

    def test_locked_file_and_junction_are_recorded_and_other_inputs_survive(self):
        locked = self.case / "locked.txt"
        locked.write_bytes(b"synthetic locked")
        (self.case / "readable.txt").write_bytes(b"synthetic readable")
        outside = self.base / "other"
        outside.mkdir()
        (outside / "outside.txt").write_bytes(b"synthetic outside")
        junction = self.case / "junction"
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.addCleanup(os.rmdir, junction)
        with locked.open("ab"):
            inventory = scan_case(self.case, "synthetic")
        self.assertEqual({source.relative_path for source in inventory.source_files}, {"readable.txt"})
        self.assertEqual({(item.key, item.code) for item in inventory.exceptions}, {
            ("locked.txt", "FILE_UNREADABLE"), ("junction", "UNSAFE_ENTRY"),
        })

    def test_records_file_changed_between_listing_and_opening(self):
        original = self.case / "changed.txt"
        original.write_bytes(b"first version")
        open_file = CaseDirectory.open_file

        @contextmanager
        def mutate(case, path, *, expected=None):
            original.write_bytes(b"second, longer version")
            with open_file(case, path, expected=expected) as opened:
                yield opened

        with patch.object(CaseDirectory, "open_file", mutate):
            inventory = scan_case(self.case, "synthetic")
        self.assertFalse(inventory.source_files)
        self.assertIn(("changed.txt", "ENTRY_CHANGED"), {(e.key, e.code) for e in inventory.exceptions})

    def test_refuses_entry_without_confirmed_identity(self):
        (self.case / "unidentified.txt").write_bytes(b"synthetic unidentified")
        list_entries = CaseDirectory.entries

        @contextmanager
        def no_identity(case, path, *, expected=None):
            with list_entries(case, path, expected=expected) as entries:
                yield (replace(entry, file_id=0) for entry in entries)

        with patch.object(CaseDirectory, "entries", no_identity):
            inventory = scan_case(self.case, "synthetic")
        self.assertFalse(inventory.source_files)
        self.assertEqual([(issue.key, issue.code) for issue in inventory.exceptions], [
            ("unidentified.txt", "UNSAFE_ENTRY"),
        ])

    def test_inventory_stops_at_configured_limits(self):
        (self.case / "over.txt").write_bytes(b"more than four bytes")
        (self.case / "small.txt").write_bytes(b"data")
        inventory = scan_case(self.case, "synthetic", limits=ScanLimits(file_bytes=4))
        self.assertEqual([item.relative_path for item in inventory.source_files], ["small.txt"])
        self.assertEqual([(issue.key, issue.code) for issue in inventory.exceptions], [
            ("over.txt", "FILE_LIMIT"),
        ])
        inventory = scan_case(self.case, "synthetic", limits=ScanLimits(entries=1))
        self.assertFalse(inventory.source_files)
        self.assertEqual([issue.code for issue in inventory.exceptions], ["SCAN_LIMIT"])

    def test_cli_writes_manifest_to_stdout_and_reports_incomplete_with_exit_1(self):
        self._fixture()

        def run(path):
            return subprocess.run(
                [sys.executable, "-B", "-E", "-S", "-m", "app", "scan", str(path),
                 "--case-id", "synthetic-cli"],
                cwd=ROOT, capture_output=True, encoding="utf-8", timeout=10,
            )

        complete = run(self.case)
        self.assertEqual(complete.returncode, 0, complete.stderr or complete.stdout)
        self.assertEqual(len(Manifest.from_json(complete.stdout).source_files), 2)
        missing = run(self.case / "missing")
        self.assertEqual(missing.returncode, 1, missing.stderr)
        self.assertEqual([issue.code for issue in Manifest.from_json(missing.stdout).exceptions],
                         ["ROOT_UNAVAILABLE"])

    @unittest.skipUnless(
        os.environ.get("VALIDATION_PRO_TEST_LOOPBACK_UNC") == "1",
        "requires opt-in and an existing Windows localhost share",
    )
    def test_recursive_inventory_on_unc(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT, prefix="vp-inventory-unc-")
        self.addCleanup(temp.cleanup)
        case = Path(temp.name) / "Заявка"
        case.mkdir()
        nested = case / "Документы"
        nested.mkdir()
        data = b"%PDF-1.7\nsynthetic UNC\n"
        (nested / "data.bin").write_bytes(data)
        unc = f"\\\\localhost\\{case.drive[0]}$\\{case.relative_to(case.anchor)}"
        local = scan_case(case, "synthetic")
        remote = scan_case(unc, "synthetic")
        self.assertFalse(remote.exceptions)
        self.assertEqual([source.sha256 for source in remote.source_files], [hashlib.sha256(data).hexdigest()])
        self.assertEqual(remote.to_json(), local.to_json())
