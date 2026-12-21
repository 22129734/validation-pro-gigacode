"""Windows-only handle operations for read-only case access."""

import ctypes as ct
import msvcrt
import os
import re
import struct
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as w
from typing import BinaryIO, Iterator

from .case_access import CaseEntry, CaseEntryChanged, UnsafeCasePath, _split_root


_SYNCHRONIZED_ATTRIBUTES = 0x00100080  # SYNCHRONIZE | FILE_READ_ATTRIBUTES
_FILE_READ_DATA, _FILE_TRAVERSE = 0x0001, 0x0020
_SHARE_READ, _SHARE_WRITE = 0x0001, 0x0002
_OPEN_EXISTING, _FILE_OPEN = 3, 1
_BACKUP_SEMANTICS, _FLAG_OPEN_REPARSE_POINT = 0x02000000, 0x00200000
_OPEN_REPARSE_POINT, _SYNCHRONOUS_NONALERT = 0x00200000, 0x0020
_CASE_INSENSITIVE, _DONT_REPARSE = 0x0040, 0x1000
_DIRECTORY_ATTRIBUTE, _REPARSE_ATTRIBUTE = 0x0010, 0x0400
_FILE_TYPE_DISK, _DRIVE_REMOTE = 1, 4
_VOLUME_NAME_GUID = 1
_INVALID_HANDLE = w.HANDLE(-1).value
_VOLUME_ROOT = re.compile(r"\\\\\?\\Volume\{[0-9a-f-]{36}\}\\", re.I)
_LIST_DIRECTORY = 0x0001
_DIR_INFO, _DIR_RESTART_INFO, _NO_MORE_FILES = 10, 11, 18
_DIR_HEADER = struct.Struct("<II6qIII28xQ")


class _UnicodeString(ct.Structure):
    _fields_ = [("length", w.USHORT), ("maximum_length", w.USHORT), ("buffer", ct.c_void_p)]


class _ObjectAttributes(ct.Structure):
    _fields_ = [
        ("length", w.ULONG),
        ("root_directory", w.HANDLE),
        ("name", ct.POINTER(_UnicodeString)),
        ("attributes", w.ULONG),
        ("security_descriptor", ct.c_void_p),
        ("security_qos", ct.c_void_p),
    ]


class _IoStatusBlock(ct.Structure):
    _fields_ = [("status_or_pointer", ct.c_void_p), ("information", ct.c_size_t)]


class _FileInformation(ct.Structure):
    _fields_ = [
        ("attributes", w.DWORD),
        ("creation_time", w.FILETIME),
        ("access_time", w.FILETIME),
        ("write_time", w.FILETIME),
        ("volume_serial", w.DWORD),
        ("size_high", w.DWORD),
        ("size_low", w.DWORD),
        ("links", w.DWORD),
        ("index_high", w.DWORD),
        ("index_low", w.DWORD),
    ]


_kernel = ct.WinDLL("kernel32", use_last_error=True)
_nt = ct.WinDLL("ntdll")
_mpr = ct.WinDLL("mpr")

_create_file = _kernel.CreateFileW
_create_file.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ct.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
_create_file.restype = w.HANDLE
_file_type = _kernel.GetFileType
_file_type.argtypes, _file_type.restype = [w.HANDLE], w.DWORD
_file_information = _kernel.GetFileInformationByHandle
_file_information.argtypes = [w.HANDLE, ct.POINTER(_FileInformation)]
_file_information.restype = w.BOOL
_directory_information = _kernel.GetFileInformationByHandleEx
_directory_information.argtypes = [w.HANDLE, ct.c_int, ct.c_void_p, w.DWORD]
_directory_information.restype = w.BOOL
_close = _kernel.CloseHandle
_close.argtypes, _close.restype = [w.HANDLE], w.BOOL

_drive_type = _kernel.GetDriveTypeW
_drive_type.argtypes, _drive_type.restype = [w.LPCWSTR], w.UINT
_final_path = _kernel.GetFinalPathNameByHandleW
_final_path.argtypes, _final_path.restype = [w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD], w.DWORD
_network_path = _mpr.WNetGetConnectionW
_network_path.argtypes = [w.LPCWSTR, w.LPWSTR, ct.POINTER(w.DWORD)]
_network_path.restype = w.DWORD

