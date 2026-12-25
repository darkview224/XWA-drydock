"""OpenXWA: reading releases, installing a build, and starting the importer. GitHub is faked."""

import hashlib
import io
import json
import os
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import make_game
from xwa_drydock import cli, net, openxwa, state
from xwa_drydock.errors import XwaError
from xwa_drydock.ui import Reporter

IMPORTER = "#!/bin/sh\necho \"$@\" > \"$(dirname \"$0\")/arguments\"\necho \"$SDL_VIDEO_DRIVER\" > \"$(dirname \"$0\")/driver\"\nexit ${IMPORT_CODE:-0}\n"


def archive(top: str, files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz") as file:
        for name, text in files.items():
            info = tarfile.TarInfo(f"{top}/{name}" if top else name)
            info.size, info.mode = len(text), 0o755
            file.addfile(info, io.BytesIO(text.encode()))
    return buffer.getvalue()


@pytest.fixture
def github(monkeypatch):
    """A release with a game and a tools package, and packages for others."""
    files = {
        "openxwa-abc1234-linux-x86_64-release.tar.xz": archive("openxwa-abc1234", {"OpenXWA": "game", "lib/a.so": ""}),
        "openxwa-abc1234-linux-x86_64-release-symbols.tar.xz": b"no",
        "openxwa-abc1234-linux-x86_64-debug.tar.xz": b"no",
        "openxwa-abc1234-tools-linux-x86_64.tar.xz": archive("tools", {"xwa_mod_import": IMPORTER, "networks/n": ""}),
        "openxwa-abc1234-windows-x86_64-release.zip": b"no",
        "update-development.txt": b"no",
    }

    def fetch(url, **_):
        assets = [{"name": name, "browser_download_url": f"https://example.invalid/{name}", "size": len(data),
                   "digest": "sha256:" + hashlib.sha256(data).hexdigest()} for name, data in files.items()]
        return net.Response(json.dumps({"assets": assets}).encode(), "", "", url)

    def download(url, target, *, sha256, reporter):
        data = files[url.rpartition("/")[2]]
        assert hashlib.sha256(data).hexdigest() == sha256
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return True

    monkeypatch.setattr(net, "fetch", fetch)
    monkeypatch.setattr(net, "download", download)
    return files


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "SDL_VIDEO_DRIVER", "SDL_VIDEODRIVER"):
        monkeypatch.delenv(name, raising=False)
    return lambda *arguments: cli.main(["--root", str(tmp_path / "root"), *arguments])


def install_mod(root, name="Mod-A"):
    folder = make_game(root / name)
    state.write(folder, [state.Layer(name, "1.0", "full")])
    return folder


def test_install_and_import(github, run, tmp_path, capsys):
    root = tmp_path / "root"
    make_game(root / "vanilla")
    source = install_mod(root)
    assert run("openxwa", "install", "--yes") == 0
    build = root / "OpenXWA/abc1234"
    assert (build / "game/OpenXWA").read_text() == "game"
    assert sorted(path.name for path in root.iterdir()) == [
        ".xwa-drydock.lock", "Mod-A", "OpenXWA", "downloads", "vanilla"]
    assert not list((root / "downloads").iterdir())
    assert run("openxwa", "install", "--yes") == 0
    assert "already installed" in capsys.readouterr().out

    target = tmp_path / "data/TotallyOpen/OpenXWA/mods/mod-a-1.0"
    assert run("openxwa", "import", "--dry-run") == 0
    assert not (build / "tools/arguments").exists()
    assert run("openxwa", "import", "mod-a", "--extra=--skip-ship-light") == 0
    assert (build / "tools/arguments").read_text().strip() == (
        f"--source {source} --mod {target} --game {root / 'vanilla'} --skip-ship-light")

    target.mkdir(parents=True)
    (target / "mod.yaml").touch()
    assert run("openxwa", "import") == 1
    assert "--replace" in capsys.readouterr().err
    assert run("openxwa", "import", "--replace") == 0


