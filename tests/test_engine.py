import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from fakes import group, item, make_202, make_game, make_package, make_zip
from test_package import symlink_zip
from xwa_drydock.components import change, choices
from xwa_drydock.engine import COMMANDS, check_requirements, install, package_commands, parse_line, preflight
from xwa_drydock.errors import PackageError, ScriptError, XwaError
from xwa_drydock.package import Package
from xwa_drydock.ui import Reporter


class EngineTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.game = make_game(self.folder / "game")
        self.reporter = Reporter(quiet=True)
        self.log = []

    def load(self, components, **options):
        groups = options.pop("groups", None) or [group([item(key) for key in components])]
        package = Package(make_package(self.folder / "p.zip", groups, components, **options))
        self.addCleanup(package.close)
        return package, choices(package)

    def install(self, *components, **options):
        """Install components called A, B, ... in this order. Text stands for a script."""
        named = {chr(65 + i): {"script.txt": c} if isinstance(c, (str, bytes)) else c
                 for i, c in enumerate(components)}
        package, items = self.load(named, **options)
        preflight(package, items)
        self.log = []
        install(package, items, self.game, self.reporter, self.log.append)

    def write(self, name, data=b""):
        path = self.game / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def read(self, name):
        return (self.game / name).read_bytes()

    def names(self, folder="."):
        return sorted(path.name for path in (self.game / folder).iterdir())


class FilesTest(EngineTest):
    def test_files_go_into_existing_folders(self):
        for stored in (True, False):
            self.install({"FlightModels\\XWing.opt": "new", "Missions/New/a.tie": "tie", "strings.txt": "s"},
                         stored=stored)
            self.assertEqual(self.read("FLIGHTMODELS/XWING.OPT"), b"new")
            self.assertEqual(self.read("MISSIONS/New/a.tie"), b"tie")
            self.assertEqual(self.names(), sorted([
                "ALLIANCE.EXE", "FLIGHTMODELS", "FRONTTXT.TXT", "MISSIONS", "MOVIES", "RESDATA.TXT", "SHIPLIST.TXT",
                "SPECDESC.TXT", "STRINGS.TXT", "WAVE", "XWINGALLIANCE.EXE"]))
        self.assertEqual((self.game / "STRINGS.TXT").stat().st_mtime, datetime(2025, 6, 1, 12).timestamp())

    def test_overwrite_if_newer(self):
        package_time = datetime(2025, 6, 1, 12).timestamp()
        for age, expected in ((-10, b"new"), (0, b"old"), (10, b"old")):
            os.utime(self.write("STRINGS.TXT", b"old"), (package_time + age,) * 2)
            self.install({"OverwriteIfNewer/Strings.txt": "new", "OverwriteIfNewer/added.txt": "new"})
            self.assertEqual(self.read("STRINGS.TXT"), expected)
            self.assertEqual(self.read("added.txt"), b"new")

    def test_overwrite_on(self):
        self.install({"OverwriteOn\\Strings.txt": "new"})
        self.assertEqual(self.read("STRINGS.TXT"), b"new")
        self.assertNotIn("OverwriteOn", self.names())

    def test_link_is_replaced_not_followed(self):
        (self.game / "LINK.TXT").symlink_to("STRINGS.TXT")
        (self.game / "EDIT.TXT").symlink_to("STRINGS.TXT")
        before = self.read("STRINGS.TXT")
        self.install({"link.txt": "new", "script.txt": "AppendLine edit.txt x\nCopyFile RESDATA.TXT Edit.txt"})
        self.assertEqual((self.read("STRINGS.TXT"), self.read("LINK.TXT")), (before, b"new"))
        self.assertEqual(self.read("EDIT.TXT"), self.read("RESDATA.TXT"))
        self.assertFalse((self.game / "LINK.TXT").is_symlink() or (self.game / "EDIT.TXT").is_symlink())

    def test_link_outside_is_refused(self):
        outside = self.folder / "outside.txt"
        outside.write_text("safe")
        (self.game / "OUT.TXT").symlink_to(outside)
        with self.assertRaises(XwaError):
            self.install({"out.txt": "bad"})
        self.assertEqual(outside.read_text(), "safe")

    def test_component_selected_twice_is_installed_once(self):
        self.install("AppendLine new.txt x", groups=[group([item("A"), item("a")])])
        self.assertEqual(self.read("new.txt"), b"x\r\n")
        self.assertTrue(any("selected twice" in line for line in self.log))

    def test_damaged_content_names_component_and_file(self):
        data = bytearray(make_zip({"x.bin": bytes(1000)}))
        data[40] ^= 0xFF
        with self.assertRaisesRegex(PackageError, "Component A.*x.bin"):
            package, items = self.load({"A": bytes(data)})
            install(package, items, self.game, self.reporter, self.log.append)


