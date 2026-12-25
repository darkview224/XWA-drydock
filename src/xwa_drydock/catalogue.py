"""Reads mod lists, follows their ModPacks and keeps cached copies.

A mod list comes from the internet and is not trusted: any value can be
missing, of the wrong type or made to do harm.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections import Counter, deque
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import quote, urldefrag, urljoin, urlsplit

from . import net
from .errors import UnsafePathError, XwaError
from .models import Catalogue, Mod, ModVersion, Source
from .paths import safe_name
from .ui import Reporter, clean

MAX_LEVELS = 5
MAX_LISTS = 50
RESERVED_IDS = {"vanilla", "downloads", "openxwa", "pilots"}   # other folders in <root>; a mod's folder is named by its ModId

_SHA256 = re.compile(r"[0-9a-fA-F]{64}")

Parsed = tuple[list[Mod], list[str], list[str]]


# Reading one document

def _fields(entry: object) -> dict[str, object]:
    """The entry with lower-case keys."""
    if not isinstance(entry, dict):
        raise XwaError("it is not a JSON object")
    return {key.lower(): value for key, value in entry.items()}


def _text(fields: dict[str, object], key: str) -> str:
    """A text that matters: "" when absent or null, XwaError when it isn't text."""
    value = fields.get(key.lower())
    if value is None:
        return ""
    if not isinstance(value, str):
        raise XwaError(f"{key} is not text")
    # JSON can hold half of a surrogate pair, which can't be written anywhere.
    return value.encode("utf-8", "replace").decode("utf-8").strip()


def _note(fields: dict[str, object], key: str) -> str:
    """A text that is only shown: "" when it isn't usable."""
    try:
        return _text(fields, key)
    except XwaError:
        return ""


def _required(fields: dict[str, object], key: str) -> str:
    value = _text(fields, key)
    if not value:
        raise XwaError(f"{key} is missing")
    return value


def _name(fields: dict[str, object], key: str) -> str:
    """A required text that can be used as a file or folder name as it is."""
    value = _required(fields, key)
    try:
        safe = safe_name(value) == value
    except UnsafePathError:
        safe = False
    if not safe:
        raise XwaError(f'{key} "{value}" is not a safe file name')
    return value


def _list(fields: dict[str, object], key: str, problems: list[str]) -> list:
    value = fields.get(key.lower())
    if value is None:
        return []
    if not isinstance(value, list):
        problems.append(f"{key} is not a list")
        return []
    return value


def _is_web_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        parts.port   # raises ValueError for a bad one
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname) and url.isprintable()


def _parse_source(entry: object) -> Source:
    fields = _fields(entry)
    url = _required(fields, "Url")
    if not _is_web_url(url):
        raise XwaError(f'"{url}" is not an http or https address')
    return Source(_note(fields, "SourceName"), url, _text(fields, "Platform"))


def _parse_hash(fields: dict[str, object], problems: list[str]) -> str:
    key = "InstallerFileSHA256"
    try:
        value = _text(fields, key)
    except XwaError:
        value = "(not text)"
    if not value or _SHA256.fullmatch(value):
        return value.lower()
    # Kept as it is: "" would mean that there is nothing to verify.
    problems.append(f'{key} "{value}" is not a SHA-256 hash, so a download can\'t pass the check')
    return value


def _parse_version(entry: object, mod_id: str, problems: list[str]) -> ModVersion:
    fields = _fields(entry)
    version = _required(fields, "Version")
    file_name = _name(fields, "InstallerFileName")
    prerequisite_id = _text(fields, "PrerequisiteModId")
    prerequisite_version = _text(fields, "PrerequisiteVersion")
    found: list[str] = []
    sha256 = _parse_hash(fields, found)
    sources = []
    for number, source in enumerate(_list(fields, "Sources", found), 1):
        try:
            sources.append(_parse_source(source))
        except XwaError as error:
            found.append(f"source {number} left out: {error}")
    problems += [f"version {version}: {problem}" for problem in found]
    return ModVersion(
        mod_id=mod_id, version=version, file_name=file_name, sha256=sha256,
        date=_note(fields, "Date"), changelog=_note(fields, "ChangeLog"), sources=tuple(sources),
        is_base=fields.get("isbaseversion") is True, is_plain_zip=fields.get("isplainzip") is True,
        prerequisite_id=prerequisite_id, prerequisite_version=prerequisite_version,
    )


