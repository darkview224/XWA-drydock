import json
from types import SimpleNamespace

import pytest

from xwa_drydock import catalogue as module
from xwa_drydock.catalogue import download_url, load_catalogue, parse_document
from xwa_drydock.errors import DownloadError, XwaError
from xwa_drydock.models import ModVersion, Source
from xwa_drydock.ui import Reporter

URL = "https://mods.example/lists/main.json"
HASH = "AB" * 32
SOURCE = {"SourceName": "Mirror", "Url": "https://files.example/nova/"}
JUNK = [None, 7, 1.5, True, "text", [], {}, [None], [7], ["x"], [[]], [{}], {"a": 1}]


def version(number="1.0", **changes):
    return {"Version": number, "InstallerFileName": f"nova_full_{number}.exe", "InstallerFileSHA256": HASH,
            "Date": "2030-12-22 16:10 UTC", "ChangeLog": "New", "Sources": [SOURCE], "IsBaseVersion": True,
            "PrerequisiteModId": "", "PrerequisiteVersion": "", **changes}


def mod(mod_id="NOVA", *versions, **changes):
    return {"ModId": mod_id, "BaseKey": "K", "Name": "Nova", "ShortName": "Nv", "Company": "Team",
            "Url": "https://nova.example", "Versions": list(versions) or [version()], **changes}


def document(*mods, packs=()):
    return json.dumps({"Mods": mods, "ModPacks": packs}).encode()


def parse_version(**changes):
    mods, _, problems = parse_document(document(mod("NOVA", version(**changes))), URL)
    return (mods[0].versions[0] if mods else None), problems


# parse_document

def test_all_fields():
    entry = version(PrerequisiteModId="BASE", PrerequisiteVersion="0.9", IsPlainZip=True,
                    Sources=[{**SOURCE, "Platform": "Linux"}])
    mods, packs, problems = parse_document(document(mod("NOVA", entry), packs=["../more.json"]), URL)
    assert problems == []
    assert packs == ["https://mods.example/more.json"]
    assert (mods[0].mod_id, mods[0].name, mods[0].base_key, mods[0].short_name, mods[0].company, mods[0].url) == (
        "NOVA", "Nova", "K", "Nv", "Team", "https://nova.example")
    assert mods[0].versions == (ModVersion(
        "NOVA", "1.0", "nova_full_1.0.exe", HASH.lower(), "2030-12-22 16:10 UTC", "New",
        (Source("Mirror", "https://files.example/nova/", "Linux"),), True, True, "BASE", "0.9"),)


def test_keys_ignore_case_and_bom_is_allowed():
    def lower(value):
        if isinstance(value, dict):
            return {key.lower(): lower(item) for key, item in value.items()}
        return [lower(item) for item in value] if isinstance(value, list) else value

    data = document(mod(), packs=["https://x.example/a"])
    lowered = json.dumps(lower(json.loads(data))).encode("utf-8-sig")
    assert parse_document(lowered, URL) == parse_document(data, URL)


def test_optional_fields_can_be_absent():
    entry = {"ModId": "NOVA", "Versions": [{"Version": "1", "InstallerFileName": "a.exe"}]}
    mods, packs, problems = parse_document(json.dumps({"mods": [entry]}).encode(), URL)
    assert problems == packs == []
    assert mods[0].name == "NOVA"
    assert mods[0].versions == (ModVersion("NOVA", "1", "a.exe"),)


@pytest.mark.parametrize("data", [
    b"", b"<html>", b"\xff\xfe\x00", b"[]", b"null", b'"x"', b"{}", b'{"error": "gone"}', b"[" * 200_000,
    b'{"Mods": ' + b"1" * 5000 + b"}",
])
def test_not_a_mod_list(data):
    with pytest.raises(XwaError, match="main.json"):
        parse_document(data, URL)


@pytest.mark.parametrize("junk", JUNK)
def test_wrong_types_never_crash(junk):
    good = mod("GOOD")
    documents = [{"Mods": junk}, {"ModPacks": junk}, {"Mods": [junk, good]}, {"Mods": [good], "ModPacks": [junk]}]
    documents += [{"Mods": [{**mod(), key: junk}, good]} for key in mod()]
    documents += [{"Mods": [mod("NOVA", {**version(), key: junk}), good]} for key in version()]
    documents += [{"Mods": [mod("NOVA", junk), good]}, {"Mods": [mod("NOVA", version(Sources=[junk])), good]}]
    documents += [{"Mods": [mod("NOVA", version(Sources=[{**SOURCE, key: junk}])), good]}
                  for key in ("SourceName", "Url", "Platform")]
    for entry in documents:
        mods, _, _ = parse_document(json.dumps(entry).encode(), URL)
        if isinstance(entry.get("Mods"), list) and good in entry["Mods"]:
            assert mods[-1].mod_id == "GOOD"


