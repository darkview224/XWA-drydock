"""Arguments and commands. The work itself is in the other modules."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

from . import __version__, components, disk, engine, menu, openxwa, remove, state, table, websites, workflow
from . import config as settings
from .config import Config
from .errors import Cancelled, PackageError, XwaError
from .models import Catalogue, ModVersion
from .package import Group
from .resolve import chain, find
from .ui import Reporter, clean, human_size
from .workflow import Plan, Prepared, Step

INTERRUPTED = 130


# Showing things

def _name(version: ModVersion) -> str:
    return clean(version.label)


def _spec(version: ModVersion) -> str:
    return clean(f"{version.mod_id}@{version.version}")


def _wrapped(text: str) -> str:
    """Text of a package, with lines that fit the terminal."""
    width = max(20, min(shutil.get_terminal_size().columns, 100))
    lines = [clean(line.expandtabs(4)) for line in text.splitlines()]
    return "\n".join(textwrap.fill(line, width) if len(line) > width else line for line in lines)


def _hash_text(version: ModVersion) -> str:
    return "SHA-256" if version.sha256 else "none"


def _mark(choice: components.Choice) -> str:
    return "[x]" if choice.selected else "[ ]"


def _choice_note(choice: components.Choice) -> str:
    return ", ".join(note for note, applies in (("fixed", choice.locked), ("hidden", choice.hidden)) if applies)


def _size_text(choice: components.Choice) -> str:
    return human_size(choice.component.install_size) if choice.component else "damaged" if choice.error else "no zip"


def _group_title(group: Group) -> str:
    """The first line of its name. Others have explanations."""
    title = clean((group.name.strip().splitlines() or [""])[0]) or "Components"
    return f"{title} (one of these)" if group.is_switch else title


def _choice_lines(choices: list[components.Choice]) -> list[str]:
    """All groups with their items. Hidden and fixed ones say so."""
    rows = [[_mark(choice), clean(choice.item.key), clean(choice.item.name),
             _size_text(choice), _choice_note(choice)]
            for choice in choices]
    if not rows:
        return ["  This package has no components."]
    lines = table.render(["", "Key", "Name", "Size", ""], rows, right={3}).splitlines()
    result = [f"  {lines[0]}"]
    group = None
    for choice, line in zip(choices, lines[2:]):
        if choice.group is not group:
            group = choice.group
            result.append(f"  {_group_title(group)}")
        result.append(f"  {line}")
    return result


def _total_line(entry: Prepared) -> str:
    size = sum(component.zip_size for component in entry.selected)
    whole = entry.package.component_bytes
    share = f"{size * 100 // whole}%" if whole else "0%"
    count = len(entry.selected)
    return (f"  Selected: {count} component{'' if count == 1 else 's'}, {human_size(entry.install_size)} to install, "
            f"{share} of the package")


def _show_components(entry: Prepared, show: Callable[[str], None]) -> None:
    for line in [*_choice_lines(entry.choices), _total_line(entry)]:
        show(line)


def _open_choices(entry: Prepared) -> list[components.Choice]:
    """What the user can decide."""
    return [choice for choice in entry.choices if not choice.locked]


def _show_open_choices(entry: Prepared, show: Callable[[str], None]) -> None:
    """How much is installed, and only what the user can decide, with numbers."""
    count = len(entry.selected)
    show(f"\n{_name(entry.step.version)}: {count} component{'' if count == 1 else 's'}, "
         f"{human_size(entry.install_size)} to install")
    group = None
    for number, choice in enumerate(_open_choices(entry), 1):
        if choice.group is not group:
            group = choice.group
            show(f"  {_group_title(group)}")
        size = "" if choice.component and not choice.component.install_size else f"  ({_size_text(choice)})"
        show(f"  {number:>3}  {_mark(choice)} {clean(choice.item.name) or clean(choice.item.key)}{size}")


def _step_effect(step: Step, new: set[Path], vanilla: Path) -> str:
    """What a step does to which folder. `new` has the folders that earlier steps made."""
    target = clean(step.target.name)
    if step.base is None:
        return f"Unpacks into the new folder {target}."
    source = "the untouched game" if step.base == vanilla else clean(step.base.name)
    if step.base == step.target:
        there = None if step.target in new else state.read(step.target)
        now = f", which now has {clean(there.current.label)}" if there else ""
        return f"Updates the {'new ' if step.target in new else ''}folder {target}{now}."
    if step.keep_old:
        return (f"Makes the folder {target} again, from a copy of {source}. "
                f"The present one is kept as {target}.before-<time>.")
    if step.replaces:
        return f"Makes the folder {target} from a copy of {source}, in place of the one there."
    return f"Makes the new folder {target} from a copy of {source}, which stays as it is."


def _show_plan(plan: Plan, config: Config, show: Callable[[str], None], *, offline: bool) -> None:
    root = config.root
    sizes = workflow.package_sizes([step.version for step in plan.steps], root, ask_servers=not offline)
    missing = workflow.missing_packages([step.version for step in plan.steps], root)
    new: set[Path] = set()
    show("\nThese files are downloaded:" if missing else "\nThese files are downloaded already:")
    for step in plan.steps:
        version = step.version
        size = f"{human_size(sizes[version])} to download" if version in missing else "already downloaded"
        show(f"\n  {clean(version.file_name)}, {size}")
        show(f"     to {clean(workflow.package_path(root, version))}")
    show("\nThen these mods are installed:")
    for number, step in enumerate(plan.steps, 1):
        version = step.version
        show(f"\n  {number}. {_name(version)} ({version.kind.value})")
        show(f"     to {clean(step.target)}")
        show(f"     {_step_effect(step, new, config.vanilla_folder)}")
        if (not plan.name and step.replaces and not step.keep_old and step.target not in new
                and version.prerequisite_id and version.prerequisite_id.casefold() != version.mod_id.casefold()):
            show(f"     To keep {clean(step.target.name)} as it is, use --name.")
        if not version.sha256:
            show("     Checksum not available: it can't be verified.")
        if step.base != step.target:
            new.add(step.target)
    known = [sizes[version] for version in missing]
    if missing:
        show(f"\nTo download: {human_size(None if None in known else sum(known))}. "
             f"Free space: {human_size(disk.free_space(root))}.")


# Commands

def _catalogue(config: Config, reporter: Reporter, *, offline: bool = False, keep: bool = True) -> Catalogue:
    catalogue = workflow.read_catalogue(config, reporter, offline=offline, keep=keep)
    for problem in catalogue.problems:
        reporter.warn(problem)
    return catalogue


def cmd_list(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    catalogue = _catalogue(config, reporter, offline=args.offline)
    versions = [version for mod in catalogue.mods for version in mod.versions]
    sizes = workflow.package_sizes(versions, config.root, ask_servers=not (args.offline or args.no_sizes))
    folders = workflow.installed_folders(config.root)
    status = {version: workflow.version_status(version, config.root, folders) for version in versions}
    if args.json:
        print(json.dumps([{
            "mod_id": mod.mod_id, "name": mod.name, "short_name": mod.short_name, "company": mod.company,
            "url": mod.url, "version": version.version, "type": version.kind.value,
            "prerequisite_id": version.prerequisite_id, "prerequisite_version": version.prerequisite_version,
            "date": version.date, "size": sizes[version], "sha256": version.sha256, "file_name": version.file_name,
            "is_base": version.is_base, "is_plain_zip": version.is_plain_zip, "changelog": version.changelog,
            "sources": [{"name": source.name, "url": source.url, "platform": source.platform}
                        for source in version.sources],
            "status": status[version],
        } for mod in catalogue.mods for version in mod.versions], indent=2))
        return 0
    headers = ["Mod", "Version", "Type", "Needs", "Date", "Size", "Hash", "Status"]
    rows = [[version.mod_id, version.version, version.kind.value,
             f"{version.prerequisite_id} {version.prerequisite_version}".strip() or "-",
             version.date.replace("T", " ").split(" ")[0] or "?", human_size(sizes[version]), _hash_text(version),
             status[version] or "-"] for version in versions]
    names = [mod.name for mod in catalogue.mods for _ in mod.versions]
    wide = table.render([*headers, "Name"], [[*row, name] for row, name in zip(rows, names)], right={5})
    if max(map(len, wide.splitlines())) <= shutil.get_terminal_size().columns:
        print(wide)
        return 0
    print(table.render(headers, rows, right={5}))
    print()
    print(table.render(["Mod", "Name"], [[mod.mod_id, mod.name] for mod in catalogue.mods]))
    return 0


def cmd_doctor(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    checks = workflow.health(config, reporter)
    for check in checks:
        print(f"{check.level:<4}  {check.topic}: {check.detail}")
    return int(any(check.level == "FAIL" for check in checks))


def cmd_extract(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    folder = workflow.extract_game(Path(args.installer).expanduser(), config, reporter)
    print(f"The untouched game is in {clean(folder)}")
    return 0


def cmd_use(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    folder = workflow.use_folder(Path(args.folder), config)
    print(f"The untouched game is {clean(folder)}. It is only read, never changed.")
    return 0


def cmd_download(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    catalogue = _catalogue(config, reporter)
    versions: list[ModVersion] = []
    for text in args.mods:
        target = find(catalogue, text)
        versions += chain(catalogue, target) if args.with_prerequisites else [target]
    versions = list(dict.fromkeys(versions))
    reporter.assume_yes = args.yes or not sys.stdin.isatty()    # a script needs no --yes to download
    websites.announce(websites.of_versions(catalogue, versions), reporter)
    _confirm_download(catalogue, versions, config, reporter)
    verified = workflow.download_packages(versions, config.root, reporter)
    for version, checked in verified.items():
        print(f"{clean(workflow.package_path(config.root, version))}  ({'verified' if checked else 'not verified'})")
    return 0


def _confirm_download(catalogue: Catalogue, versions: list[ModVersion], config: Config, reporter: Reporter) -> None:
    """Ask before downloading what isn't there. That goes by the websites of the teams that made it."""
    missing = workflow.missing_packages(versions, config.root)
    if not missing:
        return
    sizes = workflow.package_sizes(missing, config.root, ask_servers=True).values()
    size = human_size(None if None in sizes else sum(sizes))
    question = f"Download {len(missing)} package{'s' if len(missing) > 1 else ''}, {size}?"
    websites.confirm_download(websites.of_versions(catalogue, missing), question, reporter)


