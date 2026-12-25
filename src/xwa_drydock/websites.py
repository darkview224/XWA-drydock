"""The websites of the teams behind the mods: names them clearly, and opens them in the browser."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass

from .errors import Cancelled
from .models import Catalogue, ModVersion
from .ui import Reporter, clean

MOST_TABS = 3       # a mod list can't open more than this at once
_WIDTH = 72
_visited: set[str] = set()      # addresses that this run has opened or shown on request


@dataclass(frozen=True)
class Site:
    name: str           # what they made
    team: str
    url: str


OPENXWA = Site("OpenXWA", "", "https://github.com/elyosh/OpenXWA")


def of_versions(catalogue: Catalogue, versions: Iterable[ModVersion]) -> list[Site]:
    """One website for each team, that of the last version first. `versions` is in the order of installing."""
    mods = {mod.mod_id: mod for mod in catalogue.mods}
    found: dict[str, Site] = {}
    for version in versions:
        mod = mods[version.mod_id]
        if mod.url:
            found.setdefault((mod.company or mod.url).casefold(), Site(mod.name, mod.company, mod.url))
    return list(found.values())[::-1]


def announce(sites: list[Site], reporter: Reporter) -> None:
    """A notice that is hard to miss."""
    if not sites:
        return
    lines = ["=" * _WIDTH, "  THIS IS THE WORK OF OTHERS. PLEASE VISIT THEM:"]
    for site in sites:
        lines += ["", f"  {clean(site.name)}"]
        if site.team and site.team != site.name:
            lines.append(f"  by {clean(site.team)}")
        lines.append(f"  >>>  {clean(site.url)}")
    lines += ["", "  News, guides, help and credits are there.", "=" * _WIDTH]
    text = "\n".join(lines)
    reporter.info(f"\n\033[1m{text}\033[0m\n" if sys.stderr.isatty() else f"\n{text}\n")


def remind(sites: list[Site], reporter: Reporter) -> None:
    """The websites again, in short, when the work is done."""
    if sites:
        reporter.info("\nEnjoying it? Thank the people who made it:")
        for site in sites:
            reporter.info(f"  {clean(site.name)}: {clean(site.url)}")


def can_open() -> bool:
    """Whether somebody sits at this desktop. Over SSH the browser would open elsewhere, or not at all."""
    return (sys.stdin.isatty() and not os.environ.get("SSH_CONNECTION")
            and any(os.environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY")))


def visit(sites: list[Site], reporter: Reporter) -> None:
    """Open the websites in the default browser, or show where they are."""
    _visited.update(site.url for site in sites)
    if can_open() and all([_launch(site.url) for site in sites[:MOST_TABS]]):
        reporter.info(f"Opening {'the website' if len(sites) == 1 else 'the websites'} in your browser.")
        return
    reporter.info("No browser can be opened from here. Please visit:")
    for site in sites:
        reporter.info(f"  {clean(site.url)}")


def confirm_download(sites: list[Site], question: str, reporter: Reporter) -> None:
    """Ask before a download. Who hasn't been to the websites goes there first, or cancels."""
    waiting = [site for site in sites if site.url not in _visited]
    if reporter.assume_yes or not waiting or not sys.stdin.isatty():
        reporter.confirm(question)
        return
    many = "s" if len(waiting) > 1 else ""
    reporter.info(question)
    reporter.info(f"   1  Open the website{many}, and download" if can_open() else
                  f"   1  Show the address{'es' if many else ''} to visit, and download")
    reporter.info("   0  Cancel")
    while (answer := reporter.ask("Choose: ")) != "1":
        if answer == "0":
            raise Cancelled("Cancelled. Nothing was downloaded.")
        reporter.info(f'"{clean(answer)}" isn\'t one of the choices.')
    visit(waiting, reporter)


def _launch(url: str) -> bool:
    """Start the browser on its own, so that it outlives this tool and doesn't get its Ctrl+C."""
    program = shutil.which("xdg-open")
    if program is None:
        return False
    try:
        subprocess.Popen([program, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return False
    return True
