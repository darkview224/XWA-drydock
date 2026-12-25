"""Getting OpenXWA, and importing an installed mod with its command-line importer.

Each build goes into its own folder, `<root>/OpenXWA/<version>`, with the game
in `game` and the modding tools in `tools`. Both are from the same release,
because the importer has to match the game.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import disk, game, gog, net, paths, state, workflow
from .config import Config
from .errors import XwaError
from .ui import Reporter, clean, human_size

RELEASES_URL = "https://api.github.com/repos/elyosh/OpenXWA/releases"
CHANNELS = {"stable": "latest", "development": "tags/development"}
FOLDER = "OpenXWA"
PROGRAM = "OpenXWA"
IMPORTER = "xwa_mod_import"
# As the importer names them, in its order. Its log has a heading for most of them when they begin.
STEPS = (
    "Preparing", "Restoring 8-bit textures", "Converting models", "Converting effects", "Baking cockpit light",
    "Importing craft settings", "Importing missions", "Converting skyboxes", "Importing hangars",
    "Baking interior light", "Baking ship light", "Converting menu art", "Converting flight art", "Copying files",
    "Finishing")
_LOG = "import.log"
_POLL_SECONDS = 1.0
_SIZE_SECONDS = 5.0

_PARTS = {
    "game": re.compile(r"openxwa-(?P<version>.+)-linux-x86_64-release\.tar\.xz"),
    "tools": re.compile(r"openxwa-(?P<version>.+)-tools-linux-x86_64\.tar\.xz"),
}


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    sha256: str     # "" when GitHub gives none
    size: int | None


@dataclass(frozen=True)
class Release:
    version: str
    game: Asset
    tools: Asset | None     # None: this release has no importer


@dataclass(frozen=True)
class Build:
    """An installed build."""

    version: str
    folder: Path

    @property
    def program(self) -> Path:
        return self.folder / "game" / PROGRAM

    @property
    def importer(self) -> Path | None:
        path = self.folder / "tools" / IMPORTER
        return path if path.is_file() else None


def parse_release(data: bytes) -> Release:
    """The Linux files in GitHub's description of a release."""
    found: dict[str, dict[str, Asset]] = {part: {} for part in _PARTS}
    try:
        for value in json.loads(data)["assets"]:
            digest = value.get("digest") or ""
            asset = Asset(paths.safe_name(value["name"]), str(value["browser_download_url"]),
                          digest.removeprefix("sha256:") if digest.startswith("sha256:") else "", value.get("size"))
            for part, pattern in _PARTS.items():
                if match := pattern.fullmatch(asset.name):
                    found[part][paths.safe_name(match["version"])] = asset
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise XwaError("GitHub's description of the OpenXWA release can't be read.") from error
    if not found["game"]:
        raise XwaError("This OpenXWA release has no package for Linux.")
    # While a build is being published, files of two builds can be there.
    both = [version for version in found["game"] if version in found["tools"]]
    if found["tools"] and not both:
        raise XwaError("A new OpenXWA build is being published right now. Try again in a few minutes.")
    version = (both or list(found["game"]))[-1]
    return Release(version, found["game"][version], found["tools"].get(version))


def latest(channel: str) -> Release:
    return parse_release(net.fetch(f"{RELEASES_URL}/{CHANNELS[channel]}").body)


def builds(root: Path) -> list[Build]:
    """The installed builds, the last one installed at the end."""
    folders = [path.parent.parent for path in (root / FOLDER).glob(f"[!.]*/game/{PROGRAM}")]
    return [Build(folder.name, folder) for folder in sorted(folders, key=lambda folder: folder.stat().st_mtime)]


def build_to_import(root: Path) -> Build:
    """The last installed build that has an importer. Not every release comes with one."""
    installed = builds(root)
    if not installed:
        raise XwaError("OpenXWA isn't installed here yet. Get it with: xwa-drydock openxwa install")
    return next((build for build in reversed(installed) if build.importer), installed[-1])


def _unpack(archive: Path, target: Path) -> None:
    """Unpack a package whose files are in one top folder."""
    if not hasattr(tarfile, "data_filter"):
        raise XwaError("Unpacking OpenXWA safely needs Python 3.11.4 or newer.")
    unpacked = target.with_name(target.name + ".unpacked")
    try:
        with tarfile.open(archive, "r:xz") as file:
            file.extractall(unpacked, filter="data")
    except (tarfile.TarError, EOFError, OSError) as error:
        raise XwaError(f"{clean(archive.name)} can't be unpacked: {clean(error)}") from error
    top = list(unpacked.iterdir())
    if len(top) != 1 or not top[0].is_dir():
        raise XwaError(f"{clean(archive.name)} isn't laid out as expected.")
    os.rename(top[0], target)
    shutil.rmtree(unpacked)