def _downloaded(text: str, config: Config, reporter: Reporter) -> tuple[ModVersion, Path]:
    version = find(_catalogue(config, reporter), text)
    path = workflow.package_path(config.root, version)
    if not path.is_file():
        raise XwaError(f"{_name(version)} isn't downloaded yet. Get it with:\n  xwa-drydock download {_spec(version)}")
    return version, path


def cmd_read(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    version, path = _downloaded(args.mod, config, reporter)
    with workflow.open_package(path) as package:
        text = package.document(args.document)
    if text is None:
        raise XwaError(f"{_name(version)} has no {args.document}.")
    print(_wrapped(text))
    return 0


def cmd_components(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    version, path = _downloaded(args.mod, config, reporter)
    with workflow.open_package(path) as package:
        entry = Prepared(Step(version, None, config.root / version.mod_id), package, components.choices(package))
        components.change(entry.choices, args.turn_on, args.turn_off)
        commands = engine.package_commands(package, entry.choices)
        if args.json:
            print(json.dumps(_components_json(entry, commands), indent=2))
            return 0
        print(_name(version))
        _show_components(entry, print)
        if commands:
            print("  Script commands: " + ", ".join(f"{clean(name)} {count}" for name, count in commands.items()))
        for warning in entry.review():
            reporter.warn(warning)
    return 0


def _components_json(entry: Prepared, commands: dict[str, int]) -> dict:
    return {
        "mod_id": entry.step.version.mod_id,
        "version": entry.step.version.version,
        "components": [{
            "key": choice.item.key, "name": choice.item.name, "description": choice.item.description,
            "group": choice.group.name, "one_of_group": choice.group.is_switch, "selected": choice.selected,
            "fixed": choice.locked, "hidden": choice.hidden, "error": choice.error,
            "size": choice.component.install_size if choice.component else None,
        } for choice in entry.choices],
        "selected_size": entry.install_size,
        "selected_zip_size": sum(component.zip_size for component in entry.selected),
        "package_zip_size": entry.package.component_bytes,
        "script_commands": commands,
        "warnings": entry.review(),
    }


def cmd_root(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    if args.folder is None:
        print(config.root)
        return 0
    folder = workflow.set_root(args.folder, config)
    print(f"Everything new goes to {clean(folder)} from now on.")
    if folder != config.root and config.root.is_dir():
        reporter.info(f"What is in {clean(config.root)} stays there.")
    return 0


# What to know before it is deleted
_REMOVAL = {
    remove.What.MOD: "The whole folder is deleted, with its settings, screenshots and everything else in it.",
    remove.What.IMPORT: "The installed mod that it was made from isn't touched, and can be imported again, which takes "
                        "long. If this one is chosen in OpenXWA Options, on the Mods tab, choose another one there.",
    remove.What.GAME: "OpenXWA needs this folder to play and to import, and so does installing another full mod. The "
                      "installed mods stay. To have it again, extract it from the GOG installer.",
    remove.What.OPENXWA: "OpenXWA keeps its settings, its pilots and the imported mods elsewhere, and they stay.",
}


def cmd_remove(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    reporter.assume_yes = args.yes
    workflow.recover(config.root, reporter)
    remove.recover_imports(config.root, reporter)
    target = remove.find(args.name, config.root)
    remove.check(target, config)
    reporter.info(f"{clean(target.path)}: {clean(target.label)}, {human_size(target.size)}")
    if target.what in _REMOVAL:
        reporter.info(_REMOVAL[target.what])
        if target.pilots:
            reporter.info("The pilots are deleted too." if args.discard_pilots
                          else f"The pilots are copied to {clean(config.root / remove.PILOTS)} first.")
    reporter.confirm("Delete it?")
    saved = remove.remove(target, config, keep_pilots=not args.discard_pilots)
    print(f"Deleted {clean(target.path)}")
    if saved:
        print(f"The pilots are in {clean(saved)}")
    return 0


def cmd_verify(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    folders = workflow.folders_to_verify(args.folder, config)
    if not folders:
        print("Nothing is installed yet.")
    reports = [workflow.verify_folder(folder, config) for folder in folders]
    for report in reports:
        print(f"{'PROBLEMS' if report.problems else 'OK'}  {clean(report.folder)}")
        for fact in report.facts:
            print(f"  {fact}")
        for problem in report.problems:
            print(f"  Problem: {problem}")
    return int(any(report.problems for report in reports))


# Install

def cmd_install(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    def make_plan() -> Plan:
        return workflow.make_plan(steps, config, reinstall=args.reinstall, name=args.name)

    reporter.assume_yes = args.yes
    if args.dry_run:
        for folder in state.interrupted(config.root):
            reporter.warn(f"{clean(folder)} is from an interrupted run, unless one is running. "
                          "The next real install cleans up first.")
    else:
        workflow.recover(config.root, reporter)
    catalogue = _catalogue(config, reporter, offline=args.offline, keep=not args.dry_run)
    steps = chain(catalogue, find(catalogue, args.mod))
    plan = make_plan()
    if plan.installed:
        print(f"{_name(steps[-1])} is already installed in {clean(plan.installed)}")
        return 0
    show = print if args.dry_run else reporter.info
    _show_plan(plan, config, show, offline=args.offline)
    if args.dry_run:
        return _dry_run(args, plan, config, reporter)

    versions = [step.version for step in plan.steps]
    sites = websites.of_versions(catalogue, versions)
    websites.announce(sites, reporter)
    if not args.offline:
        _confirm_download(catalogue, versions, config, reporter)
    verified = workflow.download_packages(versions, config.root, reporter, offline=args.offline)
    # Only the file itself shows whether a "plain zip" is one.
    if (final := make_plan()) != plan:
        plan = final
        reporter.info("The plan has changed, now that the packages are here:")
        _show_plan(plan, config, reporter.info, offline=True)
    try:
        with workflow.open_packages(plan.steps, config.root, verified) as prepared:
            workflow.select(prepared, plan, args.turn_on, args.turn_off)
            _accept_licenses(prepared, args, reporter)
            _choose(prepared, args, reporter)
            for entry in prepared:
                if entry.package:
                    engine.preflight(entry.package, entry.choices)
            workflow.check_space(prepared, config.root)
            reporter.confirm(f"Install {_name(steps[-1])} to {clean(plan.steps[-1].target)}?")
            folder = workflow.run_plan(plan, prepared, config, reporter)
    except (XwaError, OSError):
        reporter.info("\nThe downloads are kept. The next try installs without downloading them again.")
        raise
    print(f"{_name(steps[-1])} is installed in {clean(folder)}")
    if plan.steps[-1].base:   # a plain zip isn't a game
        print("To play it in OpenXWA, import this folder: Mods tab of OpenXWA Options, "
              "or \"xwa-drydock openxwa import\".")
    websites.remind(sites, reporter)
    return 0


def _dry_run(args: argparse.Namespace, plan: Plan, config: Config, reporter: Reporter) -> int:
    here = [step for step in plan.steps if workflow.package_path(config.root, step.version).is_file()]
    with workflow.open_packages(here, config.root) as prepared:
        workflow.select(prepared, plan, args.turn_on, args.turn_off)
        for entry in prepared:
            if not entry.package:
                continue
            print(f"\n{_name(entry.step.version)}, checked:")
            for warning in entry.review():
                reporter.warn(warning)
            if _document(entry, "license"):
                print(f"  License: xwa-drydock read {_spec(entry.step.version)}")
            engine.preflight(entry.package, entry.choices)
            print("  Every file and script command of the selected components can be installed.")
        size = sum(entry.install_size for entry in prepared)
    print(f"\nAfterwards, in {clean(config.root)}:")
    for line in _folder_lines(plan, config):
        print(line)
    if len(here) == len(plan.steps):
        free = human_size(disk.free_space(config.root))
        print(f"\nInstalling takes at least {human_size(size)}. Free space: {free}.")
    else:
        names = ", ".join(_name(step.version) for step in plan.steps if step not in here)
        print(f"\nNot known before the download of {names}: the installed size, and whether everything in it can be "
              "installed.")
    print("\nThis was a preview. Nothing was changed.")
    return 0


def _folder_lines(plan: Plan, config: Config) -> list[str]:
    """Every game folder as it will be after the installation."""
    vanilla = config.vanilla_folder
    contents: dict[Path, list[str]] = {}
    status: dict[Path, str] = {}
    for step in plan.steps:
        if step.target not in contents:
            there = state.read(step.target) if step.target.is_dir() else None
            status[step.target] = "new" if not step.replaces else "made again" if step.keep_old else "updated"
            if step.base is None:
                start = []
            elif step.base == vanilla:
                start = ["the game"]
            elif step.base == step.target:
                start = [clean(there.current.label)] if there else []
            else:
                start = [f"a copy of {clean(step.base.name)}"]
            contents[step.target] = start
        contents[step.target].append(_name(step.version))
    rows = []
    if vanilla.parent == config.root:
        rows.append([clean(vanilla.name), "unchanged", "the untouched game"])
    rows += [[clean(installed.folder.name), "unchanged", clean(installed.current.label)]
             for installed in workflow.installed_folders(config.root) if installed.folder not in contents]
    rows += [[clean(folder.name), status[folder], " + ".join(parts)] for folder, parts in contents.items()]
    return [f"  {line}" for line in table.render(["Folder", "", "What is in it"], rows).splitlines()]


def _document(entry: Prepared, name: str) -> str | None:
    try:
        return entry.package.document(name)
    except PackageError as error:
        return f"It can't be shown: {error}"


def _accept_licenses(prepared: list[Prepared], args: argparse.Namespace, reporter: Reporter) -> None:
    """Offer each license to read, and ask whether the user agrees. The same text is asked about once."""
    accepted: set[str] = set()
    for entry in prepared:
        text = _document(entry, "license") if entry.package else None
        if text is None or text in accepted:
            continue
        accepted.add(text)
        reporter.info(f"\n{_name(entry.step.version)} comes with a license. "
                      "By installing it, you agree to the license.")
        if args.yes or not sys.stdin.isatty():
            reporter.info(f"To read it: xwa-drydock read {_spec(entry.step.version)}")
            continue
        documents = [("license", text)]
        if readme := _document(entry, "readme"):
            documents.append(("readme", readme))
        while True:
            reporter.info("   1  Agree and go on")
            for number, (name, _) in enumerate(documents, 2):
                reporter.info(f"   {number}  Read the {name}")
            reporter.info("   0  Decline: nothing is installed")
            answer = reporter.ask("Choose: ")
            if answer == "0":
                raise Cancelled("Declined. Nothing was installed.")
            if answer == "1":
                break
            if answer in map(str, range(2, len(documents) + 2)):
                _show_with_pauses(documents[int(answer) - 2][1], reporter)
            else:
                reporter.info(f'"{clean(answer)}" isn\'t one of the choices.')


def _show_with_pauses(text: str, reporter: Reporter) -> None:
    """One screen at a time."""
    lines = _wrapped(text).splitlines()
    size = max(5, shutil.get_terminal_size().lines - 2)
    for start in range(0, len(lines), size):
        reporter.info("\n".join(lines[start:start + size]))
        shown = min(start + size, len(lines))
        if shown < len(lines) and reporter.ask(
                f"-- {shown * 100 // len(lines)}% -- Enter for more, 0 to stop reading: ") == "0":
            break
    reporter.info("")


def _choose(prepared: list[Prepared], args: argparse.Namespace, reporter: Reporter) -> None:
    """Show what can be decided about each package, and let the user change it on a terminal."""
    warned = False
    for entry in prepared:
        if not entry.package:
            continue
        ask = not args.yes and sys.stdin.isatty() and bool(_open_choices(entry))
        question = 'Numbers to change, Enter to go on, "a" to see all components, or 0 to cancel: '
        answer = None
        while answer != "":
            if answer != "a":
                _show_open_choices(entry, reporter.info)
                warnings = entry.review()
                for warning in warnings:
                    reporter.warn(warning)
            answer = reporter.ask(question).lower() if ask else ""
            if answer == "0":
                raise Cancelled("Cancelled. Nothing was installed.")
            if answer == "a":
                _show_components(entry, reporter.info)
            elif answer:
                _switch(entry, answer, reporter)
        warned = warned or bool(warnings)
    if warned and args.yes and not args.accept_warnings:
        raise XwaError("There are warnings about the components, see above. Run it without --yes to decide, "
                       "or add --accept-warnings.")


def _switch(entry: Prepared, answer: str, reporter: Reporter) -> None:
    """Change the open choices with these numbers. A mistake is only shown."""
    choices = _open_choices(entry)
    try:
        for text in answer.replace(",", " ").split():
            if not (text.isascii() and text.isdigit() and 1 <= int(text) <= len(choices)):
                raise XwaError(f'"{clean(text)}" isn\'t one of the numbers.')
            choice = choices[int(text) - 1]
            turn_off = choice.selected and not choice.group.is_switch
            on, off = ([], [choice.item.key]) if turn_off else ([choice.item.key], [])
            components.change(entry.choices, on, off)
    except XwaError as error:
        reporter.info(str(error))


# OpenXWA

def cmd_openxwa_install(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    reporter.assume_yes = args.yes
    release = openxwa.latest(args.channel)
    for build in openxwa.builds(config.root):
        if build.version == release.version:
            print(f"OpenXWA {clean(build.version)} is already installed: {clean(build.program)}")
            return 0
    parts = [asset for asset in (release.game, release.tools) if asset]
    for asset in parts:
        reporter.info(f"{clean(asset.name)}  {human_size(asset.size)}  {'SHA-256' if asset.sha256 else 'no hash'}")
    if not release.tools:
        reporter.warn("This release has no command-line importer. It may not play imported mods.")
    sites = [websites.OPENXWA]
    websites.announce(sites, reporter)
    websites.confirm_download(
        sites, f"Install OpenXWA {clean(release.version)} in {clean(config.root / openxwa.FOLDER)}?", reporter)
    build = openxwa.install(release, config.root, reporter)
    print(f"OpenXWA {clean(build.version)} is installed. Start it with:")
    print(f"  {shlex.quote(str(build.program))}")
    print(f"At the first start, choose the untouched game: {clean(config.vanilla_folder)}")
    websites.remind(sites, reporter)
    return 0


def cmd_openxwa_import(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    build = openxwa.build_to_import(config.root)
    installed = openxwa.source_folder(args.mod, config)
    mods = Path(args.mods_dir).expanduser().absolute() if args.mods_dir else openxwa.default_mods_folder()
    target = openxwa.mod_folder(installed, mods)
    command = openxwa.import_command(build, installed, target, config.vanilla_folder,
                                     replace=args.replace, extra=args.extra)
    if args.dry_run:
        print(shlex.join(command))
        return 0
    if newer := openxwa.newer_build(build):
        reporter.warn(f"There is a newer build, {clean(newer)}. If OpenXWA has updated itself, the importer here "
                      f"({clean(build.version)}) may not match it. Get the new one first, with:\n"
                      f"  xwa-drydock openxwa install --channel {openxwa.channel(build)}")
    if openxwa.is_finished(target) is False:
        reporter.info("The last import wasn't finished. This one uses what it has done.")
    if not openxwa.has_display():
        reporter.info("There is no display here, such as over SSH. The importer works without one.")
    reporter.info("This can take more than an hour. Ctrl+C stops it, and importing again goes on from there.")
    openxwa.run_import(command, target, reporter)
    print(f"Imported to {clean(target)}")
    print("Choose it in OpenXWA Options, on the Mods tab, or start OpenXWA with it:")
    print("  " + clean(shlex.join(["xwa-drydock", "play", target.name])))
    return 0


def cmd_play(args: argparse.Namespace, config: Config, reporter: Reporter) -> int:
    choices = openxwa.builds_to_play(config)
    build = choices[0]
    if args.build is not None:
        build = next((build for build in choices if build.version.casefold() == args.build.casefold()), None)
        if build is None:
            names = ", ".join(clean(build.version) for build in choices)
            raise XwaError(f'There is no OpenXWA "{clean(args.build)}" here. Installed are: {names}')
    mod = None
    if args.mod is not None:
        mods = openxwa.imported_mods(openxwa.default_mods_folder())
        mod = next((folder for folder in mods if folder.name.casefold() == args.mod.casefold()), None)
        if mod is None:
            names = ", ".join(clean(folder.name) for folder in mods) or "none"
            raise XwaError(f'There is no imported mod "{clean(args.mod)}". Imported are: {names}')
    command = openxwa.play_command(build, config.vanilla_folder, mod)
    if not args.show_command:
        settings.remember_played(config.path, build.version)
    if args.show_command or not openxwa.has_display():
        if not args.show_command:
            reporter.info("There is no display here, such as over SSH. On the desktop, start it with:")
        print(clean(shlex.join(command)))
        return 0
    reporter.info(f"Starting OpenXWA {clean(build.version)}")
    openxwa.play(command)
    return 0


# Arguments

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xwa-drydock", description="Refits X-Wing Alliance with mods, and gets it flying on Linux. "
                                          "It starts from your GOG installer.",
        epilog="Without a command, a menu opens.")
    parser.add_argument("--root", metavar="DIR", help=f"folder for everything (default: {settings.DEFAULT_ROOT})")
    parser.add_argument("--config", metavar="FILE", type=Path, help="settings file")
    parser.add_argument("--list-url", metavar="URL", help="address of the mod list")
    parser.add_argument("--debug", action="store_true", help="show a traceback when something fails")
    parser.add_argument("--version", action="version", version=f"xwa-drydock {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")

    def command(name: str, run: Callable[..., int], text: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name, help=text, description=text)
        added.set_defaults(run=run)
        return added

    def add_selection(added: argparse.ArgumentParser) -> None:
        added.add_argument("--with", dest="turn_on", metavar="KEY", action="append", default=[],
                           help="select this component too")
        added.add_argument("--without", dest="turn_off", metavar="KEY", action="append", default=[],
                           help="leave this component out")

    added = command("list", cmd_list, "show every mod and version")
    added.add_argument("--json", action="store_true", help="all details as JSON")
    added.add_argument("--offline", action="store_true", help="use the saved copy of the mod list")
    added.add_argument("--no-sizes", action="store_true", help="don't ask the servers for sizes")

    command("doctor", cmd_doctor, "check that everything needed is there")

    added = command("root", cmd_root, "show or choose the folder for everything")
    added.add_argument("folder", metavar="FOLDER", nargs="?", help="it is remembered; what is there now isn't moved")

    added = command("extract", cmd_extract, "unpack the GOG installer")
    added.add_argument("installer", metavar="INSTALLER", help="setup_....exe from GOG; it isn't changed")

    added = command("use", cmd_use, "use an existing folder as the untouched game")
    added.add_argument("folder", metavar="FOLDER", help="an unmodified game; it isn't changed")

    added = command("download", cmd_download, "download packages without installing them")
    added.add_argument("mods", metavar="MOD", nargs="+", help="ModId or ModId@Version")
    added.add_argument("--with-prerequisites", action="store_true", help="also what must be installed before it")
    added.add_argument("--yes", action="store_true", help="don't ask anything")

    added = command("components", cmd_components, "show the components of a downloaded package")
    added.add_argument("mod", metavar="MOD", help="ModId or ModId@Version")
    added.add_argument("--json", action="store_true", help="all details as JSON")
    add_selection(added)

    added = command("read", cmd_read, "show the license or the readme of a downloaded package")
    added.add_argument("mod", metavar="MOD", help="ModId or ModId@Version")
    added.add_argument("document", nargs="?", choices=["license", "readme"], default="license",
                       help="default: license")

    added = command("install", cmd_install, "install a mod and what it needs")
    added.add_argument("mod", metavar="MOD", help="ModId or ModId@Version")
    add_selection(added)
    added.epilog = 'KEY is for the requested mod. "ModId:KEY" is for one of its prerequisites.'
    added.add_argument("--yes", action="store_true", help="don't ask anything")
    added.add_argument("--dry-run", action="store_true", help="only show what would happen; write nothing")
    added.add_argument("--accept-warnings", action="store_true", help="with --yes: go on after warnings")
    added.add_argument("--reinstall", action="store_true", help="install it again; an old full mod folder is kept")
    added.add_argument("--name", metavar="NAME", default="", help="put the result in a new folder with this name")
    added.add_argument("--offline", action="store_true", help="use only what is already downloaded")

    added = command("verify", cmd_verify, "look for damage in installed folders")
    added.add_argument("folder", metavar="FOLDER|MOD", nargs="?", help="default: all of them")

    added = command("remove", cmd_remove, "delete a mod, an import, the untouched game, OpenXWA or a package")
    added.add_argument("name", metavar="NAME", help="name of a folder or an import, ModId, vanilla, OpenXWA or its "
                                                   "version, or file name of a package")
    added.add_argument("--discard-pilots", action="store_true", help="don't keep a copy of the pilots")
    added.add_argument("--yes", action="store_true", help="don't ask anything")

    added = command("play", cmd_play, "start OpenXWA")
    added.add_argument("mod", metavar="MOD", nargs="?",
                       help="folder name of an imported mod. Default: what is chosen in OpenXWA")
    added.add_argument("--build", metavar="VERSION", help="which OpenXWA to start. Default: the one played last")
    added.add_argument("--show-command", action="store_true", help="only print the command that starts it")

    group = commands.add_parser("openxwa", help="get OpenXWA, and import an installed mod into it")
    commands = group.add_subparsers(dest="openxwa_command", metavar="COMMAND", required=True)

    added = command("install", cmd_openxwa_install, "download OpenXWA and its importer")
    added.add_argument("--channel", choices=list(openxwa.CHANNELS), default="stable",
                       help="development: the newest build. Default: stable, the regular release")
    added.add_argument("--yes", action="store_true", help="don't ask anything")

    added = command("import", cmd_openxwa_import, "make an OpenXWA mod from an installed folder")
    added.add_argument("mod", metavar="MOD", nargs="?", help="folder name or ModId; not needed when there is only one")
    added.add_argument("--mods-dir", metavar="DIR", help="OpenXWA's mods folder, when it isn't the default one")
    added.add_argument("--replace", action="store_true", help="import again over an earlier import")
    added.add_argument("--dry-run", action="store_true", help="only print the importer's command line")
    added.add_argument("--extra", metavar="OPTION", action="append", default=[],
                       help="pass this to the importer, such as --extra=--skip-ship-light")
    return parser


def _load(args: argparse.Namespace) -> Config:
    return settings.with_overrides(settings.load(args.config), root=args.root, list_url=args.list_url)


def _menu(args: argparse.Namespace) -> int:
    given = (("--root", args.root), ("--config", args.config), ("--list-url", args.list_url))
    options = [word for name, value in given if value for word in (name, str(value))]
    if args.debug:
        options.append("--debug")
    return menu.Menu(main, lambda options: _load(_parser().parse_args(options)), options).run()


def main(argv: list[str] | None = None) -> int:
    """Run one command, or the menu, and return the exit code."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command is None and not menu.is_possible():
        parser.error("a command is needed. The menu needs a terminal.")
    try:
        code = _menu(args) if args.command is None else args.run(args, _load(args), Reporter())
        sys.stdout.flush()
        return code
    except BrokenPipeError:
        # Python flushes stdout once more at the end, which must not fail.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return INTERRUPTED
    except Cancelled as error:
        print(error, file=sys.stderr)
        return 1
    except Exception as error:
        if args.debug:
            raise
        print(f"Error: {_explain(error)}", file=sys.stderr)
        return 1


def _explain(error: Exception) -> str:
    if isinstance(error, XwaError):
        return str(error)
    if isinstance(error, OSError) and error.strerror:
        return error.strerror + (f": {clean(error.filename)}" if error.filename else "")
    return f"{type(error).__name__}: {clean(error)}. This is a bug in xwa-drydock; --debug shows more."


def entry() -> None:
    sys.exit(main())
