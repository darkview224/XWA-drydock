import os
import subprocess
import sys

import pytest

from xwa_drydock import state
from xwa_drydock.errors import XwaError
from xwa_drydock.state import Layer
from xwa_drydock.ui import Reporter


def install(folder, version="1", content="old"):
    folder.mkdir(parents=True)
    (folder / "sub").mkdir()
    (folder / "sub/pilot.plt").write_text(content)
    state.write(folder, [Layer("NEBULA", version, "full")])
    return folder


def names(root):
    return sorted(path.name for path in root.iterdir() if path.name != state.LOCK_FILE)


def recover(root):
    reporter = Reporter(quiet=True)
    with state.lock(root):
        state.recover(root, reporter)
    return reporter


def test_write_and_read(tmp_path):
    layers = [Layer("NEBULA", "1", "full", "n.zip", "ab", True, ["CORE"], "2025-06-01"), Layer("SPARK", "2", "add-on")]
    state.write(tmp_path, layers)
    installed = state.read(tmp_path)
    assert installed.layers == layers
    assert installed.current == layers[0]
    assert [path.name for path in tmp_path.iterdir()] == [state.STATE_FILE]


@pytest.mark.parametrize("text", [
    "", "{", "[]", "null", "{}", '{"layers": []}', '{"layers": 5}', '{"layers": [1]}', '{"layers": [{"mod_id": "A"}]}',
    '{"layers": [{"mod_id": 1, "version": "1", "kind": "full"}]}', "[" * 100_000, "\xff\xfe",
    '{"layers": [{"mod_id": "A", "version": "1", "kind": "full", "components": 3}]}',
])
def test_damaged_records_are_none(tmp_path, text):
    (tmp_path / state.STATE_FILE).write_bytes(text.encode("latin-1"))
    assert state.read(tmp_path) is None


def test_unknown_keys_are_ignored_and_incomplete_folders_are_none(tmp_path):
    (tmp_path / state.STATE_FILE).write_text(
        '{"new": 1, "layers": [{"mod_id": "A", "version": "1", "kind": "full", "new": 2}]}')
    assert state.read(tmp_path).current.mod_id == "A"
    (tmp_path / state.MARKER_FILE).touch()
    assert state.read(tmp_path) is None
    assert state.read(tmp_path / "missing") is None


def test_scan(tmp_path):
    assert state.scan(tmp_path / "missing") == []
    install(tmp_path / "B")
    install(tmp_path / "A.before-20250601-120000")
    install(tmp_path / ".hidden")
    (tmp_path / "other").mkdir()
    (tmp_path / "file").touch()
    assert [(entry.folder.name, entry.is_backup) for entry in state.scan(tmp_path)] == [
        ("A.before-20250601-120000", True), ("B", False)]


def test_lock_is_exclusive_between_processes_and_released(tmp_path):
    root = tmp_path / "new/root"
    code = "import sys; from pathlib import Path; from xwa_drydock import state\n" \
           "with state.lock(Path(sys.argv[1])): print('got it')"
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}

    def other():
        return subprocess.run([sys.executable, "-c", code, root], env=environment, capture_output=True, text=True)

    with state.lock(root):
        with pytest.raises(XwaError, match="Another xwa-drydock"), state.lock(root):
            pass
        assert "Another xwa-drydock" in other().stderr
    assert other().stdout == "got it\n"


def test_swap_in_new_replace_and_keep(tmp_path):
    target = tmp_path / "NEBULA"
    for version, keep in (("1", False), ("2", False), ("3", True)):
        work = state.new_work_folder(tmp_path, "NEBULA")
        built = install(work / "NEBULA", version, version)
        backup = state.swap_in(built, target, keep=keep)
        state.discard(work)
        assert state.read(target).current.version == version
    assert names(tmp_path) == ["NEBULA", backup.name]
    assert state.read(backup).current.version == "2"
    assert state.read(backup).is_backup


def test_swap_in_puts_the_old_folder_back_when_it_fails(tmp_path):
    target = install(tmp_path / "NEBULA")
    with pytest.raises(FileNotFoundError):
        state.swap_in(tmp_path / "missing", target)
    assert names(tmp_path) == ["NEBULA"]
    assert (target / "sub/pilot.plt").read_text() == "old"


