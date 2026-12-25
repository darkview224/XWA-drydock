"""The numbered menu. Every change is made by a normal command, which is shown first."""

from __future__ import annotations

import os
import re
import shlex
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import disk, game, openxwa, remove, state, table, websites, workflow
from .config import Config
from .errors import Cancelled, XwaError
from .models import Catalogue, ModVersion
from .resolve import chain
from .ui import Reporter, clean, human_size

_INSTALLER = re.compile(r"setup.*x-?wing.*alliance.*\.exe", re.IGNORECASE)

Option = tuple[str, Callable[[], object]]


class _Quit(Exception):
    """The user wants to leave the menu."""


def typed_path(text: str) -> Path:
    """The path that a user typed, pasted, or dropped on the terminal, which may add quotes or make it a file: URL."""
    text = text.strip()
    if text.startswith("file://"):
        text = unquote(urlsplit(text).path)
    elif not workflow.full_path(text).exists():
        try:
            parts = shlex.split(text)
        except ValueError:      # an apostrophe in a name
            parts = []
        text = os.path.expandvars(parts[0] if len(parts) == 1 else text)
    return workflow.full_path(text)


def complete_path(text: str) -> list[str]:
    """The paths that start with this text, for the Tab key."""
    folder, slash, start = text.rpartition("/")
    try:
        with os.scandir(os.path.expanduser(folder + slash) or ".") as entries:
            return sorted(f"{folder}{slash}{entry.name}{'/' if entry.is_dir() else ''}" for entry in entries
                          if entry.name.startswith(start) and (start or not entry.name.startswith(".")))
    except OSError:
        return []


@contextmanager
def _path_completion() -> Iterator[None]:
    try:
        import readline
    except ImportError:     # not every Python has it
        yield
        return
    found: list[str] = []

    def complete(text: str, number: int) -> str | None:
        if number == 0:
            found[:] = complete_path(text)
        return found[number] if number < len(found) else None

    before, delimiters = readline.get_completer(), readline.get_completer_delims()
    readline.set_completer(complete)
    readline.set_completer_delims("\n")
    readline.parse_and_bind("bind ^I rl_complete" if "libedit" in (readline.__doc__ or "") else "tab: complete")
    try:
        yield
    finally:
        readline.set_completer(before)
        readline.set_completer_delims(delimiters)