def install(release: Release, root: Path, reporter: Reporter) -> Build:
    """Download a build and put it into its own folder. Other builds stay as they are."""
    target = root / FOLDER / release.version
    build = Build(release.version, target)
    if os.path.lexists(target):
        raise XwaError(f"{clean(target)} is already there.")
    assets = {"game": release.game} | ({"tools": release.tools} if release.tools else {})
    needed = sum(asset.size or 0 for asset in assets.values()) * 5
    if needed > disk.free_space(root):
        raise XwaError(f"Not enough space in {clean(root)}: OpenXWA needs about {human_size(needed)}.")
    with state.lock(root):
        state.recover(root, reporter)
        archives = {}
        for part, asset in assets.items():
            archives[part] = root / "downloads" / asset.name
            reporter.info(f"Downloading {clean(asset.name)}")
            if not net.download(asset.url, archives[part], sha256=asset.sha256, reporter=reporter):
                reporter.warn(f"Checksum not available: {clean(asset.name)} can't be verified, "
                              "because GitHub gives none for it.")
        with workflow.work_folder(root, FOLDER) as work:
            built = work / release.version
            built.mkdir()
            for part, archive in archives.items():
                reporter.info(f"Unpacking {clean(archive.name)}")
                _unpack(archive, built / part)
            if not build_is_complete(built, bool(release.tools)):
                raise XwaError(f"OpenXWA {clean(release.version)} isn't laid out as expected.")
            target.parent.mkdir(exist_ok=True)
            state.swap_in(built, target)
        for archive in archives.values():
            archive.unlink(missing_ok=True)
    return build


def build_is_complete(folder: Path, with_tools: bool) -> bool:
    build = Build(folder.name, folder)
    return build.program.is_file() and (build.importer is not None or not with_tools)


# Import

def default_mods_folder() -> Path:
    data = os.environ.get("XDG_DATA_HOME", "")
    base = Path(data) if os.path.isabs(data) else Path("~/.local/share").expanduser()
    return base / "TotallyOpen" / "OpenXWA" / "mods"


def imported_mods(mods: Path) -> list[Path]:
    """The folders of the finished imports, also of those that OpenXWA made itself."""
    return sorted(path.parent for path in mods.glob("*/mod.yaml") if is_finished(path.parent))


def builds_to_play(config: Config) -> list[Build]:
    """The installed builds: the one that was played last, else the one that imports, and then the others."""
    installed = builds(config.root)[::-1]
    first = (next((build for build in installed if build.version == config.last_played), None)
             or build_to_import(config.root))
    return [first, *(build for build in installed if build != first)]


def play_command(build: Build, vanilla: Path, mod: Path | None) -> list[str]:
    """How to start OpenXWA. Without a mod, it uses the one that is chosen in its options."""
    game.check_vanilla(vanilla)
    return [str(build.program), "--game-data", str(vanilla), *(["--mod", str(mod)] if mod else [])]


def source_folder(text: str | None, config: Config) -> state.Installed:
    """The installed mod to import: a folder name or ModId, or the only one there is."""
    folders = [installed for installed in workflow.installed_folders(config.root)
               if installed.current.kind != workflow.PLAIN_ZIP]
    if text is not None:
        wanted = text.casefold()
        folders = ([installed for installed in folders if installed.folder.name.casefold() == wanted]
                   or [installed for installed in folders if installed.current.mod_id.casefold() == wanted])
    if len(folders) == 1:
        return folders[0]
    names = ", ".join(clean(installed.folder.name) for installed in workflow.installed_folders(config.root))
    if not names:
        raise XwaError("No mod is installed yet. Install one first, with: xwa-drydock install MOD")
    raise XwaError(f"Say which mod to import. Installed are: {names}")


def mod_folder(installed: state.Installed, mods: Path) -> Path:
    """Where the import goes, such as mods/some-mod-1.0.0."""
    name = f"{installed.current.mod_id}-{installed.current.version}".lower()
    return mods / re.sub(r"[^a-z0-9.-]", "-", name).lstrip(".")


def is_finished(target: Path) -> bool | None:
    """Whether the import in this folder was finished. None when there is no import."""
    try:
        text = (target / "mod.yaml").read_text("utf-8", "replace")
    except OSError:
        return None
    return re.search(r"^complete:\s*false\b", text, re.MULTILINE) is None


def import_command(build: Build, installed: state.Installed, target: Path, vanilla: Path, *,
                   replace: bool, extra: list[str]) -> list[str]:
    """The importer's command line, after the checks that need no graphics card."""
    game.check_vanilla(vanilla)
    if build.importer is None:
        raise XwaError(f"OpenXWA {clean(build.version)} came without its importer. "
                       "Get a build that has it with: xwa-drydock openxwa install")
    # The importer goes on with what an unfinished import has done, but it wants --replace for that.
    replace = replace or is_finished(target) is False
    if target.is_dir() and any(target.iterdir()) and not replace:
        raise XwaError(f"{clean(target)} is already there. Add --replace to import it again; "
                       "changes that you made in that folder are lost.")
    return [str(build.importer), "--source", str(installed.folder), "--mod", str(target), "--game", str(vanilla),
            *(["--replace"] if replace else []), *extra]


