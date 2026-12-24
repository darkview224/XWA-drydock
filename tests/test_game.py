import pytest

import fakes
from xwa_drydock import game
from xwa_drydock.errors import XwaError


def test_vanilla(tmp_path):
    folder = fakes.make_game(tmp_path / "game")
    assert game.missing_files(folder) == []
    assert game.version(folder) == "2.02.00"
    assert game.modded_by(folder) is None
    game.check_vanilla(folder)


def test_missing(tmp_path):
    folder = fakes.make_game(tmp_path / "game")
    (folder / "STRINGS.TXT").unlink()
    (folder / "FLIGHTMODELS/SPACECRAFT0.LST").unlink()
    (folder / "FLIGHTMODELS/SPACECRAFT0.LST").mkdir()
    assert game.missing_files(folder) == ["Strings.txt", "FlightModels/Spacecraft0.lst"]
    with pytest.raises(XwaError, match="Strings.txt, FlightModels/Spacecraft0.lst"):
        game.check_vanilla(folder)


def test_no_folder(tmp_path):
    assert len(game.missing_files(tmp_path / "none")) == 7
    assert game.version(tmp_path / "none") is None
    with pytest.raises(XwaError, match="no folder"):
        game.check_vanilla(tmp_path / "none")


def test_wrong_and_unreadable_version(tmp_path):
    folder = fakes.make_game(tmp_path / "game", version="2.00")
    with pytest.raises(XwaError, match="is version 2.00"):
        game.check_vanilla(folder)
    (folder / "XWINGALLIANCE.EXE").write_bytes(b"MZ")
    with pytest.raises(XwaError, match="Can't read the version"):
        game.check_vanilla(folder)


@pytest.mark.parametrize("on_disk, name", [("HOOKS.INI", "Hooks.ini"), ("xwauversion.txt", "XWAUVersion.txt")])
def test_modded(tmp_path, on_disk, name):
    folder = fakes.make_game(tmp_path / "game")
    (folder / on_disk).touch()
    assert game.modded_by(folder) == name
    with pytest.raises(XwaError, match=name):
        game.check_vanilla(folder)


def test_find_game(tmp_path):
    deep = fakes.make_game(tmp_path / "a/b/c")
    assert game.find_game(tmp_path) == deep
    assert game.find_game(tmp_path, depth=2) is None
    assert game.find_game(deep, depth=0) == deep
    near = fakes.make_game(tmp_path / "z/game")
    assert game.find_game(tmp_path) == near
    assert game.find_game(tmp_path / "missing") is None


def test_find_game_does_not_follow_links(tmp_path):
    fakes.make_game(tmp_path / "real")
    (tmp_path / "search").mkdir()
    (tmp_path / "search/link").symlink_to(tmp_path / "real")
    assert game.find_game(tmp_path / "search") is None
