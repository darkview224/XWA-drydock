import pytest

from xwa_drydock.errors import XwaError
from xwa_drydock.models import Catalogue, Mod, ModVersion
from xwa_drydock.resolve import chain, find, newest


def mod(mod_id, *versions, name=""):
    """versions: (version, date, prerequisite id, prerequisite version), the last ones optional."""
    entries = []
    for version, *rest in versions:
        date, needs, needs_version = (*rest, "", "", "")[:3]
        entries.append(ModVersion(mod_id, version, f"{mod_id}_{version}.exe", date=date,
                                  prerequisite_id=needs, prerequisite_version=needs_version))
    return Mod(mod_id, name or mod_id, versions=tuple(entries))


def labels(catalogue, text):
    return [step.label for step in chain(catalogue, find(catalogue, text))]


@pytest.fixture
def catalogue():
    return Catalogue(mods=[
        mod("NOVA2030", ("1.0", "2030-01-01 10:00 UTC"), ("1.1", "2030-03-01 10:00 UTC", "NOVA2030", "1.0"),
            ("1.0b", "2030-02-01 10:00 UTC"), name="Nova Total Overhaul"),
        mod("COMETS", ("3", "2030-05-03", "comets"), ("1", "2030-05-01"), ("2", "2030-05-02", "COMETS")),
        mod("NOVA-PAINT", ("5", "", "NOVA2030")),
        mod("LOST", ("1", "", "GHOST", "7")),
        mod("STALE", ("1", "", "NOVA2030", "9.9")),
    ])


@pytest.mark.parametrize("text, label", [
    ("NOVA2030", "NOVA2030 1.1"), ("nova2030", "NOVA2030 1.1"), (" Nova2030@1.0B ", "NOVA2030 1.0b"),
])
def test_find(catalogue, text, label):
    assert find(catalogue, text).label == label


def test_find_a_mod_with_an_at_sign():
    catalogue = Catalogue(mods=[mod("A@B", ("1",), ("2",))])
    assert find(catalogue, "a@b").version == "2"
    assert find(catalogue, "a@b@1").version == "1"


@pytest.mark.parametrize("text, message", [
    ("NOVA2031", "Did you mean NOVA2030"),
    ("overhaul", "Did you mean NOVA2030"),
    ("zzzzzz", 'no mod "zzzzzz" in the mod list.$'),
    ("zz\x1bzz@1", 'no mod "zz zz"'),
    ("", 'no mod ""'),
    ("nova2030@4", 'NOVA2030 has no version "4". It has: 1.0, 1.1, 1.0b'),
    ("nova2030@", 'NOVA2030 has no version ""'),
])
def test_find_unknown(catalogue, text, message):
    with pytest.raises(XwaError, match=message):
        find(catalogue, text)


@pytest.mark.parametrize("dates, expected", [
    (["2030-01-02", "2030-01-01"], "0"),
    (["2030-01-01 9:05 UTC", "2030-01-01T09:04:00Z"], "0"),
    (["2030-01-01", "", "soon", "2030-13-45"], "0"),
    (["", "", "?"], "2"),
    (["2030-01-01", "2030-01-01"], "1"),
])
def test_newest(dates, expected):
    assert newest(mod("M", *((str(i), date) for i, date in enumerate(dates)))).version == expected


@pytest.mark.parametrize("text, expected", [
    ("NOVA2030@1.0", ["NOVA2030 1.0"]),
    ("NOVA2030@1.1", ["NOVA2030 1.0", "NOVA2030 1.1"]),
    ("COMETS", ["COMETS 1", "COMETS 2", "COMETS 3"]),
    ("NOVA-PAINT", ["NOVA2030 1.0", "NOVA2030 1.1", "NOVA-PAINT 5"]),
])
def test_chain(catalogue, text, expected):
    assert labels(catalogue, text) == expected


def test_any_version_of_itself_without_dates_uses_list_order():
    catalogue = Catalogue(mods=[mod("M", ("1", "2030-01-01"), ("2", "", "M"), ("3",))])
    assert labels(catalogue, "M@2") == ["M 1", "M 2"]


def test_any_version_of_itself_on_the_same_date():
    catalogue = Catalogue(mods=[mod("M", ("1", "2030-01-01"), ("2", "2030-01-01", "M"))])
    assert labels(catalogue, "M@2") == ["M 1", "M 2"]


def test_nothing_older():
    catalogue = Catalogue(mods=[mod("M", ("1", "2030-01-01", "M"), ("2", "2030-01-02"))])
    with pytest.raises(XwaError, match="M 1 needs M .any version., but the mod list has no version older than 1"):
        labels(catalogue, "M@1")


@pytest.mark.parametrize("text, message", [
    ("LOST", "LOST 1 needs GHOST 7, but GHOST is not in the mod list"),
    ("STALE", "STALE 1 needs NOVA2030 9.9, but the mod list only has: 1.0, 1.1, 1.0b"),
])
def test_missing_prerequisite(catalogue, text, message):
    with pytest.raises(XwaError, match=message):
        labels(catalogue, text)


@pytest.mark.parametrize("mods, message", [
    ([mod("A", ("1", "", "B", "2")), mod("B", ("2", "", "A", "1"))], "A 1 needs B 2 needs A 1"),
    ([mod("A", ("1", "", "B")), mod("B", ("2", "", "b", "2"))], "circle: B 2 needs B 2"),
])
def test_cycle(mods, message):
    with pytest.raises(XwaError, match=message):
        labels(Catalogue(mods=mods), "A")
