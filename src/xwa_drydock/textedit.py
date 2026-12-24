"""Edits of text and ini files that leave every other byte as it was.

Text is Windows-1252, decoded so that each of the 256 bytes has its own
character: the five bytes the code page doesn't define become U+0081 and so
on, as Windows does. Decoding and encoding again therefore never changes a file.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable

from .errors import PackageError
from .paths import fold

_HIGH = {code: bytes([code]).decode("cp1252", "ignore") or chr(code) for code in range(0x80, 0xA0)}
_TO_1252 = str.maketrans(_HIGH)
_FROM_1252 = str.maketrans({text: chr(code) for code, text in _HIGH.items()})

_BOM = b"\xef\xbb\xbf"
_BLANK = " \t\v\f"
_LINE = re.compile(r"([^\r\n]*)(\r\n|\r|\n|\Z)")


def decode_1252(data: bytes) -> str:
    return data.decode("latin-1").translate(_TO_1252)


def encode_1252(text: str) -> bytes:
    return text.translate(_FROM_1252).encode("latin-1")


def split_lines(text: str) -> list[tuple[str, str]]:
    """Each line and its line end, which is empty for a last line without one."""
    return [pair for pair in _LINE.findall(text) if pair != ("", "")]


class TextFile:
    """The lines of a file. Indexes start at 0."""

    def __init__(self, data: bytes = b""):
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise PackageError("UTF-16 text files are not supported")
        self._bom = _BOM if data.startswith(_BOM) else b""
        pairs = split_lines(decode_1252(data[len(self._bom):]))
        self.lines = [text for text, _ in pairs]
        self._ends = [end for _, end in pairs]
        ends = Counter(end for end in self._ends if end)
        self._new_end = ends.most_common(1)[0][0] if ends else "\r\n"

    def to_bytes(self) -> bytes:
        return self._bom + encode_1252("".join(text + end for text, end in zip(self.lines, self._ends)))

    def append(self, line: str) -> None:
        self.insert(len(self.lines), line)

    def insert(self, index: int, line: str) -> None:
        """Insert before the line at index, after adding empty lines when the file is short."""
        self._pad(index)
        if index == len(self.lines) and self._ends and not self._ends[-1]:
            self._ends[-1] = self._new_end
        self.lines.insert(index, line)
        self._ends.insert(index, self._new_end)

    def replace(self, index: int, line: str) -> None:
        if index < len(self.lines):
            self.lines[index] = line
        else:
            self.insert(index, line)

    def delete(self, index: int) -> bool:
        """False when the file has no such line."""
        return self._remove(index, index + 1, lambda line: True) > 0

    def remove_text(self, text: str) -> int:
        """Remove every line equal to text, ignoring case. Returns how many."""
        return self._remove(0, len(self.lines), lambda line: fold(line) == fold(text))

    def _pad(self, size: int) -> None:
        while len(self.lines) < size:
            self.append("")

    def _remove(self, start: int, stop: int, matches: Callable[[str], bool]) -> int:
        """Remove the lines from start to stop that match. A missing final line end stays missing."""
        doomed = [index for index in range(start, min(stop, len(self.lines))) if matches(self.lines[index])]
        open_end = bool(self._ends) and not self._ends[-1]
        for index in reversed(doomed):
            del self.lines[index], self._ends[index]
        if open_end and self._ends:
            self._ends[-1] = ""
        return len(doomed)


def _header_name(line: str) -> str | None:
    """The folded name in a section header, or None for any other line."""
    line = line.strip(_BLANK)
    if line.startswith("[") and line.endswith("]"):
        return fold(line[1:-1].strip(_BLANK))
    return None


def _key_of(line: str) -> str | None:
    """The folded key of a "key = value" line, or None for any other line."""
    key, separator, _ = line.partition("=")
    key = key.strip(_BLANK)
    if not separator or key.startswith((";", "#", "//")):
        return None
    return fold(key)


class IniFile(TextFile):
    """A text file with sections. The name "" stands for the lines before the first one."""

    def _find(self, section: str, start: int = 0) -> range | None:
        """The line numbers of a section's content, without its header."""
        first = 0
        if section:
            wanted = fold(section.strip(_BLANK))
            for index in range(start, len(self.lines)):
                if _header_name(self.lines[index]) == wanted:
                    first = index + 1
                    break
            else:
                return None
        for index in range(first, len(self.lines)):
            if _header_name(self.lines[index]) is not None:
                return range(first, index)
        return range(first, len(self.lines))

    def _make(self, section: str) -> range:
        found = self._find(section)
        if found is None:
            self.append(f"[{section}]")
            found = range(len(self.lines), len(self.lines))
        return found

    def _without_end(self, body: range) -> range:
        """The body without the empty lines at its end."""
        stop = body.stop
        while stop > body.start and not self.lines[stop - 1].strip(_BLANK):
            stop -= 1
        return range(body.start, stop)

    def _insert_at_end(self, body: range, line: str) -> None:
        self.insert(self._without_end(body).stop, line)

    def set_value(self, section: str, key: str, value: str) -> None:
        body = self._make(section)
        line = f"{key} = {value}"
        for index in body:
            if _key_of(self.lines[index]) == fold(key.strip(_BLANK)):
                self.replace(index, line)
                return
        self._insert_at_end(body, line)

    def add_line(self, section: str, line: str) -> None:
        self._insert_at_end(self._make(section), line)

    def clear_section(self, section: str) -> bool:
        """Remove a section, and others with the same name. False when there is none."""
        body = self._find(section)
        found = body is not None
        while body is not None:
            start = body.start - 1 if section else 0
            self._remove(start, body.stop, lambda line: True)
            body = self._find(section, start) if section else None
        return found

    def copy_section(self, source: str, target: str) -> bool:
        """Replace the lines of target by those of source. False when source is missing.

        The empty lines at the end of target stay, as they separate it from the next section.
        """
        body = self._find(source)
        if body is None:
            return False
        if fold(source.strip(_BLANK)) == fold(target.strip(_BLANK)):
            return True
        lines = [self.lines[index] for index in self._without_end(body)]
        old = self._without_end(self._make(target))
        self._remove(old.start, old.stop, lambda line: True)
        for index, line in enumerate(lines, old.start):
            self.insert(index, line)
        return True

    def remove_beginning_with(self, section: str, prefix: str) -> int:
        """Remove the lines of a section that begin with prefix. Returns how many."""
        body = self._find(section)
        if body is None:
            return 0
        wanted = fold(prefix.lstrip(_BLANK))
        return self._remove(body.start, body.stop, lambda line: fold(line.lstrip(_BLANK)).startswith(wanted))
