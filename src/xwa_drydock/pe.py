"""Reads the version number of a Windows program."""

from __future__ import annotations

import re
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, NamedTuple

_RESOURCES = 2           # index in the data directories
_VERSION_TYPE = 16       # RT_VERSION
_FIXED_MAGIC = 0xFEEF04BD
_IS_FOLDER = 0x80000000  # in the offset of a resource directory entry
_MAX_ENTRIES = 256       # sections, or entries read from one resource directory
_MAX_BLOCKS = 16         # version blocks tried
_MAX_BLOCK_SIZE = 1024 * 1024
_VERSION = re.compile(r"\s*[0-9]{1,9}(\s*[.,]\s*[0-9]{1,9})*\s*")


def product_version(path: Path) -> str | None:
    """The ProductVersion text, else the fixed product version, else None. Never raises."""
    try:
        path = Path(path)
        if not path.is_file():
            return None
        with open(path, "rb") as file:
            fixed = None
            for block in _version_blocks(file):
                text, numbers = _read_version(block)
                if text:
                    return text
                fixed = fixed or numbers
            return fixed
    except (OSError, ValueError, struct.error):
        return None


def same_version(a: str, b: str) -> bool:
    """Compare version numbers: "2.02.00" is "2, 2, 0, 0". Other texts must be equal."""
    first, second = _numbers(a), _numbers(b)
    if first is None or second is None:
        return a == b
    return first == second


def _numbers(text: str) -> list[int] | None:
    if not _VERSION.fullmatch(text):
        return None
    numbers = [int(number) for number in re.findall("[0-9]+", text)]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    return numbers


def _read(file: BinaryIO, offset: int, size: int) -> bytes:
    file.seek(offset)
    data = file.read(size)
    if len(data) != size:
        raise ValueError("cut short")
    return data


class _Section(NamedTuple):
    address: int
    size: int      # in the file
    offset: int


def _version_blocks(file: BinaryIO) -> Iterator[bytes]:
    """The content of each version resource."""
    dos = _read(file, 0, 64)
    start, = struct.unpack_from("<I", dos, 60)
    signature, _, section_count, _, _, _, optional_size, _ = struct.unpack("<4sHHIIIHH", _read(file, start, 24))
    if dos[:2] != b"MZ" or signature != b"PE\0\0":
        return
    optional = _read(file, start + 24, optional_size)
    magic, = struct.unpack_from("<H", optional)
    if magic not in (0x10B, 0x20B):
        return
    directories = 96 if magic == 0x10B else 112    # PE32, PE32+
    directory_count, = struct.unpack_from("<I", optional, directories - 4)
    if directory_count <= _RESOURCES:
        return
    resources, _ = struct.unpack_from("<II", optional, directories + 8 * _RESOURCES)
    sections = []
    for index in range(min(section_count, _MAX_ENTRIES)):
        header = _read(file, start + 24 + optional_size + 40 * index, 40)
        address, size, offset = struct.unpack_from("<III", header, 12)
        sections.append(_Section(address, size, offset))

    base = _file_offset(sections, resources)
    tried = 0
    for kind, names in _entries(file, base, 0):
        if kind != _VERSION_TYPE or not names & _IS_FOLDER:
            continue
        for _, languages in _entries(file, base, names):
            if not languages & _IS_FOLDER:
                continue
            for _, leaf in _entries(file, base, languages):
                if leaf & _IS_FOLDER:
                    continue
                if tried == _MAX_BLOCKS:
                    return
                tried += 1
                address, size = struct.unpack("<II", _read(file, base + leaf, 8))
                yield _read(file, _file_offset(sections, address), min(size, _MAX_BLOCK_SIZE))


def _file_offset(sections: list[_Section], address: int) -> int:
    for section in sections:
        if section.address <= address < section.address + section.size:
            return section.offset + address - section.address
    raise ValueError("address outside the file")


def _entries(file: BinaryIO, base: int, offset: int) -> list[tuple[int, int]]:
    """(id, offset) of the entries of a resource directory."""
    offset &= ~_IS_FOLDER
    named, numbered = struct.unpack_from("<HH", _read(file, base + offset, 16), 12)
    count = min(named + numbered, _MAX_ENTRIES)
    return list(struct.iter_unpack("<II", _read(file, base + offset + 16, 8 * count)))


class _Node(NamedTuple):
    """A block in a version resource: a key, a value, and more blocks."""

    key: str
    value: int           # offset
    value_length: int    # in bytes or in characters, depending on who wrote the file
    end: int


def _align(offset: int) -> int:
    return (offset + 3) & ~3


def _node(data: bytes, start: int, limit: int) -> _Node | None:
    if start + 6 > limit:
        return None
    length, value_length = struct.unpack_from("<HH", data, start)
    end = min(start + length, limit)
    key_end = start + 6
    while key_end + 2 <= end and data[key_end:key_end + 2] != b"\0\0":
        key_end += 2
    if key_end + 2 > end:
        return None
    key = data[start + 6:key_end].decode("utf-16-le", "replace")
    return _Node(key, _align(key_end + 2), value_length, end)


def _nodes(data: bytes, start: int, limit: int) -> Iterator[_Node]:
    while node := _node(data, start, limit):
        yield node
        start = _align(node.end)


def _read_version(data: bytes) -> tuple[str | None, str | None]:
    """The ProductVersion text and the fixed product version."""
    root = _node(data, 0, len(data))
    if root is None or root.key != "VS_VERSION_INFO":
        return None, None
    fixed = None
    if root.value_length >= 24 and root.value + 24 <= root.end:
        magic, _, _, _, high, low = struct.unpack_from("<6I", data, root.value)
        if magic == _FIXED_MAGIC:
            fixed = f"{high >> 16}.{high & 0xFFFF}.{low >> 16}.{low & 0xFFFF}"
    for info in _nodes(data, _align(root.value + root.value_length), root.end):
        if info.key != "StringFileInfo":
            continue
        for table in _nodes(data, info.value, info.end):
            for string in _nodes(data, table.value, table.end):
                if string.key == "ProductVersion":
                    text = data[string.value:string.end].decode("utf-16-le", "replace")
                    if text := text.partition("\0")[0].strip():
                        return text, fixed
    return None, fixed
