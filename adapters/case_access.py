import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import BinaryIO, Iterator

from core.windows_names import valid_windows_component


class UnsafeCasePath(ValueError):
    """The requested path or handle does not meet the case boundary requirements."""


class CaseEntryChanged(OSError):
    """An entry changed while being inventoried."""


@dataclass(frozen=True)
class CaseEntry:
    name: str
    directory: bool
    reparse: bool
    file_id: int
    size: int
    write_time: int


_DRIVE = re.compile(r"[A-Za-z]:")


def _validate_parts(parts: list[str]) -> None:
    for part in parts:
        if not valid_windows_component(part):
            raise UnsafeCasePath("Invalid Windows path component")


def _split_root(root: str) -> tuple[str, list[str]]:
    root = root.replace("/", "\\")
    if root[:8].upper() == "\\\\?\\UNC\\":
        root = "\\\\" + root[8:]
    elif root.startswith("\\\\?\\"):
        root = root[4:]
        if not _DRIVE.fullmatch(root[:2]):
            raise UnsafeCasePath("Unsupported Windows namespace")

    if root.startswith("\\\\"):
        parts = root[2:].removesuffix("\\").split("\\")
        if len(parts) < 3:
            raise UnsafeCasePath("Select a case directory beneath the UNC share")
        _validate_parts(parts)
        server, share, *directories = parts
        if "@" in server or share.casefold() in {"ipc$", "pipe", "mailslot", "davwwwroot"}:
            raise UnsafeCasePath("UNC path must identify a file share")
        return f"\\\\?\\UNC\\{server}\\{share}\\", directories

    if root[2:3] != "\\" or not _DRIVE.fullmatch(root[:2]):
        raise UnsafeCasePath("Select an absolute Windows case directory")
    directories = root[3:].removesuffix("\\").split("\\")
    _validate_parts(directories)
    return root[:3], directories


def _split_relative(relative: str | os.PathLike[str]) -> list[str]:
    parts = os.fspath(relative).replace("/", "\\").split("\\")
    _validate_parts(parts)
    return parts


class CaseDirectory:
    """A pinned case root for the lifetime of an open_case context."""

    def __init__(self, handle: int):
        self._handle: int | None = handle

    @contextmanager
    def open_file(
        self, relative: str | os.PathLike[str], *, expected: CaseEntry | None = None,
    ) -> Iterator[BinaryIO]:
        """Open one regular file beneath this case for binary reading."""
        handle = self._handle
        if handle is None:
            raise ValueError("The case context is closed")
        *directories, filename = _split_relative(relative)

        from ._windows_access import open_relative

        with open_relative(handle, directories, filename, expected=expected) as source:
            yield source

    @contextmanager
    def entries(
        self, relative: str | None = None, *, expected: CaseEntry | None = None,
    ) -> Iterator[Iterator[CaseEntry]]:
        """Enumerate a directory while retaining its handles for child operations."""
        handle = self._handle
        if handle is None:
            raise ValueError("The case context is closed")
        directories = [] if relative is None else _split_relative(relative)

        from ._windows_access import list_relative

        with list_relative(handle, directories, expected=expected) as entries:
            yield entries


@contextmanager
def open_case(root: str | os.PathLike[str], *, list_entries: bool = False) -> Iterator[CaseDirectory]:
    """Pin one Windows case directory for multiple read-only file opens."""
    anchor, directories = _split_root(os.fspath(root))
    if os.name != "nt":
        raise NotImplementedError("Safe case access requires Windows file handles")

    from ._windows_access import open_root

    with open_root(anchor, directories, list_entries=list_entries) as handle:
        case = CaseDirectory(handle)
        try:
            yield case
        finally:
            case._handle = None
