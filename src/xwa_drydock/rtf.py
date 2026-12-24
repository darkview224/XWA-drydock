"""The plain text of an RTF document, such as a license. Formatting and pictures are left out."""

from __future__ import annotations

import codecs
import re

_TOKEN = re.compile(
    rb"\\(?P<word>[a-zA-Z]{1,32})(?P<number>-?[0-9]{1,10})? ?"
    rb"|\\'(?P<hex>[0-9a-fA-F]{2})"
    rb"|\\(?P<symbol>[^a-zA-Z])"
    rb"|(?P<brace>[{}])"
    rb"|(?P<text>[^\\{}\r\n]+)")
_PICTURE_DATA = re.compile(rb"[0-9a-fA-F\r\n]{512,}")      # pictures can be many megabytes
_NOT_TEXT = {
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "fldinst", "header", "footer", "headerl", "headerr",
    "footerl", "footerr", "listtable", "listoverridetable", "themedata", "colorschememapping", "latentstyles",
    "datastore", "nonshppict"}
_CHARACTERS = {
    "par": "\n", "line": "\n", "sect": "\n", "page": "\n", "row": "\n", "tab": "\t", "cell": "\t", "lquote": "\u2018",
    "rquote": "\u2019", "ldblquote": "\u201c", "rdblquote": "\u201d", "bullet": "\u2022", "endash": "\u2013",
    "emdash": "\u2014", "~": " ", "_": "-", "\\": "\\", "{": "{", "}": "}", "\n": "\n", "\r": "\n"}


def is_rtf(data: bytes) -> bool:
    return data.lstrip().startswith(b"{\\rtf")


def _codec(number: int) -> str:
    try:
        return codecs.lookup(f"cp{number}").name
    except LookupError:
        return "cp1252"


def to_text(data: bytes) -> str:
    """The text, with a line for each paragraph. Damaged documents give what can be read."""
    data = _PICTURE_DATA.sub(b"", data)
    parts: list[bytes | str] = []       # bytes are in the code page of the document
    codec, skipping, unicode_skip, to_skip = "cp1252", False, 1, 0
    groups: list[tuple[bool, int]] = []
    position = 0
    while match := _TOKEN.search(data, position):
        position = match.end()
        kind = match.lastgroup if match.lastgroup != "number" else "word"
        if kind == "brace":
            to_skip = 0
            if match["brace"] == b"{":
                groups.append((skipping, unicode_skip))
            elif groups:
                skipping, unicode_skip = groups.pop()
            continue
        if kind == "word":
            word, number = match["word"].decode("ascii"), int(match["number"] or 0)
            if word == "bin":
                position += max(number, 0)
            elif word == "ansicpg":
                codec = _codec(number)
            elif word == "uc":
                unicode_skip = max(number, 0)
            elif word in _NOT_TEXT:
                skipping = True
            elif not skipping and word == "u":
                parts.append((number % 0x10000).to_bytes(2, "little").decode("utf-16-le", "surrogatepass"))
                to_skip = unicode_skip
            elif not skipping and word in _CHARACTERS:
                parts.append(_CHARACTERS[word])
            continue
        if kind == "symbol" and match["symbol"] == b"*":
            skipping = True         # a kind of content that a reader may not know
        if skipping:
            continue
        if kind == "symbol":
            parts.append(_CHARACTERS.get(match["symbol"].decode("latin-1"), ""))
            continue
        # What stands in for a Unicode character, for old programs.
        text = bytes.fromhex(match["hex"].decode()) if kind == "hex" else match["text"]
        parts.append(text[to_skip:])
        to_skip = max(to_skip - len(text), 0)
    return _tidy(_join(parts, codec))


def _join(parts: list[bytes | str], codec: str) -> str:
    """Bytes that follow each other are decoded together: some code pages have two for a character."""
    result, waiting = [], b""
    for part in parts:
        if isinstance(part, bytes):
            waiting += part
            continue
        result += [waiting.decode(codec, "replace"), part]
        waiting = b""
    text = "".join([*result, waiting.decode(codec, "replace")])
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")     # joins surrogate pairs


def _tidy(text: str) -> str:
    lines = [line.rstrip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")