_open_child = _nt.NtCreateFile
_open_child.argtypes = [
    ct.POINTER(w.HANDLE), w.ULONG, ct.POINTER(_ObjectAttributes), ct.POINTER(_IoStatusBlock),
    ct.c_void_p, w.ULONG, w.ULONG, w.ULONG, w.ULONG, ct.c_void_p, w.ULONG,
]
_open_child.restype = w.LONG
_status_to_error = _nt.RtlNtStatusToDosError
_status_to_error.argtypes, _status_to_error.restype = [w.LONG], w.ULONG


def _resolve_anchor(anchor: str, directories: list[str]) -> tuple[str, list[str]]:
    if anchor.startswith("\\\\"):
        return anchor, directories
    if _drive_type(anchor) == _DRIVE_REMOTE:
        destination = ct.create_unicode_buffer(32768)
        size = w.DWORD(len(destination))
        error = _network_path(anchor[:2], destination, ct.byref(size))
        if error:
            raise ct.WinError(error)
        if not destination.value.startswith("\\\\"):
            raise UnsafeCasePath("Mapped drive must identify a UNC file share")
        remote_anchor, remote_dirs = _split_root(
            destination.value.rstrip("\\") + "\\" + "\\".join(directories)
        )
        return remote_anchor, remote_dirs
    return "\\\\?\\" + anchor, directories


def _require_volume_root(handle: int) -> None:
    # A drive alias to an arbitrary subdirectory is not a trusted volume anchor.
    path = ct.create_unicode_buffer(64)
    length = _final_path(handle, path, len(path), _VOLUME_NAME_GUID)
    if not length:
        raise ct.WinError(ct.get_last_error())
    if length >= len(path) or not _VOLUME_ROOT.fullmatch(path.value):
        raise UnsafeCasePath("Drive root must resolve to a local volume root")


def _check_handle(handle: int, *, directory: bool) -> _FileInformation:
    if _file_type(handle) != _FILE_TYPE_DISK:
        raise UnsafeCasePath("The source is not on a disk filesystem")
    info = _FileInformation()
    if not _file_information(handle, ct.byref(info)):
        raise ct.WinError(ct.get_last_error())
    if info.attributes & _REPARSE_ATTRIBUTE:
        raise UnsafeCasePath("Reparse points are excluded from case access")
    if bool(info.attributes & _DIRECTORY_ATTRIBUTE) != directory:
        raise UnsafeCasePath("Unexpected file or directory type")
    if not directory and info.links != 1:
        raise UnsafeCasePath("The source must have exactly one filesystem link")
    return info


def _file_stamp(info: _FileInformation) -> tuple[int, int, int]:
    file_id = (info.index_high << 32) | info.index_low
    size = (info.size_high << 32) | info.size_low
    write_time = (info.write_time.dwHighDateTime << 32) | info.write_time.dwLowDateTime
    return file_id, size, write_time


def _check_expected(info: _FileInformation, expected: CaseEntry) -> None:
    identity, size, write_time = _file_stamp(info)
    if not expected.file_id or not identity:
        raise UnsafeCasePath("Filesystem did not supply an entry identity")
    if identity != expected.file_id:
        raise CaseEntryChanged("Entry identity changed after enumeration")
    # Directory timestamps in an enumeration can lag the opened handle.
    # list_relative checks for changes using that same handle throughout the walk.
    if not expected.directory and (size, write_time) != (expected.size, expected.write_time):
        raise CaseEntryChanged("Entry metadata changed after enumeration")


def _open_component(parent: int, part: str, *, directory: bool, list_entries: bool = False) -> int:
    # part is exactly one validated component, never a path with separators.
    encoded = part.encode("utf-16-le")
    if len(encoded) > 65532:
        raise UnsafeCasePath("Windows path component is too long")
    buffer = ct.create_string_buffer(encoded + b"\0\0")
    name = _UnicodeString(len(encoded), len(encoded) + 2, ct.addressof(buffer))
    attributes = _ObjectAttributes(
        ct.sizeof(_ObjectAttributes), parent, ct.pointer(name),
        _CASE_INSENSITIVE | _DONT_REPARSE, None, None,
    )
    result = w.HANDLE()
    access = _SYNCHRONIZED_ATTRIBUTES | (_FILE_TRAVERSE if directory else _FILE_READ_DATA)
    if list_entries:
        access |= _LIST_DIRECTORY
    status = _open_child(
        ct.byref(result), access,
        ct.byref(attributes), ct.byref(_IoStatusBlock()), None, 0,
        _SHARE_READ | _SHARE_WRITE if directory else _SHARE_READ,
        _FILE_OPEN, _OPEN_REPARSE_POINT | _SYNCHRONOUS_NONALERT, None, 0,
    )
    if status < 0:
        if status & 0xFFFFFFFF == 0xC000050B:  # STATUS_REPARSE_POINT_ENCOUNTERED
            raise UnsafeCasePath("Reparse points are excluded from case access")
        raise ct.WinError(_status_to_error(status))
    return result.value