@pytest.mark.parametrize("name", ["../evil", "a/b", "a\\b", "..", ".hidden", "C:x", "a\x00b", "", None, 5])
def test_unsafe_names_are_left_out(name):
    mods, _, problems = parse_document(document(mod(name), mod("GOOD")), URL)
    assert [entry.mod_id for entry in mods] == ["GOOD"]
    assert len(problems) == 1 and "ModId" in problems[0] and URL in problems[0]

    entries = [version("1", InstallerFileName=name), version("2")]
    mods, _, problems = parse_document(document(mod("NOVA", *entries)), URL)
    assert [entry.version for entry in mods[0].versions] == ["2"]
    assert len(problems) == 1 and "NOVA: version number 1" in problems[0] and "InstallerFileName" in problems[0]


@pytest.mark.parametrize("mod_id", ["vanilla", "Downloads"])
def test_ids_of_other_folders_are_left_out(mod_id):
    mods, _, problems = parse_document(document(mod(mod_id)), URL)
    assert mods == [] and "another purpose" in problems[0]


def test_mod_without_versions_is_left_out():
    mods, _, problems = parse_document(document(mod(Versions=None)), URL)
    assert mods == [] and "NOVA has no usable version" in problems[0]


@pytest.mark.parametrize("key", ["PrerequisiteModId", "PrerequisiteVersion"])
def test_unreadable_prerequisite_is_not_ignored(key):
    found, problems = parse_version(**{key: 9})
    assert found is None and f"{key} is not text" in problems[0]


@pytest.mark.parametrize("value, kept, problem", [
    (HASH, HASH.lower(), False), ("", "", False), (None, "", False), (f" {HASH}\n", HASH.lower(), False),
    ("ABC", "ABC", True), (HASH + "0", HASH + "0", True), ("g" * 64, "g" * 64, True), (0, "(not text)", True),
])
def test_hash(value, kept, problem):
    found, problems = parse_version(InstallerFileSHA256=value)
    assert found.sha256 == kept
    assert bool(problems) == problem


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://x.example/a", "javascript:x", "/a", "https://", "https://[bad", "https://x:port/",
    "https://x.example/a\nb",
])
def test_bad_urls(url):
    found, problems = parse_version(Sources=[{"Url": url}, SOURCE])
    assert [source.name for source in found.sources] == ["Mirror"]
    assert len(problems) == 1 and "source 1" in problems[0]


def test_bad_packs():
    _, packs, problems = parse_document(document(packs=["file:///a", 5, "", "https://[bad", "ok.json#x"]), URL)
    assert packs == ["https://mods.example/lists/ok.json"]
    assert len(problems) == 4


def test_problems_have_no_control_characters_or_half_surrogates():
    _, _, problems = parse_document(document(mod("\x1b[31m/\ud800")), URL)
    assert problems[0].isprintable()


# load_catalogue

class Web:
    """Stands in for net.fetch. Pages are bytes, or an exception."""

    def __init__(self):
        self.pages = {}
        self.calls = []

    def fetch(self, url, *, etag="", modified="", **_):
        self.calls.append((url, etag, modified))
        page = self.pages.get(url, DownloadError(f"{url}: 404"))
        if isinstance(page, Exception):
            raise page
        tag = f'"{hash(page)}"'
        if etag == tag:
            return None
        return SimpleNamespace(body=page, etag=tag, modified="yesterday", url=url)


@pytest.fixture
def web(monkeypatch):
    web = Web()
    monkeypatch.setattr(module.net, "fetch", web.fetch)
    return web


@pytest.fixture
def load(tmp_path):
    return lambda url=URL, **options: load_catalogue(url, tmp_path / "cache", reporter=Reporter(quiet=True), **options)


def ids(catalogue):
    return [entry.mod_id for entry in catalogue.mods]


def test_packs_are_followed_once(web, load):
    web.pages = {URL: document(mod("A"), packs=["b.json", "b.json", URL]),
                 "https://mods.example/lists/b.json": document(mod("B"), packs=["main.json"])}
    catalogue = load()
    assert ids(catalogue) == ["A", "B"]
    assert catalogue.problems == [] and not catalogue.from_cache
    assert len(web.calls) == 2


def test_relative_packs_follow_a_redirect(web, load, monkeypatch):
    page = SimpleNamespace(body=document(mod("A"), packs=["b.json"]), etag="", modified="", url="https://new.example/x/a")
    web.pages = {"https://new.example/x/b.json": document(mod("B"))}
    monkeypatch.setattr(module.net, "fetch", lambda url, **o: page if url == URL else web.fetch(url, **o))
    assert ids(load()) == ["A", "B"]
    assert ids(load(offline=True)) == ["A", "B"]


def test_merge(web, load):
    web.pages = {
        URL: document(mod("NOVA", version("1.0a", ChangeLog="first")), packs=["b.json"]),
        "https://mods.example/lists/b.json": document(
            mod("Nova", version("1.0A", ChangeLog="second"), version("2.0"), Name="Other")),
    }
    [merged] = load().mods
    assert (merged.mod_id, merged.name) == ("NOVA", "Nova")
    assert [(v.mod_id, v.version, v.changelog) for v in merged.versions] == [
        ("NOVA", "1.0a", "first"), ("NOVA", "2.0", "New")]


