"""The mod list, as data. Nothing here knows about a particular mod."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Kind(Enum):
    """How a package is applied. It comes from the package's file name."""

    FULL = "full"
    UPDATE = "update"
    ADDON = "add-on"
    PATCH = "patch"


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    platform: str = ""


@dataclass(frozen=True)
class ModVersion:
    mod_id: str
    version: str
    file_name: str
    sha256: str = ""          # lower case, "" when the mod list has none
    date: str = ""            # as in the mod list
    changelog: str = ""
    sources: tuple[Source, ...] = ()
    is_base: bool = False
    is_plain_zip: bool = False
    prerequisite_id: str = ""
    prerequisite_version: str = ""   # "" = any version
    shares_file_name: bool = False   # another version in the mod list has the same file name

    @property
    def kind(self) -> Kind:
        name = self.file_name.lower()
        if "_full_" in name:
            return Kind.FULL
        if "_upd" in name:
            return Kind.UPDATE
        if "_addon" in name:
            return Kind.ADDON
        return Kind.PATCH

    @property
    def label(self) -> str:
        return f"{self.mod_id} {self.version}"


@dataclass(frozen=True)
class Mod:
    mod_id: str
    name: str
    base_key: str = ""
    short_name: str = ""
    company: str = ""
    url: str = ""
    versions: tuple[ModVersion, ...] = ()


@dataclass
class Catalogue:
    mods: list[Mod] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)   # lists or entries that couldn't be read
    from_cache: bool = False