def _parse_mod(entry: object, problems: list[str]) -> Mod:
    fields = _fields(entry)
    mod_id = _name(fields, "ModId")
    if mod_id.casefold() in RESERVED_IDS:
        raise XwaError(f'ModId "{mod_id}" is the name of a folder with another purpose')
    found: list[str] = []
    versions = []
    for number, version in enumerate(_list(fields, "Versions", found), 1):
        try:
            versions.append(_parse_version(version, mod_id, found))
        except XwaError as error:
            found.append(f"version number {number} left out: {error}")
    url = _note(fields, "Url").strip()
    if url and (not _is_web_url(url) or " " in url):
        found.append(f'the website "{url}" is not an http or https address')
        url = ""
    problems += [f"{mod_id}: {problem}" for problem in found]
    if not versions:
        raise XwaError(f"{mod_id} has no usable version")
    return Mod(
        mod_id=mod_id, name=_note(fields, "Name") or mod_id, base_key=_note(fields, "BaseKey"),
        short_name=_note(fields, "ShortName"), company=_note(fields, "Company"), url=url,
        versions=tuple(versions),
    )


def _parse_pack(entry: object, url: str) -> str:
    """The absolute URL of a ModPacks entry."""
    pack = _required({"url": entry}, "Url")
    try:
        pack = urldefrag(urljoin(url, pack)).url
    except ValueError:
        pass   # the check below refuses it
    if not _is_web_url(pack):
        raise XwaError(f'"{pack}" is not an http or https address')
    return pack


def parse_document(data: bytes, url: str) -> Parsed:
    """The mods, the absolute ModPacks URLs and the problems of one mod list."""
    try:
        fields = _fields(json.loads(data.decode("utf-8-sig")))
    except (ValueError, RecursionError) as error:
        raise XwaError(clean(f"{url} is not valid JSON: {error}")) from error
    except XwaError as error:
        raise XwaError(clean(f"{url} is not a mod list: {error}")) from error
    if not fields.keys() & {"mods", "modpacks"}:
        raise XwaError(clean(f"{url} is not a mod list: it has no Mods and no ModPacks"))
    mods, packs, problems = [], [], []
    for number, entry in enumerate(_list(fields, "Mods", problems), 1):
        try:
            mods.append(_parse_mod(entry, problems))
        except XwaError as error:
            problems.append(f"mod number {number} left out: {error}")
    for number, entry in enumerate(_list(fields, "ModPacks", problems), 1):
        try:
            packs.append(_parse_pack(entry, url))
        except XwaError as error:
            problems.append(f"mod pack number {number} left out: {error}")
    return mods, packs, [clean(f"{url}: {problem}") for problem in problems]


# The cache

@dataclass
class _Cached:
    parsed: Parsed
    etag: str
    modified: str


def _cache_files(cache_dir: Path, url: str) -> tuple[Path, Path]:
    """Where the list is kept, and what the server said about it."""
    key = hashlib.sha256(url.encode("utf-8", "surrogatepass")).hexdigest()
    return cache_dir / f"list-{key}.json", cache_dir / f"list-{key}.meta.json"


def _read_cache(cache_dir: Path, url: str) -> _Cached | None:
    body_path, meta_path = _cache_files(cache_dir, url)
    try:
        body = body_path.read_bytes()
    except OSError:
        return None
    try:
        meta = _fields(json.loads(meta_path.read_bytes()))
    except (OSError, ValueError, RecursionError, XwaError):
        meta = {}
    try:
        parsed = parse_document(body, _note(meta, "url") or url)
    except XwaError:
        return None
    return _Cached(parsed, _note(meta, "etag"), _note(meta, "modified"))


