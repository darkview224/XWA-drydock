import json
from pathlib import Path

import pytest

from xwa_drydock import config
from xwa_drydock.errors import XwaError


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", config.LIST_URL_VARIABLE):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def test_defaults_without_a_file(home):
    loaded = config.load()
    assert loaded.root == home / "Games/xwing-alliance"
    assert loaded.vanilla is None
    assert loaded.vanilla_folder == loaded.root / "vanilla"
    assert loaded.catalogue_url == config.DEFAULT_LIST_URL
    assert loaded.path == home / ".config/xwa-drydock/config.json"
    assert list(home.iterdir()) == []


def test_xdg_folders(monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", "/c")
    monkeypatch.setenv("XDG_CACHE_HOME", "relative")
    assert config.config_file() == Path("/c/xwa-drydock/config.json")
    assert config.cache_dir() == Path("~/.cache/xwa-drydock").expanduser()


def test_save_and_load(home):
    first = config.Config(home / "r", home / "v", "http://list.test/a.json")
    config.save(first)
    assert config.load() == first
    assert [path.name for path in first.path.parent.iterdir()] == ["config.json"]


def test_save_leaves_defaults_out_and_keeps_unknown_keys(home):
    path = home / "my.json"
    path.write_text('{"other": 1, "root": "~/x"}')
    loaded = config.load(path)
    assert loaded.root == home / "x"
    loaded.root = config.Config().root
    config.save(loaded)
    assert json.loads(path.read_text()) == {"other": 1}


def test_overrides_are_not_remembered(home, monkeypatch):
    monkeypatch.setenv(config.LIST_URL_VARIABLE, "http://env.test/")
    monkeypatch.chdir(home)
    stored = config.load()
    assert config.with_overrides(stored).catalogue_url == "http://env.test/"
    used = config.with_overrides(stored, root="here/../there", list_url="http://option.test/")
    assert (used.root, used.catalogue_url) == (home / "there", "http://option.test/")
    config.remember_vanilla(used.path, home / "v")
    assert json.loads(used.path.read_text()) == {"vanilla": str(home / "v")}


@pytest.mark.parametrize("text", ["{", "[]", '{"root": 1}', '{"vanilla": "relative"}', "\xff"])
def test_bad_files_are_named(home, text):
    path = home / "bad.json"
    path.write_bytes(text.encode("latin-1"))
    with pytest.raises(XwaError, match="bad.json"):
        config.load(path)
