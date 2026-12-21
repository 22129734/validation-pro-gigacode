"""Bounded ZIP metadata shared by format detection and archive inspection."""

import struct
from dataclasses import dataclass
from typing import BinaryIO


ZIP_START = (b"PK\x03\x04", b"PK\x05\x06")
END = struct.Struct("<4s4H2IH")
CENTRAL = struct.Struct("<4s6H3I5H2I")
LOCAL = struct.Struct("<4s5H3I2H")
DESCRIPTOR = struct.Struct("<III")
EXTRA_HEADER = struct.Struct("<HH")
HAS_DESCRIPTOR = 0x0008
UTF8_NAMES = 0x0800


class ZipRejected(ValueError):
    """The archive is invalid, unsupported, or exceeds an inspection limit."""


@dataclass(frozen=True)
class ZipRecord:
    name: bytes
    flags: int
    method: int
    crc: int
    packed: int
    size: int
    attrs: int
    offset: int
    extra: bytes = b""


def read_exact(source: BinaryIO, size: int) -> bytes:
    data = source.read(size)
    if len(data) != size:
        raise ZipRejected("ZIP data ended early")
    return data


def _find_end(tail: bytes, start: int) -> tuple[int, int, int]:
    stop = len(tail)
    while True:
        end = tail.rfind(ZIP_START[1], 0, stop)
        if end < 0:
            raise ZipRejected("ZIP end of central directory is missing or unsupported")
        stop = end
        if end + END.size > len(tail):
            continue
        _, disk, directory_disk, local_count, count, length, offset, comment = END.unpack_from(tail, end)
        if (
            not disk and not directory_disk and local_count == count and count != 0xFFFF
            and offset + length == start + end and end + END.size + comment == len(tail)
        ):
            return count, length, offset


def check_extra(extra: bytes) -> None:
    position = 0
    while position < len(extra):
        if position + EXTRA_HEADER.size > len(extra):
            raise ZipRejected("ZIP extra field header is truncated")
        tag, length = EXTRA_HEADER.unpack_from(extra, position)
        position += EXTRA_HEADER.size + length
        if position > len(extra):
            raise ZipRejected("ZIP extra field data is truncated")
        # These fields can carry alternate sizes, paths, or Unix link metadata.
        if tag in (0x0001, 0x000D, 0x7075, 0x756E):
            raise ZipRejected("ZIP uses unsupported alternate metadata")


def read_directory(
    source: BinaryIO, size: int, *, max_bytes: int, max_entries: int,
) -> tuple[int, tuple[ZipRecord, ...]]:
    tail_size = min(size, END.size + 65535)
    source.seek(size - tail_size)
    tail = read_exact(source, tail_size)
    count, length, offset = _find_end(tail, size - tail_size)
    if length > max_bytes or count > max_entries:
        raise ZipRejected("ZIP central directory exceeds the inspection limits")
    source.seek(offset)
    directory = read_exact(source, length)
    records = []
    position = 0
    for _ in range(count):
        start = position + CENTRAL.size
        if start > length:
            raise ZipRejected("ZIP central directory header is truncated")
        (signature, _, _, flags, method, _, _, crc, packed, unpacked,
         name_size, extra_size, comment_size, member_disk, _, attrs, local_offset) = (
            CENTRAL.unpack_from(directory, position)
        )
        position = start + name_size + extra_size + comment_size
        if (
            signature != b"PK\x01\x02" or not name_size or position > length
            or member_disk or 0xFFFFFFFF in (packed, unpacked, local_offset)
        ):
            raise ZipRejected("ZIP central directory contains an invalid or unsupported member")
        extra_start = start + name_size
        records.append(ZipRecord(
            directory[start:extra_start], flags, method, crc, packed, unpacked, attrs, local_offset,
            directory[extra_start:extra_start + extra_size],
        ))
    if position != length:
        raise ZipRejected("ZIP central directory length does not match its entries")
    return offset, tuple(records)


def position_member(source: BinaryIO, record: ZipRecord, boundary: int) -> None:
    """Verify local metadata and position the stream at the compressed data."""
    if record.offset + LOCAL.size > boundary:
        raise ZipRejected("ZIP local header exceeds its member boundary")
    source.seek(record.offset)
    signature, _, flags, method, _, _, crc, packed, size, name_size, extra_size = (
        LOCAL.unpack(read_exact(source, LOCAL.size))
    )
    if signature != ZIP_START[0] or flags != record.flags or method != record.method:
        raise ZipRejected("ZIP local header does not match the central directory")
    start = record.offset + LOCAL.size + name_size + extra_size
    end = start + record.packed
    if end > boundary or name_size != len(record.name) or read_exact(source, name_size) != record.name:
        raise ZipRejected("ZIP local member name or size is inconsistent")
    check_extra(read_exact(source, extra_size))
    expected = record.crc, record.packed, record.size
    if record.flags & HAS_DESCRIPTOR:
        if (crc, packed, size) not in ((0, 0, 0), expected):
            raise ZipRejected("ZIP local header contains inconsistent sizes")
        length = boundary - end
        if length not in (DESCRIPTOR.size, DESCRIPTOR.size + 4):
            raise ZipRejected("ZIP member data descriptor has an unsupported layout")
        source.seek(end)
        descriptor = read_exact(source, length)
        if length == DESCRIPTOR.size + 4:
            if not descriptor.startswith(b"PK\x07\x08"):
                raise ZipRejected("ZIP member data descriptor signature is invalid")
            descriptor = descriptor[4:]
        if DESCRIPTOR.unpack(descriptor) != expected:
            raise ZipRejected("ZIP member data descriptor does not match the central directory")
    elif end != boundary or (crc, packed, size) != expected:
        raise ZipRejected("ZIP member sizes or offsets are inconsistent")
    source.seek(start)