def _write_atomic(path: Path, data: bytes) -> None:
    handle, name = tempfile.mkstemp(prefix=".list-", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.replace(name, path)
    except BaseException:
        os.unlink(name)
        raise


def _write_cache(cache_dir: Path, url: str, response: net.Response, reporter: Reporter) -> None:
    body_path, meta_path = _cache_files(cache_dir, url)
    meta = {"url": response.url, "etag": response.etag, "modified": response.modified}
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        # Without its sidecar a list is only fetched again. An old sidecar with
        # a new list could hide a change, so it goes first.
        meta_path.unlink(missing_ok=True)
        _write_atomic(body_path, response.body)
        _write_atomic(meta_path, json.dumps(meta).encode())
    except OSError as error:
        reporter.warn(clean(f"Can't keep a copy of the mod list: {error}"))


# Reading all lists

def _fetch(url: str, cached: _Cached | None, cache_dir: Path, reporter: Reporter) -> Parsed:
    response = net.fetch(url, etag=cached.etag if cached else "", modified=cached.modified if cached else "")
    if response is None:
        if cached is None:
            raise XwaError(clean(f"{url}: the server sent no content"))
        return cached.parsed
    parsed = parse_document(response.body, response.url or url)
    _write_cache(cache_dir, url, response, reporter)
    return parsed


def _merge(mods: dict[str, Mod], mod: Mod) -> None:
    """Add a mod, or the versions that aren't there yet to the mod with the same id."""
    key = mod.mod_id.casefold()
    first = mods.get(key) or replace(mod, versions=())
    versions = {version.version.casefold(): version for version in first.versions}
    for version in mod.versions:
        versions.setdefault(version.version.casefold(), replace(version, mod_id=first.mod_id))
    mods[key] = replace(first, versions=tuple(versions.values()))


def load_catalogue(url: str, cache_dir: Path, *, offline: bool = False, reporter: Reporter) -> Catalogue:
    """Read the list at url and all lists it refers to, nearest first."""
    catalogue = Catalogue()
    mods: dict[str, Mod] = {}
    waiting = deque([(url, 1)])
    seen = {url}
    while waiting:
        current, level = waiting.popleft()
        cached = _read_cache(cache_dir, current)
        try:
            if offline:
                if cached is None:
                    raise XwaError(clean(f"There is no saved copy of {current}, which is needed to work offline."))
                parsed = cached.parsed
                catalogue.from_cache = True
            else:
                parsed = _fetch(current, cached, cache_dir, reporter)
        except XwaError as error:
            if cached:
                catalogue.problems.append(clean(f"Using the saved copy of {current}: {error}"))
                catalogue.from_cache = True
                parsed = cached.parsed
            elif current == url:
                raise
            else:
                catalogue.problems.append(clean(f"Mod pack left out: {error}"))
                continue
        found, packs, problems = parsed
        catalogue.problems += problems
        for mod in found:
            _merge(mods, mod)
        for pack in packs:
            if pack in seen:
                continue
            if level == MAX_LEVELS or len(seen) == MAX_LISTS:
                catalogue.problems.append(clean(f"Mod pack left out, too many lists: {pack}"))
                continue
            seen.add(pack)
            waiting.append((pack, level + 1))
    catalogue.mods = _mark_shared_names(list(mods.values()))
    return catalogue


def _mark_shared_names(mods: list[Mod]) -> list[Mod]:
    """Say which versions can't be told apart by their file name."""
    counts = Counter(version.file_name.casefold() for mod in mods for version in mod.versions)
    return [replace(mod, versions=tuple(
        replace(version, shares_file_name=counts[version.file_name.casefold()] > 1) for version in mod.versions))
        for mod in mods]


# Downloads

def download_url(version: ModVersion) -> str:
    """Where to get the package: a source for Linux, else one for any platform."""
    sources = [source for source in version.sources if source.platform.lower() == "linux"]
    sources += [source for source in version.sources if not source.platform]
    if not sources:
        raise XwaError(clean(f"The mod list has no download for {version.label} that works on Linux."))
    url = sources[0].url
    if url.endswith(("/", "\\")):
        url = url[:-1] + "/" + quote(version.file_name, safe="")
    # Spaces and other characters that can't be in a request; what is quoted already stays.
    return quote(url, safe="%/:?#[]@!$&'()*+,;=~")
