"""Checks a selection of components, and installs it into a folder."""

from __future__ import annotations

import os
import re
import shutil
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import patch202
from .components import Choice, selected_components
from .errors import PackageError, ScriptError, XwaError
from .package import IF_NEWER, Component, FileEntry, Package, Requirement, ScriptLine, replaceable_path, write_file
from .paths import GameTree, extension_matches, fold, split_path
from .textedit import IniFile, decode_1252, split_lines
from .ui import Reporter, clean

_ARGUMENT = re.compile(r'[ \t\v\f]*(?:"((?:[^"]|"")*+)"(?=[ \t\v\f]|\Z)|([^" \t\v\f]++)(?!"))')
_MAX_INDEX = 1_000_000      # a larger line number is a mistake, and would fill the memory
_MAX_PROBLEMS = 20
_HOME = re.compile(r"%userprofile%[\\/]", re.IGNORECASE)
_HOME_COPIES = ("CreateDirectory", "CopyDirectory", "CopyFile")     # they only add something at their last argument
_NO_FILE = "nothing to do, the file doesn't exist"
_NO_FOLDER = "nothing to do, the folder doesn't exist"
_NO_SECTION = "nothing to do, the section doesn't exist"


# Script lines

def parse_line(text: str) -> list[str]:
    """The command and its arguments. ScriptError when the quotes are wrong."""
    text = text.strip(" \t\v\f")
    parts = []
    position = 0
    while position < len(text):
        match = _ARGUMENT.match(text, position)
        if not match:
            raise ScriptError("The double quotes don't match, or one is inside an argument")
        quoted, plain = match.groups()
        parts.append(plain if quoted is None else quoted.replace('""', '"'))
        position = match.end()
    return parts


def _index(text: str) -> int:
    if not re.fullmatch(r"[0-9]{1,18}", text) or int(text) > _MAX_INDEX:
        raise ScriptError(f"'{clean(text)}' is not a usable line number")
    return int(text)


def _ini_name(path: str) -> str:
    segments = split_path(path)
    return path + ".ini" if segments and "." not in segments[-1] else path


def _check_argument(kind: str, value: str, component: Component) -> None:
    if kind in ("path", "ini"):
        if not split_path(value):
            raise ScriptError(f"'{clean(value)}' is the game folder itself")
        if kind == "ini":
            split_path(_ini_name(value))
    elif kind == "folder":
        split_path(value)
    elif kind == "index":
        _index(value)
    elif kind == "patch":
        _patch(component, value)


def _patch(component: Component, name: str) -> patch202.Patch202:
    data = component.patch(name)
    if data is None:
        raise ScriptError(f"The component has no patch '{clean(name)}'")
    return patch202.parse(data)


def _is_home_copy(name: str, arguments: list[str]) -> bool:
    """Whether the command only makes a copy in the Windows user folder. It is skipped, as nothing is written there."""
    return name in _HOME_COPIES and bool(_HOME.match(arguments[-1]))


def _check_line(line: ScriptLine, component: Component) -> tuple[str, list[str]]:
    """The command and its arguments, after every check that needs no game folder."""
    name, *arguments = parse_line(line.text)
    command = COMMANDS.get(name)
    if command is None:
        raise ScriptError(f"Unknown command '{clean(name)}'")
    if len(arguments) != len(command.arguments):
        raise ScriptError(f"{name} needs {len(command.arguments)} arguments, but this line has {len(arguments)}")
    checked = arguments[:-1] if _is_home_copy(name, arguments) else arguments
    for kind, value in zip(command.arguments, checked):
        _check_argument(kind, value, component)
    return name, arguments


def _place(component: Component, line: ScriptLine) -> str:
    return f"Component {clean(component.key)}, script line {line.number}: {clean(line.text)}"


def package_commands(package: Package, choices: list[Choice]) -> dict[str, int]:
    """How often the selected components use each command, known or not. Unreadable lines are left out."""
    counts: Counter[str] = Counter()
    for component in selected_components(choices):
        for line in component.script:
            try:
                counts[parse_line(line.text)[0]] += 1
            except ScriptError:
                continue
    return dict(counts)


# Before the installation

