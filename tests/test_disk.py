import errno
import os
import socket

import pytest

from xwa_drydock import disk
from xwa_drydock.errors import XwaError
from xwa_drydock.ui import Reporter


class Recorder(Reporter):
    def __init__(self):
        super().__init__(quiet=True)
        self.calls = []

    def progress(self, label, done, total):
        self.calls.append((label, done, total))


@pytest.fixture
def source(tmp_path):
    source = tmp_path / "source"
    (source / "Sub/Deep").mkdir(parents=True)
    (source / "empty").mkdir()
    (source / "a.bin").write_bytes(os.urandom(100_000))
    (source / "Sub/Deep/b.txt").write_text("b")
    (source / "zero").touch()
    return source


def copy(source, target):
    recorder = Recorder()
    disk.copy_tree(source, target, recorder, "Copying")
    return recorder.calls


def content(root):
    return {str(p.relative_to(root)): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


def test_free_space(tmp_path, monkeypatch):
    seen = []
    statvfs = os.statvfs
    monkeypatch.setattr(os, "statvfs", lambda path: seen.append(str(path)) or statvfs(path))
    assert disk.free_space(tmp_path / "not/yet/there") > 0
    assert seen[-1] == str(tmp_path)
    (tmp_path / "file").touch()
    assert disk.free_space(tmp_path / "file/x") > 0
    monkeypatch.chdir(tmp_path)
    assert disk.free_space("relative/path") > 0
    assert seen[-1] == str(tmp_path)


def test_tree_size(source):
    assert disk.tree_size(source) == 100_001
    (source / "link").symlink_to("a.bin")
    (source / "dangling").symlink_to("none")
    (source / "folder").symlink_to(source)
    assert disk.tree_size(source) == 200_001


def test_supports_reflink_leaves_nothing(tmp_path):
    assert disk.supports_reflink(tmp_path) in (True, False)
    assert os.listdir(tmp_path) == []
    assert disk.supports_reflink(tmp_path / "missing") is False


def test_copy(source, tmp_path):
    target = tmp_path / "target"
    os.chmod(source / "a.bin", 0o444)
    os.chmod(source / "Sub", 0o555)
    for path in (source / "a.bin", source / "Sub/Deep/b.txt", source / "Sub/Deep", source / "Sub", source):
        os.utime(path, ns=(1_000_000_000_000_000_001, 1_100_000_000_123_456_789))
    calls = copy(source, target)
    assert content(target) == content(source)
    for path in ("", "a.bin", "Sub", "Sub/Deep", "Sub/Deep/b.txt"):
        assert (target / path).stat().st_mtime_ns == 1_100_000_000_123_456_789
    assert (target / "a.bin").stat().st_mode & 0o777 == 0o644
    assert (target / "Sub").stat().st_mode & 0o777 == 0o755
    assert (target / "a.bin").stat().st_ino != (source / "a.bin").stat().st_ino
    assert calls[-1] == ("Copying", 100_001, 100_001)
    assert [call[1] for call in calls] == sorted({call[1] for call in calls})


@pytest.mark.parametrize("code", [errno.EXDEV, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOTTY])
def test_copy_without_help_from_the_kernel(source, tmp_path, monkeypatch, code):
    def fail(*args):
        raise OSError(code, os.strerror(code))
    monkeypatch.setattr(disk.fcntl, "ioctl", fail)
    monkeypatch.setattr(os, "copy_file_range", fail, raising=False)
    monkeypatch.setattr(disk, "_CHUNK", 7000)
    calls = copy(source, tmp_path / "target")
    assert content(tmp_path / "target") == content(source)
    assert len(calls) > 10 and calls[-1][1] == 100_001


@pytest.mark.skipif(not hasattr(os, "copy_file_range"), reason="this Python lacks it")
def test_copy_file_range_that_stops_early(source, tmp_path, monkeypatch):
    real, count = os.copy_file_range, []

    def once(reader, writer, size):
        count.append(1)
        return real(reader, writer, 1000) if len(count) == 1 else 0
    monkeypatch.setattr(disk, "_clone", lambda *args: False)
    monkeypatch.setattr(os, "copy_file_range", once)
    copy(source, tmp_path / "target")
    assert content(tmp_path / "target") == content(source)


def test_copy_uses_reflinks(source, tmp_path, monkeypatch):
    def clone(target, request, reader):
        assert request == 0x40049409
        os.write(target, os.pread(reader, 1_000_000, 0))
    monkeypatch.setattr(disk.fcntl, "ioctl", clone)
    monkeypatch.setattr(disk, "_copy_data", None)
    assert copy(source, tmp_path / "target")[-1][1] == 100_001
    assert content(tmp_path / "target") == content(source)


def test_full_disk(source, tmp_path, monkeypatch):
    def fail(*args):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(disk, "_clone", lambda *args: False)
    monkeypatch.setattr(os, "copy_file_range", fail, raising=False)
    monkeypatch.setattr(os, "write", fail)
    with pytest.raises(XwaError, match="No space left"):
        copy(source, tmp_path / "target")
    assert (tmp_path / "target").is_dir()


def test_file_links_become_files(source, tmp_path):
    (tmp_path / "elsewhere").write_text("content")
    (source / "link").symlink_to("../elsewhere")
    copy(source, tmp_path / "target")
    assert not (tmp_path / "target/link").is_symlink()
    assert (tmp_path / "target/link").read_text() == "content"


def test_what_cannot_be_copied(source, tmp_path):
    (source / "folderlink").symlink_to("Sub")
    (source / "dangling").symlink_to("none")
    (source / "loop").symlink_to("loop")
    os.mkfifo(source / "Sub/pipe")
    (source / "pipelink").symlink_to("Sub/pipe")
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(source / "sock"))
        with pytest.raises(XwaError) as error:
            copy(source, tmp_path / "target")
    for name in ("folderlink", "dangling", "loop", "Sub/pipe", "pipelink", "sock"):
        assert f"{source / name}:" in str(error.value)
    assert not (tmp_path / "target").exists()


def test_refused_targets(source, tmp_path):
    (tmp_path / "exists").mkdir()
    (tmp_path / "dangling").symlink_to("none")
    (tmp_path / "alias").symlink_to(source)
    for target in (source, source / "new", source / "Sub/new", tmp_path / "exists", tmp_path / "dangling",
                   tmp_path / "alias/new"):
        with pytest.raises(XwaError):
            copy(source, target)
    with pytest.raises(XwaError):
        copy(tmp_path / "missing", tmp_path / "target")
    copy(source, tmp_path / "source2")    # a sibling with the same start isn't inside


def test_a_python_without_copy_file_range(source, tmp_path, monkeypatch):
    monkeypatch.delattr(os, "copy_file_range", raising=False)
    disk.copy_tree(source, tmp_path / "copy", Reporter(quiet=True), "Copying")
    names = [path.relative_to(source) for path in source.rglob("*") if path.is_file()]
    assert names and all((tmp_path / "copy" / name).read_bytes() == (source / name).read_bytes() for name in names)
