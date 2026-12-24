"""Defects that a review found, so that they don't come back."""

import resource

import pytest

from fakes import group, item, make_package, make_zip
from test_workflow import installed_snapshot, snapshot, world  # noqa: F401
from xwa_drydock import cli, components, engine, state, workflow
from xwa_drydock.errors import PackageError, XwaError
from xwa_drydock.package import Package
from xwa_drydock.ui import Reporter


def test_a_linked_mod_folder_is_never_replaced(world, tmp_path):
    world.install("NEBULA@1.0")
    real = tmp_path / "other disk"
    (world.root / "NEBULA").rename(real)
    (world.root / "NEBULA").symlink_to(real)
    before = snapshot(real)
    with pytest.raises(XwaError, match="is a link to"):
        world.install("NEBULA@1.1")
    with pytest.raises(XwaError, match="is a link"):
        state.swap_in(tmp_path / "x", world.root / "NEBULA")
    with pytest.raises(OSError):
        state.discard(world.root / "NEBULA")
    assert snapshot(real) == before
    # A full mod only reads it.
    world.add("STAR", "1", "star_full_1.zip", ("NEBULA", "1.0"), groups=[group([item("S")])], components={"S": {"s": "s"}})
    assert world.install("STAR") == world.root / "STAR"
    assert snapshot(real) == before


@pytest.mark.parametrize("hashed", [True, False])
def test_versions_with_the_same_file_name(world, hashed):
    for version in ("1", "2"):
        path = world.folder / f"v{version}.zip"
        make_package(path, [group([item("A")])], {"A": {"dup.txt": version}})
        # Both files can't be on the test server under one name, so the first is put into place by hand.
        world.add("DUP", version, "dup_full_.zip", data=path.read_bytes(), hashed=hashed)
        found = world.plan(f"DUP@{version}").steps[-1].version
        if version == "1":
            assert not found.shares_file_name
            continue
        assert found.shares_file_name
        for name in ("1", "2"):
            step = world.plan(f"DUP@{name}", name=f"d{name}").steps[-1]
            target = workflow.package_path(world.root, step.version)
            target.parent.mkdir(parents=True)
            target.write_bytes((world.folder / f"v{name}.zip").read_bytes())
            assert (world.install(f"DUP@{name}", name=f"d{name}") / "dup.txt").read_text() == name


def test_name_leaves_the_installed_folder_alone(world):
    world.add("FIX2", "1", "fix2.zip", ("COMETFIX", "3a"), groups=[group([item("F")])], components={"F": {"f2": "x"}})
    world.install("COMET")
    before = snapshot(world.root / "COMET")
    assert world.install("FIX2", name="separate") == world.root / "separate"
    assert snapshot(world.root / "COMET") == before
    assert world.layers("separate")[-3:] == ["COMET 3", "COMETFIX 3a", "FIX2 1"]
    assert world.folders() == ["COMET", "NEBULA", "separate"]


def test_a_damaged_component_only_matters_when_it_is_selected(tmp_path):
    path = make_package(tmp_path / "p.zip", [group([item("GOOD"), item("BAD", selected=False)])],
                        {"GOOD": {"a": "a"}, "BAD": b"not a zip"})
    with Package(path) as package:
        choices = components.choices(package)
        engine.preflight(package, choices)
        components.change(choices, ["BAD"], [])
        with pytest.raises(PackageError, match="BAD"):
            engine.preflight(package, choices)


def test_many_compressed_components(tmp_path):
    keys = [f"K{number}" for number in range(300)]
    path = make_package(tmp_path / "p.zip", [group([item(key) for key in keys])],
                        {key: {f"{key}.txt": key} for key in keys}, stored=False)
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (100, hard))
    try:
        (tmp_path / "game").mkdir()
        with Package(path) as package:
            engine.install(package, components.choices(package), tmp_path / "game", Reporter(quiet=True), lambda _: None)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
    assert all((tmp_path / "game" / f"{key}.txt").read_text() == key for key in keys)


def test_a_replaced_folder_with_read_only_folders_goes_away(world):
    folder = world.install("NEBULA@1.0")
    (folder / "Screens").mkdir()
    (folder / "Screens/shot").touch()
    (folder / "Screens").chmod(0o555)
    world.install("NEBULA@1.1")
    assert world.folders() == ["NEBULA"]


def test_space_doesnt_count_replaced_files_twice(world):
    big = b"x" * 1_000_000
    world.add("BIG", "1", "big_full_1.zip", groups=[group([item("B")])], components={"B": {"Big.dat": big}})
    world.add("BIG", "2", "big_upd_2.zip", ("BIG", "1"), groups=[group([item("B")])], components={"B": {"BIG.DAT": big}})
    world.install("BIG@1")
    plan = world.plan("BIG@2")
    workflow.download_packages([plan.steps[0].version], world.root, world.reporter)
    with workflow.open_packages(plan.steps, world.root) as prepared:
        assert 1_000_000 < workflow.peak_space(prepared, reflinks=False) < 1_100_000
        assert workflow.peak_space(prepared, reflinks=True) == 1_000_000


def test_lenient_package_json(tmp_path):
    text = ('\ufeff{ // a comment, here\n "Groups": [ {"Name": "a // b, ]", "Items": [ /* one */ '
            '{"Key": "A", "Description": "two\nlines", "IsSelected": true,}, /* x */ ], }, ],\n}')
    path = tmp_path / "p.zip"
    path.write_bytes(make_zip([("script.nsi", ""), ("Package.json", text.encode("utf-8")), ("A.zip", make_zip({"a": ""}))]))
    with Package(path) as package:
        assert package.info.groups[0].name == "a // b, ]"
        assert package.info.groups[0].items[0].description == "two\nlines"


def test_requirements_are_checked_before_copying(tmp_path):
    def check(method, pattern):
        path = make_package(tmp_path / "p.zip", [group([item("A")])], {"A": {"a": ""}}, requirements=[
            {"Name": "R", "FileName": "x.txt", "Method": method, "Parameters": [pattern]}])
        with Package(path) as package:
            engine.preflight(package, components.choices(package))

    check("OneLineMustMatch", r"(?<v>\d+)(?<!x)")
    for bad in (("Whatever", "x"), ("OneLineMustMatch", "(")):
        with pytest.raises(PackageError, match="Requirement 'R'"):
            check(*bad)


def test_reinstall_of_an_update_says_what_to_do(world):
    world.install("NEBULA")
    before = installed_snapshot(world.root)
    with pytest.raises(PackageError, match='install NEBULA@1.0 --reinstall'):
        world.install("NEBULA", reinstall=True)
    assert installed_snapshot(world.root) == before


def test_a_root_inside_the_game_is_refused_early(world):
    world.config.root = world.root = world.vanilla / "mods"
    with pytest.raises(XwaError, match="is inside"):
        world.plan("NEBULA")
    assert not world.root.exists()


def test_component_key_with_a_backslash(tmp_path):
    path = make_package(tmp_path / "p.zip", [group([item("sub\\A")])], {"sub/A": {"a": ""}})
    with Package(path) as package:
        assert components.choices(package)[0].component


def test_hint_about_name(world, capsys):
    world.install("COMET")
    common = ["--root", str(world.root), "--config", str(world.config_file), "install", "COMETFIX", "--dry-run"]
    assert cli.main(common) == 0
    assert "use --name" in capsys.readouterr().out
    assert cli.main([*common, "--name", "other"]) == 0
    assert "use --name" not in capsys.readouterr().out
