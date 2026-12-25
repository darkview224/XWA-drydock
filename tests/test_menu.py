import os
import sys
from pathlib import Path

import pytest

from test_cli import Terminal
from test_workflow import snapshot, world  # noqa: F401  (world is a fixture)
from xwa_drydock import cli, config, menu, openxwa, state, workflow
from xwa_drydock.errors import XwaError


@pytest.fixture
def use_menu(world, monkeypatch, capsys):  # noqa: F811
    """Open the menu, and give these answers. The input ends after them, which quits."""
    monkeypatch.setattr(menu, "is_possible", lambda: True)

    def call(*answers, options=()):
        monkeypatch.setattr(sys, "stdin", Terminal("".join(f"{answer}\n" for answer in answers)))
        code = cli.main(["--config", str(world.config_file), *map(str, options)])
        output = capsys.readouterr()
        return code, output.out, output.err
    return call


def test_needs_a_terminal(world, capsys):  # noqa: F811
    with pytest.raises(SystemExit) as error:
        cli.main(["--config", str(world.config_file)])
    assert error.value.code == 2 and "needs a terminal" in capsys.readouterr().err


def test_quit_and_wrong_answers(world, use_menu):  # noqa: F811
    before = snapshot(world.folder)
    for answers in (["0"], ["q"], [], ["9", "x", "", "-1", "00", "²", "Q"], ["7", "0", "7", "1", "0", "0"]):
        code, out, _ = use_menu(*answers)
        assert code == 0
        assert str(world.root) in out and str(world.vanilla) in out and "none installed" in out
    assert out.count("Choose another main folder") == 2
    assert out.count("0  Exit") == 3 and out.count("0  Back") == 2
    assert snapshot(world.folder) == before


def test_install_from_the_list(world, use_menu):  # noqa: F811
    code, out, err = use_menu("3", "2", "2", "y", "", "", "y", "0", "q")
    assert code == 0, err
    assert "Needs:    NEBULA 1.0" in out and "2 packages" in out
    assert f"Command: xwa-drydock --config {world.config_file} install NEBULA@1.1" in out
    assert world.layers("NEBULA") == ["NEBULA 1.0", "NEBULA 1.1"]
    assert "Mods:   none installed" in out and "Mods:   NEBULA 1.1" in out


def test_preview_download_and_cancel(world, use_menu):  # noqa: F811
    _, out, _ = use_menu("3", "2", "1", "0", "q")
    assert out.count("Preview (dry run)") == 2 and "This was a preview" in out
    assert not world.root.exists()
    use_menu("3", "2", "3", "n", "q")
    assert not world.root.exists()
    code, out, _ = use_menu("3", "2", "3", "y", "2", "1", "n", "q")
    assert len(list((world.root / "downloads").iterdir())) == 2
    assert "already here" in out and world.folders() == []


def test_an_installed_mod(world, use_menu):  # noqa: F811
    world.install("NEBULA@1.0")
    code, out, _ = use_menu("3", "1", "1", "1", "3", "y", "q")
    assert code == 0 and "OK  " in out and "game version" in out
    assert world.folders() == []


def test_without_a_game(world, use_menu):  # noqa: F811
    world.vanilla.rename(world.folder / "away")
    world.config.vanilla = None
    config.save(world.config)
    code, out, _ = use_menu("3", "1", "1", "y", "q")
    assert code == 0 and "not extracted yet" in out and "can't be installed now" in out
    assert (world.root / "downloads/nebula_full_10.zip").is_file()


def test_a_problem_goes_back_to_the_menu(world, use_menu):  # noqa: F811
    (world.server / "list.json").unlink()
    code, out, _ = use_menu("3", "4", "6", "q")
    assert code == 0 and out.count("Error:") == 1
    assert "No mod is installed yet" in out and "nothing to remove" in out


def test_remove(world, use_menu):  # noqa: F811
    world.install("NEBULA@1.0")
    (world.root / "NEBULA/a.plt").touch()
    code, out, _ = use_menu("6", "1", "0", "1", "1", "n", "1", "1", "y", "1", "y", "q")
    assert code == 0 and "1 pilot file." in out
    assert world.folders() == ["pilots"] and list((world.root / "downloads").iterdir()) == []
    assert out.count("nothing to remove") == 1


def test_choose_the_main_folder(world, use_menu):  # noqa: F811
    new = world.folder / "My Games/xwa"
    code, out, _ = use_menu("7", "1", f"'{new}'", "n", "7", "1", new, "y", "q", options=["--root", world.root])
    assert code == 0, out
    assert config.load(world.config_file).root == new and not new.exists()
    assert str(new) in out.rpartition("Folder:")[2].splitlines()[0]
    assert config.load(world.config_file).vanilla == world.vanilla


def test_extract_finds_the_installer(world, use_menu, monkeypatch):  # noqa: F811
    world.config.vanilla = None
    config.save(world.config)
    downloads = Path.home() / "Downloads"
    downloads.mkdir()
    for name in ("setup_star_wars_-_x-wing_alliance_2.02_(18061).exe", "setup_other_game.exe"):
        (downloads / name).touch()
    calls = []

    def extract(installer, *_):
        calls.append(installer)
        return world.root
    monkeypatch.setattr(workflow, "extract_game", extract)
    _, out, _ = use_menu("1", "1", "1", "2", downloads / "setup_other_game.exe", "1", "2", "", "1", "3", world.vanilla)
    assert "setup_other_game" not in out.partition("Choose:")[2].partition("Choose:")[0]
    assert [path.name for path in calls] == [
        "setup_star_wars_-_x-wing_alliance_2.02_(18061).exe", "setup_other_game.exe"]
    assert config.load(world.config_file).vanilla == world.vanilla
    assert "already here" in use_menu("1", "0")[1]


