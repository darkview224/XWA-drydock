"""Reads a mod package: a zip with Package.json and one zip for each component.

Packages are untrusted. Anything damaged or unsupported raises PackageError
with the component and entry; unsafe file paths are left in FileEntry.path, and
GameTree and engine.preflight refuse them.
"""

from __future__ import annotations

import io
import json
import lzma
import os
import re
import shutil
import stat
import struct
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from . import rtf
from .errors import PackageError
from .paths import GameTree, fold, split_path
from .textedit import decode_1252, split_lines
from .ui import Reporter, clean

ALWAYS = "always"
IF_NEWER = "if-newer"
_PREFIXES = {"overwriteon": ALWAYS, "overwriteifnewer": IF_NEWER}

_CHUNK = 1024 * 1024
_MEMORY_LIMIT = 32 * _CHUNK     # for entries that are read whole: scripts, patches, Package.json
_DOCUMENT_LIMIT = 128 * _CHUNK  # a readme can have many pictures
_METHOD_NAMES = {1: "Shrink", 6: "Implode", 9: "Deflate64", 12: "BZip2", 14: "LZMA", 93: "Zstandard", 95: "XZ",
                 98: "PPMd", 99: "AES encryption"}
_SUPPORTED = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA,
              getattr(zipfile, "ZIP_ZSTANDARD", zipfile.ZIP_STORED)}
# What zipfile and the decompressors raise for bad data. bz2 raises OSError.
_DAMAGED = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, NotImplementedError, RuntimeError,
            struct.error, ValueError, OverflowError, OSError)


@dataclass(frozen=True)
class Requirement:
    name: str
    description: str
    file_name: str
    method: str
    parameters: tuple[str, ...]


@dataclass(frozen=True)
class Item:
    key: str
    name: str
    description: str
    is_selected: bool
    is_fixed: bool


@dataclass(frozen=True)
class Group:
    name: str
    is_switch: bool
    visibility_key: str
    items: tuple[Item, ...]

    @property
    def hidden(self) -> bool:
        return fold(self.visibility_key) == "hide"


@dataclass(frozen=True)
class PackageInfo:
    name: str
    version: str
    requirements: tuple[Requirement, ...]
    groups: tuple[Group, ...]
    flags: tuple[str, ...]      # names of the other settings that are true


@dataclass(frozen=True)
class ScriptLine:
    number: int
    text: str


@dataclass(frozen=True)
class FileEntry:
    path: str               # in the game folder, as given in the zip; may be unsafe
    mode: str               # ALWAYS or IF_NEWER
    size: int
    mtime: float | None     # None when the zip has no valid date
    name: str               # in the component zip
    info: zipfile.ZipInfo = field(repr=False, compare=False)


class _Window(io.RawIOBase):
    """A read-only part of a file, as a file."""

    def __init__(self, fd: int, start: int, size: int):
        self._fd, self._start, self._size = fd, start, size
        self._position = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        base = {os.SEEK_SET: 0, os.SEEK_CUR: self._position, os.SEEK_END: self._size}[whence]
        if base + offset < 0:
            raise ValueError("negative seek position")
        self._position = base + offset
        return self._position

    def readinto(self, buffer: Any) -> int:
        wanted = min(len(buffer), max(self._size - self._position, 0))
        data = os.pread(self._fd, wanted, self._start + self._position)
        buffer[:len(data)] = data
        self._position += len(data)
        return len(data)


class _EntryReader(io.RawIOBase):
    """An entry's content. Damage, and a wrong size, raise PackageError."""

    def __init__(self, source: BinaryIO, size: int, where: str):
        self._source, self._left, self._where = source, size, where

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        with _damage(self._where):
            data = self._source.read(len(buffer))
            if not data and self._left and len(buffer):
                raise EOFError("it is shorter than the zip says")
        buffer[:len(data)] = data
        self._left -= len(data)
        return len(data)

    def close(self) -> None:
        if not self.closed:
            self._source.close()
        super().close()


@contextmanager
def _damage(where: str) -> Iterator[None]:
    try:
        yield
    except _DAMAGED as error:
        reason = clean(error) or type(error).__name__
        raise PackageError(f"{where} is damaged or can't be read: {reason}") from error