def test_level_limit(web, load):
    names = [URL] + [f"https://mods.example/{level}" for level in range(2, 9)]
    for level, (name, following) in enumerate(zip(names, names[1:]), 1):
        web.pages[name] = document(mod(f"M{level}"), packs=[following])
    catalogue = load()
    assert ids(catalogue) == ["M1", "M2", "M3", "M4", "M5"]
    assert len(catalogue.problems) == 1 and "https://mods.example/6" in catalogue.problems[0]


def test_list_limit(web, load):
    packs = [f"https://mods.example/{number}" for number in range(60)]
    web.pages = {URL: document(packs=packs), **{pack: document() for pack in packs}}
    assert len(load().problems) == 11
    assert len(web.calls) == 50


def test_unchanged_list_comes_from_the_cache(web, load):
    web.pages[URL] = document(mod("A"))
    load()
    catalogue = load()
    assert ids(catalogue) == ["A"] and not catalogue.from_cache and catalogue.problems == []
    assert web.calls[0] == (URL, "", "")
    assert web.calls[1][1] and web.calls[1][2] == "yesterday"


@pytest.mark.parametrize("failure", [DownloadError("no network"), b"<html>login</html>", b'{"Mods": ['])
def test_failure_uses_the_saved_copy(web, load, failure):
    web.pages[URL] = document(mod("A"))
    load()
    web.pages[URL] = failure
    for _ in range(2):   # a bad document must not replace the copy
        catalogue = load()
        assert ids(catalogue) == ["A"] and catalogue.from_cache
        assert len(catalogue.problems) == 1 and URL in catalogue.problems[0]


def test_failure_without_a_copy(web, load):
    with pytest.raises(XwaError, match="404"):
        load()
    web.pages[URL] = document(mod("A"), packs=["https://gone.example/"])
    catalogue = load()
    assert ids(catalogue) == ["A"] and not catalogue.from_cache
    assert len(catalogue.problems) == 1 and "gone.example" in catalogue.problems[0]


def test_offline(web, load):
    with pytest.raises(XwaError, match="saved copy"):
        load(offline=True)
    web.pages[URL] = document(mod("A"), packs=["https://gone.example/"])
    load()
    web.calls.clear()
    catalogue = load(offline=True)
    assert ids(catalogue) == ["A"] and catalogue.from_cache
    assert len(catalogue.problems) == 1 and "gone.example" in catalogue.problems[0]
    assert web.calls == []


@pytest.mark.parametrize("junk", [b"", b"{", b"[1]", b'{"etag": 5}', b"\xff"])
def test_corrupt_cache_is_ignored(web, load, tmp_path, junk):
    web.pages[URL] = document(mod("A"))
    load()
    [meta] = (tmp_path / "cache").glob("*.meta.json")
    meta.write_bytes(junk)
    assert ids(load(offline=True)) == ["A"]
    assert ids(load()) == ["A"]
    assert web.calls[-1] == (URL, "", "")

    for path in (tmp_path / "cache").iterdir():
        path.write_bytes(junk)
    catalogue = load()
    assert ids(catalogue) == ["A"] and catalogue.problems == []
    assert web.calls[-1] == (URL, "", "")


def test_unchanged_answer_without_a_copy(load, monkeypatch):
    monkeypatch.setattr(module.net, "fetch", lambda url, **_: None)
    with pytest.raises(XwaError, match="no content"):
        load()


def test_cache_that_cannot_be_written(web, tmp_path):
    web.pages[URL] = document(mod("A"))
    (tmp_path / "file").write_text("")
    reporter = Reporter(quiet=True)
    assert ids(load_catalogue(URL, tmp_path / "file" / "cache", reporter=reporter)) == ["A"]
    assert len(reporter.warnings) == 1


# download_url

def with_sources(*sources, file_name="nova full.exe"):
    return ModVersion("NOVA", "1", file_name, sources=tuple(Source("s", *source) for source in sources))


@pytest.mark.parametrize("sources, expected", [
    ([("https://a.example/x.exe",)], "https://a.example/x.exe"),
    ([("https://a.example/1",), ("https://a.example/2", "Windows"), ("https://a.example/3", "Linux")],
     "https://a.example/3"),
    ([("https://a.example/1", "windows"), ("https://a.example/2",)], "https://a.example/2"),
    ([("https://a.example/d/",)], "https://a.example/d/nova%20full.exe"),
    ([("https://a.example/d\\",)], "https://a.example/d/nova%20full.exe"),
    ([("https://a.example/a b%20c?id=1&x=ü",)], "https://a.example/a%20b%20c?id=1&x=%C3%BC"),
])
def test_download_url(sources, expected):
    assert download_url(with_sources(*sources)) == expected


def test_download_url_quotes_the_whole_file_name():
    assert download_url(with_sources(("https://a.example/",), file_name="a#b?c%.exe")).endswith("/a%23b%3Fc%25.exe")


@pytest.mark.parametrize("sources", [[], [("https://a.example/1", "windows")]])
def test_no_download(sources):
    with pytest.raises(XwaError, match="NOVA 1"):
        download_url(with_sources(*sources))