KILL = """
import os, shutil, sys
from pathlib import Path
from xwa_drydock import state
root, keep, point = Path(sys.argv[1]), sys.argv[2] == "keep", int(sys.argv[3])
calls = 0
def counted(real):
    def call(*args, **options):
        global calls
        calls += 1
        if calls == point:
            os._exit(9)
        return real(*args, **options)
    return call
with state.lock(root):
    work = state.new_work_folder(root, "NEBULA")
    built = work / "NEBULA"
    shutil.copytree(root / "NEBULA", built)
    (built / "sub/pilot.plt").write_text("new")
    state.write(built, [state.Layer("NEBULA", "2", "full")])
    for name in ("rename", "unlink", "rmdir", "open", "replace"):
        setattr(os, name, counted(getattr(os, name)))
    state.swap_in(built, root / "NEBULA", keep=keep)
    state.discard(work)
"""


@pytest.mark.parametrize("keep", ["keep", "replace"])
def test_a_kill_at_any_point_leaves_a_complete_folder(tmp_path, keep):
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    seen = set()
    for point in range(1, 100):
        root = tmp_path / str(point)
        install(root / "NEBULA")
        code = subprocess.run([sys.executable, "-c", KILL, root, keep, str(point)], env=environment).returncode
        recover(root)
        recover(root)
        installed = state.read(root / "NEBULA")
        content = (root / "NEBULA/sub/pilot.plt").read_text()
        assert (installed.current.version, content) in {("1", "old"), ("2", "new")}
        others = [name for name in names(root) if name != "NEBULA"]
        # Only an empty folder, killed between removing the marker and the folder itself, may stay.
        empty = [name for name in others if ".partial-" in name or ".previous-" in name]
        assert all(not any((root / name).iterdir()) for name in empty)
        backups = [name for name in others if name not in empty]
        assert len(backups) == (1 if keep == "keep" and content == "new" else 0)
        for name in backups:
            assert state.read(root / name).is_backup
            assert (root / name / "sub/pilot.plt").read_text() == "old"
        seen.add(content)
        if code == 0:
            break
    assert code == 0
    assert seen == {"old", "new"}


def test_recover_leaves_folders_that_are_not_ours(tmp_path):
    install(tmp_path / "GOOD")
    (tmp_path / "BROKEN").mkdir()
    for name in (".A.partial-1a", ".A.previous-1a", ".GOOD.previous-1b", ".other"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "file").touch()
    install(tmp_path / ".BROKEN.previous-1c")
    before = names(tmp_path)
    reporter = recover(tmp_path)
    assert names(tmp_path) == before
    assert len(reporter.warnings) == 4


def test_a_half_deleted_previous_folder_never_comes_back(tmp_path):
    previous = install(tmp_path / ".NEBULA.previous-1a")
    (previous / state.MARKER_FILE).touch()
    recover(tmp_path)
    assert names(tmp_path) == []


def test_recover_goes_on_when_something_cannot_be_deleted(tmp_path, monkeypatch):
    work = state.new_work_folder(tmp_path, "NEBULA")
    def refuse(folder):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(state, "discard", refuse)
    assert "Permission denied" in recover(tmp_path).warnings[0]
    assert work.is_dir()


def test_interrupted_lists_only_ours(tmp_path):
    work = state.new_work_folder(tmp_path, "NEBULA")
    previous = install(tmp_path / ".NEBULA.previous-1a")
    (tmp_path / ".X.partial-1a").mkdir()
    assert set(state.interrupted(tmp_path)) == {work, previous}
    assert state.interrupted(tmp_path / "missing") == []


def test_recover_removes_empty_work_folders(tmp_path):
    (tmp_path / ".Mod.partial-0a1b2c3d").mkdir()
    (tmp_path / ".Mod.previous-0a1b2c3d").mkdir()
    (tmp_path / ".Mod.other").mkdir()
    state.recover(tmp_path, Reporter(quiet=True))
    assert [path.name for path in tmp_path.iterdir()] == [".Mod.other"]
