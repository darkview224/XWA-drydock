"""Plans and runs installs, and the checks behind the other commands."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import sys
import tempfile
import zipfile
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import components, config as settings, disk, engine, game, gog, net, paths, state
from .catalogue import RESERVED_IDS, download_url, load_catalogue
from .config import Config
from .errors import PackageError, XwaError
from .models import Catalogue, Kind, ModVersion
from .package import Package, extract_plain_zip, is_package
from .ui import Reporter, clean, human_size

LOG_FILE = "xwa-drydock.log"
PLAIN_ZIP = "plain zip"     # the kind of a layer that isn't a mod package
_SIZE_THREADS = 8
_SIZE_TIMEOUT = 5


# The mod list

def read_catalogue(config: Config, reporter: Reporter, *, offline: bool = False, keep: bool = True) -> Catalogue:
    """The mod list. With keep=False nothing is written to the cache."""
    cache = settings.cache_dir()
    if keep or offline:
        return load_catalogue(config.catalogue_url, cache, offline=offline, reporter=reporter)
    with tempfile.TemporaryDirectory(prefix="xwa-drydock-") as folder:
        copy = Path(folder) / "cache"
        if cache.is_dir():
            shutil.copytree(cache, copy)
        return load_catalogue(config.catalogue_url, copy, reporter=reporter)


def package_path(root: Path, version: ModVersion) -> Path:
    """Where the downloaded package is, or would be."""
    folder = root / "downloads"
    if version.shares_file_name:
        folder /= f"{paths.safe_name(version.mod_id)}@{re.sub(r'[^A-Za-z0-9._-]', '_', version.version)}"
    return folder / paths.safe_name(version.file_name)


def _remote_size(version: ModVersion) -> int | None:
    try:
        return net.remote_size(download_url(version), timeout=_SIZE_TIMEOUT)
    except XwaError:
        return None


def package_sizes(versions: Iterable[ModVersion], root: Path, *, ask_servers: bool) -> dict[ModVersion, int | None]:
    """The size of each package: of the downloaded file, else what the server says."""
    sizes: dict[ModVersion, int | None] = {}
    for version in versions:
        path = package_path(root, version)
        sizes[version] = path.stat().st_size if path.is_file() else None
    unknown = [version for version, size in sizes.items() if size is None]
    if ask_servers and unknown:
        with ThreadPoolExecutor(_SIZE_THREADS) as pool:
            sizes.update(zip(unknown, pool.map(_remote_size, unknown)))
    return sizes


def version_status(version: ModVersion, root: Path, folders: list[state.Installed]) -> str:
    """ "installed", "downloaded", "partial download" or "". """
    if any(_has_layer(installed, version) for installed in folders):
        return "installed"
    path = package_path(root, version)
    if path.is_file():
        return "downloaded"
    return "partial download" if path.with_name(path.name + ".part").is_file() else ""


# What is installed

def _same(layer: state.Layer, version: ModVersion) -> bool:
    return (layer.mod_id.casefold(), layer.version.casefold()) == (
        version.mod_id.casefold(), version.version.casefold())


def _own_layers(installed: state.Installed) -> list[state.Layer]:
    """The layers from the last full package on. Those before it belong to the mod it was built from."""
    starts = [index for index, layer in enumerate(installed.layers) if layer.kind == Kind.FULL.value]
    return installed.layers[starts[-1] if starts else 0:]


def _has_layer(installed: state.Installed, version: ModVersion) -> bool:
    return any(_same(layer, version) for layer in _own_layers(installed))


def _is_at(installed: state.Installed, version: ModVersion) -> bool:
    """Whether the folder can be used where exactly this version is needed."""
    if version.kind is Kind.ADDON:
        return _has_layer(installed, version)
    return _same(installed.current, version)


def installed_folders(root: Path) -> list[state.Installed]:
    """The installed folders, without the backups of --reinstall."""
    return [installed for installed in state.scan(root) if not installed.is_backup]


def _pick(found: list[state.Installed], version: ModVersion) -> state.Installed | None:
    """The folder named by the ModId when there are more."""
    if len(found) < 2:
        return found[0] if found else None
    for installed in found:
        if installed.folder.name.casefold() == version.mod_id.casefold():
            return installed
    names = ", ".join(clean(installed.folder.name) for installed in found)
    raise XwaError(f"{clean(version.label)} is installed in more than one folder: {names}. "
                   f"Rename the one to use to {clean(version.mod_id)}.")


def _describe(installed: state.Installed) -> str:
    return clean(f"{installed.current.mod_id} {installed.current.version}")


# The plan

@dataclass(frozen=True)
class Step:
    """One package, installed into a copy of `base` that becomes `target`."""

    version: ModVersion
    base: Path | None           # None: a plain zip, which goes into an empty folder
    target: Path
    replaces: bool = False      # target exists by then, and the new folder takes its place
    keep_old: bool = False      # the replaced folder stays as <name>.before-<time>


@dataclass(frozen=True)
class Plan:
    """The steps to do. Without steps, `installed` says where the mod already is."""

    chain: tuple[ModVersion, ...]
    steps: tuple[Step, ...]
    installed: Path | None = None
    reinstall: bool = False
    name: str = ""


def _check_name(name: str) -> None:
    if paths.safe_name(name) != name or name.casefold() in RESERVED_IDS:
        raise XwaError(f'"{clean(name)}" can\'t be the name of a mod folder.')


def _existing(root: Path, name: str) -> Path | None:
    """What has this name in the root, ignoring case."""
    try:
        return next((path for path in sorted(root.iterdir()) if path.name.casefold() == name.casefold()), None)
    except (FileNotFoundError, NotADirectoryError):
        return None


def _already_installed(folders: list[state.Installed], target: ModVersion, name: str) -> Path | None:
    if name:
        folders = [installed for installed in folders if installed.folder.name.casefold() == name.casefold()]
    found = [installed for installed in folders if _has_layer(installed, target)]
    # Being the current version counts for more than having been updated since.
    found.sort(key=lambda installed: not _is_at(installed, target))
    return found[0].folder if found else None


def _start(chain: tuple[ModVersion, ...], folders: list[state.Installed],
           reinstall: bool) -> tuple[state.Installed | None, list[ModVersion]]:
    """The folder to build on (None: the untouched game), and the versions still to install."""
    target = chain[-1]
    if reinstall and target.kind is not Kind.FULL:
        again = _pick([installed for installed in folders if _is_at(installed, target)], target)
        if again:
            return again, [target]
    needed = [target]
    for version in reversed(chain[:-1]):
        follower = needed[0]
        # The mod list names no version when any will do.
        any_version = not follower.prerequisite_version and version.mod_id.casefold() != follower.mod_id.casefold()
        found = _pick([installed for installed in folders if _is_at(installed, version) or (
            any_version and installed.current.mod_id.casefold() == version.mod_id.casefold())], version)
        if found:
            return found, needed
        needed.insert(0, version)
    return None, needed


def _conflict(existing: Path, version: ModVersion, chain: tuple[ModVersion, ...]) -> XwaError:
    """Why a new folder can't get the name of an existing one."""
    shown = clean(existing)
    installed = state.read(existing) if existing.is_dir() else None
    if installed is None:
        return XwaError(f"{shown} exists, and it wasn't installed by this tool. It was left alone. "
                        + ("Rename it, or use --name." if version is chain[-1] else "Rename it first."))
    if version is chain[-1]:
        return XwaError(f"{shown} has {_describe(installed)}. To put {clean(version.label)} in its place, add "
                        "--reinstall: the old folder is kept under another name. Or use --name for a new folder.")
    following = chain[chain.index(version):]
    needs = next(later for earlier, later in zip(following, following[1:])
                 if later is chain[-1] or later.mod_id.casefold() != version.mod_id.casefold())
    exact = chain[chain.index(needs) - 1]
    return XwaError(f"{shown} has {_describe(installed)}, but {clean(needs.label)} needs exactly "
                    f"{clean(exact.label)}. That can be built apart from it: use --root with another folder.")