@contextmanager
def open_root(anchor: str, directories: list[str], *, list_entries: bool = False) -> Iterator[int]:
    anchor, directories = _resolve_anchor(anchor, directories)
    with ExitStack() as parents:
        parent = _create_file(
            anchor, _SYNCHRONIZED_ATTRIBUTES | _FILE_TRAVERSE, _SHARE_READ | _SHARE_WRITE,
            None, _OPEN_EXISTING, _BACKUP_SEMANTICS | _FLAG_OPEN_REPARSE_POINT, None,
        )
        if parent == _INVALID_HANDLE:
            raise ct.WinError(ct.get_last_error())
        parents.callback(_close, parent)
        _check_handle(parent, directory=True)
        if not anchor.startswith("\\\\?\\UNC\\"):
            _require_volume_root(parent)
        yield _open_directories(parents, parent, directories, list_entries=list_entries)


def _open_directories(
    parents: ExitStack, parent: int, directories: list[str], *, list_entries: bool = False,
) -> int:
    for index, directory in enumerate(directories):
        list_current = list_entries and index == len(directories) - 1
        parent = _open_component(parent, directory, directory=True, list_entries=list_current)
        parents.callback(_close, parent)
        _check_handle(parent, directory=True)
    return parent


@contextmanager
def open_relative(
    root: int, directories: list[str], filename: str, *, expected: CaseEntry | None = None,
) -> Iterator[BinaryIO]:
    with ExitStack() as parents:
        parent = _open_directories(parents, root, directories)
        handle = _open_component(parent, filename, directory=False)
        try:
            info = _check_handle(handle, directory=False)
            if expected is not None:
                _check_expected(info, expected)
            descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            _close(handle)
            raise
        try:
            source = os.fdopen(descriptor, "rb")
        except BaseException:
            os.close(descriptor)
            raise
        with source:
            yield source
            if expected is not None:
                _check_expected(_check_handle(handle, directory=False), expected)


def _directory_entries(handle: int) -> Iterator[CaseEntry]:
    buffer = ct.create_string_buffer(64 * 1024)
    info_class = _DIR_RESTART_INFO
    while True:
        ct.memset(buffer, 0, len(buffer))
        if not _directory_information(handle, info_class, buffer, len(buffer)):
            error = ct.get_last_error()
            if error == _NO_MORE_FILES:
                return
            raise ct.WinError(error)
        info_class = _DIR_INFO
        offset = 0
        while True:
            if offset + _DIR_HEADER.size > len(buffer):
                raise OSError("Invalid directory record header")
            next_offset, _, _, _, write_time, _, size, _, attrs, name_bytes, _, file_id = (
                _DIR_HEADER.unpack_from(buffer, offset)
            )
            start = offset + _DIR_HEADER.size
            end = start + name_bytes
            if (
                not name_bytes or name_bytes % 2 or end > len(buffer)
                or (next_offset and (offset + next_offset < end or next_offset % 8))
            ):
                raise OSError("Invalid directory record layout")
            name = buffer[start:end].decode("utf-16-le", errors="surrogatepass")
            if name not in {".", ".."}:
                yield CaseEntry(
                    name, bool(attrs & _DIRECTORY_ATTRIBUTE), bool(attrs & _REPARSE_ATTRIBUTE),
                    file_id, size, write_time,
                )
            if not next_offset:
                break
            offset += next_offset


@contextmanager
def list_relative(
    root: int, directories: list[str], *, expected: CaseEntry | None = None,
) -> Iterator[Iterator[CaseEntry]]:
    with ExitStack() as parents:
        parent = _open_directories(parents, root, directories, list_entries=True)
        before = _check_handle(parent, directory=True)
        if expected is not None:
            _check_expected(before, expected)
        entries = _directory_entries(parent)
        try:
            yield entries
            after = _check_handle(parent, directory=True)
            if _file_stamp(before) != _file_stamp(after):
                raise CaseEntryChanged("Directory metadata changed during enumeration")
        finally:
            entries.close()