class Menu:
    """`command` runs one command line and returns its exit code. `load` reads the settings again.

    `options` are the general options of this run, such as ["--root", "/x"].
    """

    def __init__(self, command: Callable[[list[str]], int], load: Callable[[list[str]], Config], options: list[str]):
        self.command = command
        self.load = load
        self.options = options
        self.reporter = Reporter()
        self.stay = False       # see _stay_open

    @property
    def config(self) -> Config:
        return self.load(self.options)

    # Asking

    def _ask(self, prompt: str) -> str:
        try:
            return input(prompt).strip()
        except EOFError:
            print()
            raise _Quit from None

    def _ask_path(self, prompt: str) -> Path | None:
        print('  Type or paste a full path. "~" is your home folder, and Tab completes names. 0 goes back.')
        with _path_completion():
            text = self._ask(f"{prompt}: ")
        return typed_path(text) if text not in ("", "0") else None

    def _confirm(self, question: str) -> bool:
        return self._ask(f"{question} [y/N] ").lower() in ("y", "yes")

    def _choose(self, options: list[Option], *, top: bool = False, enter: bool = False) -> bool:
        """Show the options and do the chosen one. False when the user goes back. "q" quits from anywhere.

        With `enter`, the Enter key alone means the first one.
        """
        print()
        for number, (label, _) in enumerate(options, 1):
            print(f"  {number:>2}  {label}")
        print("   0  Exit" if top else "   0  Back")
        while True:
            answer = self._ask("\nChoose (Enter for 1): " if enter else "\nChoose: ").lower()
            if enter and not answer:
                answer = "1"
            if answer == "q" or (top and answer == "0"):
                raise _Quit
            if answer in ("0", "b"):
                return False
            if answer.isascii() and answer.isdigit() and 1 <= int(answer) <= len(options):
                self._do(options[int(answer) - 1][1])
                return True
            if answer:
                print(f'"{clean(answer)}" isn\'t one of the choices.')

    def _stay_open(self, show: Callable[[], None]) -> None:
        """Show a menu again after each choice that only looks at something. Those set `stay`."""
        self.stay = True
        while self.stay:
            self.stay = False
            show()

    def _website(self, sites: list[websites.Site]) -> list[Option]:
        """The choice to visit them, when there are any."""
        def visit() -> None:
            websites.visit(sites, self.reporter)
            self.stay = True
        label = "Visit the website" if len(sites) == 1 else "Visit the websites of the teams"
        return [(f"{label}: {clean(', '.join(site.url for site in sites))}", visit)] if sites else []

    def _do(self, action: Callable[[], object]) -> None:
        """Do something from the menu. A problem is shown, and the menu goes on."""
        try:
            action()
        except Cancelled as error:
            print(error)
        except (XwaError, OSError) as error:
            print(f"Error: {error}")

    def _run(self, *words: object) -> bool:
        """Run a command as if it had been typed."""
        line = [*self.options, *map(str, words)]
        print(f"\nCommand: {clean(shlex.join(['xwa-drydock', *line]))}\n", flush=True)
        try:
            return self.command(line) == 0
        except SystemExit:      # argparse has said why
            return False

    # The menus

    def run(self) -> int:
        """Show the main menu until the user quits. Returns the exit code."""
        print("\nWelcome to the drydock, where X-Wing Alliance is refitted with mods.")
        try:
            while True:
                self._show_overview()
                self._choose([
                    ("Extract X-Wing Alliance from the GOG installer", self.extract),
                    ("Get OpenXWA", self.openxwa),
                    ("Download and install an XWAU-related mod", self.mods),
                    ("Import a mod into OpenXWA", self.import_mod),
                    ("Play", self.play),
                    ("Remove mods, imports, the game, OpenXWA or downloads", self.remove),
                    ("Folders: see and choose where things go", self.folders),
                    ("Check this computer", lambda: self._run("doctor")),
                ], top=True)
        except _Quit:
            return 0

    def _show_overview(self) -> None:
        config = self.config
        print(f"\nxwa-drydock\n  Folder: {clean(config.root)} ({human_size(disk.free_space(config.root))} free)")
        print(f"  Game:   {self._game(config) or 'not extracted yet'}")
        mods = [installed.current.label for installed in workflow.installed_folders(config.root)]
        print(f"  Mods:   {clean(', '.join(mods)) or 'none installed'}")

    @staticmethod
    def _game(config: Config) -> str:
        """The folder of the untouched game, or "" when it isn't there."""
        return "" if game.missing_files(config.vanilla_folder) else clean(config.vanilla_folder)

    # 1. The game

    def _installers(self) -> list[Path]:
        folders = dict.fromkeys([Path("~/Downloads").expanduser(), self.config.root, Path.cwd()])
        found = []
        for folder in folders:
            if folder.is_dir():
                found += sorted(path for path in folder.iterdir() if _INSTALLER.fullmatch(path.name) and path.is_file())
        return found

    def extract(self) -> None:
        if there := self._game(self.config):
            print(f"\nThe untouched game is already here:\n  {there}")
            self._choose([("Use another folder with the unmodified game", self._use)])
            return
        print("\nThe game is unpacked from the GOG installer. The installer itself isn't changed.")
        print(f"It goes to {clean(self.config.root / 'vanilla')}")
        options: list[Option] = [
            (f"{clean(path)}  ({human_size(path.stat().st_size)})", lambda path=path: self._run("extract", path))
            for path in self._installers()]
        if not options:
            print("No GOG installer was found in Downloads.")
        self._choose([*options, ("Another installer: type its path", self._extract_other),
                      ("I already have an unmodified game: type its folder", self._use)])

    def _extract_other(self) -> None:
        if path := self._ask_path("Installer"):
            self._run("extract", path)

    def _use(self) -> None:
        if path := self._ask_path("Folder of the unmodified game"):
            self._run("use", path)

    # 2. OpenXWA

    def openxwa(self) -> None:
        self._stay_open(self._show_openxwa)

    def _show_openxwa(self) -> None:
        builds = openxwa.builds(self.config.root)
        print("\nOpenXWA is a separate project: an open-source engine that runs the game on Linux, also with mods.\n"
              "It keeps its settings, pilots and imported mods in its own place.")
        for build in builds:
            print(f"  Installed: {clean(build.program)}")
        if not builds:
            print("  None is installed by this tool. One that you already have works too.")
        print(f"  It goes to {clean(self.config.root / openxwa.FOLDER)}")
        self._choose([
            *self._website([websites.OPENXWA]),
            ("Regular release: steadier", lambda: self._run("openxwa", "install")),
            ("Development build: newest features, may have new bugs",
             lambda: self._run("openxwa", "install", "--channel", "development"))])

    # 3. Mods

    def mods(self) -> None:
        catalogue = workflow.read_catalogue(self.config, self.reporter)
        for problem in catalogue.problems:
            self.reporter.warn(problem)
        versions = [version for mod in catalogue.mods for version in mod.versions]
        names = {version: mod.name for mod in catalogue.mods for version in mod.versions}
        sizes = workflow.package_sizes(versions, self.config.root, ask_servers=True)
        again = True
        while again:
            root = self.config.root
            folders = workflow.installed_folders(root)
            rows = [[clean(version.label), version.kind.value, human_size(sizes[version]),
                     workflow.version_status(version, root, folders) or "-", names[version]] for version in versions]
            header, _, *lines = table.render(["Mod", "Type", "Size", "Status", "Name"], rows, right={2}).splitlines()
            print(f"\n      {header}", end="")
            again = self._choose([(line, lambda version=version: self._stay_open(
                                       lambda: self._show_mod(catalogue, version, names[version], sizes)))
                                  for line, version in zip(lines, versions)])

    def _preview(self, spec: str) -> None:
        self._run("install", spec, "--dry-run")
        self.stay = True

    def _show_mod(self, catalogue: Catalogue, version: ModVersion, name: str,
                  sizes: dict[ModVersion, int | None]) -> None:
        config, spec = self.config, f"{version.mod_id}@{version.version}"
        print(f"\n{clean(version.label)}: {clean(name)}")
        steps = chain(catalogue, version)
        if len(steps) > 1:
            print(f"  Needs:    {clean(', '.join(step.label for step in steps[:-1]))}")
        try:
            plan = workflow.make_plan(steps, config)
        except XwaError as error:       # such as no game yet; downloading is still possible
            plan = None
            print(f"  It can't be installed now: {error}")
        if plan and plan.installed:
            folder = plan.installed
            print(f"  Installed in {clean(folder)}")
            self._choose([*self._website(websites.of_versions(catalogue, [version])),
                          ("Check it for damage", lambda: self._run("verify", folder.name)),
                          ("Install it again", lambda: self._run("install", spec, "--reinstall")),
                          ("Remove it", lambda: self._remove(remove.find(folder.name, config.root)))])
            return
        wanted = [step.version for step in plan.steps] if plan else steps
        missing = workflow.missing_packages(wanted, config.root)
        known = [sizes.get(package) for package in missing]
        size = human_size(None if None in known else sum(known))
        packages = f"{len(missing)} package{'s' * (len(missing) > 1)}"
        print(f"  Download: {f'{size}, {packages}' if missing else 'already here'}")
        options = self._website(websites.of_versions(catalogue, wanted))
        if plan:
            print(f"  Goes to:  {clean(plan.steps[-1].target)}")
            options += [("Preview (dry run): where the files and mods will go", lambda: self._preview(spec)),
                        ("Download and install" if missing else "Install", lambda: self._run("install", spec))]
        if missing:
            options.append(("Download only", lambda: self._download(missing)))
        self._choose(options)

    def _download(self, missing: list[ModVersion]) -> None:
        self._run("download", *(f"{version.mod_id}@{version.version}" for version in missing))

    # 4. Importing

    def import_mod(self) -> None:
        folders = workflow.installed_folders(self.config.root)
        if not folders:
            print("\nNo mod is installed yet. Install one first.")
            return
        print("\nOpenXWA makes its own mod from an installed one. That can take more than an hour and much space.")
        if any(build.importer for build in openxwa.builds(self.config.root)):
            self._choose([self._import_option(installed) for installed in folders])
            return
        print("In OpenXWA: open OpenXWA Options, the Mods tab, and Import a Mod. Leave the mods folder there as it\n"
              "is, and choose the folder of the installed mod:")
        for installed in folders:
            print(f"  {clean(installed.folder)}")
        print("With OpenXWA from this tool, you can import from here.")

    def _import_option(self, installed: state.Installed) -> Option:
        name = installed.folder.name
        finished = openxwa.is_finished(openxwa.mod_folder(installed, openxwa.default_mods_folder()))
        words = ["openxwa", "import", name, *(["--replace"] if finished else [])]
        label = {None: f"Import {clean(name)}", False: f"Go on with the import of {clean(name)}",
                 True: f"Import {clean(name)} again, in place of the finished import"}[finished]
        return label, lambda: self._run(*words)

    # 5. Playing

    def play(self) -> None:
        if not openxwa.builds(self.config.root):
            print("\nThis tool has no OpenXWA in the main folder yet. Get it first, or start the one that you have.")
            return
        kinds = {"stable": "regular release", "development": "development build"}
        print("\nThe build that you played last comes first. To switch mods, open OpenXWA Options in the game, and\n"
              "there the Mods tab.")
        self._choose([(f"Play OpenXWA {clean(build.version)} ({kinds[openxwa.channel(build)]})",
                       lambda build=build: self._run("play", "--build", build.version))
                      for build in openxwa.builds_to_play(self.config)], enter=True)

    # 6. Removing

    def remove(self) -> None:
        again = True
        while again:
            targets = remove.targets(self.config.root)
            if not targets:
                print("\nThere is nothing to remove.")
                return
            print("\nEach one is deleted on its own, and you are asked first.")
            again = self._choose([
                (f"{clean(target.path.name)}  ({clean(target.label)}, {human_size(target.size)})",
                 lambda target=target: self._remove(target)) for target in targets])

    def _remove(self, target: remove.Target) -> None:
        name = target.path.name
        if target.what is remove.What.MOD and target.pilots:
            print(f"\n{clean(target.path)} has {len(target.pilots)} pilot file{'s' * (len(target.pilots) > 1)}.")
            self._choose([("Remove the mod, keep a copy of the pilots", lambda: self._run("remove", name)),
                          ("Remove the mod and the pilots", lambda: self._run("remove", name, "--discard-pilots"))])
        else:
            self._run("remove", name)

    # 7. Folders

    def folders(self) -> None:
        config = self.config
        print(f"\n  Main folder:    {clean(config.root)}"
              f"\n    downloads     packages"
              f"\n    MOD           one folder for each full mod"
              f"\n    {openxwa.FOLDER}       OpenXWA from this tool"
              f"\n    {remove.PILOTS}        pilots of removed mods"
              f"\n  Untouched game: {self._game(config) or 'not extracted yet'}"
              f"\n  Settings:       {clean(config.path)}")
        self._choose([("Choose another main folder", self._root),
                      ("Choose another folder with the unmodified game", self._use)])

    def _root(self) -> None:
        print("\nNew things will go to the folder that you choose. What is there now isn't moved.")
        folder = self._ask_path("Main folder")
        if folder and self._confirm(f"Use {clean(folder)} ({human_size(disk.free_space(folder))} free)?"):
            if self._run("root", folder):
                self._forget_option("--root")   # it would win over the setting

    def _forget_option(self, name: str) -> None:
        if name in self.options:
            index = self.options.index(name)
            del self.options[index:index + 2]


def is_possible() -> bool:
    """Whether there is a terminal to show a menu on."""
    return sys.stdin.isatty() and sys.stdout.isatty()