def _is_plain(version: ModVersion, root: Path) -> bool:
    """The mod list says so, but a downloaded file knows better."""
    return version.is_plain_zip and not is_package(package_path(root, version))


def make_plan(chain: Iterable[ModVersion], config: Config, *, reinstall: bool = False, name: str = "") -> Plan:
    """Work out what to do to have the last version of the chain installed. Changes nothing."""
    chain = tuple(chain)
    root, vanilla = config.root, config.vanilla_folder
    if name:
        _check_name(name)
    folders = installed_folders(root)
    if not reinstall and (found := _already_installed(folders, chain[-1], name)):
        return Plan(chain, (), found)
    start, needed = _start(chain, folders, reinstall)
    current = start.folder if start else vanilla
    steps: list[Step] = []
    for version in needed:
        last = version is needed[-1]
        plain = _is_plain(version, root)
        in_place = not plain and version.kind is not Kind.FULL and current != vanilla
        # With a name, the installed folder that the plan starts from stays as it is.
        named = bool(name) and in_place and (last or (
            start is not None and current == start.folder and needed[-1].kind is not Kind.FULL))
        if in_place and not named:
            target, replaces, keep_old = current, True, False
        else:
            named = named or (last and bool(name))
            wanted = name if named else version.mod_id
            _check_name(wanted)
            built = next((step.target for step in steps if step.target.name.casefold() == wanted.casefold()), None)
            existing = built or _existing(root, wanted)
            target, replaces, keep_old = existing or root / wanted, existing is not None, False
            # A full package can be the successor of the folder that it is built from.
            if existing and not built and (existing != current or named):
                if not (last and reinstall and state.read(existing)):
                    raise _conflict(existing, version, chain)
                keep_old = True
        if replaces and target.is_symlink():
            raise XwaError(f"{clean(target)} is a link to {clean(target.resolve())}. This tool replaces the whole "
                           "folder, so it needs the real one. Move the folder back here, or use --root with the "
                           "folder that it is in now.")
        steps.append(Step(version, None if plain else current, target, replaces, keep_old))
        current = target
    if any(step.base == vanilla for step in steps):
        _check_vanilla(config)
    for step in steps:
        if step.base and root.resolve().is_relative_to(step.base.resolve()):
            raise XwaError(f"{clean(root)} is inside {clean(step.base)}, which would have to be copied into itself. "
                           "Use --root with another folder.")
    return Plan(chain, tuple(steps), None, reinstall, name)