def preflight(package: Package, choices: list[Choice]) -> None:
    """Check everything that can be known before a folder is changed. Lists all problems in one PackageError."""
    problems = [choice.error for choice in choices if choice.selected and choice.error]
    for requirement in package.info.requirements:
        try:
            _check_requirement(requirement)
        except XwaError as error:
            problems.append(f"Requirement '{clean(requirement.name or requirement.file_name)}': {error}")
    for component in selected_components(choices):
        for entry in component.files:
            try:
                if not split_path(entry.path):
                    raise PackageError("the entry has no file name")
            except XwaError as error:
                problems.append(f"Component {clean(component.key)}, file {clean(entry.name)}: {error}")
        for line in component.script:
            try:
                _check_line(line, component)
            except XwaError as error:
                problems.append(f"{_place(component, line)}: {error}")
    if problems:
        shown = problems[:_MAX_PROBLEMS]
        if len(problems) > len(shown):
            shown.append(f"and {len(problems) - len(shown)} more")
        raise PackageError(f"{clean(package.path.name)} can't be installed:\n  " + "\n  ".join(shown))


def check_requirements(package: Package, folder: Path) -> list[str]:
    """The requirements that this folder doesn't meet."""
    tree = GameTree(folder)
    failed = []
    for requirement in package.info.requirements:
        name = clean(requirement.name or requirement.file_name)
        try:
            passes = _passes(requirement, tree)
        except (XwaError, OSError) as error:
            raise PackageError(f"Requirement '{name}' can't be checked: {error}") from error
        if not passes:
            failed.append(f"{name}: {clean(requirement.description)}" if requirement.description else name)
    return failed


_LINE_METHOD = re.compile(r"(all|one)lines?must(not)?(exist|match)")


def _check_requirement(requirement: Requirement) -> None:
    """What can be known without a folder: the method, the path and the patterns."""
    split_path(requirement.file_name)
    method = fold(requirement.method)
    words = _LINE_METHOD.fullmatch(method)
    if not words and method not in ("filemustexist", "filemustnotexist"):
        raise PackageError(f"unknown method '{clean(requirement.method)}'")
    if words and words[3] == "match":
        for pattern in requirement.parameters:
            _expression(pattern)


def _passes(requirement: Requirement, tree: GameTree) -> bool:
    _check_requirement(requirement)
    exists = tree.is_file(requirement.file_name)
    method = fold(requirement.method)
    if method == "filemustexist":
        return exists
    if method == "filemustnotexist":
        return not exists
    words = _LINE_METHOD.fullmatch(method)
    if not requirement.parameters:
        return True
    lines = []
    if exists:
        lines = [line for line, _ in split_lines(decode_1252(tree.resolve(requirement.file_name).read_bytes()))]
    quantity, negated, comparison = words.groups()
    if comparison == "exist":
        known = {fold(line) for line in lines}
        found = [fold(parameter) in known for parameter in requirement.parameters]
    else:
        found = [_matches_any(parameter, lines) for parameter in requirement.parameters]
    result = all(found) if quantity == "all" else any(found)
    return result != bool(negated)


def _expression(pattern: str) -> re.Pattern[str]:
    try:
        # .NET writes named groups without the P.
        return re.compile(re.sub(r"\(\?<(?=[A-Za-z_])", "(?P<", pattern), re.IGNORECASE)
    except (re.error, OverflowError, RecursionError) as error:
        raise PackageError(f"'{clean(pattern)}' is not a regular expression this tool can use: {error}") from error


def _matches_any(pattern: str, lines: list[str]) -> bool:
    expression = _expression(pattern)
    return any(expression.search(line) for line in lines)


# The installation

def install(package: Package, choices: list[Choice], folder: Path, reporter: Reporter,
            log: Callable[[str], None]) -> None:
    """Install the selected components into a folder, which should be a copy: a failure leaves it half done."""
    _Installation(package, choices, folder, reporter, log).run()


@dataclass
class _Edit:
    """A file whose new content is in memory."""

    rel: str
    original: bytes | None              # None for a new file
    content: bytearray | IniFile

    def to_bytes(self) -> bytes:
        return self.content.to_bytes() if isinstance(self.content, IniFile) else bytes(self.content)


_Key = tuple[str, ...]      # the folded segments of a path


def _key(rel: str) -> _Key:
    return tuple(fold(segment) for segment in split_path(rel))


def _join(folder: str, name: str) -> str:
    return "/".join([*split_path(folder), name])


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


