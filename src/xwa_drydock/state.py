"""What is installed in a folder, and changing folders in <root> safely.

A folder is built inside a work folder, `.<name>.partial-<id>/<name>`, and then
renamed into place. The marker file in the work folder says that everything in
it can be deleted. An old folder waits as `.<name>.previous-<id>`, or as
`.<name>.previous-keep-<time>` when it stays as a backup.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import secrets
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .errors import XwaError
from .models import Kind
from .ui import Reporter, clean

STATE_FILE = ".xwa-drydock.json"
MARKER_FILE = ".xwa-drydock-partial"
LOCK_FILE = ".xwa-drydock.lock"

_PARTIAL = re.compile(r"\.(?P<name>.+)\.partial-[0-9a-f]+")
_PREVIOUS = re.compile(r"\.(?P<name>.+)\.previous-(?:keep-(?P<time>[0-9-]+)|[0-9a-f]+)")
_BACKUP = re.compile(r".+\.before-\d{8}-\d{6}(-\d+)?")


@dataclass
class Layer:
    """One package that was installed into a folder."""

    mod_id: str
    version: str
    kind: str
    file_name: str = ""
    sha256: str = ""
    verified: bool = False
    components: list[str] = field(default_factory=list)
    date: str = ""

    @property
    def label(self) -> str:
        return f"{self.mod_id} {self.version}"


@dataclass
class Installed:
    """A complete folder that this tool made."""

    folder: Path
    layers: list[Layer]

    @property
    def current(self) -> Layer:
        """The last layer that isn't an add-on."""
        for layer in reversed(self.layers):
            if layer.kind != Kind.ADDON.value:
                return layer
        return self.layers[-1]

    @property
    def is_backup(self) -> bool:
        """Whether --reinstall put this folder aside."""
        return bool(_BACKUP.fullmatch(self.folder.name))


def _layer(value: dict) -> Layer:
    layer = Layer(**{key: value[key] for key in Layer.__dataclass_fields__ if key in value})
    texts = (layer.mod_id, layer.version, layer.kind, layer.file_name, layer.sha256, layer.date, *layer.components)
    if not all(isinstance(text, str) for text in texts) or not isinstance(layer.components, list):
        raise TypeError("not a text")
    return layer


def read(folder: Path) -> Installed | None:
    """The record of an installed folder. None when it isn't ours or isn't complete."""
    if os.path.lexists(folder / MARKER_FILE):
        return None
    try:
        values = json.loads((folder / STATE_FILE).read_text("utf-8"))
        layers = [_layer(value) for value in values["layers"]]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    return Installed(folder, layers) if layers else None


def write(folder: Path, layers: list[Layer]) -> None:
    """Record what is installed in a folder."""
    text = json.dumps({"layers": [asdict(layer) for layer in layers]}, indent=2) + "\n"
    temporary = folder / f"{STATE_FILE}.new"
    temporary.write_text(text, "utf-8")
    os.replace(temporary, folder / STATE_FILE)


def scan(root: Path) -> list[Installed]:
    """Every installed folder in the root, sorted by name."""
    try:
        folders = sorted(path for path in root.iterdir() if path.is_dir() and not path.name.startswith("."))
    except (FileNotFoundError, NotADirectoryError):
        return []
    return [installed for installed in map(read, folders) if installed]


def interrupted(root: Path) -> list[Path]:
    """Folders of ours that an interrupted run left in the root."""
    try:
        folders = sorted(path for path in root.iterdir() if path.is_dir() and not path.is_symlink())
    except (FileNotFoundError, NotADirectoryError):
        return []
    return [
        folder for folder in folders
        if (_PARTIAL.fullmatch(folder.name) and os.path.lexists(folder / MARKER_FILE))
        or (_PREVIOUS.fullmatch(folder.name) and (os.path.lexists(folder / MARKER_FILE) or read(folder)))
    ]


@contextmanager
def lock(root: Path) -> Iterator[None]:
    """Hold the root, so that two runs don't change it at the same time."""
    root.mkdir(parents=True, exist_ok=True)
    with open(root / LOCK_FILE, "a", encoding="utf-8") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise XwaError(f"Another xwa-drydock is working in {root}. Wait until it is finished.") from None
        yield


def new_work_folder(root: Path, name: str) -> Path:
    """A marked, hidden folder in the root to build <name> in. Needs the lock."""
    folder = root / f".{name}.partial-{secrets.token_hex(4)}"
    folder.mkdir()
    (folder / MARKER_FILE).write_text("xwa-drydock deletes this folder.\n", "utf-8")
    return folder