def _check_vanilla(config: Config) -> None:
    if config.vanilla is None and not config.vanilla_folder.exists():
        raise XwaError("There is no untouched game to build on yet. Make one from the GOG installer with:\n"
                       "  xwa-drydock extract INSTALLER\nor name an existing folder with:\n  xwa-drydock use FOLDER")
    game.check_vanilla(config.vanilla_folder)


# Downloads

def missing_packages(versions: Iterable[ModVersion], root: Path) -> list[ModVersion]:
    return [version for version in versions if not package_path(root, version).exists()]


def download_packages(versions: Iterable[ModVersion], root: Path, reporter: Reporter, *,
                      offline: bool = False) -> dict[ModVersion, bool]:
    """Download what isn't there, and check all. Says for each whether its hash was verified."""
    missing = missing_packages(versions := list(versions), root)
    if offline and missing:
        names = ", ".join(clean(version.label) for version in missing)
        raise XwaError(f"Not downloaded yet, which is needed to work offline: {names}")
    urls = {version: download_url(version) for version in missing}
    verified = {}
    with state.lock(root):
        for version in versions:
            path = package_path(root, version)
            if version in urls:
                reporter.info(f"Downloading {clean(version.label)}: {clean(version.file_name)}")
            # A file that is there is only checked, which needs no address.
            verified[version] = net.download(urls.get(version, ""), path, sha256=version.sha256, reporter=reporter)
            if not verified[version]:
                reporter.warn(f"Checksum not available: {clean(version.label)} can't be verified, "
                              "because the mod list has none for it.")
    return verified


# The packages of a plan

@dataclass
class Prepared:
    """A step with its open package. A plain zip has no package."""

    step: Step
    package: Package | None = None
    choices: list[components.Choice] = field(default_factory=list)
    verified: bool = False

    @property
    def selected(self) -> list[components.Component]:
        return components.selected_components(self.choices)

    @property
    def install_size(self) -> int:
        """Bytes that the step writes, apart from the copy."""
        if self.package:
            return sum(component.install_size for component in self.selected)
        return 0

    def review(self) -> list[str]:
        return components.review(self.package, self.choices) if self.package else []


def _check_zip(path: Path) -> None:
    if not zipfile.is_zipfile(path):
        raise PackageError(f"{clean(path)} isn't a zip file, so it can't be installed. "
                           "If the download went wrong, delete the file and try again.")