def test_the_regular_release_beside_the_development_build(github, run, tmp_path, capsys, monkeypatch):
    """The regular release can come without the importer. Importing still works with the other build."""
    root = tmp_path / "root"
    make_game(root / "vanilla")
    install_mod(root)
    development = dict(github)
    regular = {"openxwa-1.0-linux-x86_64-release.tar.xz": archive("openxwa-1.0", {"OpenXWA": "regular"})}
    fetch, urls = net.fetch, []

    def fetch_channel(url, **options):
        urls.append(url)
        github.clear()
        github.update(regular if url.endswith("/latest") else development)
        return fetch(url, **options)
    monkeypatch.setattr(net, "fetch", fetch_channel)

    assert run("openxwa", "install", "--yes") == 0
    assert urls == [openxwa.RELEASES_URL + "/latest"]
    assert "no command-line importer" in capsys.readouterr().err
    assert run("openxwa", "import") == 1
    assert "Get a build that has it" in capsys.readouterr().err
    assert run("openxwa", "install", "--yes", "--channel", "development") == 0
    os.utime(root / "OpenXWA/1.0", (2**31, 2**31))
    assert [build.version for build in openxwa.builds(root)] == ["abc1234", "1.0"]
    capsys.readouterr()
    assert run("openxwa", "import") == 0
    output = capsys.readouterr()
    assert (root / "OpenXWA/abc1234/tools/arguments").is_file()
    assert "newer build" not in output.err
    assert run("play", "--show-command") == 0
    assert "abc1234/game/OpenXWA" in capsys.readouterr().out


def test_newer_build(github, tmp_path):
    assert openxwa.newer_build(openxwa.Build("abc1234", tmp_path)) is None
    assert openxwa.newer_build(openxwa.Build("old", tmp_path)) == "abc1234"


def test_newer_build_of_the_same_kind(tmp_path, monkeypatch):
    newest = {"stable": SimpleNamespace(version="0.2.0"), "development": SimpleNamespace(version="8332027")}
    monkeypatch.setattr(openxwa, "latest", newest.get)
    assert openxwa.newer_build(openxwa.Build("0.1.0", tmp_path)) == "0.2.0"
    assert openxwa.newer_build(openxwa.Build("1234567", tmp_path)) == "8332027"