class CommandsTest(EngineTest):
    def test_folder_commands(self):
        self.install("\n".join([
            r"CreateDirectory Movies\Extra\Deep",
            r"RenameDirectory movies\extra Movies/Renamed",
            "RenameDirectory missing other",
            r'CopyDirectory Wave "New Wave"',
            "CopyDirectory missing other",
            r"DeleteDirectory wave\frontend",
            "DeleteDirectory missing",
        ]))
        self.assertTrue((self.game / "MOVIES/Renamed/Deep").is_dir())
        self.assertEqual(self.read("New Wave/FRONTEND/B1M1/N010101.WAV"),
                         b"original WAVE/FRONTEND/B1M1/N010101.WAV\r\n")
        self.assertEqual(self.names("WAVE"), [])
        self.assertNotIn("other", self.names())
        self.assertEqual(sum("nothing to do" in line for line in self.log), 3)

    def test_copy_directory_merges_and_can_go_inside_its_source(self):
        self.write("New/PROLOGUE.snm", b"old")
        self.write("New/keep.txt", b"keep")
        os.utime(self.game / "MOVIES/PROLOGUE.SNM", (1000, 1000))
        self.install("CopyDirectory Movies new\nCopyDirectory movies Movies/Backup\nCopyDirectory movies MOVIES")
        self.assertEqual(self.names("New"), ["BATTLE1.SNM", "PROLOGUE.snm", "keep.txt"])
        self.assertEqual(self.read("New/PROLOGUE.snm"), b"original MOVIES/PROLOGUE.SNM\r\n")
        self.assertEqual((self.game / "New/PROLOGUE.snm").stat().st_mtime, 1000)
        self.assertEqual(self.names("MOVIES/Backup"), ["BATTLE1.SNM", "PROLOGUE.SNM"])

    def test_replace_directory(self):
        self.write("Fresh/a.txt", b"a")
        self.install("ReplaceDirectory fresh Movies\nReplaceDirectory missing Missions")
        self.assertEqual(sorted(name.lower() for name in self.names()).count("movies"), 1)
        movies = next(path for path in self.game.iterdir() if path.name.lower() == "movies")
        self.assertEqual([path.name for path in movies.iterdir()], ["a.txt"])
        self.assertEqual(self.names("MISSIONS"), ["MISSION.LST"])

    def test_replace_directory_keeps_the_folder_when_it_is_the_same_or_nested(self):
        self.install(r"ReplaceDirectory Movies movies")
        self.assertEqual(self.names("MOVIES"), ["BATTLE1.SNM", "PROLOGUE.SNM"])
        for line in (r"ReplaceDirectory wave\frontend Wave", r"ReplaceDirectory wave Wave\Frontend"):
            with self.assertRaises(ScriptError):
                self.install(line)
            self.assertEqual(self.names("WAVE/FRONTEND/B1M1"), ["N010101.WAV"])

    def test_file_commands(self):
        os.utime(self.game / "RESDATA.TXT", (1000, 1000))
        self.install("\n".join([
            r"RenameFile Movies\Battle1.snm movies\Prologue.snm",
            "RenameFile missing other",
            "RenameFile strings.txt Strings.txt",
            r"CopyFile resdata.txt Missions\New\res.txt",
            "CopyFile resdata.txt RESDATA.txt",
            "DeleteFile shiplist.txt",
            "DeleteFile missing",
        ]))
        self.assertEqual([self.read(f"MOVIES/{name}") for name in self.names("MOVIES")],
                         [b"original MOVIES/BATTLE1.SNM\r\n"])
        self.assertEqual((self.game / "MISSIONS/New/res.txt").stat().st_mtime, 1000)
        self.assertEqual(self.read("RESDATA.TXT"), b"original RESDATA.TXT\r\n")
        self.assertNotIn("SHIPLIST.TXT", self.names())
        self.assertIn("STRINGS.TXT", self.names())
        with self.assertRaisesRegex(ScriptError, r"Component A, script line 2: CopyFile missing x.*exist"):
            self.install("\nCopyFile missing x")

    def test_extension_commands(self):
        self.write("a.DAT", b"a")
        self.write("b.dat", b"b")
        self.write("Sub/c.dat", b"c")
        self.install('CopyFilesWithExtension "" Copies .dat\nMoveFilesWithExtension . Moved dat\n'
                     r"CopyFilesWithExtension copies . DAT" "\nDeleteFilesWithExtension COPIES dat\n"
                     "DeleteFilesWithExtension missing dat\nMoveFilesWithExtension Moved moved dat")
        self.assertEqual(self.names("Moved"), ["a.DAT", "b.dat"])
        self.assertEqual(self.names("Copies"), [])
        self.assertTrue({"a.DAT", "b.dat"} <= set(self.names()))
        self.assertEqual(self.names("Sub"), ["c.dat"])
        self.assertIn("  Copies/a.DAT: deleted", [line.replace("COPIES", "Copies") for line in self.log])

    def test_line_commands(self):
        self.write("T.TXT", b"one\ntwo\nONE\nlast")
        self.install("\n".join([
            "RemoveLineText t.txt One", 'InsertLine t.txt 0 "first ""line"""', "ReplaceLine t.txt 1 2nd",
            "AppendLine t.txt end", "DeleteLine t.txt 2", "DeleteLine t.txt 50", "DeleteLine missing 1",
            "RemoveLineText missing x", "InsertLine New.txt 1 x", "ReplaceLine new2.txt 0 y",
        ]))
        self.assertEqual(self.read("T.TXT"), b'first "line"\n2nd\nend\n')
        self.assertEqual((self.read("New.txt"), self.read("new2.txt")), (b"\r\nx\r\n", b"y\r\n"))
        self.assertNotIn("missing", self.names())

    def test_if_exist_commands(self):
        script = "\n".join(["AppendLineIfExist {0} z", "InsertLineIfExist {0} 0 a", "ReplaceLineIfExist {0} 1 b",
                            "RemoveLineTextIfExist {0} Z", "DeleteLineIfExist {0} 0"])
        self.write("T.TXT", b"1\n2\n")
        before = self.names()
        self.install(script.format("t.txt") + "\n" + script.format("missing.txt"))
        self.assertEqual(self.read("T.TXT"), b"b\n2\n")
        self.assertEqual(self.names(), before)

    def test_ini_commands(self):
        self.write("HOOKS.INI", b"[One]\na=1\nabc=2\n[Two]\nb=1\n")
        self.install("\n".join([
            "SetConfigLine hooks top 1", "SetConfigSectionLine Hooks.ini one A 5", "SetConfigSectionLine hooks New k v",
            "RemoveSectionLinesBeginningWith hooks one AB", 'AddSectionLine hooks two "x y"', "CopySection two hooks Three",
            "ClearSection hooks two", "ClearSection hooks none", "ClearSection missing none", "CopySection no hooks one",
            "SetConfigLine other.cfg k v",
        ]))
        self.assertEqual(self.read("HOOKS.INI"), b"top = 1\n[One]\nA = 5\n[New]\nk = v\n[Three]\nb=1\nx y\n")
        self.assertEqual(self.read("other.cfg"), b"k = v\r\n")
        self.assertNotIn("missing.ini", self.names())

    def test_script_bytes_survive(self):
        self.install(b'AppendLine \xe9.txt "\x81\x80\xff"')
        self.assertEqual(self.read("\u00e9.txt"), b"\x81\x80\xff\r\n")

    def test_apply_patch(self):
        self.write("GAME.EXE", b"0123456789")
        self.install({"script.txt": "ApplyPatch FIX.202 game.exe", "Fix.202": make_202("GAME.EXE", [(3, b"abc")])})
        self.assertEqual(self.read("GAME.EXE"), b"012abc6789")

    def test_patch_for_a_longer_file(self):
        self.write("GAME.EXE", b"0123")
        with self.assertRaisesRegex(ScriptError, "at least 6 bytes"):
            self.install({"script.txt": "ApplyPatch fix.202 game.exe", "Fix.202": make_202("X", [(0, b"a"), (3, b"abc")])})
        self.assertEqual(self.read("GAME.EXE"), b"0123")

    def test_copies_to_the_user_folder_are_skipped(self):
        """The real packages back up the pilots to the documents of the Windows user."""
        self.write("UserData/a.plt", b"pilot")
        before = self.names()
        backup = r"%UserProfile%\Documents\X-Wing Alliance\Pilots Backup"
        self.install(f'CreateDirectory "{backup}"\nCopyDirectory "UserData" "{backup}\\UserData"\n'
                     f'CopyFile "Missing.txt" "{backup}\\Missing.txt"\nCreateDirectory "After"')
        self.assertEqual(sum("skipped, this tool writes nothing" in line for line in self.log), 3)
        self.assertEqual(self.names(), sorted([*before, "After"]))
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["game", "p.zip"])
        for script in (rf'RenameFile "STRINGS.TXT" "{backup}\x"', rf'DeleteDirectory "{backup}"',
                       rf'CopyFile "{backup}\x" "x"', r'CopyFile "../x" "%UserProfile%\x"',
                       r'CreateDirectory "%AppData%\x"', r'CreateDirectory "a\%UserProfile%\x"',
                       'CreateDirectory "%UserProfile%"', rf'MoveFilesWithExtension "" "{backup}" ".plt"'):
            with self.subTest(script), self.assertRaises(PackageError):
                self.install(script)

    def test_shortcut_is_skipped(self):
        before = self.names()
        self.install(r'CreateDesktopShortcut "My Game" C:\x.exe "" icon.ico')
        self.assertEqual(self.names(), before)
        self.assertIn("skipped", self.log[-1])


