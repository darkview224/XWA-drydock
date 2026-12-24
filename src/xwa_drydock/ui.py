"""Messages, progress and questions. Results go to stdout, the rest to stderr."""

from __future__ import annotations

import shutil
import sys
import time

from .errors import Cancelled, XwaError


def clean(text: object) -> str:
    """Text from a mod list or package, without control characters."""
    return "".join(c if c.isprintable() else " " for c in str(text))


def human_size(size: int | None) -> str:
    """1536 -> '1.5 KiB'. None -> '?'."""
    if size is None:
        return "?"
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError


class Reporter:
    """Where long operations report. Pass quiet=True in tests."""

    def __init__(self, quiet: bool = False, assume_yes: bool = False):
        self.quiet = quiet
        self.assume_yes = assume_yes
        self.warnings: list[str] = []
        self._last = 0.0
        self._line_open = False
        self._status_open = False

    def _end_line(self) -> None:
        if self._status_open:
            print("\r\033[K", end="", file=sys.stderr)
            self._status_open = False
        if self._line_open:
            print(file=sys.stderr)
            self._line_open = False

    def info(self, message: str) -> None:
        if not self.quiet:
            self._end_line()
            print(message, file=sys.stderr, flush=True)

    def warn(self, message: str) -> None:
        self.warnings.append(message)
        if not self.quiet:
            self._end_line()
            print(f"Warning: {message}", file=sys.stderr, flush=True)

    def progress(self, label: str, done: int, total: int | None) -> None:
        """Report bytes done. Redraws one line on a terminal; sparse lines otherwise."""
        if self.quiet:
            return
        now = time.monotonic()
        finished = total is not None and done >= total
        interval = 0.2 if sys.stderr.isatty() else 15.0
        if not finished and now - self._last < interval:
            return
        self._last = now
        text = f"{label}: {human_size(done)}"
        if total:
            text += f" of {human_size(total)} ({min(done * 100 // total, 100)}%)"
        if sys.stderr.isatty():
            print(f"\r\033[K{text}", end="", file=sys.stderr, flush=True)
            self._line_open = True
            if finished:
                self._end_line()
        else:
            print(text, file=sys.stderr, flush=True)

    def status(self, text: str) -> None:
        """A line about work that goes on, which the next message replaces. Only on a terminal."""
        if self.quiet or not sys.stderr.isatty():
            return
        self._end_line()
        print(text[:shutil.get_terminal_size().columns - 1], end="", file=sys.stderr, flush=True)
        self._status_open = True

    def confirm(self, question: str) -> None:
        """Return when the answer is yes; raise Cancelled when it is no."""
        self._end_line()
        if self.assume_yes:
            return
        if not sys.stdin.isatty():
            raise XwaError("This needs a yes. Run it in a terminal, or add --yes.")
        print(f"{question} [y/N] ", end="", file=sys.stderr, flush=True)
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            raise Cancelled("Cancelled. Nothing was changed.")

    def ask(self, prompt: str) -> str:
        """One line of input. Cancelled when the input has ended. Only call this when stdin is a terminal."""
        self._end_line()
        print(prompt, end="", file=sys.stderr, flush=True)
        line = sys.stdin.readline()
        if not line:
            raise Cancelled("\nCancelled. Nothing was installed.")
        return line.strip()