def _label(where: str, name: str) -> str:
    return f"{where}: {clean(name)}"


def _entry_key(name: str) -> str:
    return fold(name).replace("\\", "/")


def _is_folder(name: str) -> bool:
    return name.endswith(("/", "\\"))


def _open_zip(file: BinaryIO, where: str) -> zipfile.ZipFile:
    with _damage(where):
        return zipfile.ZipFile(file)


def _checked(info: zipfile.ZipInfo, where: str) -> zipfile.ZipInfo:
    """The entry itself, unless it is of a kind that is refused."""
    label = _label(where, info.orig_filename)
    if "\0" in info.orig_filename:
        raise PackageError(f"{label}: the name has a NUL character")
    if info.flag_bits & 0x41:
        raise PackageError(f"{label}: encrypted entries are not supported")
    if stat.S_ISLNK(info.external_attr >> 16):
        raise PackageError(f"{label}: links are not allowed in a package")
    if info.compress_type not in _SUPPORTED:
        method = _METHOD_NAMES.get(info.compress_type, "unknown")
        raise PackageError(f"{label}: compression method {info.compress_type} ({method}) is not supported")
    return info


def _open_entry(archive: zipfile.ZipFile, info: zipfile.ZipInfo, where: str) -> BinaryIO:
    label = _label(where, info.filename)
    with _damage(label):
        source = archive.open(info)
    return io.BufferedReader(_EntryReader(source, info.file_size, label), _CHUNK)


def _read_entry(archive: zipfile.ZipFile, info: zipfile.ZipInfo, where: str, limit: int = _MEMORY_LIMIT) -> bytes:
    if info.file_size > limit:
        raise PackageError(f"{_label(where, info.filename)} is too large")
    with _open_entry(archive, info, where) as source:
        return source.read()


def _local_time(info: zipfile.ZipInfo) -> float | None:
    try:
        return datetime(*info.date_time).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def replaceable_path(tree: GameTree, rel: str) -> Path:
    """The path to write a file to. A link there is removed, so that nothing is written through it."""
    tree.prepare_file(rel)
    path = tree.resolve(rel)
    if path.is_symlink():
        path.unlink()
        tree.forget(path)
    return path


def write_file(source: BinaryIO, path: Path, mtime: float | None, written: Callable[[int], None]) -> None:
    """Copy a stream to a file, with this time. `written` gets the size of each block."""
    with open(path, "wb") as target:
        while block := source.read(_CHUNK):
            target.write(block)
            written(len(block))
    if mtime is not None:
        os.utime(path, (mtime, mtime))


class Component:
    """One component zip: files to install, a script, and patches for the script."""

    def __init__(self, key: str, file: BinaryIO, zip_size: int):
        self.key = key
        self.zip_size = zip_size
        self.script: list[ScriptLine] = []
        self.patches: dict[str, bytes] = {}
        self.files: list[FileEntry] = []
        self._file = file
        self._where = f"Component {clean(key)}"
        self._archive = _open_zip(file, self._where)
        for info in self._archive.infolist():
            self._add(_checked(info, self._where))
        self.install_size = sum(entry.size for entry in self.files)

    def _add(self, info: zipfile.ZipInfo) -> None:
        name = info.filename
        if _is_folder(name):
            return
        if fold(name) == "script.txt":
            self.script = _parse_script(_read_entry(self._archive, info, self._where))
        elif fold(name).endswith(".202") and not re.search(r"[/\\]", name):
            self.patches[name] = _read_entry(self._archive, info, self._where)
        else:
            first, separator, rest = name.replace("\\", "/").partition("/")
            mode = _PREFIXES.get(fold(first)) if separator else None
            path = name if mode is None else rest
            self.files.append(FileEntry(path, mode or ALWAYS, info.file_size, _local_time(info), name, info))

    def patch(self, name: str) -> bytes | None:
        """A patch by its name, ignoring case."""
        return next((data for known, data in self.patches.items() if fold(known) == fold(name)), None)

    def open(self, entry: FileEntry) -> BinaryIO:
        return _open_entry(self._archive, entry.info, self._where)

    def close(self) -> None:
        self._archive.close()
        self._file.close()


