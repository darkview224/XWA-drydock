import os

import pytest

from fakes import make_game
from xwa_drydock import config, disk, gog, state, workflow
from xwa_drydock.errors import XwaError
from xwa_drydock.ui import Reporter

FIND_TARGET = 'case "$*" in *--version*) echo "innoextract 0.0"; exit 0;; esac\n' \
              'while [ $# -gt 1 ]; do [ "$1" = -d ] && target="$2"; shift; done\n'


@pytest.fixture
def quiet():
    return Reporter(quiet=True)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """Puts a shell script named innoextract on PATH. $target and $1 are the folder and the installer."""
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")

    def write(script):
        program = folder / "innoextract"
        program.write_text("#!/bin/sh\n" + FIND_TARGET + script)
        program.chmod(0o755)
    return write


@pytest.fixture
def installer(tmp_path):
    path = tmp_path / "in" / "setup game.exe"
    path.parent.mkdir()
    path.write_bytes(b"installer")
    return path


@pytest.fixture
def settings(tmp_path):
    return config.Config(root=tmp_path / "root", path=tmp_path / "config.json")


def test_missing_innoextract(tmp_path, monkeypatch, installer, quiet, settings):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(XwaError, match="brew install innoextract"):
        workflow.extract_game(installer, settings, quiet)
    assert not settings.root.exists()


def test_version(fake):
    fake("exit 1")
    assert gog.innoextract_version(gog.find_innoextract()) == "innoextract 0.0"
    assert gog.innoextract_version("/does/not/exist") == ""


def test_options(tmp_path, fake, installer, quiet):
    fake('echo "$1" > "$target/name"')
    target = tmp_path / "out"
    target.mkdir()
    gog.extract(installer, target, quiet)
    assert (target / "name").read_text() == f"{installer}\n"


@pytest.mark.parametrize("inside", ["", "/app", "/app/Game Folder"])
def test_extract_finds_the_game(tmp_path, fake, installer, quiet, settings, inside):
    source = make_game(tmp_path / "source")
    fake(f'mkdir -p "$target{inside}" "$target/tmp"; cp -r "{source}/." "$target{inside}"')
    folder = workflow.extract_game(installer, settings, quiet)
    assert folder == settings.root / "vanilla"
    assert (folder / "XWINGALLIANCE.EXE").is_file()
    assert config.load(settings.path).vanilla == folder
    assert sorted(path.name for path in settings.root.iterdir()) == [state.LOCK_FILE, "vanilla"]
    assert installer.read_bytes() == b"installer"
    with pytest.raises(XwaError, match="already there"):
        workflow.extract_game(installer, settings, quiet)


@pytest.mark.parametrize("script, message", [
    ('echo x > "$target/f"; echo "Setup is broken" >&2; exit 3', r"exit code 3\).\n  Setup is broken$"),
    ('echo "Unexpected setup data version: 9.9" >&2; exit 2', "newer innoextract than innoextract 0.0"),
    ('head -c 100000 /dev/urandom; printf "\\033[31mlast words"; exit 1', "last words"),
    ("kill -9 $$", "signal 9"),
    ('echo x > "$target/f"', "isn't in it"),
])
def test_failures_leave_nothing(fake, installer, quiet, settings, script, message):
    fake(script)
    with pytest.raises(XwaError, match=message) as error:
        workflow.extract_game(installer, settings, quiet)
    assert "\033" not in str(error.value)
    assert len(str(error.value)) < 6000
    assert [path.name for path in settings.root.iterdir()] == [state.LOCK_FILE]
    assert not settings.path.exists()


def test_a_wrong_version_is_refused(tmp_path, fake, installer, quiet, settings):
    source = make_game(tmp_path / "source", version="2.00.00")
    fake(f'cp -r "{source}/." "$target"')
    with pytest.raises(XwaError, match="2.00.00"):
        workflow.extract_game(installer, settings, quiet)
    assert not (settings.root / "vanilla").exists()


def test_space_counts_the_parts(fake, installer, quiet, settings, monkeypatch):
    fake("exit 0")
    (installer.parent / "setup game-1.bin").write_bytes(b"x" * 91)
    (installer.parent / "another-1.bin").write_bytes(b"x" * 500)
    assert gog.installer_size(installer) == 100
    monkeypatch.setattr(disk, "free_space", lambda path: 299)
    with pytest.raises(XwaError, match="300 B, and 299 B is free"):
        workflow.extract_game(installer, settings, quiet)
    assert not settings.root.exists()


def test_ctrl_c_stops_innoextract(tmp_path, fake, installer, settings, monkeypatch):
    fake('echo $$ > "$target/../../pid"; exec sleep 60')
    monkeypatch.setattr(gog, "_POLL_SECONDS", 0.5)

    class Impatient(Reporter):
        def progress(self, label, done, total):
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        workflow.extract_game(installer, settings, Impatient(quiet=True))
    with pytest.raises(ProcessLookupError):
        os.kill(int((settings.root / "pid").read_text()), 0)
    assert sorted(path.name for path in settings.root.iterdir()) == [state.LOCK_FILE, "pid"]


def test_the_real_program_refuses_other_files(tmp_path, installer, quiet):
    try:
        gog.find_innoextract()
    except XwaError:
        pytest.skip("innoextract isn't installed")
    with pytest.raises(XwaError, match="newer innoextract"):
        gog.extract(installer, tmp_path, quiet)
