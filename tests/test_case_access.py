import os
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from adapters.case_access import UnsafeCasePath, _split_relative, _split_root, open_case


@contextmanager
def open_case_file(root, relative):
    with open_case(root) as case, case.open_file(relative) as source:
        yield source


class WindowsPathTests(unittest.TestCase):
    def test_drive_and_unc_roots(self):
        examples = (
            (r"D:\Cases\Заявка", ("D:\\", ["Cases", "Заявка"])),
            (r"\\server\share\Заявка", ("\\\\?\\UNC\\server\\share\\", ["Заявка"])),
            (r"\\?\UNC\server\share\Заявка", ("\\\\?\\UNC\\server\\share\\", ["Заявка"])),
            (r"\\?\D:\Cases\Заявка", ("D:\\", ["Cases", "Заявка"])),
        )
        for root, expected in examples:
            with self.subTest(root=root):
                self.assertEqual(_split_root(root), expected)

    def test_rejects_non_case_roots(self):
        for root in (
            ".", r"D:case", "D:\\", r"\\server\share", r"\\server\IPC$\case",
            r"\\server@443\DavWWWRoot\case", r"\\.\D:\case",
            r"\\?\GLOBALROOT\Device\HarddiskVolume1\case", r"D:\cases\..\outside",
        ):
            with self.subTest(root=root), self.assertRaises(UnsafeCasePath):
                _split_root(root)

    def test_rejects_unsafe_relative_names_before_io(self):
        for relative in (
            "", ".", r"..\outside.txt", r"nested\..\outside.txt", r"\outside.txt",
            r"C:outside.txt", r"C:\outside.txt", r"\\server\share\outside.txt",
            "file.txt:secret", "NUL.txt", "LPT¹.txt", "case. /file.txt", "file.txt ",
            "nested//file.txt", "a\0b",
        ):
            with self.subTest(relative=relative), self.assertRaises(UnsafeCasePath):
                _split_relative(relative)


