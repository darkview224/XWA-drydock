import os

import pytest

from fakes import make_game
from test_cli import run  # noqa: F401  (run and world are fixtures)
from test_workflow import installed_snapshot, snapshot, world  # noqa: F401
from xwa_drydock import config, openxwa, remove, state
from xwa_drydock.errors import XwaError
from xwa_drydock.ui import Reporter


@pytest.fixture
def played(world):  # noqa: F811
    """NEBULA with a pilot in it, as after playing."""
    world.install("NEBULA")
    pilot = world.root / "NEBULA/UserData/Main/ace.PLT"
    pilot.parent.mkdir(parents=True)
    pilot.write_text("ace")
    return world


def test_remove_keeps_the_pilots(played, run):  # noqa: F811
    vanilla = snapshot(played.vanilla)
    code, out, err = run("remove", "nebula", "--yes")
    assert code == 0, err
    assert played.folders() == ["pilots"]
    saved, = (played.root / "pilots").iterdir()
    assert saved.name.startswith("NEBULA-") and str(saved) in out
    assert [path.read_text() for path in saved.rglob("*") if path.is_file()] == ["ace"]
    assert (saved / "UserData/Main/ace.PLT").is_file()
    assert snapshot(played.vanilla) == vanilla
    assert len(remove.packages(played.root)) == 2
    assert run("install", "NEBULA", "--yes")[0] == 0


def test_two_copies_of_the_pilots_in_one_second(played, monkeypatch):
    monkeypatch.setattr(remove.time, "strftime", lambda form: "now")
    (played.root / "pilots/NEBULA-now").mkdir(parents=True)
    saved = remove.remove(remove.find("NEBULA", played.root), played.config)
    assert saved == played.root / "pilots/NEBULA-now-2"


def test_discard_pilots(played, run):  # noqa: F811
    assert run("remove", "NEBULA", "--yes", "--discard-pilots")[0] == 0
    assert played.folders() == []


def test_nothing_is_removed_without_a_yes(played, run):  # noqa: F811
    before = installed_snapshot(played.root)
    code, out, err = run("remove", "NEBULA")
    assert (code, out) == (1, "") and "--yes" in err
    assert installed_snapshot(played.root) == before


def test_a_mod_with_an_imported_one_inside_is_refused(played, run):  # noqa: F811
    """OpenXWA's mods folder can be set to the installed folder."""
    imported = played.root / "NEBULA/nebula-1.1"
    imported.mkdir()
    (imported / "mod.yaml").touch()
    before = installed_snapshot(played.root)
    code, _, err = run("remove", "NEBULA", "--yes")
    assert code == 1 and str(imported) in err and "Nothing was changed" in err
    with pytest.raises(XwaError):
        remove.remove(remove.find("NEBULA", played.root), played.config)
    assert installed_snapshot(played.root) == before


def test_links_and_the_game_are_left_alone(played, run):  # noqa: F811
    away = played.folder / "away"
    (played.root / "NEBULA").rename(away)
    (played.root / "NEBULA").symlink_to(away)
    code, _, err = run("remove", "NEBULA", "--yes")
    assert code == 1 and "link" in err and (away / "XWINGALLIANCE.EXE").is_file()
    (played.root / "NEBULA").unlink()
    away.rename(played.root / "NEBULA")
    played.vanilla.rename(played.root / "NEBULA/game")
    played.config.vanilla = played.root / "NEBULA/game"
    with pytest.raises(XwaError, match="untouched game"):
        remove.check(remove.find("NEBULA", played.root), played.config)


@pytest.mark.parametrize("name", ["vanilla", "downloads", "../game", ".", "", "nothing", "own"])
def test_only_what_this_tool_made(played, run, name):  # noqa: F811
    (played.root / "own").mkdir()
    (played.root / "vanilla").mkdir()
    before = snapshot(played.folder)
    assert run("remove", name, "--yes")[0] == 1
    assert {path: value[0] for path, value in snapshot(played.folder).items()} == {
        path: value[0] for path, value in before.items()}


def test_names(played):
    played.install("NEBULA@1.0", name="Second")
    assert remove.find("second", played.root).path.name == "Second"
    assert remove.find("NEBULA", played.root).path.name == "NEBULA"
    (played.root / "NEBULA").rename(played.root / "First")
    with pytest.raises(XwaError, match="First, Second"):
        remove.find("NEBULA", played.root)


def test_packages(world, run):  # noqa: F811
    run("download", "NEBULA@1.0", "COMET")
    downloads = world.root / "downloads"
    (downloads / "x.zip.part").write_text("half")
    (downloads / "x.zip.part.json").write_text("{}")
    (downloads / "A@1").mkdir()
    (downloads / "A@1/shared.zip").touch()
    assert [target.path.name for target in remove.targets(world.root)] == [
        "shared.zip", "comet_full_3.zip", "nebula_full_10.zip", "x.zip.part"]
    for name in ("shared.zip", "NEBULA_full_10.zip", "x.zip.part"):
        assert run("remove", name, "--yes")[0] == 0
    assert [path.name for path in downloads.iterdir()] == ["comet_full_3.zip"]


