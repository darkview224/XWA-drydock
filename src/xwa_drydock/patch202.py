"""The .202 patch format.

A file name of 13 bytes padded with NUL, the number of records (16 bits), then
for each record the offset (32 bits), the length (8 bits) and the new bytes.
What follows is a comment. Numbers are little-endian.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .errors import PackageError

_NAME_SIZE = 13


@dataclass(frozen=True)
class Patch202:
    target: str                             # the file it was made for
    records: tuple[tuple[int, bytes], ...]  # offset, new bytes
    comment: str


def parse(data: bytes) -> Patch202:
    """Read a patch. PackageError when it is cut short or has a negative offset."""
    try:
        (count,) = struct.unpack_from("<H", data, _NAME_SIZE)
        position = _NAME_SIZE + 2
        records = []
        for number in range(1, count + 1):
            offset, length = struct.unpack_from("<iB", data, position)
            position += 5
            value = data[position:position + length]
            if len(value) < length:
                raise PackageError("The patch is cut short")
            if offset < 0:
                raise PackageError(f"The patch has a negative offset in record {number}")
            records.append((offset, value))
            position += length
    except struct.error:
        raise PackageError("The patch is cut short") from None
    target = data[:_NAME_SIZE].split(b"\0", 1)[0]
    return Patch202(target.decode("cp1252", "replace"), tuple(records), data[position:].decode("cp1252", "replace"))


def apply(patch: Patch202, content: bytearray) -> None:
    """Write the records into content. When one doesn't fit, nothing is changed."""
    needed = max((offset + len(value) for offset, value in patch.records), default=0)
    if needed > len(content):
        raise PackageError(f"The patch needs a file of at least {needed} bytes, but this one has {len(content)}")
    for offset, value in patch.records:
        content[offset:offset + len(value)] = value
