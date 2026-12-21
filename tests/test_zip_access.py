import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from adapters._zip_layout import ZipRecord
from adapters.inventory import scan_case
from adapters.zip_access import (
    ZipLimits, ZipRejected, _Budget, _member_name, _read_member, inspect_zip,
)


ROOT = Path(__file__).resolve().parents[1]


def archive_bytes(entries, *, compression=zipfile.ZIP_DEFLATED, target=None, comment=b""):
    target = io.BytesIO() if target is None else target
    with zipfile.ZipFile(target, "w", compression=compression) as archive:
        archive.comment = comment
        for name, data in entries:
            archive.writestr(name, data)
    return target.getvalue()


class ArchiveTests(unittest.TestCase):
    def test_verifies_stored_deflated_and_empty_archives(self):
        data = bytes(range(256)) * 300
        for method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            with self.subTest(method=method):
                content = archive_bytes([("Папка/", b""), ("Папка/данные.txt", data)], compression=method)
                directory, member = inspect_zip(io.BytesIO(content))
                self.assertTrue(directory.directory)
                self.assertIsNone(directory.sha256)
                self.assertEqual(member.path, "Папка/данные.txt")
                self.assertEqual(member.size, len(data))
                self.assertEqual(member.sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual(inspect_zip(io.BytesIO(archive_bytes([]))), ())

    def test_accepts_standard_data_descriptor_and_archive_comment(self):
        class OutputOnly(io.BytesIO):
            def seek(self, *_):
                raise io.UnsupportedOperation("destination does not support seek")

        data = b"synthetic streaming entry"
        stream = OutputOnly()
        content = archive_bytes([("data.txt", data)], target=stream, comment=b"comment PK\x05\x06 suffix")
        member, = inspect_zip(io.BytesIO(content))
        self.assertEqual(member.sha256, hashlib.sha256(data).hexdigest())

    def test_nested_inventory_preserves_ancestors_and_shares_budgets(self):
        data = b"synthetic nested"
        inner = archive_bytes([("nested.txt", data)])
        outer = archive_bytes([("folder/inner.zip", inner)])
        first, second = inspect_zip(io.BytesIO(outer))
        self.assertEqual((first.ancestors, first.path), ((), "folder/inner.zip"))
        self.assertEqual((second.ancestors, second.path), (("folder/inner.zip",), "nested.txt"))
        self.assertEqual(second.sha256, hashlib.sha256(data).hexdigest())
        for limits, message in (
            (ZipLimits(archive_depth=1), "nesting depth"),
            (ZipLimits(entries=1), "central directory exceeds"),
            (ZipLimits(total_bytes=len(inner) + len(data) - 1), "expanded size|member size"),
        ):
            with self.subTest(limits=limits), self.assertRaisesRegex(ZipRejected, message):
                inspect_zip(io.BytesIO(outer), limits=limits)

    def test_rejects_unsafe_member_names_and_special_entry_types(self):
        for name in (b"/notes.txt", b"parent/../notes.txt", b"drive:notes.txt", b"plain/CON.txt",
                     b"folder\\notes.txt", b"notes.txt ", b"notes\x00.txt"):
            record = ZipRecord(name, 0, 0, 0, 0, 0, 0, 0)
            with self.subTest(name=name), self.assertRaisesRegex(ZipRejected, "relative Windows path"):
                _member_name(record, 32)
        for attributes in (stat.S_IFLNK << 16, stat.S_IFIFO << 16, 0x0400):
            record = ZipRecord(b"note.txt", 0, 0, 0, 0, 0, attributes, 0)
            with self.subTest(attributes=attributes), self.assertRaisesRegex(ZipRejected, "special file"):
                _member_name(record, 32)

    def test_rejects_ambiguous_names_and_file_directory_conflicts(self):
        for names in (
            ("Readme.txt", "README.TXT"),
            ("Café.txt", "Cafe\u0301.txt"),
            ("folder", "folder/document.txt"),
            ("Folder/one.txt", "folder/two.txt"),
        ):
            archive = archive_bytes([(name, b"synthetic") for name in names])
            with self.subTest(names=names), self.assertRaisesRegex(ZipRejected, "paths collide"):
                inspect_zip(io.BytesIO(archive))

    def test_enforces_compressed_metadata_count_path_and_ratio_limits(self):
        content = archive_bytes([("folder/data.txt", b"synthetic repeated bytes " * 50)])
        for limits, message in (
            (ZipLimits(archive_bytes=len(content) - 1), "compressed size"),
            (ZipLimits(directory_bytes=16), "central directory exceeds"),
            (ZipLimits(path_depth=1), "path exceeds"),
            (ZipLimits(file_bytes=5), "member size"),
            (ZipLimits(ratio=2), "expansion ratio"),
        ):
            with self.subTest(limits=limits), self.assertRaisesRegex(ZipRejected, message):
                inspect_zip(io.BytesIO(content), limits=limits)

    def test_checks_measured_size_and_crc(self):
        record = ZipRecord(b"data.txt", 0, 8, 0, 8, 3, 0, 0)
        for output, message in ((b"four", "declared"), (b"abc", "CRC")):
            with self.subTest(output=output), patch(
                "adapters.zip_access._expanded", return_value=iter((output,)),
            ), self.assertRaisesRegex(ZipRejected, message):
                _read_member(io.BytesIO(), record, _Budget(ZipLimits(), None))
        content = archive_bytes([("data.txt", b"synthetic note")], compression=zipfile.ZIP_STORED)
        changed = content.replace(b"synthetic note", b"synthetic NOTE", 1)
        with self.assertRaisesRegex(ZipRejected, "CRC"):
            inspect_zip(io.BytesIO(changed))

    def test_expired_deadline_rejects_archive(self):
        content = archive_bytes([("data.txt", b"synthetic")])
        with self.assertRaisesRegex(ZipRejected, "time budget"):
            inspect_zip(io.BytesIO(content), deadline=0)

    def test_rejects_truncation_and_unsupported_methods(self):
        content = archive_bytes([("data.txt", b"synthetic")])
        for truncated in (content[:-1], content[:20]):
            with self.subTest(size=len(truncated)), self.assertRaises(ZipRejected):
                inspect_zip(io.BytesIO(truncated))
        content = archive_bytes([("data.txt", b"synthetic")], compression=zipfile.ZIP_BZIP2)
        with self.assertRaisesRegex(ZipRejected, "unsupported compression"):
            inspect_zip(io.BytesIO(content))


@unittest.skipUnless(os.name == "nt", "requires native Windows filesystem handles")
class CaseArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.case = Path(temp.name) / "Заявка"
        self.case.mkdir()
        self.original = archive_bytes([("Документы/данные.txt", b"synthetic ZIP member")])
        (self.case / "данные.zip").write_bytes(self.original)
        (self.case / "incomplete.zip").write_bytes(self.original[:-3])

    def test_scan_reports_rejected_archive_and_preserves_input_inventory(self):
        result = scan_case(self.case, "synthetic-archives")
        by_name = {source.relative_path: source for source in result.source_files}
        self.assertEqual(set(by_name), {"данные.zip", "incomplete.zip"})
        self.assertEqual(by_name["данные.zip"].sha256, hashlib.sha256(self.original).hexdigest())
        issue, = result.exceptions
        self.assertEqual((issue.code, issue.key, issue.source_ids),
                         ("ZIP_REJECTED", "incomplete.zip", (by_name["incomplete.zip"].id,)))
        self.assertEqual((self.case / "данные.zip").read_bytes(), self.original)
        self.assertEqual({path.name for path in self.case.iterdir()}, set(by_name))

    def test_zip_inspect_cli_emits_contents_only_after_full_verification(self):
        for name, status, code in (("данные.zip", "VERIFIED", 0), ("incomplete.zip", "REJECTED", 1)):
            with self.subTest(name=name):
                result = subprocess.run(
                    [sys.executable, "-B", "-E", "-S", "-m", "app", "zip-inspect", str(self.case), name],
                    cwd=ROOT, capture_output=True, encoding="utf-8", timeout=10,
                )
                self.assertEqual(result.returncode, code, result.stderr or result.stdout)
                payload = json.loads(result.stdout)
                self.assertEqual(payload["status"], status)
                if code == 0:
                    self.assertEqual(payload["members"][0]["path"], "Документы/данные.txt")
                else:
                    self.assertNotIn("members", payload)
