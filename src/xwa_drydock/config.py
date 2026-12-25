"""Settings, in one small JSON file."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from .errors import XwaError

DEFAULT_ROOT = "~/Games/xwing-alliance"
DEFAULT_LIST_URL = "https://xwaupgrade.com/version/mod-versions.json"
LIST_URL_VARIABLE = "XWA_DRYDOCK_LIST_URL"


def _xdg_dir(variable: str, fallback: str) -> Path:
    value = os.environ.get(variable, "")
    # The XDG specification says to ignore relative paths.
    base = Path(value) if os.path.isabs(value) else Path(fallback).expanduser()
    return base / "xwa-drydock"


def config_file() -> Path:
    return _xdg_dir("XDG_CONFIG_HOME", "~/.config") / "config.json"


def cache_dir() -> Path:
    return _xdg_dir("XDG_CACHE_HOME", "~/.cache")


@dataclass
class Config:
    """The settings. `vanilla` is None until "extract" or "use" has set it."""

    root: Path = field(default_factory=lambda: Path(DEFAULT_ROOT).expanduser())
    vanilla: Path | None = None
    catalogue_url: str = DEFAULT_LIST_URL
    path: Path = field(default_factory=config_file)
    last_played: str | None = None      # the version of a build of OpenXWA

    @property
    def vanilla_folder(self) -> Path:
        """The untouched game: the one that was set, else the one in the root."""
        return self.vanilla or self.root / "vanilla"


def _read(path: Path) -> dict:
    try:
        values = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise XwaError(f"Can't read the settings in {path}: {error}") from error
    if not isinstance(values, dict):
        raise XwaError(f"Can't read the settings in {path}: not a JSON object")
    for key in ("root", "vanilla", "catalogue_url", "last_played"):
        if values.get(key) is not None and not isinstance(values[key], str):
            raise XwaError(f'Wrong setting in {path}: "{key}" must be a text')
    return values


def _folder(text: str, key: str, path: Path) -> Path:
    folder = Path(text).expanduser()
    if not folder.is_absolute():
        raise XwaError(f'Wrong setting in {path}: "{key}" must be a full path')
    return folder


def load(path: Path | None = None) -> Config:
    """The settings as they are in the file. Without a file, the defaults."""
    config = Config(path=path or config_file())
    values = _read(config.path)
    if values.get("root"):
        config.root = _folder(values["root"], "root", config.path)
    if values.get("vanilla"):
        config.vanilla = _folder(values["vanilla"], "vanilla", config.path)
    if values.get("catalogue_url"):
        config.catalogue_url = values["catalogue_url"]
    config.last_played = values.get("last_played")
    return config


def with_overrides(config: Config, *, root: str | None = None, list_url: str | None = None) -> Config:
    """The settings for this run: options win over the environment, that over the file."""
    return replace(
        config,
        root=Path(os.path.abspath(Path(root).expanduser())) if root else config.root,
        catalogue_url=list_url or os.environ.get(LIST_URL_VARIABLE) or config.catalogue_url,
    )


def save(config: Config) -> None:
    """Write the settings. Defaults are left out, and unknown keys are kept."""
    values = _read(config.path)
    defaults = Config()
    for key, value, default in (
        ("root", config.root, defaults.root),
        ("vanilla", config.vanilla, None),
        ("catalogue_url", config.catalogue_url, DEFAULT_LIST_URL),
        ("last_played", config.last_played, None),
    ):
        values.pop(key, None)
        if value != default:
            values[key] = str(value)
    config.path.parent.mkdir(parents=True, exist_ok=True)
    temporary = config.path.with_name(config.path.name + ".new")
    temporary.write_text(json.dumps(values, indent=2) + "\n", "utf-8")
    os.replace(temporary, config.path)


def remember_root(path: Path, folder: Path) -> None:
    """Save the folder for everything. The untouched game stays where it is."""
    config = load(path)
    if config.vanilla is None and config.vanilla_folder.is_dir():
        config.vanilla = config.vanilla_folder
    config.root = folder
    save(config)


def remember_vanilla(path: Path, folder: Path | None) -> None:
    """Save the folder of the untouched game, and nothing else of this run's settings. None forgets it."""
    config = load(path)
    config.vanilla = folder
    save(config)


def remember_played(path: Path, version: str) -> None:
    """Save which build of OpenXWA was started, to be the first choice from now on."""
    config = load(path)
    if config.last_played != version:
        config.last_played = version
        save(config)
