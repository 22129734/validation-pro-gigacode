"""Verify and inventory a ZIP stream without mapping its names to filesystem paths."""

import hashlib
import io
import math
import stat
import unicodedata
import zlib
from dataclasses import dataclass
from time import monotonic
from typing import BinaryIO, Iterator

from ._zip_layout import (
    HAS_DESCRIPTOR, UTF8_NAMES, ZIP_START, ZipRecord, ZipRejected,
    check_extra, position_member, read_directory, read_exact,
)
from .case_access import UnsafeCasePath, _validate_parts


_CHUNK = 64 * 1024
_STORED, _DEFLATED = 0, 8
_DEFLATE_OPTIONS = 0x0006
_DOS_DIRECTORY, _REPARSE_POINT = 0x0010, 0x0400


@dataclass(frozen=True)
class ZipLimits:
    archive_bytes: int = 128 * 1024**2
    directory_bytes: int = 2 * 1024**2
    entries: int = 4096
    archive_depth: int = 3
    path_depth: int = 32
    file_bytes: int = 32 * 1024**2
    total_bytes: int = 128 * 1024**2
    ratio: int = 200
    seconds: float = 30

    def __post_init__(self):
        sizes = (
            self.archive_bytes, self.directory_bytes, self.entries, self.archive_depth,
            self.path_depth, self.file_bytes, self.total_bytes, self.ratio,
        )
        if any(type(value) is not int or value < 1 for value in sizes):
            raise ValueError("ZIP limits must be positive integers")
        if self.archive_depth > 8 or not math.isfinite(self.seconds) or self.seconds <= 0:
            raise ValueError("Invalid ZIP archive depth or time limit")


@dataclass(frozen=True)
class ZipMember:
    ancestors: tuple[str, ...]
    path: str
    directory: bool
    size: int
    sha256: str | None


class _Budget:
    def __init__(self, limits: ZipLimits, deadline: float | None):
        self.limits = limits
        self.deadline = monotonic() + limits.seconds
        if deadline is not None:
            self.deadline = min(deadline, self.deadline)
        self.entries_left = limits.entries
        self.bytes_left = limits.total_bytes

    def check_time(self):
        if monotonic() >= self.deadline:
            raise ZipRejected("ZIP inspection time budget exceeded")

    def consume(self, amount: int):
        self.check_time()
        if amount > self.bytes_left:
            raise ZipRejected("ZIP total expanded size exceeds the inspection limit")
        self.bytes_left -= amount


class _MemberPaths:
    def __init__(self):
        self.nodes: dict[str, tuple[str, bool]] = {}
        self.explicit: set[str] = set()

    def register(self, parts: list[str], directory: bool) -> str:
        for index in range(1, len(parts) + 1):
            prefix = "/".join(parts[:index])
            key = unicodedata.normalize("NFC", prefix).casefold()
            node = prefix, directory or index < len(parts)
            if self.nodes.setdefault(key, node) != node:
                raise ZipRejected("ZIP member paths collide")
        if key in self.explicit:
            raise ZipRejected("ZIP contains a duplicate member path")
        self.explicit.add(key)
        return prefix


def _member_name(record: ZipRecord, max_depth: int) -> tuple[list[str], bool]:
    try:
        name = record.name.decode("utf-8" if record.flags & UTF8_NAMES else "cp437")
        directory = name.endswith("/")
        parts = name.removesuffix("/").split("/")
        _validate_parts(parts)
    except (UnicodeError, UnsafeCasePath) as error:
        raise ZipRejected("ZIP member path is not a valid relative Windows path") from error
    if len(parts) > max_depth or any(len(part.encode("utf-16-le")) > 510 for part in parts):
        raise ZipRejected("ZIP member path exceeds the inspection limits")
    mode = stat.S_IFMT(record.attrs >> 16)
    if record.attrs & _REPARSE_POINT or mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG):
        raise ZipRejected("ZIP member is a link, reparse point, or special file")
    if not directory and record.attrs & _DOS_DIRECTORY:
        raise ZipRejected("ZIP member directory attributes do not match its path")
    if directory and record.size:
        raise ZipRejected("ZIP directory entry contains file data")
    return parts, directory