@pytest.mark.parametrize("point", ["before", "after"])
def test_interrupted(played, monkeypatch, point):
    """A kill before the marker is there brings the mod back; later, the next run finishes the job."""
    def killed(folder):
        if point == "after":
            (folder / state.MARKER_FILE).touch()
            (folder / "SHIPLIST.TXT").unlink()
        raise KeyboardInterrupt
    monkeypatch.setattr(state, "discard", killed)
    with pytest.raises(KeyboardInterrupt):
        remove.remove(remove.find("NEBULA", played.root), played.config)
    monkeypatch.undo()
    with state.lock(played.root):
        state.recover(played.root, Reporter(quiet=True))
    assert played.folders() == (["NEBULA", "pilots"] if point == "before" else ["pilots"])


def test_pilots_that_cannot_be_saved(played, monkeypatch):
    def full(*arguments):
        raise OSError(28, os.strerror(28))
    monkeypatch.setattr(remove.shutil, "copy2", full)
    with pytest.raises(OSError):
        remove.remove(remove.find("NEBULA", played.root), played.config)
    assert (played.root / "NEBULA/UserData/Main/ace.PLT").read_text() == "ace"


# The untouched game, OpenXWA and imports

@pytest.fixture
def everything(played):
    """The game in the root, two builds of OpenXWA, and in its mods folder two imports and a mod made by hand."""
    make_game(played.root / "vanilla")
    config.remember_vanilla(played.config_file, played.root / "vanilla")
    for version in ("abc1234", "1.0"):
        program = played.root / "OpenXWA" / version / "game/OpenXWA"
        program.parent.mkdir(parents=True)
        program.touch()
    for name, text in (("nebula-1.1", remove._IMPORTER_LINE + "\ncomplete: true\n"),
                       ("half-1", remove._IMPORTER_LINE + "\ncomplete: false\n"), ("mine", "name: mine\n")):
        folder = openxwa.default_mods_folder() / name
        folder.mkdir(parents=True)
        (folder / "mod.yaml").write_text(text)
        (folder / "ship.bin").write_text(name)
    return played


def mods():
    return sorted(path.name for path in openxwa.default_mods_folder().iterdir())


def test_list_of_everything(everything):
    labels = {target.path.name: target.label for target in remove.targets(everything.root)
              if target.what is not remove.What.PACKAGE}
    assert labels == {"NEBULA": "NEBULA 1.1", "nebula-1.1": "imported into OpenXWA",
                      "half-1": "unfinished import into OpenXWA", "vanilla": "the untouched game",
                      "abc1234": "OpenXWA abc1234", "1.0": "OpenXWA 1.0"}


def test_remove_the_game(everything, run):  # noqa: F811
    code, _, err = run("remove", "vanilla", "--yes")
    assert code == 0 and "extract it from the GOG installer" in err
    assert everything.folders() == ["NEBULA", "OpenXWA"]
    assert config.load(everything.config_file).vanilla is None
    assert run("verify", "NEBULA")[0] == 0


def test_a_game_elsewhere_belongs_to_the_user(world, run):  # noqa: F811
    assert run("remove", "vanilla", "--yes")[0] == 1
    assert world.vanilla.is_dir() and remove.targets(world.root) == []
    world.root.mkdir()
    (world.root / "vanilla").symlink_to(world.vanilla)
    assert run("remove", "vanilla", "--yes")[0] == 1 and world.vanilla.is_dir()


def test_remove_openxwa(everything, run):  # noqa: F811
    code, _, err = run("remove", "openxwa", "--yes")
    assert code == 1 and "more than one" in err
    assert run("remove", "1.0", "--yes")[0] == 0
    assert [build.version for build in openxwa.builds(everything.root)] == ["abc1234"]
    assert run("remove", "OpenXWA", "--yes")[0] == 0
    assert everything.folders() == ["NEBULA", "vanilla"] and mods() == ["half-1", "mine", "nebula-1.1"]


def test_remove_an_import(everything, run):  # noqa: F811
    before = installed_snapshot(everything.root)
    assert run("remove", "nebula-1.1")[0] == 1
    assert run("remove", "mine", "--yes")[0] == 1
    assert mods() == ["half-1", "mine", "nebula-1.1"]
    code, _, err = run("remove", "nebula-1.1", "--yes")
    assert code == 0 and "can be imported again" in err
    assert run("remove", "half-1", "--yes")[0] == 0
    assert mods() == ["mine"] and installed_snapshot(everything.root) == before


@pytest.mark.parametrize("name", ["vanilla", "abc1234", "nebula-1.1"])
def test_interrupted_without_a_record(everything, run, monkeypatch, name):  # noqa: F811
    """These have no record of this tool, so the work folder is what shows that the rest can be deleted."""
    def killed(folder):
        raise KeyboardInterrupt
    monkeypatch.setattr(state, "discard", killed)
    with pytest.raises(KeyboardInterrupt):
        remove.remove(remove.find(name, everything.root), everything.config)
    monkeypatch.undo()
    monkeypatch.setenv("XDG_DATA_HOME", str(everything.folder / "xdg-data"))
    run("remove", "nothing", "--yes")
    left = [path for folder in (everything.root, openxwa.default_mods_folder()) for path in folder.iterdir()]
    assert not [path for path in left if ".partial-" in path.name or path.name == name]
    assert (everything.root / "NEBULA/XWINGALLIANCE.EXE").is_file()
