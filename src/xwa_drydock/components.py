"""Which components of a package are selected."""

from __future__ import annotations

import difflib
from collections import defaultdict
from dataclasses import dataclass

from .errors import PackageError, XwaError
from .package import Component, Group, Item, Package
from .paths import fold
from .ui import clean, human_size

_OTHER_GAMES = {
    "validatexwingdirectory": "X-Wing",
    "validatetiefighterdirectory": "TIE Fighter",
    "validatexwingvstiefighterdirectory": "X-Wing vs. TIE Fighter",
}


@dataclass
class Choice:
    item: Item
    group: Group
    selected: bool
    locked: bool
    hidden: bool
    component: Component | None     # None when the item has no key or its zip is missing or unusable
    error: str = ""                 # why the zip can't be used


def choices(package: Package) -> list[Choice]:
    """Every item of the package with its default, in the order of Package.json."""
    result = []
    for group in package.info.groups:
        selected = [index for index, item in enumerate(group.items) if item.is_selected]
        if group.is_switch:
            selected = selected[-1:]
        for index, item in enumerate(group.items):
            component, error = None, ""
            try:
                component = package.component(item.key)
            except PackageError as problem:
                error = str(problem)
            result.append(Choice(item, group, index in selected, item.is_fixed, group.hidden, component, error))
    return result


def change(choices: list[Choice], turn_on: list[str], turn_off: list[str]) -> None:
    """Turn items on and off by key. When a key is wrong, nothing changes."""
    known = {fold(choice.item.key): choice.item.key for choice in choices if choice.item.key}
    for key in [*turn_on, *turn_off]:
        if fold(key) not in known:
            near = difflib.get_close_matches(fold(key), known, n=3)
            hint = f" Did you mean {', '.join(clean(known[name]) for name in near)}?" if near else ""
            raise XwaError(f"There is no component '{clean(key)}'.{hint}")
    on, off = {fold(key) for key in turn_on}, {fold(key) for key in turn_off}
    if both := on & off:
        raise XwaError(f"Component '{clean(known[min(both)])}' can't be both on and off.")

    selected = [choice.selected and fold(choice.item.key) not in off for choice in choices]
    # Groups are told apart by identity: two of them can have the same content.
    groups: dict[int, list[int]] = defaultdict(list)
    for index, choice in enumerate(choices):
        groups[id(choice.group)].append(index)
    for members in groups.values():
        wanted = [index for index in members if fold(choices[index].item.key) in on]
        if not wanted:
            continue
        group = choices[members[0]].group
        if group.is_switch:
            keys = {fold(choices[index].item.key) for index in wanted}
            if len(keys) > 1:
                names = ", ".join(sorted(clean(known[key]) for key in keys))
                raise XwaError(f"Only one of these can be on: {names}.")
            wanted = wanted[-1:]
            for index in members:
                selected[index] = False
        for index in wanted:
            selected[index] = True

    for choice, new in zip(choices, selected):
        if choice.locked and new != choice.selected:
            state = "off" if choice.selected else "on"
            raise XwaError(f"Component '{clean(choice.item.key)}' is fixed: it can't be turned {state}.")
    for choice, new in zip(choices, selected):
        choice.selected = new


def selected_components(choices: list[Choice]) -> list[Component]:
    """The components to install, each once, in order."""
    found = {id(choice.component): choice.component for choice in choices if choice.selected and choice.component}
    return list(found.values())


def review(package: Package, choices: list[Choice]) -> list[str]:
    """Warnings about the package's defaults and the current selection."""
    warnings = []
    for flag in package.info.flags:
        if game := _OTHER_GAMES.get(fold(flag)):
            warnings.append(f"This package also asks for the folder of {game}, which this tool doesn't handle.")

    switches: dict[str, list[str]] = defaultdict(list)
    for group in package.info.groups:
        members = [choice for choice in choices if choice.group is group]
        defaults = [clean(item.key or item.name) for item in group.items if item.is_selected]
        active = [clean(choice.item.key or choice.item.name) for choice in members if choice.selected]
        name = f"Group '{clean(group.name)}'"
        if group.is_switch:
            if len(defaults) > 1:
                warnings.append(f"{name} allows one choice but has several defaults ({', '.join(defaults)}). "
                                f"Selected: {', '.join(active) or 'none'}.")
            if members and not defaults and not active:
                warnings.append(f"{name} needs a choice but has no default. Nothing in it is selected.")
            if group.visibility_key and not group.hidden and defaults:
                switches[fold(group.visibility_key)].append(clean(group.name))
    for names in switches.values():
        if len(names) > 1:
            warnings.append(f"The groups {', '.join(names)} share a VisibilityKey and each has a default. "
                            "Another installer may treat them as one choice.")

    missing = [clean(choice.item.key) for choice in choices
               if choice.selected and choice.item.key and choice.component is None and not choice.error]
    if missing:
        more = f" and {len(missing) - 3} more" if len(missing) > 3 else ""
        warnings.append(f"The package has no zip for {len(missing)} of the selected components: "
                        f"{', '.join(missing[:3])}{more}. They are left out.")

    size = sum(component.zip_size for component in selected_components(choices))
    if size * 10 < package.component_bytes:
        warnings.append(f"Only {human_size(size)} of the {human_size(package.component_bytes)} in this package "
                        "is selected.")
    return warnings