def test_play_starts_the_build_that_was_played_last(run, tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    make_game(root / "vanilla")
    for number, version in enumerate(("0.1.0", "abc1234", "def5678"), 1):
        for name in ("game/OpenXWA", "tools/xwa_mod_import"):
            path = root / "OpenXWA" / version / name
            path.parent.mkdir(parents=True)
            path.touch()
        os.utime(root / "OpenXWA" / version, (number, number))
    started = []
    monkeypatch.setattr(openxwa, "play", lambda command: started.append(Path(command[0]).parts[-3]))
    monkeypatch.setenv("DISPLAY", ":0")
    assert run("play") == run("play", "--build", "0.1.0") == run("play") == 0
    assert run("play", "--build", "abc1234", "--show-command") == 0     # nothing was played
    assert run("play") == 0
    assert started == ["def5678", "0.1.0", "0.1.0", "0.1.0"]
    assert run("play", "--build", "9") == 1 and "Installed are: 0.1.0, def5678, abc1234" in capsys.readouterr().err
    assert run("remove", "0.1.0", "--yes") == run("play") == 0
    assert started[-1] == "def5678"


def test_failing_importer(github, run, tmp_path, monkeypatch, capsys):
    make_game(tmp_path / "root/vanilla")
    install_mod(tmp_path / "root")
    assert run("openxwa", "install", "--yes") == 0
    monkeypatch.setenv("IMPORT_CODE", "2")
    assert run("openxwa", "import") == 1
    err = capsys.readouterr().err
    assert "exit code 2" in err and "mods/mod-a-1.0/import.log" in err


def test_without_a_display(github, run, tmp_path, monkeypatch, capsys):
    """Over SSH, the real importer said "No available video device"."""
    make_game(tmp_path / "root/vanilla")
    install_mod(tmp_path / "root")
    assert run("openxwa", "install", "--yes") == 0
    driver = tmp_path / "root/OpenXWA/abc1234/tools/driver"
    assert run("openxwa", "import") == 0
    assert driver.read_text() == "offscreen\n" and "no display" in capsys.readouterr().err
    for name, expected in (("WAYLAND_DISPLAY", ""), ("SDL_VIDEO_DRIVER", "kmsdrm")):
        monkeypatch.setenv(name, "kmsdrm")
        assert run("openxwa", "import") == 0
        assert driver.read_text() == expected + "\n" and "no display" not in capsys.readouterr().err


def test_an_unfinished_import_goes_on(github, run, tmp_path, capsys):
    make_game(tmp_path / "root/vanilla")
    install_mod(tmp_path / "root")
    assert run("openxwa", "install", "--yes") == 0
    target = tmp_path / "data/TotallyOpen/OpenXWA/mods/mod-a-1.0"
    arguments = tmp_path / "root/OpenXWA/abc1234/tools/arguments"
    target.mkdir(parents=True)
    (target / "mod.yaml").write_text('name: "Mod A"\ncomplete: false\n')
    assert run("openxwa", "import") == 0
    assert "--replace" in arguments.read_text() and "wasn't finished" in capsys.readouterr().err
    (target / "mod.yaml").write_text('name: "Mod A"\ncomplete: true\n')
    assert run("openxwa", "import") == 1
    (target / "mod.yaml").unlink()
    (target / "own.txt").touch()
    assert run("openxwa", "import") == 1


def test_which_mod(run, github, tmp_path, capsys):
    root = tmp_path / "root"
    make_game(root / "vanilla")
    assert run("openxwa", "import") == 1
    assert "openxwa install" in capsys.readouterr().err
    assert run("openxwa", "install", "--yes") == 0
    assert run("openxwa", "import") == 1
    assert "No mod is installed" in capsys.readouterr().err
    install_mod(root, "Mod-A")
    install_mod(root, "Mod-B")
    assert run("openxwa", "import") == 1
    assert "Mod-A, Mod-B" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["../escape", "/tmp/xwa-drydock-escape"])
def test_hostile_archive(github, run, tmp_path, name):
    github["openxwa-abc1234-linux-x86_64-release.tar.xz"] = archive("", {name: "x", "top/OpenXWA": "x"})
    assert run("openxwa", "install", "--yes") == 1
    assert not list((tmp_path / "root").glob("OpenXWA/*"))
    assert not list((tmp_path / "root").glob(".OpenXWA*"))
    assert not list(tmp_path.rglob("escape"))


def test_release_without_tools_or_linux():
    def data(*names):
        return json.dumps({"assets": [{"name": name, "browser_download_url": "https://x/"} for name in names]}).encode()

    release = openxwa.parse_release(data("openxwa-0.0.17-linux-x86_64-release.tar.xz"))
    assert (release.version, release.tools, release.game.sha256) == ("0.0.17", None, "")
    with pytest.raises(XwaError, match="Linux"):
        openxwa.parse_release(data("openxwa-1-windows-x86_64-release.zip"))
    with pytest.raises(XwaError, match="being published"):
        openxwa.parse_release(data("openxwa-new-linux-x86_64-release.tar.xz", "openxwa-old-tools-linux-x86_64.tar.xz"))
    with pytest.raises(XwaError, match="can't be read"):
        openxwa.parse_release(b"[]")


def test_no_space(github, tmp_path, monkeypatch):
    monkeypatch.setattr(openxwa.disk, "free_space", lambda _: 10)
    with pytest.raises(XwaError, match="space"):
        openxwa.install(openxwa.latest("development"), tmp_path, Reporter(quiet=True))


SLOW_IMPORTER = """#!/bin/sh
log="$4/import.log"
sleep 0.1
echo "Importing" > "$log"
for step in "Restoring 8-bit textures" "Converting models" "A new step"; do
  echo "== $step" >> "$log"; echo "a detail" >> "$log"; echo "chatter"; sleep 0.15
done
echo "the GPU failed" >&2
exit $IMPORT_CODE
"""


