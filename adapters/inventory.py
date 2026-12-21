"""Read-only inventory of one selected Windows case directory."""

import hashlib
import math
import os
from dataclasses import dataclass
from time import monotonic
from typing import BinaryIO

from core.models import Exception as CaseException
from core.models import Manifest, SourceFile
from core.windows_names import RESULT_DIRECTORY

from ._file_types import detect_type, is_zip_type
from .case_access import CaseDirectory, CaseEntry, CaseEntryChanged, UnsafeCasePath, _validate_parts, open_case
from .zip_access import ZipRejected, inspect_zip


_OUTPUT_DIRECTORY = RESULT_DIRECTORY.casefold()
_CHUNK_SIZE = 1024 * 1024
_VERSION = "inventory-2"
UNKNOWN_FORMAT = "UNKNOWN_FORMAT"


@dataclass(frozen=True)
class ScanLimits:
    entries: int = 100_000
    depth: int = 64
    file_bytes: int = 2 * 1024**3
    total_bytes: int = 16 * 1024**3
    seconds: float = 900

    def __post_init__(self):
        if (
            min(self.entries, self.depth, self.file_bytes, self.total_bytes) <= 0
            or not math.isfinite(self.seconds) or self.seconds <= 0
        ):
            raise ValueError("Inventory limits must be positive")


class _ScanLimit(RuntimeError):
    def __init__(self, path: str, message: str):
        super().__init__(message)
        self.path = path


class _Inventory:
    def __init__(self, case_id: str, limits: ScanLimits):
        self.case_id = case_id
        self.limits = limits
        self.deadline = monotonic() + limits.seconds
        self.entries_left = limits.entries
        self.bytes_left = limits.total_bytes
        self.sources: list[SourceFile] = []
        self.issues: list[CaseException] = []

    def issue(self, code: str, path: str, message: str, *, source: str | None = None):
        self.issues.append(CaseException(
            self.case_id, code, path, message, source_ids=(source,) if source else (),
        ))

    def _record_error(self, default: str, path: str, error: BaseException):
        number = getattr(error, "winerror", None)
        suffix = f" (Windows error {number})" if number is not None else ""
        if isinstance(error, UnsafeCasePath):
            self.issue("UNSAFE_ENTRY", path, str(error))
        elif isinstance(error, CaseEntryChanged):
            self.issue("ENTRY_CHANGED", path, str(error))
        else:
            self.issue(default, path, f"Could not read the selected input{suffix}")

    def _check_time(self, path: str):
        if monotonic() >= self.deadline:
            raise _ScanLimit(path, "Inventory time budget exceeded")

    def _hash(self, source: BinaryIO, size: int, path: str) -> str:
        digest = hashlib.sha256()
        source.seek(0)
        left = size
        while left:
            self._check_time(path)
            chunk = source.read(min(left, _CHUNK_SIZE))
            if not chunk:
                raise CaseEntryChanged("File ended before its enumerated size")
            digest.update(chunk)
            left -= len(chunk)
        if source.read(1):
            raise CaseEntryChanged("File grew beyond its enumerated size")
        return digest.hexdigest()

    def _file(self, case: CaseDirectory, path: str, entry: CaseEntry):
        if entry.size < 0:
            self.issue("FILE_UNREADABLE", path, "Invalid file size")
            return
        if entry.size > self.limits.file_bytes:
            self.issue("FILE_LIMIT", path, "File size exceeds the inventory limit")
            return
        if entry.size > self.bytes_left:
            raise _ScanLimit(path, "Total input size exceeds the inventory limit")
        self.bytes_left -= entry.size
        rejected_zip = None
        try:
            with case.open_file(path, expected=entry) as source:
                media_type = detect_type(source, entry.size)
                digest = self._hash(source, entry.size, path)
                if is_zip_type(media_type):
                    try:
                        inspect_zip(source, deadline=self.deadline)
                    except ZipRejected as error:
                        rejected_zip = str(error)
                self._check_time(path)
            original = SourceFile(self.case_id, path, digest, media_type or "application/octet-stream")
        except (OSError, UnsafeCasePath) as error:
            self._record_error("FILE_UNREADABLE", path, error)
            return
        self.sources.append(original)
        if rejected_zip is not None:
            self.issue("ZIP_REJECTED", path, rejected_zip, source=original.id)
        elif media_type is None:
            self.issue(UNKNOWN_FORMAT, path, "Format could not be determined", source=original.id)

    def directory(
        self, case: CaseDirectory, path: str | None = None, expected: CaseEntry | None = None, depth: int = 0,
    ):
        scope = path or "."
        try:
            self._check_time(scope)
            with case.entries(path, expected=expected) as entries:
                children = {}
                for entry in entries:
                    self._check_time(scope)
                    if not self.entries_left:
                        raise _ScanLimit(scope, "Directory entry count exceeds the inventory limit")
                    self.entries_left -= 1
                    if entry.name in children:
                        raise CaseEntryChanged("Directory returned the same entry more than once")
                    children[entry.name] = entry
                self._check_time(scope)
                for name in sorted(children):
                    self._entry(case, path, children[name], depth)
        except (OSError, UnsafeCasePath) as error:
            self._record_error("DIRECTORY_UNREADABLE", scope, error)

    def _entry(self, case: CaseDirectory, parent: str | None, entry: CaseEntry, depth: int):
        path = f"{parent}/{entry.name}" if parent else entry.name
        # A filesystem can return an invalid UTF-16 name. Keep the report valid JSON.
        display = path.encode("utf-8", "backslashreplace").decode("utf-8")
        self._check_time(display)
        try:
            _validate_parts([entry.name])
        except UnsafeCasePath as error:
            self._record_error("UNSAFE_ENTRY", display, error)
            return
        if entry.reparse:
            self.issue("UNSAFE_ENTRY", path, "Reparse points are excluded from case access")
        elif entry.directory:
            if parent is None and entry.name.casefold() == _OUTPUT_DIRECTORY:
                return
            if depth >= self.limits.depth:
                self.issue("DIRECTORY_LIMIT", path, "Directory depth exceeds the inventory limit")
            else:
                self.directory(case, path, entry, depth + 1)
        else:
            self._file(case, path, entry)


def scan_case(
    root: str | os.PathLike[str], case_id: str, *, limits: ScanLimits = ScanLimits(),
) -> Manifest:
    """Scan read-only. Per-input errors are retained in the resulting manifest."""
    if not case_id.strip():
        raise ValueError("A nonempty case ID is required")
    try:
        with open_case(root, list_entries=True) as case:
            return scan_open_case(case, case_id, limits=limits)
    except (OSError, UnsafeCasePath, NotImplementedError) as error:
        scan = _Inventory(case_id, limits)
        scan._record_error("ROOT_UNAVAILABLE", ".", error)
        return Manifest(case_id, _VERSION, exceptions=tuple(scan.issues))


def scan_open_case(case: CaseDirectory, case_id: str, *, limits: ScanLimits = ScanLimits()) -> Manifest:
    """Scan an already pinned case root opened with directory-listing access."""
    if not case_id.strip():
        raise ValueError("A nonempty case ID is required")
    scan = _Inventory(case_id, limits)
    try:
        scan.directory(case)
    except _ScanLimit as error:
        scan.issue("SCAN_LIMIT", error.path, str(error))
    return Manifest(case_id, _VERSION, source_files=tuple(scan.sources), exceptions=tuple(scan.issues))
