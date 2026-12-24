import os
from pathlib import Path

import pytest

from xwa_drydock import paths
from xwa_drydock.errors import PackageError, UnsafePathError
from xwa_drydock.paths import GameTree, backslash_names, case_duplicates, extension_matches, safe_name, split_path


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "game"
    (root / "FLIGHTMODELS").mkdir(parents=True)
    (root / "FLIGHTMODELS/XWING.OPT").write_text("xwing")
    (root / "STRINGS.TXT").write_text("strings")
    outside = tmp_path / "game2"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")
    return root


@pytest.fixture
def tree(root):
    return GameTree(root)


def check_cache(tree):
    """What the tree believes must be what is on the disk."""
    for folder, listing in tree._listings.items():
        cached = sorted(name for group in listing.values() for name in group)
        assert cached == sorted(os.listdir(folder)), folder


HOSTILE = [
    "../x", "a/../../x", "a\\..\\x", "..", "...", "a/.../b", " ", "a/ /b", ". .", "/etc/passwd", "\\windows",
    "\\\\server\\share", "//x", "C:\\x", "c:x", "a/b:stream", "a\0b", "a\nb", "a\x7fb", "a\x85b", "%TEMP%\\x",
    "a/%ProgramFiles(x86)%", "x" * 256, "é" * 128, "a/\ud800", "/", "\\",
]


@pytest.mark.parametrize("text", HOSTILE)
def test_hostile_paths(tree, text):
    with pytest.raises(UnsafePathError) as error:
        split_path(text)
    assert str(error.value).isprintable()
    with pytest.raises(UnsafePathError):
        safe_name(text)
    for method in (tree.resolve, tree.is_file, tree.is_dir, tree.files, tree.make_dir,
                   tree.prepare_file, tree.remove_file, tree.remove_dir):
        with pytest.raises(UnsafePathError):
            method(text)
    with pytest.raises(UnsafePathError):
        tree.move("STRINGS.TXT", text)
    with pytest.raises(UnsafePathError):
        tree.move(text, "x")


@pytest.mark.parametrize("text, expected", [
    ("", []), (".", []), ("a\\b/c", ["a", "b", "c"]), ("a//b\\", ["a", "b"]), (".\\a\\.", ["a"]),
    ("100% new.txt", ["100% new.txt"]), ("50%/60%", ["50%", "60%"]), ("100% a 50%", ["100% a 50%"]),
    ("..a/b..c", ["..a", "b..c"]), ("x" * 255, ["x" * 255]), (" a b ", [" a b "]),
])
def test_split_path(text, expected):
    assert split_path(text) == expected


def test_safe_name():
    assert safe_name("XWAU2025 v1.zip") == "XWAU2025 v1.zip"
    for bad in ("", ".", ".hidden", "a/b", "a\\b", "a/", "./a"):
        with pytest.raises(UnsafePathError):
            safe_name(bad)


def test_extension_matches():
    assert extension_matches("A.DAT", "dat")
    assert extension_matches("a.dat", ".DAT")
    assert extension_matches("a.tar.gz", "gz")
    assert not extension_matches("x.star", "tar")
    assert not extension_matches("tar", "tar")
    assert not extension_matches("a.dat", "")
    assert not extension_matches("a.", ".")


def test_fold_is_windows_like():
    assert paths.fold("ÀÉÖ.TXT") == paths.fold("àéö.txt")
    assert paths.fold("straße") != paths.fold("STRASSE")
    assert paths.fold("ΑΣ") == paths.fold("ας".replace("ς", "σ"))


def test_root_must_exist(tmp_path):
    for path in (tmp_path / "missing", tmp_path / "file"):
        (tmp_path / "file").touch()
        with pytest.raises(UnsafePathError):
            GameTree(path)


def test_resolve_ignores_case(tree, root):
    assert tree.resolve("FlightModels\\xwing.opt") == root / "FLIGHTMODELS/XWING.OPT"
    assert tree.resolve("flightmodels/New/File.opt") == root / "FLIGHTMODELS/New/File.opt"
    assert tree.is_file("strings.txt") and not tree.is_file("flightmodels") and not tree.is_file("none")
    assert tree.is_dir("FlightModels") and tree.is_dir("") and not tree.is_dir("strings.txt")


def test_root_needs_permission(tree, root):
    for rel in ("", "."):
        with pytest.raises(UnsafePathError):
            tree.resolve(rel)
        assert tree.resolve(rel, allow_root=True) == root
        for method in (tree.remove_dir, tree.remove_file, tree.prepare_file):
            with pytest.raises(UnsafePathError):
                method(rel)
        with pytest.raises(UnsafePathError):
            tree.move(rel, "x")
        with pytest.raises(UnsafePathError):
            tree.move("FLIGHTMODELS", rel)
    assert tree.make_dir("") == root


