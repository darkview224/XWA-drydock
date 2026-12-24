"""Safe, case-insensitive access to a folder by paths written for Windows."""

from __future__ import annotations

import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .errors import PackageError, UnsafePathError
from .ui import clean

_VARIABLE = re.compile(r"%[^\W\d][^%/\\]*%")
_MAX_NAME = 255    # bytes, on every common Linux file system
_MAX_PATH = 4095


def fold(name: str) -> str:
    """The form in which two names are equal when Windows sees them as equal.

    Works letter by letter: whole-string lower() and casefold() also equate
    names of different lengths, such as "ß" and "ss".
    """
    if name.isascii():
        return name.lower()
    return "".join(low if len(low := c.lower()) == 1 else c for c in name)


def extension_matches(name: str, ext: str) -> bool:
    """Whether a file name has this extension. An empty one matches nothing."""
    ext = ext.removeprefix(".")
    return bool(ext) and fold(name).endswith("." + fold(ext))


def split_path(text: str) -> list[str]:
    """The segments of a relative path. UnsafePathError when it could lead elsewhere."""
    def unsafe(reason: str) -> UnsafePathError:
        shown = clean(text)
        return UnsafePathError(f"Unsafe path '{shown[:200]}{'...' if len(shown) > 200 else ''}': {reason}")

    if any(unicodedata.category(c) == "Cc" for c in text):
        raise unsafe("it has a control character")
    if ":" in text:
        raise unsafe("it has a colon or a drive letter")
    if _VARIABLE.search(text):
        raise unsafe("it has a %variable%")
    parts = text.replace("\\", "/").split("/")
    if len(parts) > 1 and not parts[0]:
        raise unsafe("it is absolute")
    segments = [part for part in parts if part not in ("", ".")]
    for segment in segments:
        if not segment.strip(". "):
            raise unsafe(f"'{segment}' is not a usable name")
        try:
            size = len(os.fsencode(segment))
        except UnicodeEncodeError:
            raise unsafe("it has a character that can't be in a file name") from None
        if size > _MAX_NAME:
            raise unsafe("a name in it is too long")
    return segments


def safe_name(text: str) -> str:
    """The text itself, when it can be the name of one file or folder that isn't hidden."""
    if split_path(text) != [text]:
        raise UnsafePathError(f"'{clean(text)}' is not a single file name")
    if text.startswith("."):
        raise UnsafePathError(f"'{clean(text)}' starts with a dot")
    return text


class _Kind(Enum):
    FILE = "file"
    DIR = "folder"
    LINK = "link"
    OTHER = "special file"


@dataclass(frozen=True)
class _Spot:
    """Where a path leads. Its deepest existing folder has no links in it."""

    path: Path
    kind: _Kind | None              # what the entry is itself; None when missing
    real: Path                      # where a link leads, else path
    real_kind: _Kind | None
    folder: Path                    # the deepest existing folder above path
    missing: tuple[str, ...] = ()   # the names between folder and path that don't exist


# The names in a folder, by their folded form.
_Listing = dict[str, dict[str, _Kind]]