class PendingEditsTest(EngineTest):
    def test_later_component_does_not_replace_an_edited_file(self):
        self.install("AppendLine strings.txt x", {"Strings.txt": "new", "other.txt": "o"})
        self.assertEqual(self.read("STRINGS.TXT"), b"original STRINGS.TXT\r\nx\r\n")
        self.assertEqual(self.read("other.txt"), b"o")
        self.assertEqual(len(self.reporter.warnings), 1)
        self.assertIn("Strings.txt", self.reporter.warnings[0])

    def test_own_files_come_before_the_edit(self):
        self.install({"script.txt": "AppendLine strings.txt x", "strings.txt": "new"})
        self.assertEqual(self.read("STRINGS.TXT"), b"new\r\nx\r\n")

    def test_edits_are_written_before_files_move(self):
        self.write("D/A.TXT", b"a\r\n")
        self.install("\n".join([
            r"AppendLine d\a.txt 1", "RenameDirectory d E", r"AppendLine e\a.txt 2", r"CopyFile e\a.txt e\b.txt",
            r"AppendLine e\b.txt 3", r"RenameFile E\B.txt E\A.txt", r"AppendLine e\new.txt n",
            "CopyFilesWithExtension e F txt", r"AppendLine e\a.txt 4", "CopyDirectory e G", r"AppendLine g\a.txt 5",
            r"DeleteFile g\a.txt",
        ]))
        self.assertEqual(self.read("F/A.TXT") if "A.TXT" in self.names("F") else self.read("F/A.txt"),
                         b"a\r\n1\r\n2\r\n3\r\n")
        self.assertEqual(self.names("G"), ["new.txt"])
        self.assertEqual(self.read("F/new.txt"), b"n\r\n")

    def test_replaced_file_loses_its_edits(self):
        self.install("AppendLine strings.txt x\nCopyFile resdata.txt strings.txt")
        self.assertEqual(self.read("STRINGS.TXT"), b"original RESDATA.TXT\r\n")

    def test_patch_and_text_edit_of_one_file(self):
        self.write("X.TXT", b"abc\n")
        self.install({"script.txt": "AppendLine x.txt def\nApplyPatch p.202 x.txt\nAppendLine x.txt g",
                      "p.202": make_202("X", [(4, b"D")])})
        self.assertEqual(self.read("X.TXT"), b"abc\nDef\ng\n")


