import functools
import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading

import pytest

from fakes import group, item, make_game, make_package, make_zip
from xwa_drydock import catalogue, config, disk, engine, game, state, workflow
from xwa_drydock.errors import DownloadError, PackageError, XwaError
from xwa_drydock.resolve import chain, find
from xwa_drydock.ui import Reporter


class _Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *arguments):
        pass


def snapshot(folder):
    """Every path with its content and time."""
    return {str(path.relative_to(folder)): (path.read_bytes() if path.is_file() else None, path.lstat().st_mtime_ns)
            for path in sorted(folder.rglob("*"))}


def installed_snapshot(root):
    """Everything in the root apart from the lock file and downloads."""
    return {name: value for name, value in snapshot(root).items()
            if not name.startswith(("downloads", state.LOCK_FILE))}


class World:
    """A mod list on a local server, an untouched game, and settings that use them."""

    def __init__(self, folder, url):
        self.folder, self.url = folder, url
        self.server = folder / "server"
        self.server.mkdir()
        self.packages = folder / "packages"
        self.vanilla = make_game(folder / "game")
        self.root = folder / "root"
        self.config_file = folder / "config.json"
        self.config = config.Config(self.root, self.vanilla, f"{url}/list.json", self.config_file)
        config.save(self.config)
        self.reporter = Reporter(quiet=True, assume_yes=True)
        self.mods = {"list": [], "pack": []}
        self.changes = 0
        self._add_mods()

    def add(self, mod_id, version, file_name, needs=("", ""), *, data=None, where="list", hashed=True, plain=False,
            groups=None, components=None, **options):
        path = self.server / file_name
        if data is None:
            make_package(path, groups or [], components or {}, **options)
        else:
            path.write_bytes(data)
        entry = {
            "Version": version, "Date": f"2025-06-{len(list(self.server.glob('*.zip'))):02}T10:00:00",
            "InstallerFileName": file_name, "PrerequisiteModId": needs[0], "PrerequisiteVersion": needs[1],
            "InstallerFileSHA256": hashlib.sha256(path.read_bytes()).hexdigest() if hashed else "",
            "IsPlainZip": plain, "Sources": [{"SourceName": "local", "Url": f"{self.url}/"}],
        }
        mods = self.mods[where]
        mod = next((mod for mod in mods if mod["ModId"] == mod_id), None)
        if mod is None:
            mod = {"ModId": mod_id, "Name": f"The {mod_id.title()} Mod", "Versions": []}
            mods.append(mod)
        mod["Versions"].append(entry)
        self.publish()

    def publish(self):
        (self.server / "list.json").write_text(json.dumps({"Mods": self.mods["list"], "ModPacks": ["pack.json"]}))
        (self.server / "pack.json").write_text(json.dumps({"mods": self.mods["pack"]}))
        # The server tells changes apart by whole seconds.
        self.changes += 1
        for name in ("list.json", "pack.json"):
            os.utime(self.server / name, (self.changes * 10, self.changes * 10))

    def _add_mods(self):
        self.add("NEBULA", "1.0", "nebula_full_10.zip", groups=[
            group([item("CORE", fixed=True), item("EXTRA", selected=False)], name="Main"),
            group([item("RED"), item("BLUE", selected=False)], name="Colour", switch=True)],
            components={"CORE": {"FlightModels/Station.opt": "station 1", "nebula.txt": "1.0\r\n",
                                 "script.txt": 'AppendLine Shiplist.txt "nebula ship"\r\n'},
                        "EXTRA": {"extra.txt": "extra"}, "RED": {"colour.txt": "red"}, "BLUE": {"colour.txt": "blue"}})
        self.add("NEBULA", "1.1", "nebula_upd_11.zip", ("NEBULA", "1.0"), groups=[group([item("FIX")])],
                 components={"FIX": {"flightmodels/STATION.OPT": "station 1.1", "script.txt": "DeleteFile nebula.txt"}},
                 requirements=[{"Name": "Nebula 1.0", "FileName": "nebula.txt", "Method": "OneLineMustExist",
                                "Parameters": ["1.0"]}])
        self.add("COMET", "3", "comet_full_3.zip", ("NEBULA", "1.1"), where="pack", groups=[group([item("TAIL")])],
                 components={"TAIL": {"Missions/tail.tie": "tail"}})
        self.add("COMETFIX", "3a", "comet_fix.zip", ("COMET", "3"), where="pack", hashed=False,
                 groups=[group([item("TAIL"), item("SPARE", selected=False)])],
                 components={"TAIL": {"MISSIONS/TAIL.TIE": "tail fixed"}, "SPARE": {"spare.txt": "x"}})
        self.add("SPARK", "1", "spark_addon_1.zip", ("NEBULA", "1.1"), groups=[group([item("SPARKS")])],
                 components={"SPARKS": {"sparks.txt": "sparks"}})
        self.add("TOOLS", "1", "tools.zip", plain=True, data=make_zip({"bin/tool.exe": "tool", "read me.txt": "x"}))

    def plan(self, text, **options):
        mods = catalogue.load_catalogue(self.config.catalogue_url, self.folder / "cache", reporter=self.reporter)
        return workflow.make_plan(chain(mods, find(mods, text)), self.config, **options)

    def install(self, text, turn_on=(), turn_off=(), **options):
        plan = self.plan(text, **options)
        if plan.installed:
            return plan.installed
        verified = workflow.download_packages([step.version for step in plan.steps], self.root, self.reporter)
        plan = self.plan(text, **options)
        with workflow.open_packages(plan.steps, self.root, verified) as prepared:
            workflow.select(prepared, plan, list(turn_on), list(turn_off))
            return workflow.run_plan(plan, prepared, self.config, self.reporter)

    def layers(self, name):
        return [f"{layer.mod_id} {layer.version}" for layer in state.read(self.root / name).layers]

    def folders(self):
        return sorted(path.name for path in self.root.iterdir() if path.name not in (state.LOCK_FILE, "downloads"))


