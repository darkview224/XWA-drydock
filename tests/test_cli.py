import io
import json
import os
import subprocess
import sys

import pytest

from fakes import group, item
from test_workflow import World, snapshot, world  # noqa: F401  (world is a fixture)
from xwa_drydock import cli, package, state, workflow


@pytest.fixture
def run(world: World, capsys):  # noqa: F811
    """Run a command with the settings of the world. Returns the exit code, stdout and stderr."""
    def call(*arguments):
        code = cli.main(["--config", str(world.config_file), *map(str, arguments)])
        output = capsys.readouterr()
        return code, output.out, output.err
    return call


class Terminal(io.StringIO):
    def isatty(self):
        return True


def test_usage(capsys):
    with pytest.raises(SystemExit) as error:
        cli.main([])
    assert error.value.code == 2
    with pytest.raises(SystemExit) as error:
        cli.main(["--version"])
    assert error.value.code == 0
    assert "xwa-drydock" in capsys.readouterr().out


def test_list(world, run, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COLUMNS", "300")
    world.install("NEBULA@1.0")
    run("download", "COMET")
    (world.root / "downloads/tools.zip.part").touch()
    code, out, err = run("list")
    lines = {tuple(line.split()[:2]): line for line in out.splitlines()}
    assert code == 0 and err == ""
    assert "2025-06-01  " in lines["NEBULA", "1.0"] and "installed" in lines["NEBULA", "1.0"]
    assert "NEBULA 1.0" in lines["NEBULA", "1.1"]
    assert "downloaded" in lines["COMET", "3"]
    assert "partial download" in lines["TOOLS", "1"]
    assert " none " in lines["COMETFIX", "3a"] and "SHA-256" in lines["COMET", "3"]
    assert "?" not in out
    assert "The Comet Mod" in lines["COMET", "3"]


def test_list_narrow_offline_and_problems(world, run, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COLUMNS", "60")
    code, out, _ = run("list", "--offline")
    assert code == 1
    world.mods["list"].append({"Name": "no id"})
    world.publish()
    code, out, err = run("list", "--no-sizes")
    assert code == 0
    assert "Warning:" in err
    assert out.split("\n\n")[1].splitlines()[2].split() == ["NEBULA", "The", "Nebula", "Mod"]
    (world.server / "list.json").unlink()
    assert run("list", "--offline")[1] == out


def test_list_json(run):
    code, out, _ = run("list", "--json")
    entries = json.loads(out)
    assert code == 0 and len(entries) == 6
    assert entries[1]["prerequisite_version"] == "1.0"
    assert entries[1]["size"] > 0 and len(entries[1]["sha256"]) == 64


def test_download(world, run):  # noqa: F811
    code, out, err = run("download", "COMETFIX", "--with-prerequisites")
    assert code == 0
    assert len(out.splitlines()) == 4 and out.count("(verified)") == 3
    assert len(list((world.root / "downloads").iterdir())) == 4
    assert err.count("Checksum matches: ") == 3
    assert "Checksum not available: COMETFIX 3a can't be verified" in err
    assert run("download", "NEBULA@1.0")[2].count("Checksum matches: ") == 1
    package = world.root / "downloads/nebula_full_10.zip"
    package.write_bytes(b"damaged")
    code, _, err = run("download", "NEBULA@1.0")
    assert code == 1 and "Checksum doesn't match" in err and "not deleted" in err and package.exists()
    package.unlink()
    (world.server / package.name).write_bytes(b"something else")
    code, _, err = run("download", "NEBULA@1.0")
    assert code == 1 and "Checksum doesn't match" in err and "deleted automatically" in err
    assert not list(package.parent.glob("nebula_full_10*"))


def test_components(run):
    code, _, err = run("components", "NEBULA@1.0")
    assert code == 1 and "xwa-drydock download NEBULA@1.0" in err
    run("download", "NEBULA@1.0")
    code, out, _ = run("components", "NEBULA@1.0", "--with", "blue")
    assert code == 0
    assert "Colour (one of these)" in out and "AppendLine 1" in out and "% of the package" in out
    lines = {line.split("] ")[1].split()[0]: line for line in out.splitlines() if "[" in line}
    assert "[x]" in lines["CORE"] and "fixed" in lines["CORE"]
    assert "[ ]" in lines["RED"] and "[x]" in lines["BLUE"]
    values = json.loads(run("components", "NEBULA@1.0", "--json")[1])
    assert [entry["selected"] for entry in values["components"]] == [True, False, True, False]
    assert run("components", "NEBULA@1.0", "--without", "CORE")[0] == 1


def test_hidden_components_are_marked(world, run):  # noqa: F811
    world.add("GHOST", "1", "ghost_full.zip", groups=[
        group([item("A")]), group([item("B", fixed=True)], name="Secret", visibility="hide")],
        components={"A": {"a": "a"}, "B": {"b": "b"}})
    run("download", "GHOST")
    _, out, err = run("components", "GHOST")
    line = next(line for line in out.splitlines() if " B " in line)
    assert "[x]" in line and line.endswith("fixed, hidden")
    assert "Warning:" not in err


def test_install_unattended(world, run):  # noqa: F811
    code, out, err = run("install", "COMET", "--yes")
    assert code == 0, err
    assert str(world.root / "COMET") in out.splitlines()[0]
    assert "Mods tab of OpenXWA Options" in out.splitlines()[1]
    assert "1. NEBULA 1.0 (full)" in err and "new folder NEBULA from a copy of the untouched game" in err
    assert "Updates the new folder NEBULA." in err
    assert "new folder COMET from a copy of NEBULA, which stays as it is" in err
    code, out, _ = run("install", "COMET", "--yes")
    assert code == 0 and "already installed" in out


def test_install_offline(world, run):  # noqa: F811
    run("download", "NEBULA@1.0")
    (world.server / "list.json").unlink()
    code, _, err = run("install", "NEBULA", "--yes", "--offline")
    assert code == 1 and "Not downloaded yet" in err and "NEBULA 1.1" in err
    assert run("install", "NEBULA@1.0", "--yes", "--offline")[0] == 0


def test_warnings_stop_an_unattended_install(world, run):  # noqa: F811
    world.add("ODD", "1", "odd_full.zip", groups=[group([item("A"), item("GONE")])], components={"A": {"a": "a"}})
    code, _, err = run("install", "ODD", "--yes")
    assert code == 1 and "GONE" in err and "--accept-warnings" in err
    assert not (world.root / "ODD").exists()
    assert run("install", "ODD", "--yes", "--accept-warnings")[0] == 0


def test_preflight_comes_before_any_change(world, run):  # noqa: F811
    world.add("BAD", "1", "bad_full.zip", ("NEBULA", "1.0"), groups=[group([item("A")])],
              components={"A": {"script.txt": "Explode now"}})
    code, _, err = run("install", "BAD", "--yes")
    assert code == 1 and "Explode" in err
    assert world.folders() == []


def test_without_a_terminal_nothing_is_done(world, run, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\n"))
    code, _, err = run("install", "NEBULA")
    assert code == 1 and "--yes" in err
    assert not world.root.exists()


def test_answers_on_a_terminal(world, run, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sys, "stdin", Terminal("n\n"))
    code, out, err = run("install", "NEBULA@1.0")
    assert (code, out) == (1, "") and "Error" not in err
    assert not world.root.exists()
    monkeypatch.setattr(sys, "stdin", Terminal("y\n0\n"))
    code, out, err = run("install", "NEBULA@1.0")
    assert (code, out) == (1, "") and "Nothing was installed" in err and world.folders() == []
    monkeypatch.setattr(sys, "stdin", Terminal("a\n99 x\n1 3\n3\n\ny\n"))
    code, out, err = run("install", "NEBULA@1.0")
    assert code == 0, err
    assert "fixed" in err and "isn't one of the numbers" in err
    short = err[err.index("NEBULA 1.0: 2 components"):].split("Numbers to")[0]
    assert "CORE" not in short and "Colour (one of these)" in short and "  2  [x] RED" in short
    assert state.read(world.root / "NEBULA").current.components == ["CORE", "EXTRA", "BLUE"]


@pytest.mark.parametrize("prepared", ["nothing", "download", "install"])
def test_dry_run_writes_nothing(world, run, prepared):  # noqa: F811
    if prepared == "download":
        run("download", "NEBULA@1.0")
    elif prepared == "install":
        run("install", "NEBULA@1.0", "--yes")
    before = snapshot(world.folder)
    code, out, err = run("install", "COMET", "--dry-run", "--with", "NEBULA:FIX")
    assert code == 0, err
    assert snapshot(world.folder) == before
    assert "from a copy of NEBULA" in out and "Nothing was changed" in out
    assert "Not known before the download of" in out and "COMET 3" in out.rpartition("Not known")[2]
    assert ("Updates the folder NEBULA, which now has NEBULA 1.0." in out) == (prepared == "install")
    assert ("NEBULA 1.0, checked:" in out) == (prepared == "download")


def test_preview_of_the_folders(world, run):  # noqa: F811
    after = run("install", "COMET", "--dry-run")[1].partition("Afterwards")[2]
    assert "NEBULA  new  the game + NEBULA 1.0 + NEBULA 1.1" in after
    assert "COMET   new  a copy of NEBULA + COMET 3" in after
    run("install", "NEBULA@1.0", "--yes")
    after = run("install", "COMET", "--dry-run")[1].partition("Afterwards")[2]
    assert "updated  NEBULA 1.0 + NEBULA 1.1" in after
    run("install", "COMET", "--yes")
    after = run("install", "COMETFIX", "--dry-run")[1].partition("Afterwards")[2]
    assert "NEBULA  unchanged  NEBULA 1.1" in after and "COMET 3 + COMETFIX 3a" in after


def test_preview_says_where_everything_goes(world, run):  # noqa: F811
    run("download", "NEBULA@1.0")
    code, out, err = run("install", "COMET", "--dry-run")
    assert code == 0, err
    files, _, installs = out.partition("Then these mods are installed:")
    downloads = world.root / "downloads"
    assert f"nebula_full_10.zip, already downloaded\n     to {downloads / 'nebula_full_10.zip'}\n" in files
    assert f"to download\n     to {downloads / 'comet_full_3.zip'}\n" in files
    assert f"2. NEBULA 1.1 (update)\n     to {world.root / 'NEBULA'}\n" in installs
    assert f"3. COMET 3 (full)\n     to {world.root / 'COMET'}\n" in installs


def test_plan_in_words(world, run):  # noqa: F811
    def plan(*arguments):
        return run("install", *arguments, "--dry-run")[1]
    assert "Unpacks into the new folder TOOLS." in plan("TOOLS")
    run("install", "COMET", "--yes")
    assert "in place of" not in plan("NEBULA", "--reinstall")
    out = plan("NEBULA@1.0", "--reinstall")
    assert "The present one is kept as NEBULA.before-<time>" in out and "already downloaded" in out
    assert "Installing takes at least" in out and "To download" not in out
    out = plan("COMETFIX")
    assert "Updates the folder COMET, which now has COMET 3." in out and "To keep COMET as it is, use --name" in out
    assert "Checksum not available" in out and "To download" in out
    assert "new folder Mine from a copy of COMET" in plan("COMETFIX", "--name", "Mine")


def test_dry_run_mentions_an_interrupted_run(world, run):  # noqa: F811
    world.root.mkdir()
    work = state.new_work_folder(world.root, "NEBULA")
    code, _, err = run("install", "NEBULA", "--dry-run")
    assert code == 0 and "interrupted" in err and work.is_dir()
    assert run("install", "NEBULA", "--yes")[0] == 0
    assert not work.exists()


def test_reinstall_and_name(world, run):  # noqa: F811
    run("install", "NEBULA@1.0", "--yes")
    code, _, err = run("install", "NEBULA@1.0", "--yes", "--reinstall")
    assert code == 0 and "The old folder is kept as" in err
    assert run("install", "NEBULA@1.0", "--yes", "--name", "Second")[0] == 0
    assert [name.split("-")[0] for name in world.folders()] == ["NEBULA", "NEBULA.before", "Second"]


def test_use_and_verify(world, run):  # noqa: F811
    assert run("use", world.vanilla)[0] == 0
    assert run("use", world.server)[0] == 1
    assert run("verify")[0] == 0
    run("install", "NEBULA", "--yes")
    code, out, _ = run("verify")
    assert code == 0 and out.count("OK") == 2 and "NEBULA 1.1" in out
    (world.root / "NEBULA/shiplist.txt").touch()
    code, out, _ = run("verify", "NEBULA")
    assert code == 1 and "Problem:" in out


def test_doctor(world, run, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("PATH", str(tmp_path))
    world.install("NEBULA@1.0")
    before = snapshot(world.folder)
    code, out, _ = run("doctor")
    levels = {line[6:].split(":")[0]: line.split()[0] for line in out.splitlines()}
    assert code == 0, out
    assert levels["innoextract"] == "WARN" and levels["Untouched game"] == "OK" and levels["Mod list"] == "OK"
    assert "NEBULA (NEBULA 1.0)" in out
    assert {name: value[0] for name, value in snapshot(world.folder).items()} == {
        name: value[0] for name, value in before.items()}
    (world.server / "list.json").unlink()
    assert run("doctor")[0] == 1
    code, out, _ = run("--root", tmp_path / "absent", "doctor")
    assert "doesn't exist yet" in out and not (tmp_path / "absent").exists()


def test_errors_have_no_traceback(world, run, monkeypatch, capsys):  # noqa: F811
    code, out, err = run("install", "NEBULLA", "--yes")
    assert (code, out) == (1, "") and err.startswith("Error: ") and "NEBULA" in err

    def broken(error):
        def raise_it(*arguments, **options):
            raise error
        return raise_it
    monkeypatch.setattr(workflow, "health", broken(PermissionError(13, "Permission denied", "/x")))
    assert run("doctor")[::2] == (1, "Error: Permission denied: /x\n")
    monkeypatch.setattr(workflow, "health", broken(KeyError("oops")))
    code, _, err = run("doctor")
    assert code == 1 and "bug" in err and "Traceback" not in err
    with pytest.raises(KeyError):
        run("--debug", "doctor")
    monkeypatch.setattr(workflow, "health", broken(KeyboardInterrupt()))
    assert run("doctor")[::2] == (130, "\nInterrupted.\n")


def test_a_closed_pipe_is_no_error(world):  # noqa: F811
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    read, write = os.pipe()
    os.close(read)
    with os.fdopen(write, "wb") as pipe:
        result = subprocess.run([sys.executable, "-m", "xwa_drydock", "--config", world.config_file, "list"],
                                env=environment, stdout=pipe, stderr=subprocess.PIPE)
    assert (result.returncode, result.stderr) == (1, b"")


LICENSE = r"{\rtf1\ansi{\fonttbl{\f0 Arial;}}\b LICENSE\b0\par By installing you agree.\par}"


@pytest.fixture
def licensed(world):  # noqa: F811
    """A mod with fixed parts only and a license, and an update with the same license."""
    documents = {"License.rtf": LICENSE, "README.RTF": r"{\rtf1 Back up your pilots.}"}
    for version, name, needs in (("1", "moon_full_1.zip", ("", "")), ("2", "moon_upd_2.zip", ("MOON", "1"))):
        world.add("MOON", version, name, needs, groups=[group([item("A", fixed=True)])], components={"A": {"a": version}},
                  documents=documents)
    return world


def test_license(licensed, run, monkeypatch):
    monkeypatch.setattr(sys, "stdin", Terminal("y\n0\n"))
    code, _, err = run("install", "MOON")
    assert code == 1 and "Nothing was installed" in err and licensed.folders() == []
    monkeypatch.setattr(sys, "stdin", Terminal("2\n3\nx\n1\ny\n"))
    code, out, err = run("install", "MOON")
    assert code == 0, err
    assert "By installing you agree." in err and "Back up your pilots." in err and "Arial" not in err
    assert err.count("Agree and go on") == 4
    assert err.count("comes with a license") == 1
    assert "MOON 1: 1 component" in err and "Numbers to change" not in err


def test_a_long_license_has_pauses(world, run, monkeypatch):  # noqa: F811
    text = "".join(rf"line {number}\par " for number in range(1, 31))
    world.add("LONG", "1", "long_full_1.zip", groups=[group([item("A", fixed=True)])], components={"A": {"a": "a"}},
              documents={"License.rtf": rf"{{\rtf1 {text}}}"})
    monkeypatch.setenv("LINES", "12")
    monkeypatch.setattr(sys, "stdin", Terminal("y\n2\n\n\n2\n0\n0\n"))
    code, _, err = run("install", "LONG")
    assert code == 1 and "Declined" in err and world.folders() == []
    assert err.count("line 30") == 1 and err.count("line 10\n") == 2 and err.count("line 11\n") == 1
    assert err.count("-- 33% --") == 2 and err.count("-- 66% --") == 1


def test_the_end_of_the_input_cancels(licensed, run, monkeypatch):
    monkeypatch.setattr(sys, "stdin", Terminal("y\n"))
    code, _, err = run("install", "MOON")
    assert code == 1 and "Cancelled" in err and licensed.folders() == []


def test_license_without_questions(licensed, run):
    run("download", "MOON@1")
    assert "read MOON@1" in run("install", "MOON@1", "--dry-run")[1]
    code, _, err = run("install", "MOON@1", "--yes")
    assert code == 0 and "you agree to the license" in err and "xwa-drydock read MOON@1" in err


def test_read(licensed, run, monkeypatch):
    assert run("read", "MOON")[0] == 1
    run("download", "MOON@1", "COMET")
    monkeypatch.setenv("COLUMNS", "20")
    assert run("read", "MOON@1")[1] == "LICENSE\nBy installing you\nagree.\n"
    assert "pilots" in run("read", "MOON@1", "readme")[1]
    code, _, err = run("read", "COMET")
    assert code == 1 and "has no license" in err


def test_a_license_that_cannot_be_read_does_not_stop_the_installation(licensed, run, monkeypatch):
    monkeypatch.setattr(package, "_DOCUMENT_LIMIT", 5)
    code, _, err = run("install", "MOON@1", "--yes")
    assert code == 0, err
    assert run("read", "MOON@1")[::2][0] == 1


def test_linux_only():
    code = "import sys; sys.platform = 'win32'; import xwa_drydock"
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    result = subprocess.run([sys.executable, "-c", code], env=environment, stderr=subprocess.PIPE, text=True)
    assert result.returncode == 1 and "for Linux only" in result.stderr
