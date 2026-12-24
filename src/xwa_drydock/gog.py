"""Getting the game out of the GOG installer, with innoextract."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import BinaryIO

from . import disk
from .errors import XwaError
from .ui import Reporter, clean, human_size

INSTALL_HINT = "Most distributions have it as the package innoextract. Or use:  brew install innoextract"

_TOO_NEW = re.compile(r"setup data version|not a supported|unsupported|not supported|newer version", re.IGNORECASE)
_LAST_LINES = 8
_POLL_SECONDS = 1.0


def find_innoextract() -> str:
    """The path of innoextract."""
    program = shutil.which("innoextract")
    if program is None:
        raise XwaError(f"innoextract is needed to open the GOG installer, and it isn't installed.\n{INSTALL_HINT}")
    return program


def innoextract_version(program: str) -> str:
    """Such as "innoextract 1.9", or "" when it doesn't say."""
    try:
        result = subprocess.run([program, "--version", "--quiet"], capture_output=True, timeout=10, check=False,
                                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    lines = result.stdout.decode("utf-8", "replace").splitlines()
    return clean(lines[0]).strip()[:80] if result.returncode == 0 and lines else ""


def installer_size(installer: Path) -> int:
    """The installer and the .bin parts beside it."""
    prefix = installer.stem.lower() + "-"
    parts = [path for path in installer.parent.iterdir()
             if path.suffix.lower() == ".bin" and path.name.lower().startswith(prefix)]
    return sum(path.stat().st_size for path in [installer, *parts])


def check_space(installer: Path, folder: Path) -> None:
    """An estimate: the unpacked game takes about three times the installer."""
    needed = installer_size(installer) * 3
    free = disk.free_space(folder)
    if free < needed:
        raise XwaError(f"Not enough space in {folder}: unpacking takes about {human_size(needed)}, "
                       f"and {human_size(free)} is free.")


def last_lines(output: BinaryIO) -> list[str]:
    """The end of what a program has written."""
    size = output.seek(0, os.SEEK_END)
    output.seek(max(0, size - 4096))
    text = output.read().decode("utf-8", "replace")
    lines = [clean(line).strip() for line in re.split(r"[\r\n]+", text)]
    return [line for line in lines if line][-_LAST_LINES:]


def _unpacked_size(folder: Path) -> int:
    """Like disk.tree_size, but files may come and go meanwhile."""
    total = 0
    for parent, _, names in os.walk(folder):
        for name in names:
            with contextlib.suppress(FileNotFoundError):
                total += os.lstat(os.path.join(parent, name)).st_size
    return total


def extract(installer: Path, target: Path, reporter: Reporter) -> None:
    """Unpack the installer into the existing folder `target`."""
    if not installer.is_file():
        raise XwaError(f"{clean(installer)} isn't a file.")
    program = find_innoextract()
    # A full path can't be taken for an option.
    command = [program, "-e", "--silent", "--color=0", "--progress=0", "-d", os.path.abspath(target),
               os.path.abspath(installer)]
    with tempfile.TemporaryFile() as output:
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output)
        except OSError as error:
            raise XwaError(f"Can't run {program}: {error}") from error
        try:
            while True:
                try:
                    code = process.wait(timeout=_POLL_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    reporter.progress("Unpacking", _unpacked_size(target), None)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if code == 0:
            return
        lines = last_lines(output)
    reason = f"exit code {code}" if code > 0 else f"stopped by signal {-code}"
    message = f"innoextract couldn't unpack {clean(installer.name)} ({reason})."
    if lines:
        message += "\n" + "\n".join(f"  {line}" for line in lines)
    if any(_TOO_NEW.search(line) for line in lines):
        message += ("\nIf this is the GOG installer, it needs a newer innoextract than "
                    f"{innoextract_version(program) or 'this one'}.")
    raise XwaError(message)