def has_display() -> bool:
    """Whether programs can open windows, or the user has chosen how SDL does it."""
    return any(os.environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY", "SDL_VIDEO_DRIVER", "SDL_VIDEODRIVER"))


class _Steps:
    """Follows an import by the headings in its log, and tells what is done."""

    def __init__(self, target: Path, reporter: Reporter):
        self.target = target
        self.reporter = reporter
        self.old = self._log_time()     # the log of an earlier import, until the importer writes its own
        self.started = self.step_started = time.monotonic()
        self.seen: list[str] = []
        self.size, self.size_read = 0, 0.0

    def _log_time(self) -> int | None:
        try:
            return (self.target / _LOG).stat().st_mtime_ns
        except OSError:
            return None

    def _headings(self) -> list[str]:
        if self._log_time() in (None, self.old):
            return []
        with contextlib.suppress(OSError):
            return re.findall(r"^== (.+?)\s*$", (self.target / _LOG).read_text("utf-8", "replace"), re.MULTILINE)
        return []

    def _finish_step(self, now: float) -> None:
        if self.seen:
            self.reporter.info(f"  done  {self._label(self.seen[-1])}  {_duration(now - self.step_started)}")

    @staticmethod
    def _label(name: str) -> str:
        """With its number, unless this importer has a step that isn't in the list."""
        return f"{STEPS.index(name) + 1:>2}  {name}" if name in STEPS else f"    {clean(name)}"

    def update(self) -> None:
        now = time.monotonic()
        for name in self._headings()[len(self.seen):]:
            self._finish_step(now)
            self.seen.append(name)
            self.step_started = now
        if now - self.size_read > _SIZE_SECONDS:
            with contextlib.suppress(OSError):      # files come and go
                self.size = disk.tree_size(self.target)
            self.size_read = time.monotonic()
        name = self.seen[-1] if self.seen else STEPS[0]
        self.reporter.status(f"  now   {self._label(name)}  {_duration(now - self.step_started)}   "
                             f"(whole import {_duration(now - self.started)}, {human_size(self.size)} written)")

    def finish(self) -> None:
        self.update()
        self._finish_step(time.monotonic())
        self.reporter.info(f"The import took {_duration(time.monotonic() - self.started)}.")


def _duration(seconds: float) -> str:
    """75 -> "1:15", 3700 -> "1:01:40"."""
    minutes, rest = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{rest:02}" if hours else f"{minutes}:{rest:02}"


def play(command: list[str]) -> None:
    """Run the game until the user quits it. It keeps its own log."""
    try:
        code = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, check=False).returncode
    except OSError as error:
        raise XwaError(f"Can't run {clean(command[0])}: {error.strerror or error}") from error
    if code:
        raise XwaError(f"OpenXWA ended with an error ({code}). Its logs are in "
                       f"{clean(default_mods_folder().parent / 'diagnostics')}")


def run_import(command: list[str], target: Path, reporter: Reporter) -> None:
    """Run the importer and show its steps. Ctrl+C lets it stop cleanly. Its messages are in its log."""
    # It uses the graphics card through SDL, which wants a display, though no window opens.
    environment = None if has_display() else {**os.environ, "SDL_VIDEO_DRIVER": "offscreen"}
    steps = _Steps(target, reporter)
    reporter.info("The steps of the import. Some take seconds, and some many minutes:")
    for name in STEPS:
        reporter.info(f"        {steps._label(name)}")
    reporter.info("")
    with tempfile.TemporaryFile() as output:
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output, env=environment)
        except OSError as error:
            raise XwaError(f"Can't run {clean(command[0])}: {error.strerror or error}") from error
        try:
            while True:
                try:
                    code = process.wait(timeout=_POLL_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    steps.update()
        except KeyboardInterrupt:
            reporter.info("Stopping the import. This can take a minute.")
            process.wait()      # the importer got the Ctrl+C too
            raise
        if code == 0:
            steps.finish()
            return
        steps.update()
        lines = "".join(f"\n  {line}" for line in gog.last_lines(output))
    raise XwaError(f"The importer failed (exit code {code}).{lines}\nIts log is {clean(target / _LOG)}\n"
                   "Import again to go on from there. The Mods tab of OpenXWA Options runs the same import.")


def channel(build: Build) -> str:
    """Releases have a version such as 1.2.3, and development builds the name of a commit."""
    return "stable" if "." in build.version else "development"


def newer_build(build: Build) -> str | None:
    """The newest version in the build's own channel, when this build is the newest of no channel."""
    try:
        versions = {name: latest(name).version for name in CHANNELS}
    except XwaError:
        return None
    return None if build.version in versions.values() else versions[channel(build)]
