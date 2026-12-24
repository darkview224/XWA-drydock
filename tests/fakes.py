"""Builds small stand-ins for the game and for mod packages."""

from __future__ import annotations

import io
import json
import struct
import zipfile
from pathlib import Path

GAME_FILES = [
    "XWINGALLIANCE.EXE", "ALLIANCE.EXE", "STRINGS.TXT", "FRONTTXT.TXT", "SPECDESC.TXT", "SHIPLIST.TXT",
    "RESDATA.TXT", "FLIGHTMODELS/SPACECRAFT0.LST", "FLIGHTMODELS/EQUIPMENT0.LST", "FLIGHTMODELS/XWING.OPT",
    "MISSIONS/MISSION.LST", "MOVIES/PROLOGUE.SNM", "MOVIES/BATTLE1.SNM", "WAVE/FRONTEND/B1M1/N010101.WAV",
]


def _align(data: bytes) -> bytes:
    return data + b"\0" * (-len(data) % 4)


def version_resource(version: str) -> bytes:
    """A VS_VERSIONINFO block with a ProductVersion string."""
    def node(key: str, value: bytes, children: bytes, text: bool, value_length: int) -> bytes:
        body = _align(b"\0" * 6 + key.encode("utf-16-le") + b"\0\0")
        body = _align(body + value) + children
        return struct.pack("<HHH", len(body), value_length, int(text)) + body[6:]

    text = (version + "\0").encode("utf-16-le")
    string = node("ProductVersion", text, b"", True, len(text) // 2)
    table = node("040904B0", b"", string, True, 0)
    info = node("StringFileInfo", b"", table, True, 0)
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x10000, 1, 0, 1, 0, 0x3F, 0, 4, 1, 0, 0, 0)
    return node("VS_VERSION_INFO", fixed, info, False, len(fixed))


def make_exe(version: str = "2.02.00", padding: int = 4096) -> bytes:
    """A PE file with only a resource section."""
    resource = version_resource(version)
    rva, raw = 0x1000, 0x400
    def directory(entry_id: int, offset: int, is_dir: bool) -> bytes:
        return struct.pack("<IIHHHH", 0, 0, 0, 0, 0, 1) + struct.pack("<II", entry_id, offset | (0x80000000 if is_dir else 0))
    section = directory(16, 24, True) + directory(1, 48, True) + directory(1033, 72, False)
    section += struct.pack("<IIII", rva + 88, len(resource), 0, 0) + resource
    section += b"\0" * (-len(section) % 512)
    dos = b"MZ" + b"\0" * 58 + struct.pack("<I", 0x80)
    dos += b"\0" * (0x80 - len(dos))
    coff = b"PE\0\0" + struct.pack("<HHIIIHH", 0x14C, 1, 0, 0, 0, 224, 0x102)
    optional = struct.pack("<H", 0x10B) + b"\0" * 90 + struct.pack("<I", 16)
    directories = [(0, 0)] * 16
    directories[2] = (rva, len(section))
    optional += b"".join(struct.pack("<II", *d) for d in directories)
    header = b".rsrc\0\0\0" + struct.pack("<IIIIIIHHI", len(section), rva, len(section), raw, 0, 0, 0, 0, 0x40000040)
    head = dos + coff + optional + header
    return head + b"\0" * (raw - len(head)) + section + b"\xcc" * padding


def make_game(folder: Path, version: str = "2.02.00") -> Path:
    """The game as GOG ships it: every name in upper case."""
    for name in GAME_FILES:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(make_exe(version) if name == "XWINGALLIANCE.EXE" else f"original {name}\r\n".encode())
    return folder


def make_zip(entries: dict[str, bytes | str] | list[tuple[str, bytes | str]], *, date=(2025, 6, 1, 12, 0, 0),
             compression=zipfile.ZIP_DEFLATED) -> bytes:
    """A zip in memory. Entry names are written as given, even bad ones."""
    buffer = io.BytesIO()
    items = entries.items() if isinstance(entries, dict) else entries
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in items:
            info = zipfile.ZipInfo("placeholder", date)
            info.filename = name
            info.compress_type = compression
            archive.writestr(info, content.encode("cp1252") if isinstance(content, str) else content)
    return buffer.getvalue()


def make_202(target: str, records: list[tuple[int, bytes]], comment: str = "") -> bytes:
    data = target.encode("ascii").ljust(13, b"\0") + struct.pack("<H", len(records))
    for offset, value in records:
        data += struct.pack("<iB", offset, len(value)) + value
    return data + comment.encode()


def item(key: str, *, name: str = "", selected: bool = True, fixed: bool = False) -> dict:
    return {"Key": key, "Name": name or key, "Description": "", "IsSelected": selected, "IsFixed": fixed}


def group(items: list[dict], *, name: str = "", switch: bool = False, visibility: str = "") -> dict:
    return {"Name": name, "IsSwitch": switch, "VisibilityKey": visibility, "Items": items}


def make_package(path: Path, groups: list[dict], components: dict[str, dict | list | bytes], *,
                 requirements: list[dict] | None = None, stored: bool = True, extra: dict | None = None,
                 documents: dict[str, str] | None = None) -> Path:
    """A mod package. `components` maps a key to its zip entries, or to raw bytes."""
    info = {"Name": path.stem, "Version": "1", "Requirements": requirements or [], "Groups": groups, **(extra or {})}
    entries: dict[str, bytes | str] = {"script.nsi": "; made by a test\r\n", "Package.json": json.dumps(info),
                                       **(documents or {})}
    for key, content in components.items():
        entries[f"{key}.zip"] = content if isinstance(content, bytes) else make_zip(content)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(make_zip(entries, compression=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED))
    return path