def _parse_script(data: bytes) -> list[ScriptLine]:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError as error:
            raise PackageError(f"the script is not valid UTF-16: {error.reason}") from error
    else:
        text = decode_1252(data.removeprefix(b"\xef\xbb\xbf"))
    lines = (ScriptLine(number, line.strip(" \t\v\f")) for number, (line, _) in enumerate(split_lines(text), 1))
    return [line for line in lines if line.text and not line.text.startswith((";", "#", "//"))]


class Package:
    """An open mod package. Use it as a context manager."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._components: dict[str, Component] = {}
        try:
            self._file = open(self.path, "rb")
        except OSError as error:
            raise PackageError(f"Can't open {clean(self.path)}: {error.strerror}") from error
        self._unpacked_file: BinaryIO | None = None     # for compressed components, one after the other
        try:
            self._where = clean(self.path.name)
            self._archive = _open_zip(self._file, self._where)
            self._entries: dict[str, zipfile.ZipInfo] = {}
            for info in self._archive.infolist():
                self._entries.setdefault(_entry_key(info.filename), info)
            for name in ("script.nsi", "package.json"):
                if name not in self._entries:
                    raise PackageError(f"{self._where} is not a mod package: it has no {name}")
            info = _checked(self._entries["package.json"], self._where)
            self.info = _parse_info(_read_entry(self._archive, info, self._where), f"{self._where}: Package.json")
        except BaseException:
            self._file.close()
            raise
        self.component_bytes = sum(info.file_size for name, info in self._entries.items() if name.endswith(".zip"))

    def __enter__(self) -> Package:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        for component in self._components.values():
            component.close()
        self._components.clear()
        if self._unpacked_file:
            self._unpacked_file.close()
        self._archive.close()
        self._file.close()

    def component(self, key: str) -> Component | None:
        """The component with this key, or None when the package has no zip for it."""
        info = self._entries.get(_entry_key(f"{key}.zip")) if key else None
        if info is None:
            return None
        if fold(key) not in self._components:
            _checked(info, self._where)
            file = self._window(info) if info.compress_type == zipfile.ZIP_STORED else self._unpacked(info)
            try:
                self._components[fold(key)] = Component(key, file, info.file_size)
            except BaseException:
                file.close()
                raise
        return self._components[fold(key)]

    def document(self, name: str) -> str | None:
        """The text of the package's "license" or "readme", or None when it has none."""
        info = self._entries.get(_entry_key(f"{name}.rtf"))
        if info is None:
            return None
        data = _read_entry(self._archive, _checked(info, self._where), self._where, _DOCUMENT_LIMIT)
        return (rtf.to_text(data) if rtf.is_rtf(data) else decode_1252(data)).strip() or None

    def _window(self, info: zipfile.ZipInfo) -> BinaryIO:
        """A stored entry, read in place."""
        label = _label(self._where, info.filename)
        header = os.pread(self._file.fileno(), 30, info.header_offset)
        if len(header) < 30 or header[:4] != b"PK\x03\x04" or info.compress_size != info.file_size:
            raise PackageError(f"{label} is damaged: its header is wrong")
        name_size, extra_size = struct.unpack("<HH", header[26:30])
        start = info.header_offset + 30 + name_size + extra_size
        if start + info.file_size > os.fstat(self._file.fileno()).st_size:
            raise PackageError(f"{label} is damaged: the package is cut short")
        return io.BufferedReader(_Window(self._file.fileno(), start, info.file_size))

    def _unpacked(self, info: zipfile.ZipInfo) -> BinaryIO:
        """A compressed entry, copied to the end of a temporary file that is gone when the package is closed."""
        try:
            if self._unpacked_file is None:
                try:
                    self._unpacked_file = tempfile.TemporaryFile(dir=self.path.absolute().parent)
                except OSError:
                    self._unpacked_file = tempfile.TemporaryFile()
            copy = self._unpacked_file
            start = copy.seek(0, os.SEEK_END)
            with _open_entry(self._archive, info, self._where) as source:
                shutil.copyfileobj(source, copy, _CHUNK)
            copy.flush()
        except OSError as error:
            raise PackageError(f"Can't unpack {_label(self._where, info.filename)}: {error.strerror}") from error
        return io.BufferedReader(_Window(copy.fileno(), start, info.file_size))