def discard(folder: Path) -> None:
    """Delete a folder of ours. If that is interrupted, `recover` still knows it is ours."""
    if folder.is_symlink():
        raise OSError(errno.ELOOP, "it is a link", str(folder))
    # The game's own files can be read-only, and a read-only folder can't be emptied.
    for parent, _, _ in os.walk(folder):
        with suppress(OSError):
            os.chmod(parent, os.lstat(parent).st_mode | 0o700)
    marker = folder / MARKER_FILE
    marker.write_text("xwa-drydock deletes this folder.\n", "utf-8")
    for path in folder.iterdir():
        if path == marker:
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    marker.unlink()
    folder.rmdir()


def remove(folder: Path) -> None:
    """Delete an installed folder. Needs the lock. If it is interrupted, `recover` brings it back or finishes it."""
    previous = folder.with_name(f".{folder.name}.previous-{secrets.token_hex(4)}")
    os.rename(folder, previous)
    discard(previous)


def _rename_to_backup(previous: Path, target: Path, stamp: str) -> Path:
    backup = target.with_name(f"{target.name}.before-{stamp}")
    number = 1
    while os.path.lexists(backup):
        number += 1
        backup = target.with_name(f"{target.name}.before-{stamp}-{number}")
    os.rename(previous, backup)
    return backup


def swap_in(built: Path, target: Path, *, keep: bool = False) -> Path | None:
    """Rename a finished folder to its place. Needs the lock.

    A folder that is there now is deleted, or with `keep` it gets the name
    `<name>.before-<time>`, which is returned.
    """
    if target.is_symlink():
        raise XwaError(f"{clean(target)} is a link, so it can't be replaced.")
    if not os.path.lexists(target):
        os.sync()
        os.rename(built, target)
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    previous = target.with_name(f".{target.name}.previous-{f'keep-{stamp}' if keep else secrets.token_hex(4)}")
    os.sync()
    try:
        os.rename(target, previous)
        os.rename(built, target)
    except BaseException:
        if os.path.lexists(previous) and not os.path.lexists(target):
            os.rename(previous, target)
        raise
    os.sync()
    if keep:
        return _rename_to_backup(previous, target, stamp)
    with suppress(OSError):   # the new folder is in place; `recover` tries again in the next run
        discard(previous)
    return None


def _clean_up(folder: Path, reporter: Reporter) -> None:
    try:
        discard(folder)
    except OSError as error:
        reporter.warn(f"Can't delete {clean(folder)}: {error.strerror or error}")


def _recover_previous(folder: Path, name: str, stamp: str | None, reporter: Reporter) -> None:
    target = folder.with_name(name)
    if os.path.lexists(folder / MARKER_FILE):
        _clean_up(folder, reporter)
    elif read(folder) is None:
        reporter.warn(f"{clean(folder)} has no record of this tool. It was left alone.")
    elif not os.path.lexists(target):
        os.rename(folder, target)
        reporter.info(f"An interrupted run had moved {clean(target)} away. It is back.")
    elif read(target) is None:
        reporter.warn(f"{clean(folder)} was left alone, because {clean(target)} isn't a complete installation.")
    elif stamp:
        backup = _rename_to_backup(folder, target, stamp)
        reporter.info(f"The replaced folder is kept as {clean(backup)}.")
    else:
        _clean_up(folder, reporter)


def recover(root: Path, reporter: Reporter) -> None:
    """Clean up after an interrupted run. Needs the lock."""
    folders = sorted(path for path in root.iterdir() if path.is_dir() and not path.is_symlink())
    # A kill right before or after the marker's life leaves an empty folder. rmdir only removes those.
    for folder in folders:
        if _PARTIAL.fullmatch(folder.name) or _PREVIOUS.fullmatch(folder.name):
            with suppress(OSError):
                folder.rmdir()
    folders = [folder for folder in folders if folder.exists()]
    # Previous folders first: a user's folder comes back before anything slow happens.
    for folder in folders:
        if match := _PREVIOUS.fullmatch(folder.name):
            _recover_previous(folder, match["name"], match["time"], reporter)
    for folder in folders:
        if not _PARTIAL.fullmatch(folder.name):
            continue
        if os.path.lexists(folder / MARKER_FILE):
            reporter.info(f"Deleting {clean(folder.name)}, left by an interrupted run.")
            _clean_up(folder, reporter)
        else:
            reporter.warn(f"{clean(folder)} has no marker of this tool. It was left alone.")