class _Installation:
    """One run of install. Each command method returns what it did, for the log."""

    def __init__(self, package: Package, choices: list[Choice], folder: Path, reporter: Reporter,
                 log: Callable[[str], None]):
        self.package = package
        self.choices = choices
        self.tree = GameTree(folder)
        self.reporter = reporter
        self.log = log
        self.edits: dict[_Key, _Edit] = {}
        self.component: Component
        self.done = 0
        self.total = sum(component.install_size for component in selected_components(choices))

    def run(self) -> None:
        seen: set[int] = set()
        for choice in self.choices:
            if not choice.selected or not choice.item.key:
                continue
            key = clean(choice.item.key)
            if choice.component is None:
                self.log(f"Component {key}: skipped, the package has no zip for it")
            elif id(choice.component) in seen:
                self.log(f"Component {key}: skipped, it is selected twice and already installed")
            else:
                seen.add(id(choice.component))
                self._install_component(choice.component)
        for edit in list(self.edits.values()):
            try:
                self._write_edit(edit)
            except (XwaError, OSError) as error:
                raise PackageError(f"The edits of {clean(edit.rel)} can't be written: {error}") from error

    def _install_component(self, component: Component) -> None:
        self.component = component
        self.log(f"Component {clean(component.key)}: {_count(len(component.files), 'file')}, "
                 f"{_count(len(component.script), 'command')}")
        for entry in component.files:
            try:
                self._install_file(entry)
            except (XwaError, OSError) as error:
                raise PackageError(f"Component {clean(component.key)}, file {clean(entry.name)}: {error}") from error
        for line in component.script:
            try:
                name, arguments = _check_line(line, component)
                if _is_home_copy(name, arguments):
                    effect = "skipped, this tool writes nothing to the user folder"
                else:
                    effect = COMMANDS[name].run(self, *arguments)
            except (XwaError, OSError) as error:
                raise ScriptError(f"{_place(component, line)}: {error}") from error
            self.log(f"  {clean(line.text)}: {effect}")

    def _progress(self, size: int) -> None:
        self.done += size
        self.reporter.progress("Installing", self.done, self.total)

    def _install_file(self, entry: FileEntry) -> None:
        name = clean(entry.path)
        if entry.mode == IF_NEWER and self.tree.is_file(entry.path):
            if entry.mtime is None or self.tree.resolve(entry.path).stat().st_mtime >= entry.mtime:
                self.log(f"  {name}: kept, the package's file is not newer")
                self._progress(entry.size)
                return
        if _key(entry.path) in self.edits:
            self.reporter.warn(f"Component {clean(self.component.key)} brings {name}, but an earlier component "
                               "has edited that file. The edited file stays.")
            self.log(f"  {name}: skipped, an earlier component has edited it")
            self._progress(entry.size)
            return
        with self.component.open(entry) as source:
            write_file(source, replaceable_path(self.tree, entry.path), entry.mtime, self._progress)

    # Edits in memory

    def _exists(self, rel: str) -> bool:
        return _key(rel) in self.edits or self.tree.is_file(rel)

    def _edit(self, rel: str) -> _Edit:
        """The pending edit of a file. The file is read when this is the first one."""
        edit = self.edits.get(_key(rel))
        if edit is None:
            original = None
            if self.tree.is_file(rel):
                original = self.tree.resolve(rel).read_bytes()
            elif self.tree.is_dir(rel):
                raise PackageError(f"'{clean(rel)}' is a folder")
            edit = _Edit(rel, original, bytearray(original or b""))
            self.edits[_key(rel)] = edit
        return edit

    def _text(self, rel: str) -> IniFile:
        """A file's content, to edit as text."""
        edit = self._edit(rel)
        if not isinstance(edit.content, IniFile):
            edit.content = IniFile(bytes(edit.content))
        return edit.content

    def _write_edit(self, edit: _Edit) -> None:
        del self.edits[_key(edit.rel)]
        content = edit.to_bytes()
        if content == edit.original:
            return
        replaceable_path(self.tree, edit.rel).write_bytes(content)
        self.log(f"  {clean(edit.rel)}: edits written")

    def _flush(self, rel: str) -> None:
        """Write the pending edits of a file, or of everything in a folder."""
        key = _key(rel)
        for known in [known for known in self.edits if known[:len(key)] == key]:
            self._write_edit(self.edits[known])

    # Folder commands

    def create_directory(self, path: str) -> str:
        if self.tree.is_dir(path):
            return "it exists"
        self.tree.make_dir(path)
        return "created"

    def rename_directory(self, source: str, target: str) -> str:
        self._flush(source)
        self._flush(target)
        if not self.tree.is_dir(source):
            return _NO_FOLDER
        self.tree.move(source, target)
        return "renamed"

    def replace_directory(self, source: str, target: str) -> str:
        self._flush(source)
        self._flush(target)
        if not self.tree.is_dir(source):
            return _NO_FOLDER
        if self.tree.is_dir(target):
            old, new = (Path(os.path.realpath(self.tree.resolve(rel))) for rel in (source, target))
            if old == new:
                return "nothing to do, both are the same folder"
            if old.is_relative_to(new) or new.is_relative_to(old):
                raise PackageError("One of the folders is inside the other")
            self.tree.remove_dir(target)
        self.tree.move(source, target)
        return "replaced"

    def copy_directory(self, source: str, target: str) -> str:
        self._flush(source)
        if not self.tree.is_dir(source):
            return _NO_FOLDER
        root = Path(os.path.realpath(self.tree.resolve(source)))
        if self.tree.is_dir(target) and root == Path(os.path.realpath(self.tree.resolve(target))):
            return "nothing to do, both are the same folder"
        # The whole list first: the target can be inside the source.
        folders, files = [], []
        for folder, _, names in os.walk(root):
            relative = Path(folder).relative_to(root).as_posix()
            folders.append(relative)
            files += [f"{relative}/{name}" for name in sorted(names)]
        for relative in folders:
            self.tree.make_dir(f"{target}/{relative}")
        for relative in files:
            self._copy(f"{source}/{relative}", f"{target}/{relative}")
        return f"copied {_count(len(files), 'file')}"

    def delete_directory(self, path: str) -> str:
        self._flush(path)
        return "deleted" if self.tree.remove_dir(path) else _NO_FOLDER

    # File commands

    def _copy(self, source: str, target: str) -> bool:
        """Copy a file with its time. False when both are the same file."""
        self._flush(source)
        self._flush(target)
        old = self.tree.resolve(source)
        if self.tree.is_file(target) and old.samefile(self.tree.resolve(target)):
            return False
        new = replaceable_path(self.tree, target)
        shutil.copyfile(old, new)
        status = old.stat()
        os.utime(new, ns=(status.st_atime_ns, status.st_mtime_ns))
        return True

    def _move(self, source: str, target: str) -> None:
        self._flush(source)
        self._flush(target)
        self.tree.move(source, target)

    def rename_file(self, source: str, target: str) -> str:
        if not self._exists(source):
            return _NO_FILE
        self._move(source, target)
        return "renamed"

    def copy_file(self, source: str, target: str) -> str:
        if not self._exists(source):
            raise PackageError(f"The file '{clean(source)}' doesn't exist")
        return "copied" if self._copy(source, target) else "nothing to do, both are the same file"

    def delete_file(self, path: str) -> str:
        self._flush(path)
        return "deleted" if self.tree.remove_file(path) else _NO_FILE

    def _files_with_extension(self, folder: str, extension: str) -> list[str]:
        """The paths of the files directly in a folder that have the extension."""
        parent = _key(folder)
        for key in [key for key in self.edits if key[:-1] == parent and extension_matches(key[-1], extension)]:
            self._write_edit(self.edits[key])
        return [_join(folder, name) for name in self.tree.files(folder) if extension_matches(name, extension)]

    def copy_files_with_extension(self, source: str, target: str, extension: str) -> str:
        files = self._files_with_extension(source, extension)
        copied = [self._copy(path, _join(target, split_path(path)[-1])) for path in files]
        return f"copied {_count(sum(copied), 'file')}"

    def move_files_with_extension(self, source: str, target: str, extension: str) -> str:
        files = self._files_with_extension(source, extension)
        for path in files:
            self._move(path, _join(target, split_path(path)[-1]))
        return f"moved {_count(len(files), 'file')}"

    def delete_files_with_extension(self, folder: str, extension: str) -> str:
        files = self._files_with_extension(folder, extension)
        for path in files:
            self.tree.remove_file(path)
            self.log(f"  {clean(path)}: deleted")
        return f"deleted {_count(len(files), 'file')}"

    def create_desktop_shortcut(self, *_: str) -> str:
        return "skipped, this tool makes no shortcuts"

    # Edits of binary and text files

    def apply_patch(self, name: str, path: str) -> str:
        if not self._exists(path):
            raise PackageError(f"The file '{clean(path)}' doesn't exist")
        patch = _patch(self.component, name)
        edit = self._edit(path)
        content = bytearray(edit.to_bytes())
        patch202.apply(patch, content)
        edit.content = content
        return f"changed {_count(len(patch.records), 'place')}"

    def append_line(self, path: str, line: str) -> str:
        self._text(path).append(line)
        return "line added"

    def insert_line(self, path: str, index: str, line: str) -> str:
        self._text(path).insert(_index(index), line)
        return "line inserted"

    def replace_line(self, path: str, index: str, line: str) -> str:
        self._text(path).replace(_index(index), line)
        return "line replaced"

    def remove_line_text(self, path: str, text: str) -> str:
        if not self._exists(path):
            return _NO_FILE
        return f"removed {_count(self._text(path).remove_text(text), 'line')}"

    def delete_line(self, path: str, index: str) -> str:
        if not self._exists(path):
            return _NO_FILE
        return "line deleted" if self._text(path).delete(_index(index)) else "nothing to do, the file is shorter"

    def set_config_line(self, path: str, key: str, value: str) -> str:
        return self.set_config_section_line(path, "", key, value)

    def set_config_section_line(self, path: str, section: str, key: str, value: str) -> str:
        self._text(_ini_name(path)).set_value(section, key, value)
        return "value set"

    def add_section_line(self, path: str, section: str, line: str) -> str:
        self._text(_ini_name(path)).add_line(section, line)
        return "line added"

    def clear_section(self, path: str, section: str) -> str:
        if not self._exists(_ini_name(path)):
            return _NO_FILE
        return "section removed" if self._text(_ini_name(path)).clear_section(section) else _NO_SECTION

    def copy_section(self, source: str, path: str, target: str) -> str:
        if not self._exists(_ini_name(path)):
            return _NO_FILE
        return "section copied" if self._text(_ini_name(path)).copy_section(source, target) else _NO_SECTION

    def remove_section_lines(self, path: str, section: str, prefix: str) -> str:
        if not self._exists(_ini_name(path)):
            return _NO_FILE
        removed = self._text(_ini_name(path)).remove_beginning_with(section, prefix)
        return f"removed {_count(removed, 'line')}"