class GameTree:
    """A folder in which names are matched ignoring case.

    Listings are cached: call forget() after making, renaming or removing
    something without this class. Writing to a path from prepare_file is fine.
    """

    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise UnsafePathError(f"Not a folder: {clean(root)}")
        self._listings: dict[Path, _Listing] = {}

    # Reading

    def resolve(self, rel: str, *, allow_root: bool = False) -> Path:
        """Where rel is, or where it would be created."""
        return self._locate(rel, allow_root=allow_root).path

    def is_file(self, rel: str) -> bool:
        return self._locate(rel, allow_root=True).path.is_file()

    def is_dir(self, rel: str) -> bool:
        return self._locate(rel, allow_root=True).path.is_dir()

    def files(self, rel: str) -> list[str]:
        """The names of the files directly in a folder, sorted. Empty when the folder is missing."""
        spot = self._locate(rel, allow_root=True)
        if spot.kind is None:
            return []
        if spot.real_kind is not _Kind.DIR:
            raise self._not_a(_Kind.DIR, spot.path)
        names = []
        for group in self._listing(spot.real).values():
            for name, kind in group.items():
                if kind is _Kind.LINK:
                    kind = self._follow(spot.real / name)[1]
                if kind is _Kind.FILE:
                    names.append(name)
        return sorted(names)

    # Changing

    def make_dir(self, rel: str) -> Path:
        """Make a folder and its parents. Nothing when it is there."""
        spot = self._locate(rel, allow_root=True)
        if spot.kind is None:
            return self._make_dirs(spot.folder, (*spot.missing, spot.path.name))
        if spot.real_kind is not _Kind.DIR:
            raise self._not_a(_Kind.DIR, spot.path)
        return spot.real

    def prepare_file(self, rel: str) -> Path:
        """The path to write a file to. Makes its parents; counts it as existing from now on."""
        spot = self._locate(rel)
        if spot.kind is None:
            self._make_dirs(spot.folder, spot.missing)
            self._record(spot.path, _Kind.FILE)
        elif spot.real_kind is not _Kind.FILE:
            raise self._not_a(_Kind.FILE, spot.path)
        return spot.real

    def remove_file(self, rel: str) -> bool:
        """Remove a file, or a link to one. False when there was none."""
        spot = self._locate(rel)
        if spot.kind is None:
            return False
        if spot.real_kind is not _Kind.FILE:
            raise self._not_a(_Kind.FILE, spot.path)
        existed = os.path.lexists(spot.path)    # prepare_file records files that may never be written
        spot.path.unlink(missing_ok=True)
        self._unrecord(spot.path)
        return existed

    def remove_dir(self, rel: str) -> bool:
        """Remove a folder with its content, or a link to a folder. False when there was none."""
        spot = self._locate(rel)
        if spot.kind is None:
            return False
        if spot.real_kind is not _Kind.DIR:
            raise self._not_a(_Kind.DIR, spot.path)
        self._forget_below(spot.path)
        if spot.kind is _Kind.LINK:
            spot.path.unlink()
        else:
            shutil.rmtree(spot.path)
        self._unrecord(spot.path)
        return True

    def move(self, source: str, target: str) -> None:
        """Rename a file or folder. A file replaces an existing file and takes its name."""
        old, new = self._locate(source), self._locate(target)
        if old.kind is None:
            raise PackageError(f"Can't move {self._show(old.path)}: it doesn't exist")
        if old.path.parent == new.path.parent and fold(old.path.name) == fold(new.path.name):
            return

        def refuse(reason: str) -> PackageError:
            return PackageError(f"Can't move {self._show(old.path)} to {self._show(new.path)}: {reason}")

        if new.kind is not None:
            if old.real_kind is not _Kind.FILE or new.real_kind is not _Kind.FILE:
                raise refuse("the target exists")
            if old.real == new.real:
                raise refuse("they are the same file")
        elif new.path.is_relative_to(old.real):
            raise refuse("the target is inside the source")
        self._make_dirs(new.folder, new.missing)
        self._forget_below(old.path)
        os.replace(old.path, new.path)
        self._unrecord(old.path)
        self._record(new.path, old.kind)

    def forget(self, path: Path | None = None) -> None:
        """Read the folders again, because path (or anything, when None) was changed from outside."""
        if path is not None:
            path = self.root / path
        if path is None or not path.is_relative_to(self.root):
            self._listings.clear()
            return
        self._forget_below(path)
        self._listings.pop(path.parent, None)

    # Inside

    def _show(self, path: Path) -> str:
        return f"'{clean(path.relative_to(self.root))}'"

    def _not_a(self, wanted: _Kind, path: Path) -> PackageError:
        return PackageError(f"{self._show(path)} exists and is not a {wanted.value}")

    def _locate(self, rel: str, *, allow_root: bool = False) -> _Spot:
        segments = split_path(rel)
        if not segments:
            if not allow_root:
                raise UnsafePathError(f"The path '{clean(rel)}' is the game folder itself")
            return _Spot(self.root, _Kind.DIR, self.root, _Kind.DIR, self.root)
        folder = self.root
        for index, segment in enumerate(segments):
            group = self._listing(folder).get(fold(segment))
            if group is None:
                path = folder.joinpath(*segments[index:])
                if len(os.fsencode(path)) > _MAX_PATH:
                    raise UnsafePathError(f"The path '{clean(rel)[:200]}...' is too long")
                return _Spot(path, None, path, None, folder, tuple(segments[index:-1]))
            name = segment if segment in group else min(group)
            path = folder / name
            kind = group[name]
            real, real_kind = self._follow(path) if kind is _Kind.LINK else (path, kind)
            if index == len(segments) - 1:
                return _Spot(path, kind, real, real_kind, folder)
            if real_kind is not _Kind.DIR:
                raise self._not_a(_Kind.DIR, path)
            folder = real
        raise AssertionError

    def _follow(self, link: Path) -> tuple[Path, _Kind]:
        """Where a link leads and what is there."""
        real = Path(os.path.realpath(link))
        if not real.is_relative_to(self.root):
            raise UnsafePathError(f"{self._show(link)} is a link that leads outside the game folder")
        if not os.path.exists(real):
            raise UnsafePathError(f"{self._show(link)} is a link that leads nowhere")
        if real.is_dir():
            return real, _Kind.DIR
        return real, _Kind.FILE if real.is_file() else _Kind.OTHER

    def _listing(self, folder: Path) -> _Listing:
        listing = self._listings.get(folder)
        if listing is None:
            listing = {}
            with os.scandir(folder) as entries:
                for entry in entries:
                    listing.setdefault(fold(entry.name), {})[entry.name] = _kind(entry)
            self._listings[folder] = listing
        return listing

    def _make_dirs(self, folder: Path, names: tuple[str, ...]) -> Path:
        for name in names:
            folder = folder / name
            folder.mkdir()
            self._record(folder, _Kind.DIR)
            self._listings[folder] = {}
        return folder

    def _record(self, path: Path, kind: _Kind) -> None:
        listing = self._listings.get(path.parent)
        if listing is not None:
            listing.setdefault(fold(path.name), {})[path.name] = kind

    def _unrecord(self, path: Path) -> None:
        listing = self._listings.get(path.parent)
        if listing is None:
            return
        group = listing.get(fold(path.name), {})
        group.pop(path.name, None)
        if not group:
            listing.pop(fold(path.name), None)

    def _forget_below(self, folder: Path) -> None:
        for known in [known for known in self._listings if known.is_relative_to(folder)]:
            del self._listings[known]


def _kind(entry: os.DirEntry) -> _Kind:
    if entry.is_symlink():
        return _Kind.LINK
    if entry.is_dir(follow_symlinks=False):
        return _Kind.DIR
    return _Kind.FILE if entry.is_file(follow_symlinks=False) else _Kind.OTHER


def case_duplicates(root: Path) -> list[list[Path]]:
    """Groups of files or folders in one folder whose names differ only by case."""
    found = []
    for folder, dirs, files in os.walk(root):
        groups: dict[str, list[Path]] = {}
        for name in sorted(dirs + files):
            groups.setdefault(fold(name), []).append(Path(folder, name))
        found += [group for group in groups.values() if len(group) > 1]
    return sorted(found)


def backslash_names(root: Path) -> list[Path]:
    """Files and folders with a backslash in the name: a badly unpacked zip."""
    return sorted(Path(folder, name) for folder, dirs, files in os.walk(root)
                  for name in dirs + files if "\\" in name)
