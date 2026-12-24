"""Finds a mod by name and works out what must be installed before it."""

from __future__ import annotations

import difflib
import re
from datetime import datetime

from .errors import XwaError
from .models import Catalogue, Mod, ModVersion
from .ui import clean

_DATE = re.compile(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?")


def parse_date(text: str) -> datetime | None:
    """The date of a version ("2025-12-22 16:10 UTC"), or None when it can't be read."""
    match = _DATE.match(text)
    if not match:
        return None
    try:
        return datetime(*(int(part or 0) for part in match.groups()))
    except ValueError:
        return None


def _newest(versions: list[ModVersion]) -> ModVersion:
    """Versions without a date count as the oldest. Of equals, the one listed last wins."""
    ranked = [(parse_date(version.date) or datetime.min, index) for index, version in enumerate(versions)]
    return versions[max(ranked)[1]]


def newest(mod: Mod) -> ModVersion:
    return _newest(list(mod.versions))


def _older(mod: Mod, target: ModVersion) -> list[ModVersion]:
    """The versions before target: by date, or by list order when that doesn't decide."""
    position = mod.versions.index(target)
    date = parse_date(target.date)
    if date is None:
        return list(mod.versions[:position])
    return [version for index, version in enumerate(mod.versions)
            if ((parse_date(version.date) or datetime.min), index) < (date, position)]


def _mod(catalogue: Catalogue, mod_id: str) -> Mod | None:
    return next((mod for mod in catalogue.mods if mod.mod_id.casefold() == mod_id.casefold()), None)


def _version(mod: Mod, version: str) -> ModVersion | None:
    return next((entry for entry in mod.versions if entry.version.casefold() == version.casefold()), None)


def _versions_text(mod: Mod) -> str:
    return ", ".join(clean(version.version) for version in mod.versions)


def _near_matches(catalogue: Catalogue, text: str) -> list[str]:
    """ModIds whose id or name looks like text."""
    names: dict[str, str] = {}
    for mod in catalogue.mods:
        for name in (mod.mod_id, mod.short_name, mod.name):
            if name:
                names.setdefault(name.casefold(), mod.mod_id)
    wanted = text.casefold()
    near = difflib.get_close_matches(wanted, names, n=5, cutoff=0.6)
    if len(wanted) > 1:
        near += [name for name in names if wanted in name]
    return list(dict.fromkeys(names[name] for name in near))[:5]


def find(catalogue: Catalogue, text: str) -> ModVersion:
    """The version meant by "ModId" (the newest) or "ModId@Version", ignoring case."""
    text = text.strip()
    mod = _mod(catalogue, text)
    if mod:
        return newest(mod)
    mod_id, at, version = (part.strip() for part in text.rpartition("@"))
    if not at:
        mod_id = text
    mod = _mod(catalogue, mod_id)
    if mod is None:
        near = _near_matches(catalogue, mod_id)
        hint = f" Did you mean {' or '.join(clean(name) for name in near)}?" if near else ""
        raise XwaError(f'There is no mod "{clean(mod_id)}" in the mod list.{hint}')
    found = _version(mod, version)
    if found is None:
        raise XwaError(f'{clean(mod.mod_id)} has no version "{clean(version)}". It has: {_versions_text(mod)}.')
    return found


def _prerequisite(catalogue: Catalogue, version: ModVersion) -> ModVersion:
    needs = f"{version.label} needs {version.prerequisite_id} {version.prerequisite_version or '(any version)'}"
    mod = _mod(catalogue, version.prerequisite_id)
    if mod is None:
        raise XwaError(clean(f"{needs}, but {version.prerequisite_id} is not in the mod list."))
    if version.prerequisite_version:
        found = _version(mod, version.prerequisite_version)
        if found is None:
            raise XwaError(clean(f"{needs}, but the mod list only has: {_versions_text(mod)}."))
        return found
    if mod.mod_id.casefold() != version.mod_id.casefold():
        return newest(mod)
    older = _older(mod, version)
    if not older:
        raise XwaError(clean(f"{needs}, but the mod list has no version older than {version.version}."))
    return _newest(older)


def chain(catalogue: Catalogue, target: ModVersion) -> list[ModVersion]:
    """Everything that must be installed, first to last, target included."""
    steps = [target]
    while steps[-1].prerequisite_id:
        needed = _prerequisite(catalogue, steps[-1])
        if needed in steps:
            circle = " needs ".join(step.label for step in [*steps[steps.index(needed):], needed])
            raise XwaError(clean(f"The mod list has prerequisites that go in a circle: {circle}."))
        steps.append(needed)
    return steps[::-1]