def open_package(path: Path) -> Package:
    """Open a downloaded package. A file that is something else gets a helpful error."""
    _check_zip(path)
    return Package(path)


@contextlib.contextmanager
def open_packages(steps: Iterable[Step], root: Path,
                  verified: dict[ModVersion, bool] | None = None) -> Iterator[list[Prepared]]:
    """Open the packages of these steps, with their default components."""
    with contextlib.ExitStack() as stack:
        prepared = []
        for step in steps:
            path = package_path(root, step.version)
            entry = Prepared(step, verified=(verified or {}).get(step.version, False))
            if step.base is not None:
                entry.package = stack.enter_context(open_package(path))
                entry.choices = components.choices(entry.package)
            else:
                _check_zip(path)
            prepared.append(entry)
        yield prepared


def select(prepared: list[Prepared], plan: Plan, turn_on: list[str], turn_off: list[str]) -> None:
    """Apply --with and --without. KEY is for the requested mod, "ModId:KEY" for any step.

    A key for a step whose package isn't open, as in a dry run, is passed over.
    """
    requests: dict[int, tuple[list[str], list[str]]] = {}
    for side, texts in enumerate((turn_on, turn_off)):
        for text in texts:
            entry, key = _addressed(prepared, plan, text)
            if entry is not None:
                requests.setdefault(prepared.index(entry), ([], []))[side].append(key)
    for index, (on, off) in requests.items():
        components.change(prepared[index].choices, on, off)


def _addressed(prepared: list[Prepared], plan: Plan, text: str) -> tuple[Prepared | None, str]:
    """The step and the key that a --with or --without means."""
    mod, colon, key = text.rpartition(":")
    if not colon:
        steps, key = [plan.steps[-1]], text
    else:
        names = [(step, step.version.mod_id, f"{step.version.mod_id}@{step.version.version}") for step in plan.steps]
        steps = [step for step, *aliases in names if mod.casefold() in map(str.casefold, aliases)]
        if not steps:
            raise XwaError(f"{clean(text)}: {clean(mod)} isn't one of the packages to install.")
    entries = [entry for entry in prepared if entry.step in steps]
    # A mod can have more than one package in the plan. The key tells them apart.
    for entry in entries:
        if _has_key(entry, key):
            return entry, key
    return (entries[-1] if len(entries) == len(steps) else None), key


def _has_key(entry: Prepared, key: str) -> bool:
    return any(choice.item.key.casefold() == key.casefold() for choice in entry.choices)


# Space

def peak_space(prepared: list[Prepared], *, reflinks: bool) -> int:
    """The most that the steps take in the root at one time. A replaced folder is gone after its step."""
    sizes: dict[Path, int] = {}
    used = peak = 0
    for entry in prepared:
        step = entry.step
        added = entry.install_size
        if entry.package is None:
            with zipfile.ZipFile(package_path(step.target.parent, step.version)) as archive:
                added = sum(info.file_size for info in archive.infolist())
        elif not reflinks:
            if step.base not in sizes:
                sizes[step.base] = disk.tree_size(step.base)
            added = max(sizes[step.base], sizes[step.base] + added - _overwritten(entry))
        used += added
        peak = max(peak, used)
        if not reflinks:
            if step.replaces and not step.keep_old:
                if step.target not in sizes:
                    sizes[step.target] = disk.tree_size(step.target)
                used -= sizes[step.target]
            sizes[step.target] = added
    return peak


def _overwritten(entry: Prepared) -> int:
    """The size of the files in the base that the package replaces, as far as the base is there already."""
    if not entry.step.base.is_dir():
        return 0
    tree = paths.GameTree(entry.step.base)
    found = {}
    for component in entry.selected:
        for file in component.files:
            path = tree.resolve(file.path)
            if path.is_file():
                found[path] = path.stat().st_size
    return sum(found.values())


def can_reflink(prepared: list[Prepared], root: Path) -> bool:
    """Whether every copy will share its data. Writes temporary files in the root."""
    device = root.stat().st_dev
    bases = {entry.step.base for entry in prepared if entry.step.base and entry.step.base.exists()}
    return all(base.stat().st_dev == device for base in bases) and disk.supports_reflink(root)


def check_space(prepared: list[Prepared], root: Path) -> None:
    needed, free = peak_space(prepared, reflinks=can_reflink(prepared, root)), disk.free_space(root)
    if needed > free:
        raise XwaError(f"Not enough space in {clean(root)}: the installation needs {human_size(needed)}, "
                       f"and {human_size(free)} is free.")


