"""Free space, and copying whole folders."""

from __future__ import annotations

import fcntl
import os
import stat
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

from .errors import XwaError
from .ui import Reporter, clean

_FICLONE = 0x40049409    # ioctl: share the data blocks of another file
_CHUNK = 16 * 1024 * 1024


def free_space(path: Path) -> int:
    """Bytes a normal user can still write where path is or would be."""
    path = Path(path).absolute()
    for candidate in (path, *path.parents):
        try:
            info = os.statvfs(candidate)
        except (FileNotFoundError, NotADirectoryError):
            continue
        return info.f_bavail * info.f_frsize
    raise XwaError(f"Can't find the file system of {clean(path)}")


def tree_size(root: Path) -> int:
    """Bytes in all files below root. A link to a file counts as that file."""
    total = 0
    for entry in _walk(root):
        try:
            info = entry.stat()
        except OSError:    # a dangling link
            continue
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
    return total


def supports_reflink(folder: Path) -> bool:
    """Whether files in this folder can share their data blocks."""
    try:
        with tempfile.TemporaryFile(dir=folder) as source, tempfile.TemporaryFile(dir=folder) as target:
            source.write(b"x" * 65536)
            source.flush()
            return _clone(source.fileno(), target.fileno())
    except OSError:
        return False


def copy_tree(source: Path, target: Path, reporter: Reporter, label: str) -> None:
    """Copy a folder to a target that doesn't exist. After an error, part of it may be there."""
    source, target = Path(source), Path(target)
    if not source.is_dir():
        raise XwaError(f"Not a folder: {clean(source)}")
    if os.path.lexists(target):
        raise XwaError(f"Already exists: {clean(target)}")
    source = source.resolve()
    if target.resolve().is_relative_to(source):
        raise XwaError(f"Can't copy {clean(source)} into itself")
    try:
        _copy_tree(source, target, reporter, label)
    except OSError as error:
        name = f" {clean(error.filename)}" if error.filename else ""
        raise XwaError(f"Copying {clean(source)} failed:{name} {error.strerror or error}") from error


def _copy_tree(source: Path, target: Path, reporter: Reporter, label: str) -> None:
    folders, files = _survey(source)
    total = sum(info.st_size for _, info in files)
    done = 0

    def advance(count: int) -> None:
        nonlocal done
        done += count
        if done < total:
            reporter.progress(label, done, total)

    for path, _ in folders:
        (target / path.relative_to(source)).mkdir(mode=0o700)
    for path, info in files:
        _copy_file(path, target / path.relative_to(source), info, advance)
    # Last, and from the inside out: adding an entry changes a folder's time.
    for path, info in reversed(folders):
        copy = target / path.relative_to(source)
        copy.chmod(info.st_mode & 0o777 | 0o700)
        os.utime(copy, ns=(info.st_atime_ns, info.st_mtime_ns))
    reporter.progress(label, total, total)


def _walk(root: Path) -> Iterator[os.DirEntry]:
    """Every entry below root, a folder before its content. Doesn't follow links."""
    waiting = [os.fspath(root)]
    while waiting:
        with os.scandir(waiting.pop()) as entries:
            for entry in sorted(entries, key=lambda entry: entry.name):
                if entry.is_dir(follow_symlinks=False):
                    waiting.append(entry.path)
                yield entry


def _survey(source: Path) -> tuple[list[tuple[Path, os.stat_result]], list[tuple[Path, os.stat_result]]]:
    """The folders (source first) and files to copy. XwaError when something can't be copied."""
    folders, files, problems = [(source, source.stat())], [], []
    for entry in _walk(source):
        path = Path(entry.path)
        try:
            info = entry.stat()
        except OSError as error:
            if not entry.is_symlink():
                raise
            problems.append(f"{clean(path)}: a link that can't be followed ({error.strerror})")
            continue
        if stat.S_ISREG(info.st_mode):
            files.append((path, info))
        elif not stat.S_ISDIR(info.st_mode):
            problems.append(f"{clean(path)}: neither a file nor a folder")
        elif entry.is_symlink():
            problems.append(f"{clean(path)}: a link to a folder")
        else:
            folders.append((path, info))
    if problems:
        more = [f"and {len(problems) - 10} more"] if len(problems) > 10 else []
        raise XwaError("\n  ".join([f"Can't copy {clean(source)}:", *problems[:10], *more]))
    return folders, files


def _copy_file(source: Path, target: Path, info: os.stat_result, advance: Callable[[int], None]) -> None:
    with open(source, "rb", buffering=0) as reader, open(target, "xb", buffering=0) as writer:
        if _clone(reader.fileno(), writer.fileno()):
            advance(info.st_size)
        else:
            _copy_data(reader.fileno(), writer.fileno(), advance)
        os.fchmod(writer.fileno(), info.st_mode & 0o777 | 0o600)
        os.utime(writer.fileno(), ns=(info.st_atime_ns, info.st_mtime_ns))


def _clone(source: int, target: int) -> bool:
    """False when it isn't possible here. A real problem shows up again in the copy that follows."""
    try:
        fcntl.ioctl(target, _FICLONE, source)
    except OSError:
        return False
    return True


def _copy_data(source: int, target: int, advance: Callable[[int], None]) -> None:
    try:
        while count := os.copy_file_range(source, target, _CHUNK):
            advance(count)
    except (OSError, AttributeError):   # the Python that uv installs doesn't have this function
        pass
    # Goes on where that stopped. Usually that is the end of the file, but on
    # some file systems copy_file_range fails, or returns 0 too early. After a
    # real problem, such as a full disk, this raises it again.
    while data := os.read(source, _CHUNK):
        view = memoryview(data)
        while view:
            view = view[os.write(target, view):]
        advance(len(data))