@pytest.fixture
def world(tmp_path, monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.delenv(config.LIST_URL_VARIABLE, raising=False)
    handler = functools.partial(_Handler, directory=str(tmp_path / "server"))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        yield World(tmp_path, f"http://127.0.0.1:{server.server_port}")
        server.shutdown()


# Plans and full runs

def test_the_whole_chain(world):
    before = snapshot(world.vanilla)
    folder = world.install("cometfix")
    assert folder == world.root / "COMET"
    assert world.folders() == ["COMET", "NEBULA"]
    assert world.layers("NEBULA") == ["NEBULA 1.0", "NEBULA 1.1"]
    assert world.layers("COMET") == ["NEBULA 1.0", "NEBULA 1.1", "COMET 3", "COMETFIX 3a"]
    # New files went into the upper-case folders of the game.
    assert (folder / "MISSIONS/tail.tie").read_text() == "tail fixed"
    assert (folder / "FLIGHTMODELS/Station.opt").read_text() == "station 1.1"
    assert (folder / "SHIPLIST.TXT").read_bytes() == b"original SHIPLIST.TXT\r\nnebula ship\r\n"
    assert not (folder / "nebula.txt").exists()
    assert (world.root / "NEBULA/FLIGHTMODELS/Station.opt").read_text() == "station 1.1"
    assert not (world.root / "NEBULA/MISSIONS/tail.tie").exists()
    assert game.missing_files(folder) == []
    assert "COMETFIX 3a" in (folder / workflow.LOG_FILE).read_text()
    assert [layer.verified for layer in state.read(folder).layers] == [True, True, True, False]
    assert state.read(folder).layers[0].components == ["CORE", "RED"]
    assert "COMETFIX 3a can't be verified" in " ".join(world.reporter.warnings)
    assert snapshot(world.vanilla) == before


def test_later_installs_use_what_is_there(world):
    world.install("NEBULA@1.0")
    plan = world.plan("COMET")
    assert [(step.version.label, step.base.name, step.target.name) for step in plan.steps] == [
        ("NEBULA 1.1", "NEBULA", "NEBULA"), ("COMET 3", "NEBULA", "COMET")]
    world.install("comet")
    assert world.plan("COMET@3").installed == world.root / "COMET"
    assert world.plan("NEBULA").installed == world.root / "NEBULA"
    # It is in the folder, with an update on top.
    assert world.plan("NEBULA@1.0").installed == world.root / "NEBULA"
    assert len(world.plan("COMETFIX").steps) == 1


def test_a_mod_inside_another_one_is_not_installed_itself(world):
    world.install("COMET")
    (world.root / "NEBULA").rename(world.folder / "away")
    assert len(world.plan("NEBULA").steps) == 2


def test_an_addon_keeps_the_folder_usable_as_prerequisite(world):
    world.install("SPARK")
    assert world.layers("NEBULA")[-1] == "SPARK 1"
    assert [step.version.mod_id for step in world.plan("COMET").steps] == ["COMET"]
    assert world.plan("SPARK").installed


def test_a_renamed_folder_still_counts(world):
    world.install("NEBULA")
    (world.root / "NEBULA").rename(world.root / "My game")
    assert world.plan("NEBULA").installed == world.root / "My game"
    world.install("SPARK")
    assert world.folders() == ["My game"]
    (world.root / "Copy").mkdir()
    state.write(world.root / "Copy", state.read(world.root / "My game").layers)
    with pytest.raises(XwaError, match="more than one folder: Copy, My game"):
        world.plan("COMET")


def test_another_version_of_a_prerequisite_is_refused(world):
    world.install("NEBULA")
    world.add("NEBULA", "1.2", "nebula_upd_12.zip", ("NEBULA", "1.1"), groups=[group([item("A")])],
              components={"A": {"a.txt": "a"}})
    world.install("NEBULA")
    with pytest.raises(XwaError, match=r"has NEBULA 1\.2, but COMET 3 needs exactly NEBULA 1\.1.*--root"):
        world.plan("COMET")


def test_an_open_prerequisite_takes_any_version(world):
    world.add("DUST", "1", "dust_full_1.zip", ("NEBULA", ""), groups=[group([item("A")])],
              components={"A": {"a.txt": "a"}})
    world.install("NEBULA@1.0")
    assert [step.version.label for step in world.plan("DUST").steps] == ["DUST 1"]


def test_foreign_folders_are_never_touched(world):
    foreign = world.root / "nebula"
    foreign.mkdir(parents=True)
    (foreign / "mine.txt").write_text("mine")
    before = snapshot(foreign)
    for options in ({}, {"reinstall": True}):
        with pytest.raises(XwaError, match="wasn't installed by this tool"):
            world.plan("NEBULA@1.0", **options)
    assert snapshot(foreign) == before
    assert world.plan("NEBULA@1.0", name="Other").steps[0].target == world.root / "Other"


@pytest.mark.parametrize("name", ["vanilla", "Downloads", "../x", "a/b", ".hidden", "/abs"])
def test_bad_names(world, name):
    with pytest.raises(XwaError):
        world.plan("NEBULA@1.0", name=name)


def test_name_makes_a_separate_folder(world):
    world.install("NEBULA@1.0")
    before = snapshot(world.root / "NEBULA")
    assert world.install("NEBULA@1.1", name="Test") == world.root / "Test"
    assert snapshot(world.root / "NEBULA") == before
    assert world.layers("Test") == ["NEBULA 1.0", "NEBULA 1.1"]
    assert world.plan("NEBULA@1.1", name="test").installed == world.root / "Test"
    with pytest.raises(XwaError, match="--reinstall"):
        world.plan("COMET", name="Test")


def test_reinstall_keeps_the_old_folder(world):
    world.install("NEBULA@1.0")
    pilot = world.root / "NEBULA/ace0.plt"
    pilot.write_text("pilot")
    world.install("NEBULA@1.0", turn_on=["EXTRA", "BLUE"], reinstall=True)
    backup = next(name for name in world.folders() if name.startswith("NEBULA.before-"))
    assert (world.root / backup / "ace0.plt").read_text() == "pilot"
    assert not pilot.exists()
    assert (world.root / "NEBULA/colour.txt").read_text() == "blue"
    assert (world.root / "NEBULA/extra.txt").exists()
    # The backup is not a place to install to or from.
    (world.root / "NEBULA").rename(world.folder / "away")
    assert len(world.plan("NEBULA").steps) == 2


def test_reinstall_of_an_addon_applies_it_again(world):
    world.install("SPARK")
    (world.root / "NEBULA/sparks.txt").unlink()
    world.install("SPARK", reinstall=True)
    assert (world.root / "NEBULA/sparks.txt").exists()
    assert world.layers("NEBULA") == ["NEBULA 1.0", "NEBULA 1.1", "SPARK 1"]
    assert world.folders() == ["NEBULA"]


def test_a_full_successor_replaces_the_folder_it_is_built_from(world):
    world.install("NEBULA")
    world.add("NEBULA", "2", "nebula_full_2.zip", ("NEBULA", "1.1"), groups=[group([item("A")])],
              components={"A": {"a.txt": "a"}})
    world.install("NEBULA")
    assert world.folders() == ["NEBULA"]
    assert world.layers("NEBULA")[-1] == "NEBULA 2"


def test_a_patch_without_prerequisite_makes_a_folder(world):
    world.add("LONE", "1", "lone.zip", groups=[group([item("A")])], components={"A": {"a.txt": "a"}})
    assert world.install("LONE") == world.root / "LONE"
    assert not (world.vanilla / "a.txt").exists()


def test_plain_zips(world):
    folder = world.install("TOOLS")
    assert (folder / "bin/tool.exe").read_text() == "tool"
    assert not (folder / "XWINGALLIANCE.EXE").exists()
    assert state.read(folder).current.kind == workflow.PLAIN_ZIP
    assert workflow.verify_folder(folder, world.config).problems == []
    world.add("KIT", "1", "kit.zip", plain=True, groups=[group([item("A")])], components={"A": {"a.txt": "a"}})
    assert (world.install("KIT") / "XWINGALLIANCE.EXE").exists()


@pytest.mark.parametrize("plain", [True, False])
def test_a_file_that_is_no_zip(world, plain):
    world.add("PAGE", "1", "page.zip", plain=plain, data=b"<html>", hashed=False)
    with pytest.raises(PackageError, match="isn't a zip file"):
        world.install("PAGE")
    assert world.folders() == []


def test_a_wrong_hash_stops(world):
    with open(world.server / "nebula_full_10.zip", "ab") as file:
        file.write(b"x")
    with pytest.raises(DownloadError):
        world.install("NEBULA")
    assert world.folders() == []


def test_no_vanilla_yet(world):
    world.config.vanilla = None
    with pytest.raises(XwaError, match="xwa-drydock extract"):
        world.plan("NEBULA")
    make_game(world.root / "vanilla")
    assert world.plan("NEBULA").steps[0].base == world.root / "vanilla"


# Selections

def test_keys_can_be_for_a_prerequisite(world):
    world.install("COMETFIX", turn_on=["SPARE", "nebula:extra", "NEBULA@1.0:BLUE"], turn_off=["COMETFIX:TAIL"])
    layers = state.read(world.root / "COMET").layers
    assert [layer.components for layer in layers] == [["CORE", "EXTRA", "BLUE"], ["FIX"], ["TAIL"], ["SPARE"]]


@pytest.mark.parametrize("key, message", [("NOPE", "NOPE"), ("NEBULA:NOPE", "NOPE"), ("SPARK:X", "isn't one of")])
def test_wrong_keys(world, key, message):
    with pytest.raises(XwaError, match=message):
        world.install("COMET", turn_on=[key])
    assert world.folders() == []


# Failures

def fail(*arguments, **options):
    raise XwaError("injected")


def interrupt(*arguments, **options):
    raise KeyboardInterrupt


@pytest.mark.parametrize("error", [fail, interrupt])
@pytest.mark.parametrize("module, name", [
    (disk, "copy_tree"), (engine, "check_requirements"), (engine, "install"), (game, "missing_files"),
    (state, "write"), (state, "swap_in"), (os, "sync"),
])
def test_a_failure_in_any_phase_changes_nothing(world, monkeypatch, module, name, error):
    world.install("NEBULA@1.0")
    before = installed_snapshot(world.root)
    plan = world.plan("NEBULA")
    verified = workflow.download_packages([step.version for step in plan.steps], world.root, world.reporter)
    with workflow.open_packages(plan.steps, world.root, verified) as prepared:
        monkeypatch.setattr(module, name, error)
        with pytest.raises((XwaError, KeyboardInterrupt)):
            workflow.run_plan(plan, prepared, world.config, world.reporter)
    monkeypatch.undo()
    assert installed_snapshot(world.root) == before


@pytest.mark.parametrize("failing", [1, 2])
def test_a_failing_rename_puts_everything_back(world, monkeypatch, failing):
    world.install("NEBULA@1.0")
    before = installed_snapshot(world.root)
    real, calls = os.rename, []

    def rename(source, target):
        calls.append(source)
        if len(calls) == failing:
            raise KeyboardInterrupt
        real(source, target)
    monkeypatch.setattr(os, "rename", rename)
    with pytest.raises(KeyboardInterrupt):
        world.install("NEBULA")
    assert installed_snapshot(world.root) == before


def test_a_failure_in_a_real_component_changes_nothing(world):
    world.install("NEBULA")
    before = installed_snapshot(world.root)
    world.add("BAD", "1", "bad.zip", ("NEBULA", "1.1"), groups=[group([item("A")])],
              components={"A": {"a.txt": "a", "script.txt": "CopyFile missing.txt b.txt"}})
    with pytest.raises(XwaError):
        world.install("BAD")
    world.add("REMOVER", "1", "remover.zip", ("NEBULA", "1.1"), groups=[group([item("A")])],
              components={"A": {"script.txt": "DeleteFile Shiplist.txt"}})
    with pytest.raises(PackageError, match="isn't a complete game any more"):
        world.install("REMOVER")
    world.add("PICKY", "1", "picky.zip", ("NEBULA", "1.1"), groups=[group([item("A")])], components={"A": {"a": "a"}},
              requirements=[{"Name": "Moon", "FileName": "moon.txt", "Method": "FileMustExist"}])
    with pytest.raises(PackageError, match="Moon"):
        world.install("PICKY")
    assert installed_snapshot(world.root) == before


def test_finished_steps_stay_when_a_later_one_fails(world):
    world.add("BAD", "1", "bad_full_1.zip", ("NEBULA", "1.1"), groups=[group([item("A")])],
              components={"A": {"script.txt": "CopyFile missing.txt b.txt"}})
    with pytest.raises(XwaError):
        world.install("BAD")
    assert world.folders() == ["NEBULA"]
    assert world.layers("NEBULA") == ["NEBULA 1.0", "NEBULA 1.1"]


def test_a_package_cannot_fake_the_record(world):
    world.add("FAKE", "1", "fake_full_1.zip", groups=[group([item("A")])],
              components={"A": {state.STATE_FILE: "{}", state.MARKER_FILE: "x"}})
    world.install("FAKE")
    assert world.layers("FAKE") == ["FAKE 1"]


KILLED = """
import os, sys
from pathlib import Path
from xwa_drydock import cli
point, calls, real = int(sys.argv[1]), 0, os.rename
def rename(source, target):
    global calls
    calls += 1
    if calls == point:
        os._exit(9)
    real(source, target)
os.rename = rename
sys.exit(cli.main(sys.argv[2:]))
"""


@pytest.mark.parametrize("point, version", [(1, "1.0"), (2, "1.0"), (3, "1.1")])
def test_a_kill_at_each_rename_is_repaired_by_the_next_run(world, point, version):
    world.install("NEBULA@1.0")
    before = snapshot(world.root / "NEBULA")
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    arguments = ["--config", world.config_file, "install", "NEBULA", "--yes"]
    result = subprocess.run([sys.executable, "-c", KILLED, str(point), *arguments], env=environment)
    assert result.returncode == (9 if point < 3 else 0)
    if point < 3:
        assert state.interrupted(world.root)
    workflow.recover(world.root, world.reporter)
    assert world.folders() == ["NEBULA"]
    assert state.read(world.root / "NEBULA").current.version == version
    if version == "1.0":
        assert snapshot(world.root / "NEBULA") == before
    world.install("NEBULA")
    assert world.layers("NEBULA") == ["NEBULA 1.0", "NEBULA 1.1"]


def test_only_the_lock_holder_works(world):
    world.install("NEBULA@1.0")
    with state.lock(world.root):
        work = state.new_work_folder(world.root, "COMET")
        with pytest.raises(XwaError, match="Another xwa-drydock"):
            workflow.recover(world.root, world.reporter)
        with pytest.raises(XwaError, match="Another xwa-drydock"):
            world.install("NEBULA")
        assert work.is_dir()


def test_a_plan_that_is_out_of_date_is_refused(world):
    plan = world.plan("NEBULA@1.0")
    workflow.download_packages(plan.chain, world.root, world.reporter)
    with workflow.open_packages(plan.steps, world.root) as prepared:
        (world.root / "NEBULA").mkdir()
        with pytest.raises(XwaError):
            workflow.run_plan(plan, prepared, world.config, world.reporter)
    assert world.folders() == ["NEBULA"]
    assert list((world.root / "NEBULA").iterdir()) == []


# Space

def test_peak_space(world, monkeypatch):
    plan = world.plan("COMET")
    workflow.download_packages(plan.chain, world.root, world.reporter)
    base = disk.tree_size(world.vanilla)
    with workflow.open_packages(plan.steps, world.root) as prepared:
        written = [entry.install_size for entry in prepared]
        assert all(written)
        assert workflow.peak_space(prepared, reflinks=True) == sum(written)
        # NEBULA twice while it is updated, then NEBULA and COMET.
        updated = base + written[0] + written[1]
        assert workflow.peak_space(prepared, reflinks=False) == updated + updated + written[2]
        monkeypatch.setattr(disk, "supports_reflink", lambda folder: False)
        monkeypatch.setattr(disk, "free_space", lambda folder: base)
        with pytest.raises(XwaError, match="Not enough space"):
            workflow.check_space(prepared, world.root)


# The other commands

def test_use_folder(world, tmp_path):
    world.install("NEBULA@1.0")
    other = make_game(tmp_path / "other")
    assert workflow.use_folder(other, world.config) == other
    assert config.load(world.config_file).vanilla == other
    inside = make_game(world.root / "NEBULA/game")
    for folder in (world.root / "NEBULA", inside):
        with pytest.raises(XwaError, match="belongs to the mod folder"):
            workflow.use_folder(folder, world.config)
    with pytest.raises(XwaError):
        workflow.use_folder(tmp_path / "missing", world.config)


def test_verify_finds_damage(world):
    folder = world.install("NEBULA")
    assert workflow.verify_folder(folder, world.config).problems == []
    assert workflow.verify_folder(world.vanilla, world.config).problems == []
    (folder / "shiplist.txt").touch()
    (folder / "a\\b").touch()
    (folder / "STRINGS.TXT").unlink()
    problems = "\n".join(workflow.verify_folder(folder, world.config).problems)
    assert "SHIPLIST.TXT, shiplist.txt" in problems
    assert "a\\b" in problems
    assert "missing game files" in problems
    (folder / state.STATE_FILE).write_text("{")
    assert folder in workflow.folders_to_verify(None, world.config)
    assert "record is damaged" in "\n".join(workflow.verify_folder(folder, world.config).problems)


def test_folders_to_verify(world):
    folder = world.install("COMET")
    assert workflow.folders_to_verify(None, world.config) == [world.vanilla, folder, world.root / "NEBULA"]
    assert workflow.folders_to_verify("comet", world.config) == [folder]
    assert workflow.folders_to_verify(str(world.vanilla), world.config) == [world.vanilla]
    folder.rename(world.root / "Mine")
    assert workflow.folders_to_verify("Comet", world.config) == [world.root / "Mine"]
    with pytest.raises(XwaError):
        workflow.folders_to_verify("unknown", world.config)