# Running a plan

def recover(root: Path, reporter: Reporter) -> None:
    """Clean up after an interrupted run, if the root exists."""
    if root.is_dir():
        with state.lock(root):
            state.recover(root, reporter)


@contextlib.contextmanager
def work_folder(root: Path, name: str) -> Iterator[Path]:
    """A place to build a folder in. Whatever happens, nothing half done stays."""
    try:
        work = state.new_work_folder(root, name)
        yield work
    except BaseException:
        # If this fails too, the next run cleans up. The first error is the one to show.
        with contextlib.suppress(OSError):
            state.recover(root, Reporter(quiet=True))
        raise
    with contextlib.suppress(OSError):
        state.discard(work)


def run_plan(plan: Plan, prepared: list[Prepared], config: Config, reporter: Reporter) -> Path:
    """Do the steps. Each one that finishes stays; one that fails changes nothing. Returns the last folder."""
    root = config.root
    with state.lock(root):
        state.recover(root, reporter)
        if make_plan(plan.chain, config, reinstall=plan.reinstall, name=plan.name) != plan:
            raise XwaError(f"Something in {clean(root)} has changed meanwhile. Run the command again.")
        for number, entry in enumerate(prepared, 1):
            reporter.info(f"Step {number} of {len(prepared)}: {clean(entry.step.version.label)}")
            backup = _run_step(entry, root, reporter)
            if backup:
                reporter.info(f"The old folder is kept as {clean(backup)}.")
    return plan.steps[-1].target


def _run_step(entry: Prepared, root: Path, reporter: Reporter) -> Path | None:
    step = entry.step
    with work_folder(root, step.target.name) as work:
        built = work / step.target.name
        layers: list[state.Layer] = []
        if entry.package is None:
            extract_plain_zip(package_path(root, step.version), built, reporter)
        else:
            if base := state.read(step.base):
                layers = [layer for layer in base.layers if not _same(layer, step.version)]
            disk.copy_tree(step.base, built, reporter, f"Copying {clean(step.base.name)}")
            _install_package(entry, built, reporter)
        layers.append(_layer(entry))
        state.write(built, layers)
        # A package could bring a file with the name of our marker.
        (built / state.MARKER_FILE).unlink(missing_ok=True)
        if os.path.lexists(step.target) and not step.replaces:
            raise XwaError(f"{clean(step.target)} has appeared meanwhile. It was left alone.")
        return state.swap_in(built, step.target, keep=step.keep_old)


def _install_package(entry: Prepared, folder: Path, reporter: Reporter) -> None:
    label = clean(entry.step.version.label)
    failed = engine.check_requirements(entry.package, folder)
    if failed:
        message = f"{label} can't be installed on this folder:\n  " + "\n  ".join(failed)
        base = state.read(entry.step.base)
        if base and _has_layer(base, entry.step.version):
            first = base.layers[-len(_own_layers(base))]
            message += (f"\nIt is installed there already. To build that folder anew, use \"install {clean(first.mod_id)}"
                        f"@{clean(first.version)} --reinstall\", and then install {label} again.")
        raise PackageError(message)
    with open(folder / LOG_FILE, "a", encoding="utf-8", errors="replace") as file:
        def log(text: str) -> None:
            file.write(clean(text) + "\n")

        log(f"{_now()}  {label}, {entry.step.version.file_name}")
        engine.install(entry.package, entry.choices, folder, reporter, log)
    if missing := game.missing_files(folder):
        raise PackageError(f"After {label} the folder isn't a complete game any more. Missing: {', '.join(missing)}")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _layer(entry: Prepared) -> state.Layer:
    version = entry.step.version
    return state.Layer(
        mod_id=version.mod_id, version=version.version,
        kind=version.kind.value if entry.package else PLAIN_ZIP,
        file_name=version.file_name, sha256=version.sha256, verified=entry.verified,
        components=[component.key for component in entry.selected], date=_now())


# The untouched game