class PreflightTest(EngineTest):
    def assert_refused(self, component, pattern=""):
        package, items = self.load({"A": component})
        with self.assertRaisesRegex(PackageError, pattern):
            preflight(package, items)
        before = sorted(self.folder.rglob("*"))
        with self.assertRaises(XwaError):
            install(package, items, self.game, self.reporter, self.log.append)
        self.assertEqual(sorted(self.folder.rglob("*")), before)

    def test_hostile_file_paths(self):
        for name in ("../x", "..\\x", "a/../../x", "/tmp/x", "\\x", "C:\\x", "C:x", "%HOME%\\x", "OverwriteOn/../x",
                     "OverwriteIfNewer//x"):
            with self.subTest(name):
                self.assert_refused({name: "bad"}, "Component A, file")

    def test_hostile_script_lines(self):
        for line in ("Explode", "deletefile x", "DeleteFile", "DeleteFile a b", "DeleteDirectory .", 'DeleteDirectory ""',
                     r"DeleteDirectory .\.", r"DeleteFile ..\x", "DeleteFile /etc/passwd", r"CopyFile STRINGS.TXT C:\x",
                     r"CopyFile STRINGS.TXT %HOME%\x", "DeleteFilesWithExtension .. txt", "InsertLine x -1 a",
                     "InsertLine x one a", "InsertLine x 99999999 a", "ApplyPatch none.202 STRINGS.TXT",
                     "ApplyPatch cut.202 STRINGS.TXT", r"SetConfigLine ..\hooks a b", 'DeleteFile "a', 'DeleteFile a"b"',
                     'DeleteFile "a"b'):
            with self.subTest(line):
                self.assert_refused({"script.txt": f"; first\r\n{line}", "cut.202": "x"}, "Component A, script line 2")

    def test_symlink_entry(self):
        with self.assertRaisesRegex(PackageError, "links"):
            preflight(*self.load({"A": symlink_zip()}))

    def test_all_problems_are_listed_up_to_a_limit(self):
        package, items = self.load({"A": {"../x": "", "script.txt": "Bad\n" * 30}, "B": {"script.txt": "Worse"}})
        with self.assertRaises(PackageError) as caught:
            preflight(package, items)
        self.assertEqual(len(str(caught.exception).splitlines()), 22)
        self.assertIn("and 12 more", str(caught.exception))
        change(items, [], ["A"])
        with self.assertRaisesRegex(PackageError, "Worse"):
            preflight(package, items)
        change(items, [], ["B"])
        preflight(package, items)

    def test_parse_line(self):
        self.assertEqual(parse_line('  A  "b  c"\t"" """x""" d'), ["A", "b  c", "", '"x"', "d"])
        for text in ('A "b', 'A b"', 'A "b"c', 'A "'):
            with self.subTest(text), self.assertRaises(ScriptError):
                parse_line(text)

    def test_package_commands(self):
        package, items = self.load({"A": {"script.txt": 'DeleteFile a\nDeleteFile b\nOdd\nx "'}})
        self.assertEqual(package_commands(package, items), {"DeleteFile": 2, "Odd": 1})
        self.assertIn("DeleteFile", COMMANDS)


