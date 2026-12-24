"""Recognises the game folder, and whether it is unmodified."""

from __future__ import annotations

import os
from pathlib import Path

from . import pe
from .errors import XwaError
from .paths import fold
from .ui import clean

REQUIRED_VERSION = "2.02.00"
_PROGRAM = "XWingAlliance.exe"
_REQUIRED_FILES = (_PROGRAM, "Strings.txt", "Fronttxt.txt", "Specdesc.txt", "Shiplist.txt",
                   "FlightModels/Spacecraft0.lst", "FlightModels/Equipment0.lst")
_MOD_FILES = ("Hooks.ini", "XWAUVersion.txt")


def _find_file(folder: Path, name: str) -> Path | None:
    """The file with this name below folder, ignoring case."""
    first, _, rest = name.partition("/")
    try:
        matches = sorted(entry for entry in os.listdir(folder) if fold(entry) == fold(first))
    except OSError:
        return None
    for match in matches:
        path = folder / match
        found = _find_file(path, rest) if rest else path if path.is_file() else None
        if found:
            return found
    return None


def missing_files(folder: Path) -> list[str]:
    """The files every copy of the game has that aren't in this folder."""
    return [name for name in _REQUIRED_FILES if _find_file(folder, name) is None]


def version(folder: Path) -> str | None:
    """The version of the game program, or None when it can't be read."""
    program = _find_file(folder, _PROGRAM)
    return pe.product_version(program) if program else None


def modded_by(folder: Path) -> str | None:
    """The file that shows that a mod is installed, if there is one."""
    return next((name for name in _MOD_FILES if _find_file(folder, name)), None)


def check_vanilla(folder: Path) -> None:
    """XwaError with the reason, unless this is the unmodified game in the right version."""
    shown = clean(folder)
    if not folder.is_dir():
        raise XwaError(f"There is no folder {shown}")
    if missing := missing_files(folder):
        raise XwaError(f"{shown} is not a complete X-Wing Alliance folder. Missing: {', '.join(missing)}")
    if found := modded_by(folder):
        raise XwaError(f"{shown} already has a mod in it ({found}). An unmodified game is needed.")
    number = version(folder)
    if number is None:
        raise XwaError(f"Can't read the version of {_PROGRAM} in {shown}. Version {REQUIRED_VERSION} is needed.")
    if not pe.same_version(number, REQUIRED_VERSION):
        raise XwaError(f"The game in {shown} is version {clean(number)}. Version {REQUIRED_VERSION} is needed.")


def find_game(folder: Path, depth: int = 3) -> Path | None:
    """The game folder nearest to this one, at most depth levels below it. Doesn't follow links."""
    level = [Path(folder)]
    for _ in range(depth + 1):
        for candidate in level:
            if not missing_files(candidate):
                return candidate
        level = [child for candidate in level for child in _subfolders(candidate)]
    return None


def _subfolders(folder: Path) -> list[Path]:
    try:
        with os.scandir(folder) as entries:
            return sorted(Path(entry.path) for entry in entries if entry.is_dir(follow_symlinks=False))
    except OSError:
        return []