def test_exact_name_wins_else_first(root):
    for name in ("b.txt", "B.txt", "B.TXT"):
        (root / name).touch()
    tree = GameTree(root)
    assert tree.resolve("b.txt").name == "b.txt"
    assert tree.resolve("B.txt").name == "B.txt"
    assert tree.resolve("b.TXT").name == "B.TXT"


def test_file_where_a_folder_is_needed(tree):
    for method in (tree.resolve, tree.make_dir, tree.prepare_file):
        with pytest.raises(PackageError, match="STRINGS.TXT"):
            method("strings.txt/x")
    with pytest.raises(PackageError, match="STRINGS.TXT"):
        tree.make_dir("strings.txt")
    with pytest.raises(PackageError, match="FLIGHTMODELS"):
        tree.prepare_file("FlightModels")


def test_too_long_path(tree):
    with pytest.raises(UnsafePathError, match="too long"):
        tree.prepare_file("/".join(["x" * 200] * 30))


def test_files(tree, root):
    (root / "a.txt").touch()
    assert tree.files("") == tree.files(".") == ["STRINGS.TXT", "a.txt"]
    assert tree.files("flightmodels") == ["XWING.OPT"]
    assert tree.files("missing/folder") == []
    with pytest.raises(PackageError):
        tree.files("strings.txt")


def test_make_and_prepare_keep_the_cache_right(tree, root):
    assert tree.make_dir("Flightmodels/New/Deep") == root / "FLIGHTMODELS/New/Deep"
    tree.prepare_file("FLIGHTMODELS/NEW/deep/A.txt").write_text("a")
    assert tree.prepare_file("flightmodels/new/DEEP/a.TXT") == root / "FLIGHTMODELS/New/Deep/A.txt"
    assert tree.files("flightmodels/new/deep") == ["A.txt"]
    check_cache(tree)


def test_remove(tree, root):
    assert not tree.remove_file("none") and not tree.remove_dir("none/x")
    tree.prepare_file("New/Sub/a.txt").touch()
    with pytest.raises(PackageError):
        tree.remove_file("new")
    with pytest.raises(PackageError):
        tree.remove_dir("strings.txt")
    assert tree.remove_file("new/sub/A.TXT")
    assert not tree.remove_file("new/sub/a.txt")
    tree.prepare_file("New/Sub/b.txt").touch()
    assert tree.remove_dir("NEW")
    assert not (root / "New").exists()
    assert not tree.is_file("new/sub/b.txt")
    assert tree.prepare_file("nEW/sUB/b.txt") == root / "nEW/sUB/b.txt"
    (root / "nEW/sUB/b.txt").touch()
    check_cache(tree)


def test_prepared_but_never_written(tree):
    tree.prepare_file("x.txt")
    assert not tree.is_file("x.txt")
    assert not tree.remove_file("x.txt")


def test_removing_one_of_two_cases(root):
    (root / "a").write_text("lower")
    (root / "A").write_text("upper")
    tree = GameTree(root)
    assert tree.remove_file("a")
    assert tree.resolve("a").read_text() == "upper"
    check_cache(tree)


def test_move_onto_itself(tree, root):
    tree.move("strings.txt", "Strings.txt")
    tree.move("flightmodels", "FlightModels")
    tree.move("flightmodels/xwing.opt", "FLIGHTMODELS\\XWING.OPT")
    assert (root / "STRINGS.TXT").read_text() == "strings"
    assert (root / "FLIGHTMODELS/XWING.OPT").read_text() == "xwing"


def test_move_file(tree, root):
    tree.prepare_file("New.txt").write_text("new")
    tree.move("new.txt", "strings.txt")
    assert (root / "STRINGS.TXT").read_text() == "new"
    assert not tree.is_file("New.txt")
    tree.move("strings.txt", "Some/Where/S.txt")
    assert tree.resolve("some/where/s.txt").read_text() == "new"
    check_cache(tree)


def test_move_folder_moves_cached_descendants(tree, root):
    tree.prepare_file("A/B/C/f.txt").write_text("f")
    tree.prepare_file("X/B/old.txt").touch()
    assert tree.is_file("a/b/c/F.TXT")
    tree.move("a", "Y/Z")
    assert not tree.is_file("a/b/c/f.txt")
    assert tree.is_file("y/z/b/c/F.txt")
    tree.prepare_file("a/b/other.txt").touch()
    assert tree.files("A/B") == ["other.txt"]
    check_cache(tree)