@dataclass(frozen=True)
class Command:
    """What a script command takes, and the method of _Installation that does it.

    Kinds of arguments: path, folder (may be the game folder), ini (a path that
    may lack ".ini"), index, patch, text.
    """

    arguments: tuple[str, ...]
    run: Callable[..., str]


def _if_exist(command: Command) -> Command:
    def run(installation: _Installation, path: str, *arguments: str) -> str:
        if not installation._exists(path):
            return _NO_FILE
        return command.run(installation, path, *arguments)

    return Command(command.arguments, run)


_LINE_COMMANDS = {
    "AppendLine": Command(("path", "text"), _Installation.append_line),
    "InsertLine": Command(("path", "index", "text"), _Installation.insert_line),
    "ReplaceLine": Command(("path", "index", "text"), _Installation.replace_line),
    "RemoveLineText": Command(("path", "text"), _Installation.remove_line_text),
    "DeleteLine": Command(("path", "index"), _Installation.delete_line),
}

COMMANDS: dict[str, Command] = {
    "CreateDirectory": Command(("path",), _Installation.create_directory),
    "RenameDirectory": Command(("path", "path"), _Installation.rename_directory),
    "ReplaceDirectory": Command(("path", "path"), _Installation.replace_directory),
    "CopyDirectory": Command(("path", "path"), _Installation.copy_directory),
    "DeleteDirectory": Command(("path",), _Installation.delete_directory),
    "ApplyPatch": Command(("patch", "path"), _Installation.apply_patch),
    **_LINE_COMMANDS,
    **{f"{name}IfExist": _if_exist(command) for name, command in _LINE_COMMANDS.items()},
    "SetConfigLine": Command(("ini", "text", "text"), _Installation.set_config_line),
    "SetConfigSectionLine": Command(("ini", "text", "text", "text"), _Installation.set_config_section_line),
    "ClearSection": Command(("ini", "text"), _Installation.clear_section),
    "CopySection": Command(("text", "ini", "text"), _Installation.copy_section),
    "AddSectionLine": Command(("ini", "text", "text"), _Installation.add_section_line),
    "RemoveSectionLinesBeginningWith": Command(("ini", "text", "text"), _Installation.remove_section_lines),
    "RenameFile": Command(("path", "path"), _Installation.rename_file),
    "CopyFile": Command(("path", "path"), _Installation.copy_file),
    "DeleteFile": Command(("path",), _Installation.delete_file),
    "CopyFilesWithExtension": Command(("folder", "folder", "text"), _Installation.copy_files_with_extension),
    "MoveFilesWithExtension": Command(("folder", "folder", "text"), _Installation.move_files_with_extension),
    "DeleteFilesWithExtension": Command(("folder", "text"), _Installation.delete_files_with_extension),
    "CreateDesktopShortcut": Command(("text",) * 4, _Installation.create_desktop_shortcut),
}