def extract_game(installer: Path, config: Config, reporter: Reporter) -> Path:
    """Unpack the GOG installer to <root>/vanilla and remember that folder."""
    root, target = config.root, config.root / "vanilla"
    if not installer.is_file():
        raise XwaError(f"{clean(installer)} isn't a file.")
    gog.find_innoextract()
    _refuse_existing(target)
    gog.check_space(installer, root)
    with state.lock(root):
        state.recover(root, reporter)
        _refuse_existing(target)
        with work_folder(root, target.name) as work:
            unpacked = work / "unpacked"
            unpacked.mkdir()
            reporter.info(f"Unpacking {clean(installer.name)}")
            gog.extract(installer, unpacked, reporter)
            found = game.find_game(unpacked)
            if found is None:
                raise XwaError(f"{clean(installer.name)} was unpacked, but X-Wing Alliance isn't in it. Is it the "
                               "installer of another game, or a .bin part missing?")
            game.check_vanilla(found)
            state.swap_in(found, target)
    settings.remember_vanilla(config.path, target)
    return target


def _refuse_existing(target: Path) -> None:
    if os.path.lexists(target):
        raise XwaError(f"{clean(target)} is already there. Nothing was changed.")


def use_folder(folder: Path, config: Config) -> Path:
    """Remember an existing folder as the untouched game."""
    folder = folder.expanduser().resolve()
    for parent in (folder, *folder.parents):
        if state.read(parent) or os.path.lexists(parent / state.MARKER_FILE):
            raise XwaError(f"{clean(folder)} belongs to the mod folder {clean(parent)}. "
                           "An unmodified game is needed.")
    game.check_vanilla(folder)
    settings.remember_vanilla(config.path, folder)
    return folder


def full_path(text: str) -> Path:
    """The folder or file that a user means: "~" is the home folder, and other paths start at the current one."""
    try:
        return Path(os.path.abspath(Path(text).expanduser()))
    except RuntimeError as error:   # "~name" for a user that doesn't exist
        raise XwaError(f"{clean(text)}: {clean(error)}") from error


def set_root(text: str, config: Config) -> Path:
    """Remember the folder for everything. It is made when something is put into it."""
    if not text.strip():
        raise XwaError("The path is empty.")
    folder = full_path(text)
    if os.path.lexists(folder) and not folder.is_dir():
        raise XwaError(f"{clean(folder)} isn't a folder.")
    real = folder.resolve()
    if real in (Path("/"), Path.home().resolve()):
        raise XwaError(f"Choose a folder of its own, such as {clean(folder / 'xwing-alliance')}.")
    for parent in (real, *real.parents):
        if state.read(parent) or os.path.lexists(parent / state.MARKER_FILE) or game.version(parent):
            raise XwaError(f"{clean(folder)} is in a folder with the game or a mod, {clean(parent)}. "
                           "Choose one outside of it.")
    existing = next(parent for parent in (real, *real.parents) if parent.exists())
    if not os.access(existing, os.W_OK | os.X_OK):
        raise XwaError(f"You can't write to {clean(existing)}.")
    settings.remember_root(config.path, folder)
    return folder


# Checks

@dataclass
class FolderReport:
    folder: Path
    facts: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def verify_folder(folder: Path, config: Config) -> FolderReport:
    """Look for damage in one folder. Changes nothing."""
    report = FolderReport(folder)
    if not folder.is_dir():
        report.problems.append("there is no such folder")
        return report
    is_vanilla = folder.resolve() == config.vanilla_folder.resolve()
    installed = state.read(folder)
    plain = installed is not None and all(layer.kind == PLAIN_ZIP for layer in installed.layers)
    if installed:
        report.facts += [clean(f"{layer.mod_id} {layer.version}, {layer.kind}, {len(layer.components)} components, "
                               f"{'verified' if layer.verified else 'not verified'}") for layer in installed.layers]
    elif os.path.lexists(folder / state.STATE_FILE) or os.path.lexists(folder / state.MARKER_FILE):
        report.problems.append("its record is damaged, or it isn't complete")
    elif not is_vanilla:
        report.facts.append("not installed by this tool")
    if is_vanilla:
        report.facts.append("the untouched game")
        try:
            game.check_vanilla(folder)
        except XwaError as error:
            report.problems.append(str(error))
    elif not plain and (missing := game.missing_files(folder)):
        report.problems.append(f"missing game files: {', '.join(missing)}")
    if not plain:
        report.facts.append(f"game version {clean(game.version(folder) or 'unknown')}")
    for same in paths.case_duplicates(folder):
        names = ", ".join(clean(path.relative_to(folder)) for path in same)
        report.problems.append(f"names that differ only in case: {names}")
    for path in paths.backslash_names(folder):
        report.problems.append(f"a backslash in the name: {clean(path.relative_to(folder))}")
    return report