def _expanded(source: BinaryIO, record: ZipRecord, budget: _Budget) -> Iterator[bytes]:
    decoder = zlib.decompressobj(-zlib.MAX_WBITS) if record.method == _DEFLATED else None
    remaining = record.packed
    expanded = 0
    while remaining:
        budget.check_time()
        chunk = read_exact(source, min(remaining, _CHUNK))
        remaining -= len(chunk)
        if decoder is None:
            yield chunk
            continue
        while chunk:
            budget.check_time()
            if decoder.eof:
                raise ZipRejected("ZIP compressed data extends past the end of its stream")
            output = decoder.decompress(chunk, min(_CHUNK, record.size - expanded + 1))
            if decoder.unused_data:
                raise ZipRejected("ZIP compressed data extends past the end of its stream")
            if output:
                expanded += len(output)
                yield output
            chunk = decoder.unconsumed_tail
    if decoder is not None:
        while not decoder.eof:
            budget.check_time()
            output = decoder.decompress(b"", min(_CHUNK, record.size - expanded + 1))
            if not output:
                if decoder.eof:
                    break
                raise ZipRejected("ZIP compressed stream ended early")
            expanded += len(output)
            yield output


def _check_features(record: ZipRecord) -> None:
    flags = UTF8_NAMES | HAS_DESCRIPTOR
    if record.method == _DEFLATED:
        flags |= _DEFLATE_OPTIONS
    if record.flags & ~flags or record.method not in (_STORED, _DEFLATED):
        raise ZipRejected("ZIP uses unsupported compression, encryption, or member flags")
    if record.method == _STORED and record.packed != record.size:
        raise ZipRejected("ZIP stored member sizes do not match")
    check_extra(record.extra)


def _read_member(source: BinaryIO, record: ZipRecord, budget: _Budget) -> tuple[str, io.BytesIO | None]:
    limits = budget.limits
    ceiling = min(limits.file_bytes, record.packed * limits.ratio)
    if record.size > ceiling or record.size > budget.bytes_left:
        raise ZipRejected("ZIP member size or expansion ratio exceeds the inspection limits")
    digest = hashlib.sha256()
    crc, size = 0, 0
    prefix = b""
    nested = None
    try:
        for chunk in _expanded(source, record, budget):
            size += len(chunk)
            if size > ceiling or size > record.size:
                raise ZipRejected("ZIP member exceeds its declared or permitted expanded size")
            budget.consume(len(chunk))
            digest.update(chunk)
            crc = zlib.crc32(chunk, crc)
            if nested is not None:
                nested.write(chunk)
            elif len(prefix) < 4:
                sample = prefix + chunk
                prefix = sample[:4]
                if prefix in ZIP_START:
                    if record.size > limits.archive_bytes:
                        raise ZipRejected("Nested ZIP compressed size exceeds the inspection limit")
                    nested = io.BytesIO(sample)
                    nested.seek(0, io.SEEK_END)
        if size != record.size or crc != record.crc:
            raise ZipRejected("ZIP member actual size or CRC does not match the central directory")
    except zlib.error as error:
        raise ZipRejected("ZIP compressed member is corrupt") from error
    return digest.hexdigest(), nested


def _inspect(source: BinaryIO, ancestors: tuple[str, ...], budget: _Budget, members: list[ZipMember]):
    budget.check_time()
    limits = budget.limits
    if len(ancestors) >= limits.archive_depth:
        raise ZipRejected("ZIP nesting depth exceeds the inspection limit")
    size = source.seek(0, io.SEEK_END)
    if size > limits.archive_bytes:
        raise ZipRejected("ZIP compressed size exceeds the inspection limit")
    if not ancestors:
        budget.bytes_left = min(budget.bytes_left, size * limits.ratio)
    central, records = read_directory(
        source, size, max_bytes=limits.directory_bytes, max_entries=budget.entries_left,
    )
    budget.entries_left -= len(records)
    ordered = sorted(records, key=lambda record: record.offset)
    if (ordered[0].offset if ordered else central) != 0:
        raise ZipRejected("ZIP has unsupported data before the first member")
    paths = _MemberPaths()
    prepared = []
    for record in ordered:
        budget.check_time()
        _check_features(record)
        parts, directory = _member_name(record, limits.path_depth)
        prepared.append((paths.register(parts, directory), directory))
    for index, (record, (path, directory)) in enumerate(zip(ordered, prepared)):
        budget.check_time()
        boundary = ordered[index + 1].offset if index + 1 < len(ordered) else central
        if boundary > central:
            raise ZipRejected("ZIP member offset lies outside the file data")
        position_member(source, record, boundary)
        digest, nested = _read_member(source, record, budget)
        members.append(ZipMember(ancestors, path, directory, record.size, None if directory else digest))
        if nested is not None:
            with nested:
                _inspect(nested, (*ancestors, path), budget, members)
    budget.check_time()


def inspect_zip(
    source: BinaryIO, *, limits: ZipLimits = ZipLimits(), deadline: float | None = None,
) -> tuple[ZipMember, ...]:
    """Return a verified member inventory, or raise ZipRejected for the entire archive."""
    members: list[ZipMember] = []
    _inspect(source, (), _Budget(limits, deadline), members)
    return tuple(sorted(members, key=lambda member: (member.ancestors, member.path)))