@pytest.mark.parametrize("code", ["0", "3"])
def test_steps_of_an_import(tmp_path, monkeypatch, capsys, code):
    importer, target = tmp_path / "importer", tmp_path / "mod"
    importer.write_text(SLOW_IMPORTER)
    importer.chmod(0o755)
    target.mkdir()
    (target / "import.log").write_text("== Finishing\n")     # of an earlier import
    monkeypatch.setenv("IMPORT_CODE", code)
    monkeypatch.setattr(openxwa, "_POLL_SECONDS", 0.02)
    command = [str(importer), "a", "b", "c", str(target)]
    if code == "0":
        openxwa.run_import(command, target, Reporter())
    else:
        with pytest.raises(XwaError, match=r"(?s)exit code 3.*the GPU failed.*import\.log"):
            openxwa.run_import(command, target, Reporter())
    err = capsys.readouterr().err
    ahead, _, after = err.partition("\n\n")
    assert [line.split(None, 1)[1] for line in ahead.splitlines()[1:]] == list(openxwa.STEPS)
    done = [line.split("  ")[1:] for line in after.splitlines() if line.startswith("  done")]
    assert [" ".join(line).split() for line in done][0][:5] == ["done", "2", "Restoring", "8-bit", "textures"]
    assert len(done) == (3 if code == "0" else 2)
    assert "Finishing" not in after and "chatter" not in err and ("The import took 0:00" in err) == (code == "0")


def test_ctrl_c_waits_for_the_importer(tmp_path, monkeypatch, capsys):
    importer = tmp_path / "importer"
    importer.write_text("#!/bin/sh\nsleep 0.3\ntouch \"$1\"\n")
    importer.chmod(0o755)

    def interrupt(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(openxwa._Steps, "update", interrupt)
    monkeypatch.setattr(openxwa, "_POLL_SECONDS", 0.02)
    with pytest.raises(KeyboardInterrupt):
        openxwa.run_import([str(importer), str(tmp_path / "stopped")], tmp_path, Reporter())
    assert (tmp_path / "stopped").exists() and "Stopping" in capsys.readouterr().err


def test_duration():
    assert [openxwa._duration(value) for value in (0, 75.9, 3600, 4884)] == ["0:00", "1:15", "1:00:00", "1:21:24"]


def test_play(github, run, tmp_path, capsys, monkeypatch):
    root, mods = tmp_path / "root", tmp_path / "data/TotallyOpen/OpenXWA/mods"
    make_game(root / "vanilla")
    assert run("play") == 1
    github["openxwa-abc1234-linux-x86_64-release.tar.xz"] = archive(
        "o", {"OpenXWA": "#!/bin/sh\necho \"$@\" > \"$(dirname \"$0\")/played\"\nexit ${PLAY_CODE:-0}\n"})
    assert run("openxwa", "install", "--yes") == 0
    played = root / "OpenXWA/abc1234/game/played"
    (mods / "a mod").mkdir(parents=True)
    (mods / "a mod/mod.yaml").write_text("complete: true\n")
    capsys.readouterr()
    assert run("play", "A Mod") == 0        # no display: the command is shown, ready to paste
    output = capsys.readouterr()
    assert f"'{mods / 'a mod'}'" in output.out and "no display" in output.err and not played.exists()
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert run("play", "a mod", "--show-command") == 0 and not played.exists()
    assert run("play", "a mod") == 0
    assert played.read_text() == f"--game-data {root / 'vanilla'} --mod {mods / 'a mod'}\n"
    assert run("play") == 0
    assert played.read_text() == f"--game-data {root / 'vanilla'}\n"
    monkeypatch.setenv("PLAY_CODE", "3")
    capsys.readouterr()
    assert run("play") == 1 and "diagnostics" in capsys.readouterr().err
    assert run("play", "none") == 1 and "Imported are: a mod" in capsys.readouterr().err
