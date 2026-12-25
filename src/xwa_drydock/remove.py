"""Deletes installed mods, imported mods, the untouched game, OpenXWA and downloaded packages."""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from . import config as settings, disk, game, openxwa, state, workflow
from .config import Config
from .errors import XwaError
from .ui import Reporter, clean

PILOTS = "pilots"               # saved pilots go to <root>/pilots/<mod folder>-<time>
_IMPORTED_MOD = "mod.yaml"      # OpenXWA's importer writes this file into each mod that it makes
_IMPORTER_LINE = "# Made by the OpenXWA mod importer."     # how mod.yaml begins then
_PACKAGES = (".zip", ".part")


class What(Enum):
    MOD = "mod"
    IMPORT = "import"       # what OpenXWA made from a mod
    GAME = "game"           # the untouched one, when this tool's folder has it
    OPENXWA = "OpenXWA"     # one build
    PACKAGE = "package"


@dataclass(frozen=True)
class Target:
    """Something that can be deleted."""

    path: Path
    label: str
    what: What
    size: int
    pilots: tuple[Path, ...] = ()   # relative to path


def packages(root: Path) -> list[Path]:
    """The downloaded packages, finished or not."""
    return sorted(path for path in (root / "downloads").rglob("*")
                  if path.suffix.lower() in _PACKAGES and path.is_file() and not path.is_symlink())


def _files_named(folder: Path, matches) -> list[Path]:
    return sorted(Path(parent, name) for parent, _, names in os.walk(folder) for name in names if matches(name.lower()))


def _folder(folder: Path, label: str, what: What) -> Target:
    pilots = [path.relative_to(folder) for path in _files_named(folder, lambda name: name.endswith(".plt"))
              if path.is_file() and not path.is_symlink()]
    return Target(folder, label, what, disk.tree_size(folder), tuple(pilots))


def _mod(installed: state.Installed) -> Target:
    return _folder(installed.folder, installed.current.label, What.MOD)


def _imports() -> list[Target]:
    """What the importer made in OpenXWA's mods folder, finished or not. Mods made in another way are left out."""
    found = []
    for path in sorted(openxwa.default_mods_folder().glob(f"[!.]*/{_IMPORTED_MOD}")):
        folder = path.parent
        if not folder.is_symlink() and path.read_text("utf-8", "replace").startswith(_IMPORTER_LINE):
            label = "imported into OpenXWA" if openxwa.is_finished(folder) else "unfinished import into OpenXWA"
            found.append(_folder(folder, label, What.IMPORT))
    return found


def _games(root: Path) -> list[Target]:
    """The untouched game, as "extract" puts it. One elsewhere belongs to the user."""
    folder = root / "vanilla"
    if folder.is_symlink() or not folder.is_dir() or game.missing_files(folder):
        return []
    return [_folder(folder, "the untouched game", What.GAME)]


def _builds(root: Path) -> list[Target]:
    if (root / openxwa.FOLDER).is_symlink():
        return []
    return [_folder(build.folder, f"OpenXWA {build.version}", What.OPENXWA)
            for build in openxwa.builds(root) if not build.folder.is_symlink()]


def _package(path: Path) -> Target:
    return Target(path, "downloaded package" if path.suffix.lower() == ".zip" else "partial download", What.PACKAGE,
                  path.stat().st_size)


def targets(root: Path) -> list[Target]:
    """Everything that can be deleted, mods first."""
    return [*map(_mod, state.scan(root)), *_imports(), *_games(root), *_builds(root),
            *map(_package, packages(root))]


def find(text: str, root: Path) -> Target:
    """What is meant by the name of a folder, build or package, a ModId, "vanilla" or "OpenXWA"."""
    wanted = text.casefold()
    installed = state.scan(root)
    found = [mod for mod in installed if mod.folder.name.casefold() == wanted] or [
        mod for mod in installed if mod.current.mod_id.casefold() == wanted and not mod.is_backup]
    if len(found) > 1:
        names = ", ".join(clean(mod.folder.name) for mod in found)
        raise XwaError(f"{clean(text)} is installed in more than one folder: {names}. Give the name of the folder.")
    if found:
        return _mod(found[0])
    if imported := [target for target in _imports() if target.path.name.casefold() == wanted]:
        return imported[0]
    if wanted == "vanilla" and (games := _games(root)):
        return games[0]
    builds = [build for build in _builds(root) if wanted in (build.path.name.casefold(), openxwa.FOLDER.casefold())]
    if len(builds) > 1:
        names = ", ".join(clean(build.path.name) for build in builds)
        raise XwaError(f"There is more than one OpenXWA here: {names}. Give the name of one.")
    if builds:
        return builds[0]
    files = [path for path in packages(root) if path.name.casefold() == wanted]
    if len(files) > 1:
        raise XwaError(f"There is more than one {clean(text)} in {clean(root / 'downloads')}. "
                       "Delete the right one there.")
    if files:
        return _package(files[0])
    raise XwaError(f'There is nothing called "{clean(text)}" in {clean(root)} that this tool can remove.')


def check(target: Target, config: Config) -> None:
    """XwaError when deleting this would lose something else."""
    if target.what is What.PACKAGE:
        return
    if target.path.is_symlink():
        raise XwaError(f"{clean(target.path)} is a link to another folder. It was left alone.")
    if target.what is not What.GAME and config.vanilla_folder.resolve().is_relative_to(target.path.resolve()):
        raise XwaError(f"The untouched game is inside {clean(target.path)}. It was left alone.")
    imported = [path for path in _files_named(target.path, lambda name: name == _IMPORTED_MOD)
                if target.what is not What.IMPORT or path.parent != target.path]
    if imported:
        raise XwaError(f"OpenXWA has an imported mod inside this folder, which would be deleted too:\n"
                       f"  {clean(imported[0].parent)}\n"
                       "Delete that folder first, or move it to another mods folder and choose that folder in the Mods "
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
        if target.what is What.PACKAGE:
            target.path.unlink()
            target.path.with_name(target.path.name + ".json").unlink(missing_ok=True)   # of a partial download
            if target.path.parent != config.root / "downloads" and not any(target.path.parent.iterdir()):
                target.path.parent.rmdir()
            return None
        if target.what is What.MOD and state.read(target.path) is None:
            raise XwaError(f"{clean(target.path)} isn't an installed mod any more. It was left alone.")
        saved = _save_pilots(target, config.root) if keep_pilots and target.pilots else None
        if target.what is What.MOD:
            state.remove(target.path)
        elif target.what is What.IMPORT:    # its folder can be on another disk than the root
            _discard(target.path, target.path.parent)
        else:
            _discard(target.path, config.root)
        if target.what is What.GAME and settings.load(config.path).vanilla == target.path:
            settings.remember_vanilla(config.path, None)
        return saved


def recover_imports(root: Path, reporter: Reporter) -> None:
    """Finish the deletion of an imported mod that was interrupted."""
    mods = openxwa.default_mods_folder()
    if mods.is_dir() and state.interrupted(mods):
        with state.lock(root):
            state.recover(mods, reporter)


def _discard(folder: Path, root: Path) -> None:
    """Delete a folder without a record. In a work folder, `recover` finishes the job after an interrupted run."""
    with workflow.work_folder(root, folder.name) as work:
        os.rename(folder, work / folder.name)
    if work.exists():
        raise XwaError(f"Not everything in {clean(work)} could be deleted. The next run tries again.")
    if folder.parent != root and not any(folder.parent.iterdir()):
        folder.parent.rmdir()