def folders_to_verify(text: str | None, config: Config) -> list[Path]:
    """The folders that "verify" means: a path, a folder name or a ModId, or everything."""
    if text is None:
        vanilla = config.vanilla_folder
        folders = [vanilla] if config.vanilla or vanilla.exists() else []
        # Not state.scan: a folder with a damaged record must be seen here.
        return folders + sorted(path.parent for path in config.root.glob(f"[!.]*/{state.STATE_FILE}"))
    named = _existing(config.root, text)
    if named and named.is_dir():
        return [named]
    folders = [installed.folder for installed in installed_folders(config.root)
               if installed.current.mod_id.casefold() == text.casefold()]
    if folders:
        return folders
    path = Path(text).expanduser()
    if path.is_dir():
        return [path.absolute()]
    raise XwaError(f'There is no folder and no installed mod "{clean(text)}".')


@dataclass
class Check:
    """One line of "doctor". The level is OK, WARN or FAIL."""

    level: str
    topic: str
    detail: str


def health(config: Config, reporter: Reporter) -> list[Check]:
    """Check what an installation needs. Leaves nothing behind."""
    python = ".".join(map(str, sys.version_info[:3]))
    checks = [Check("OK" if sys.version_info >= (3, 11) else "FAIL", "Python", f"{python} (3.11 or newer is needed)")]
    vanilla = _vanilla_health(config)
    checks += [_innoextract_health(vanilla.level == "OK"), *_root_health(config.root), vanilla]
    folders = state.scan(config.root)
    detail = ", ".join(f"{clean(entry.folder.name)} ({_describe(entry)})" for entry in folders) or "none"
    checks.append(Check("OK", "Installed mods", detail))
    if left := state.interrupted(config.root):
        names = ", ".join(clean(folder.name) for folder in left)
        checks.append(Check("WARN", "Interrupted runs", f"{names}. The next install cleans up, unless one is running"))
    else:
        checks.append(Check("OK", "Interrupted runs", "none"))
    checks.append(_list_health(config, reporter))
    return checks


def _innoextract_health(has_vanilla: bool) -> Check:
    try:
        program = gog.find_innoextract()
    except XwaError as error:
        return Check("WARN" if has_vanilla else "FAIL", "innoextract", clean(error))
    return Check("OK", "innoextract", clean(f"{gog.innoextract_version(program) or 'unknown version'} in {program}"))


def _root_health(root: Path) -> list[Check]:
    if root.exists() and not (root.is_dir() and os.access(root, os.W_OK | os.X_OK)):
        return [Check("FAIL", "Folder", f"{clean(root)} isn't a folder that can be written to")]
    free = f"{human_size(disk.free_space(root))} free"
    if not root.exists():
        return [Check("OK", "Folder", f"{clean(root)} doesn't exist yet, {free}")]
    if disk.supports_reflink(root):
        copies = Check("OK", "Copies", "take almost no space here (reflinks). The test files are deleted again")
    else:
        copies = Check("OK", "Copies", "take their full size here (no reflinks). The test files are deleted again")
    return [Check("OK", "Folder", f"{clean(root)}, {free}"), copies]


def _vanilla_health(config: Config) -> Check:
    folder = config.vanilla_folder
    if config.vanilla is None and not folder.exists():
        return Check("WARN", "Untouched game", 'not there yet. Use "extract" or "use"')
    try:
        game.check_vanilla(folder)
    except XwaError as error:
        return Check("FAIL", "Untouched game", clean(error))
    return Check("OK", "Untouched game", f"{clean(folder)}, version {clean(game.version(folder))}")


def _list_health(config: Config, reporter: Reporter) -> Check:
    try:
        catalogue = read_catalogue(config, reporter, keep=False)
    except XwaError as error:
        return Check("FAIL", "Mod list", clean(error))
    if catalogue.problems:
        return Check("WARN", "Mod list", f"{len(catalogue.mods)} mods, with problems: {'; '.join(catalogue.problems)}")
    return Check("OK", "Mod list", f"{len(catalogue.mods)} mods in {clean(config.catalogue_url)}")