def test_importing(world, use_menu, monkeypatch):  # noqa: F811
    world.install("NEBULA@1.0")
    _, out, _ = use_menu("4")
    assert "Mods tab" in out and f"  {world.root / 'NEBULA'}\n" in out and "Import NEBULA" not in out
    tools = world.root / "OpenXWA/1"
    for name in ("game/OpenXWA", "tools/xwa_mod_import"):
        (tools / name).parent.mkdir(parents=True)
        (tools / name).touch()
    target = world.folder / "data/TotallyOpen/OpenXWA/mods/nebula-1.0"
    monkeypatch.setenv("XDG_DATA_HOME", str(world.folder / "data"))
    calls = []
    monkeypatch.setattr(menu.Menu, "_run", lambda _, *words: calls.append(words))
    target.mkdir(parents=True)
    for text, label in ((None, "Import NEBULA\n"), ("complete: false\n", "Go on with the import of NEBULA"),
                        ("complete: true\n", "Import NEBULA again")):
        if text:
            (target / "mod.yaml").write_text(text)
        assert label in use_menu("4", "1", "0")[1]
    assert calls == [("openxwa", "import", "NEBULA")] * 2 + [("openxwa", "import", "NEBULA", "--replace")]


def test_typed_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a b").mkdir()
    (tmp_path / "it's").mkdir()
    for text in (f"{tmp_path}/a b", "~/a b", "a b", "'a b'", '"~/a b"', "a\\ b", f" file://{tmp_path}/a%20b ",
                 "$HOME/a\\ b", "a b/", "x/../a b"):
        assert menu.typed_path(text) == tmp_path / "a b", text
    assert menu.typed_path("it's") == tmp_path / "it's"
    assert menu.typed_path("~/new folder/x") == tmp_path / "new folder/x"


def test_path_completion(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("Games", "Get out", ".hidden"):
        (tmp_path / name).mkdir()
    (tmp_path / "Game.txt").touch()
    assert menu.complete_path("~/G") == ["~/Game.txt", "~/Games/", "~/Get out/"]
    assert menu.complete_path(f"{tmp_path}/Get") == [f"{tmp_path}/Get out/"]
    assert menu.complete_path("~/.h") == ["~/.hidden/"]
    assert menu.complete_path("~/none/x") == []


def test_root_command(world, capsys):  # noqa: F811
    def root(*arguments):
        code = cli.main(["--config", str(world.config_file), "root", *map(str, arguments)])
        return code, capsys.readouterr()
    assert root()[1].out.strip() == str(world.root)
    world.install("NEBULA@1.0")
    (world.folder / "file").touch()
    before = world.config_file.read_text()
    for bad in ("", "/", Path.home(), "~nobody-here/x", world.folder / "file", world.vanilla, world.vanilla / "x",
                world.root / "NEBULA/x", "/proc/x"):
        code, output = root(bad)
        assert code == 1 and "bug" not in output.err, (bad, output.err)
    assert world.config_file.read_text() == before
    assert root(world.folder / "new")[0] == 0
    assert config.load(world.config_file).root == world.folder / "new"
    assert state.read(world.root / "NEBULA")


def test_a_new_root_keeps_the_old_game(world):  # noqa: F811
    world.config.vanilla = None
    config.save(world.config)
    world.vanilla.rename(world.folder / "moved")
    world.root.mkdir()
    (world.folder / "moved").rename(world.root / "vanilla")
    workflow.set_root(str(world.folder / "new"), config.load(world.config_file))
    assert config.load(world.config_file).vanilla == world.root / "vanilla"


def test_both_kinds_of_openxwa(world, use_menu, monkeypatch):  # noqa: F811
    asked = []

    def latest(channel):
        asked.append(channel)
        raise XwaError("no network")
    monkeypatch.setattr(openxwa, "latest", latest)
    use_menu("2", "2", "2", "3", "0")
    assert asked == ["stable", "development"]


def test_install_again_without_downloading(world, use_menu, monkeypatch):  # noqa: F811
    def broken(*_):
        raise XwaError("the disk is full")
    working = workflow.run_plan
    monkeypatch.setattr(workflow, "run_plan", broken)
    code, out, err = use_menu("3", "1", "2", "y", "", "y", "0", "0")
    assert code == 0 and "the disk is full" in err and "The downloads are kept" in err and world.folders() == []
    monkeypatch.setattr(workflow, "run_plan", working)
    for package in world.server.glob("*.zip"):
        package.unlink()
    code, out, err = use_menu("3", "1", "2", "", "y", "0", "0")
    assert "already here" in out and "  2  Install\n" in out and "Downloading" not in err
    assert world.layers("NEBULA") == ["NEBULA 1.0"]


def test_play(world, use_menu, monkeypatch):  # noqa: F811
    monkeypatch.setenv("XDG_DATA_HOME", str(world.folder / "data"))
    assert "Get it first" in use_menu("5", "0")[1]
    programs = {version: world.root / "OpenXWA" / version / "game/OpenXWA" for version in ("old", "new")}
    for number, program in enumerate(programs.values(), 1):
        program.parent.mkdir(parents=True)
        program.touch()
        os.utime(program.parent.parent, (number, number))
    calls = []
    monkeypatch.setattr(openxwa, "play", calls.append)
    monkeypatch.setenv("DISPLAY", ":0")
    code, out, _ = use_menu("5", "", "5", "2", "5", "", "5", "2", "0")
    assert code == 0 and "Enter for 1" in out and "1  Play OpenXWA new (development build)" in out
    start = {version: [str(program), "--game-data", str(world.vanilla)] for version, program in programs.items()}
    assert calls == [start["new"], start["old"], start["old"], start["new"]]