@unittest.skipUnless(os.name == "nt", "requires native Windows filesystem handles")
class WindowsCaseAccessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.case = self.base / "Группа" / "Заявка"
        self.case.mkdir(parents=True)
        self.original = self.case / "данные.txt"
        self.original.write_bytes(b"synthetic case")
        self.outside = self.base / "outside"
        self.outside.mkdir()
        self.outside_file = self.outside / "outside.txt"
        self.outside_file.write_bytes(b"synthetic sibling")

    def test_reads_cyrillic_path_without_modifying_inputs(self):
        before = self.original.stat()
        with open_case_file(self.case, self.original.name) as source:
            self.assertFalse(source.writable())
            self.assertEqual(source.read(), b"synthetic case")
        self.assertTrue(source.closed)
        after = self.original.stat()
        self.assertEqual((after.st_size, after.st_mtime_ns), (before.st_size, before.st_mtime_ns))
        self.assertEqual(self.original.read_bytes(), b"synthetic case")
        self.assertEqual(self.outside_file.read_bytes(), b"synthetic sibling")

    def test_does_not_create_missing_file_or_open_directory(self):
        with self.assertRaises(FileNotFoundError):
            with open_case_file(self.case, "missing.txt"):
                self.fail("Missing file opened")
        self.assertFalse((self.case / "missing.txt").exists())
        directory = self.case / "nested"
        directory.mkdir()
        with self.assertRaises(UnsafeCasePath):
            with open_case_file(self.case, directory.name):
                self.fail("Directory opened as a file")

    def test_rejects_file_with_a_hard_link_outside_case(self):
        linked = self.case / "linked.txt"
        os.link(self.outside_file, linked)
        with self.assertRaises(UnsafeCasePath):
            with open_case_file(self.case, linked.name):
                self.fail("Hard link opened")

    def test_rejects_junction_as_case_root_or_intermediate_folder(self):
        junction = self.case / "junction"
        self.make_junction(junction, self.outside)
        for root, relative in (
            (junction, "outside.txt"),
            (self.case, r"junction\outside.txt"),
            (self.case, "junction"),
        ):
            with self.subTest(root=root, relative=relative), self.assertRaises(UnsafeCasePath):
                with open_case_file(root, relative):
                    self.fail("Junction target opened")

    def make_junction(self, junction, target):
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(target)],
            capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.addCleanup(os.rmdir, junction)

    def test_rejects_symbolic_link_as_final_file(self):
        link = self.case / "link.txt"
        try:
            link.symlink_to(self.outside_file)
        except OSError as error:
            if error.winerror == 1314:
                self.skipTest("Windows does not grant symbolic link creation")
            raise
        with self.assertRaises(UnsafeCasePath):
            with open_case_file(self.case, link.name):
                self.fail("Symbolic link target opened")

    def test_prevents_ancestor_move_and_source_write_during_read(self):
        ancestor = self.case.parent
        with open_case(self.case) as case:
            with case.open_file(self.original.name) as source:
                with self.assertRaises(OSError):
                    self.original.open("ab").close()
                self.assertEqual(source.read(), b"synthetic case")
            with self.assertRaises(OSError):
                ancestor.rename(self.base / "moved")
            with case.open_file(self.original.name) as source:
                self.assertEqual(source.read(), b"synthetic case")
        with self.assertRaisesRegex(ValueError, "case context is closed"):
            with case.open_file(self.original.name):
                self.fail("Closed context opened a file")
        moved = ancestor.rename(self.base / "moved")
        self.assertEqual((moved / self.case.name / self.original.name).read_bytes(), b"synthetic case")

    def test_reads_native_path_longer_than_260_characters(self):
        extended = Path("\\\\?\\" + str(self.case))
        name = "д" * 75
        result = extended
        for _ in range(4):
            result /= name
            result.mkdir()
            self.addCleanup(result.rmdir)
        file = result / "long.txt"
        file.write_bytes(b"synthetic long path")
        self.addCleanup(file.unlink)
        self.assertGreater(len(str(file)), 260)
        with open_case_file(self.case, "\\".join([name] * 4 + [file.name])) as source:
            self.assertEqual(source.read(), b"synthetic long path")

    def test_converts_mapped_drive_into_unc_components(self):
        from adapters import _windows_access

        def network_path(drive, buffer, _size):
            self.assertEqual(drive, "Z:")
            buffer.value = r"\\server\share\prefix"
            return 0

        with (
            patch.object(_windows_access, "_drive_type", return_value=4),
            patch.object(_windows_access, "_network_path", side_effect=network_path),
        ):
            result = _windows_access._resolve_anchor("Z:\\", ["case", "nested"])
        self.assertEqual(result, ("\\\\?\\UNC\\server\\share\\", ["prefix", "case", "nested"]))

    @unittest.skipUnless(
        os.environ.get("VALIDATION_PRO_TEST_LOOPBACK_UNC") == "1",
        "requires opt-in and an existing Windows localhost share",
    )
    def test_reads_unc_and_rejects_junction_on_smb(self):
        project = Path(__file__).resolve().parents[1]
        temp = tempfile.TemporaryDirectory(dir=project, prefix="vp-unc-test-")
        self.addCleanup(temp.cleanup)
        case = Path(temp.name) / "Заявка"
        case.mkdir()
        original = case / "данные.txt"
        original.write_bytes(b"synthetic SMB")
        self.make_junction(case / "junction", self.outside)
        unc = f"\\\\localhost\\{case.drive[0]}$\\{case.relative_to(case.anchor)}"
        with open_case(unc) as opened:
            with opened.open_file(original.name) as source:
                self.assertEqual(source.read(), b"synthetic SMB")
            with self.assertRaises((UnsafeCasePath, OSError)):
                with opened.open_file(r"junction\outside.txt"):
                    self.fail("SMB followed the junction")
        self.assertEqual(original.read_bytes(), b"synthetic SMB")