@pytest.mark.parametrize("source, target", [
    ("a", "A/x"), ("a", "a/b/new/deep"), ("a/b", "a"), ("a/f.txt", "a"), ("a", "other"), ("a", "strings.txt"),
    ("strings.txt", "other"), ("missing", "x"),
])
def test_refused_moves(tree, root, source, target):
    tree.prepare_file("a/b/f.txt").touch()
    tree.prepare_file("a/f.txt").touch()
    tree.make_dir("other")
    before = sorted(root.rglob("*"))
    with pytest.raises(PackageError):
        tree.move(source, target)
    assert sorted(root.rglob("*")) == before
    check_cache(tree)


def test_links_that_leave_the_folder(root, tmp_path):
    secret = tmp_path / "game2/secret.txt"
    (root / "dir").symlink_to(tmp_path / "game2")
    (root / "file").symlink_to("../game2/secret.txt")
    (root / "dangling").symlink_to("nowhere")
    (root / "loop").symlink_to("loop")
    tree = GameTree(root)
    for rel in ("dir", "dir/secret.txt", "dir/new.txt", "FILE", "dangling", "loop", "loop/x"):
        for method in (tree.resolve, tree.is_file, tree.prepare_file, tree.make_dir, tree.remove_file, tree.remove_dir):
            with pytest.raises(UnsafePathError):
                method(rel)
        with pytest.raises(UnsafePathError):
            tree.move("strings.txt", rel)
        with pytest.raises(UnsafePathError):
            tree.move(rel, "x")
    with pytest.raises(UnsafePathError):
        tree.files("")
    assert secret.read_text() == "secret"
    assert os.listdir(tmp_path / "game2") == ["secret.txt"]


def test_removing_a_folder_leaves_what_links_in_it_point_to(tree, root, tmp_path):
    tree.make_dir("d")
    (root / "d/link").symlink_to(tmp_path / "game2")
    assert tree.remove_dir("d")
    assert (tmp_path / "game2/secret.txt").exists()


def test_links_inside(root):
    (root / "link.txt").symlink_to("STRINGS.TXT")
    (root / "models").symlink_to("FLIGHTMODELS")
    tree = GameTree(root)
    assert tree.resolve("LINK.txt").read_text() == "strings"
    assert tree.files("") == ["STRINGS.TXT", "link.txt"]
    tree.prepare_file("models/new.opt").touch()
    assert tree.is_file("flightmodels/NEW.OPT")
    with pytest.raises(PackageError, match="same file"):
        tree.move("link.txt", "strings.txt")
    with pytest.raises(PackageError):
        tree.move("models", "flightmodels/x")
    assert tree.remove_file("link.txt")
    assert tree.remove_dir("models")
    assert (root / "STRINGS.TXT").exists() and (root / "FLIGHTMODELS/new.opt").exists()
    check_cache(tree)


def test_special_files_are_not_opened(root):
    os.mkfifo(root / "pipe")
    tree = GameTree(root)
    assert not tree.is_file("pipe") and "pipe" not in tree.files("")
    for method in (tree.prepare_file, tree.remove_file, tree.remove_dir):
        with pytest.raises(PackageError):
            method("pipe")


def test_forget(tree, root):
    assert not tree.is_file("Late/Deep/x.txt") and not tree.is_file("flightmodels/y")
    (root / "LATE/DEEP").mkdir(parents=True)
    (root / "LATE/DEEP/X.TXT").touch()
    (root / "FLIGHTMODELS/Y").touch()
    tree.forget(root / "LATE")
    assert tree.is_file("late/deep/x.txt")
    assert not tree.is_file("flightmodels/y")
    tree.forget()
    assert tree.is_file("flightmodels/y")


def test_many_files_are_not_rescanned(root, monkeypatch):
    for number in range(3000):
        (root / f"FLIGHTMODELS/SHIP{number}.OPT").touch()
    scans = []
    scandir = os.scandir
    monkeypatch.setattr(os, "scandir", lambda path: scans.append(path) or scandir(path))
    tree = GameTree(root)
    for number in range(20000):
        tree.prepare_file(f"FlightModels/Ship{number}.opt")
        tree.prepare_file(f"New/Folder{number % 50}/{number}")
    assert len(scans) == 2


def test_case_duplicates_and_backslashes(root):
    (root / "flightmodels").mkdir()
    for name in ("a.txt", "A.TXT", "B\\c.txt"):
        (root / "FLIGHTMODELS" / name).touch()
    folder = root / "FLIGHTMODELS"
    assert case_duplicates(root) == [[folder, root / "flightmodels"], [folder / "A.TXT", folder / "a.txt"]]
    assert backslash_names(root) == [folder / "B\\c.txt"]
    assert backslash_names(Path(root / "flightmodels")) == []