class RequirementsTest(EngineTest):
    def check(self, method, parameters=(), file="version.txt"):
        package, _ = self.load({}, requirements=[
            {"Name": "R", "Description": "d", "FileName": file, "Method": method, "Parameters": list(parameters)}])
        failed = check_requirements(package, self.game)
        self.assertIn(failed, ([], ["R: d"]))
        return not failed

    def test_methods(self):
        self.write("VERSION.TXT", b"Alpha\r\nBeta 2\r\n")
        for method, parameters, expected in (
            ("AllLinesMustExist", ["alpha", "BETA 2"], True), ("AllLinesMustExist", ["alpha", "beta"], False),
            ("OneLineMustExist", ["x", "alpha"], True), ("OneLineMustExist", ["x"], False),
            ("AllLinesMustNotExist", ["alpha", "x"], True), ("AllLinesMustNotExist", ["alpha", "beta 2"], False),
            ("OneLineMustNotExist", ["alpha", "x"], False), ("OneLineMustNotExist", ["x"], True),
            ("AllLinesMustMatch", ["^al", r"\d$"], True), ("AllLinesMustMatch", ["^al", "x"], False),
            ("OneLineMustMatch", ["^AL", "x"], True), ("AllLinesMustNotMatch", ["^al", "x"], True),
            ("OneLineMustNotMatch", ["^al", "x"], False),
            ("OneLineMustNotMatch", [], True), ("OneLineMustExist", [], True),
        ):
            with self.subTest(method=method, parameters=parameters):
                self.assertEqual(self.check(method, parameters), expected)

    def test_missing_file(self):
        self.assertTrue(self.check("FileMustExist", file="strings.txt"))
        self.assertFalse(self.check("FileMustNotExist", file="strings.txt"))
        self.assertFalse(self.check("FileMustExist"))
        self.assertTrue(self.check("FileMustNotExist"))
        self.assertFalse(self.check("OneLineMustExist", ["a"]))
        self.assertTrue(self.check("OneLineMustNotExist", ["a"]))

    def test_errors(self):
        self.write("VERSION.TXT", b"a")
        for method, parameters, file in (("Other", [], "version.txt"), ("OneLineMustMatch", ["("], "version.txt"),
                                         ("FileMustExist", [], "../x")):
            with self.subTest(method), self.assertRaisesRegex(PackageError, "Requirement 'R'"):
                self.check(method, parameters, file)


if __name__ == "__main__":
    unittest.main()
