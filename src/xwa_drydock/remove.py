"""Deletes installed mods and downloaded packages."""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from . import disk, state
from .config import Config
from .errors import XwaError
from .ui import clean

PILOTS = "pilots"               # saved pilots go to <root>/pilots/<mod folder>-<time>
_IMPORTED_MOD = "mod.yaml"      # OpenXWA's importer writes this file into each mod that it makes
_PACKAGES = (".zip", ".part")


@dataclass(frozen=True)
class Target:
    """Something that can be deleted."""

    path: Path
    label: str
    is_mod: bool                    # an installed folder; else a downloaded package
    size: int
    pilots: tuple[Path, ...] = ()   # relative to path


def packages(root: Path) -> list[Path]:
    """The downloaded packages, finished or not."""
    return sorted(path for path in (root / "downloads").rglob("*")
                  if path.suffix.lower() in _PACKAGES and path.is_file() and not path.is_symlink())


def _files_named(folder: Path, matches) -> list[Path]:
    return sorted(Path(parent, name) for parent, _, names in os.walk(folder) for name in names if matches(name.lower()))


def _mod(installed: state.Installed) -> Target:
    folder = installed.folder
    pilots = [path.relative_to(folder) for path in _files_named(folder, lambda name: name.endswith(".plt"))
              if path.is_file() and not path.is_symlink()]
    return Target(folder, f"{installed.current.mod_id} {installed.current.version}", True, disk.tree_size(folder),
                  tuple(pilots))


def _package(path: Path) -> Target:
    return Target(path, "downloaded package" if path.suffix.lower() == ".zip" else "partial download", False,
                  path.stat().st_size)


def targets(root: Path) -> list[Target]:
    """Everything that can be deleted, mods first."""
    return [*map(_mod, state.scan(root)), *map(_package, packages(root))]


def find(text: str, root: Path) -> Target:
    """What is meant by a folder name, a ModId, or the file name of a package."""
    wanted = text.casefold()
    installed = state.scan(root)
    found = [mod for mod in installed if mod.folder.name.casefold() == wanted] or [
        mod for mod in installed if mod.current.mod_id.casefold() == wanted and not mod.is_backup]
    if len(found) > 1:
        names = ", ".join(clean(mod.folder.name) for mod in found)
        raise XwaError(f"{clean(text)} is installed in more than one folder: {names}. Give the name of the folder.")
    if found:
        return _mod(found[0])
    files = [path for path in packages(root) if path.name.casefold() == wanted]
    if len(files) > 1:
        raise XwaError(f"There is more than one {clean(text)} in {clean(root / 'downloads')}. "
                       "Delete the right one there.")
    if files:
        return _package(files[0])
    raise XwaError(f'There is no installed mod and no downloaded package "{clean(text)}" in {clean(root)}.')


def check(target: Target, config: Config) -> None:
    """XwaError when deleting this would lose something else."""
    if not target.is_mod:
        return
    if target.path.is_symlink():
        raise XwaError(f"{clean(target.path)} is a link to another folder. It was left alone.")
    if config.vanilla_folder.resolve().is_relative_to(target.path.resolve()):
        raise XwaError(f"The untouched game is inside {clean(target.path)}. It was left alone.")
    imported = _files_named(target.path, lambda name: name == _IMPORTED_MOD)
    if imported:
        raise XwaError(f"OpenXWA has an imported mod inside this folder, which would be deleted too:\n"
                       f"  {clean(imported[0].parent)}\n"
                       "Delete it in OpenXWA, or move it to another mods folder and choose that folder in the Mods "
                       "tab of OpenXWA Options. Nothing was changed.")


def _save_pilots(target: Target, root: Path) -> Path:
    name = f"{target.path.name}-{time.strftime('%Y%m%d-%H%M%S')}"
    folder, number = root / PILOTS / name, 1
    while os.path.lexists(folder):
        number += 1
        folder = root / PILOTS / f"{name}-{number}"
    for pilot in target.pilots:
        copy = folder / pilot
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target.path / pilot, copy)
    os.sync()
    return folder


def remove(target: Target, config: Config, *, keep_pilots: bool = True) -> Path | None:
    """Delete it. Returns the folder with the saved pilots, if there are any."""
    with state.lock(config.root):
        check(target, config)
        if not target.is_mod:
            target.path.unlink()
            target.path.with_name(target.path.name + ".json").unlink(missing_ok=True)   # of a partial download
            if target.path.parent != config.root / "downloads" and not any(target.path.parent.iterdir()):
                target.path.parent.rmdir()
            return None
        if state.read(target.path) is None:
            raise XwaError(f"{clean(target.path)} isn't an installed mod any more. It was left alone.")
        saved = _save_pilots(target, config.root) if keep_pilots and target.pilots else None
        state.remove(target.path)
        return saved