class _Json:
    """A JSON object whose keys are matched ignoring case and whose types are checked."""

    def __init__(self, value: Any, where: str):
        if not isinstance(value, dict):
            raise PackageError(f"{where} is not a JSON object")
        self._where = where
        self._values = {fold(key): value for key, value in value.items()}

    def _get(self, key: str, kinds: type | tuple[type, ...], default: Any) -> Any:
        value = self._values.get(fold(key))
        if value is None:
            return default
        if not isinstance(value, kinds) or (isinstance(value, bool) and kinds is not bool):
            raise PackageError(f"{self._where}: {key} has a value of the wrong type")
        return value

    def text(self, key: str) -> str:
        return str(self._get(key, (str, int, float), ""))

    def flag(self, key: str) -> bool:
        return self._get(key, bool, False)

    def objects(self, key: str) -> list[_Json]:
        return [_Json(value, f"{self._where}: {key} {number}")
                for number, value in enumerate(self._get(key, list, []), 1)]

    def texts(self, key: str) -> tuple[str, ...]:
        values = self._get(key, list, [])
        if not all(isinstance(value, str) for value in values):
            raise PackageError(f"{self._where}: {key} has a value that isn't text")
        return tuple(values)


_NOT_JSON = re.compile(r'("(?:[^"\\]|\\.)*+")|/\*.*?\*/|//[^\r\n]*|,(?=\s*[}\]])', re.DOTALL)


def _lenient_json(data: bytes) -> Any:
    """JSON as Windows programs accept it: with comments, trailing commas, and line breaks in texts."""
    try:
        text = data.decode(json.detect_encoding(data))
    except UnicodeDecodeError:
        text = decode_1252(data)
    try:
        return json.loads(text, strict=False)
    except ValueError:
        for _ in range(2):      # a comment can hide a trailing comma
            text = _NOT_JSON.sub(lambda match: match[1] or "", text)
        return json.loads(text, strict=False)


def _parse_info(data: bytes, where: str) -> PackageInfo:
    try:
        document = _lenient_json(data)
    except (ValueError, RecursionError) as error:
        raise PackageError(f"{where} is not valid JSON: {clean(error)}") from error
    top = _Json(document, where)
    return PackageInfo(
        name=top.text("Name"),
        version=top.text("Version"),
        requirements=tuple(
            Requirement(r.text("Name"), r.text("Description"), r.text("FileName"), r.text("Method"),
                        r.texts("Parameters"))
            for r in top.objects("Requirements")),
        groups=tuple(
            Group(g.text("Name"), g.flag("IsSwitch"), g.text("VisibilityKey"), tuple(
                Item(i.text("Key"), i.text("Name"), i.text("Description"), i.flag("IsSelected"), i.flag("IsFixed"))
                for i in g.objects("Items")))
            for g in top.objects("Groups")),
        flags=tuple(key for key, value in document.items() if value is True),
    )


def is_package(path: Path) -> bool:
    """Whether a file is a zip with the two files every mod package has. Never raises."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = {fold(name) for name in archive.namelist()}
    except _DAMAGED:
        return False
    return {"script.nsi", "package.json"} <= names


def extract_plain_zip(path: Path, target: Path, reporter: Reporter) -> None:
    """Unpack a zip that is not a mod package into a folder, over what is there."""
    where = clean(Path(path).name)
    try:
        file = open(path, "rb")
    except OSError as error:
        raise PackageError(f"Can't open {clean(path)}: {error.strerror}") from error
    with file, _open_zip(file, where) as archive:
        entries = [_checked(info, where) for info in archive.infolist()]
        for info in entries:
            split_path(info.filename)
        total = sum(info.file_size for info in entries)
        done = 0

        def written(size: int) -> None:
            nonlocal done
            done += size
            reporter.progress(f"Unpacking {where}", done, total)

        target.mkdir(parents=True, exist_ok=True)
        tree = GameTree(target)
        for info in entries:
            if _is_folder(info.filename):
                tree.make_dir(info.filename)
                continue
            try:
                with _open_entry(archive, info, where) as source:
                    write_file(source, replaceable_path(tree, info.filename), _local_time(info), written)
            except OSError as error:
                raise PackageError(f"Can't write {_label(where, info.filename)}: {error.strerror}") from error
