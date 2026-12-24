import json
import os
import struct
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

from fakes import group, item, make_202, make_package, make_zip
from xwa_drydock.errors import PackageError, XwaError
from xwa_drydock.package import ALWAYS, IF_NEWER, Package, extract_plain_zip, is_package
from xwa_drydock.ui import Reporter

QUIET = Reporter(quiet=True)
CENTRAL = b"PK\x01\x02"


def patched(data: bytes, offset: int, fmt: str, value: int, *, local: int | None = None) -> bytes:
    """A zip with one entry, with a field of its headers changed."""
    result = bytearray(data)
    struct.pack_into(fmt, result, data.rindex(CENTRAL) + offset, value)
    if local is not None:
        struct.pack_into(fmt, result, local, value)
    return bytes(result)


def symlink_zip() -> bytes:
    return patched(make_zip({"link": "/etc"}), 38, "<I", 0o120777 << 16)


class PackageTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def package(self, components, **options) -> Package:
        package = Package(make_package(self.folder / "p.zip", [group([item("A")])], components, **options))
        self.addCleanup(package.close)
        return package

    def test_component_from_stored_and_compressed_entries(self):
        big = os.urandom(3_000_000)
        content = {
            "Sub\\": "", "Sub\\Big.bin": big, "OverwriteOn/x.txt": "1", "overwriteifnewer\\d\\y.txt": "22",
            "SCRIPT.TXT": b"\xef\xbb\xbf; no\r\n\r\n  AppendLine a \x80 \n# no\n// no\nDeleteFile b",
            "Fix.202": make_202("A", [(0, b"x")]), "sub/other.202": "z",
        }
        for stored in (True, False):
            with self.subTest(stored=stored):
                package = self.package({"A": content}, stored=stored)
                component = package.component("a")
                self.assertIs(package.component("A"), component)
                self.assertEqual([(f.path, f.mode, f.size) for f in component.files], [
                    ("Sub\\Big.bin", ALWAYS, len(big)), ("x.txt", ALWAYS, 1), ("d/y.txt", IF_NEWER, 2),
                    ("sub/other.202", ALWAYS, 1)])
                self.assertEqual(component.install_size, len(big) + 4)
                self.assertEqual(component.files[0].mtime, datetime(2025, 6, 1, 12).timestamp())
                self.assertEqual([(line.number, line.text) for line in component.script],
                                 [(3, "AppendLine a \u20ac"), (6, "DeleteFile b")])
                self.assertEqual(component.patch("fix.202"), content["Fix.202"])
                self.assertIsNone(component.patch("none"))
                with component.open(component.files[0]) as stream:
                    self.assertEqual(stream.read(), big)
                self.assertEqual(package.component_bytes, component.zip_size)
                self.assertEqual([path.name for path in self.folder.iterdir()], ["p.zip"])

    def test_utf16_script(self):
        """The graphics presets of the real packages have scripts in UTF-16."""
        text = "\ufeff//Preset\r\n\r\nSetConfigLine \"a.cfg\" \"k\" \"\u20ac\"\r\n"
        for encoding in ("utf-16-le", "utf-16-be"):
            with self.subTest(encoding):
                component = self.package({"A": {"Script.txt": text.encode(encoding)}}).component("A")
                self.assertEqual([(line.number, line.text) for line in component.script],
                                 [(3, 'SetConfigLine "a.cfg" "k" "\u20ac"')])
        with self.assertRaisesRegex(PackageError, "not valid UTF-16"):
            self.package({"A": {"Script.txt": b"\xff\xfea"}}).component("A")

    def test_temporary_file_elsewhere_when_the_folder_is_read_only(self):
        import xwa_drydock.package as module
        real = tempfile.TemporaryFile

        def refuse(dir=None):
            if dir is not None:
                raise PermissionError(13, "no")
            return real()

        with mock.patch.object(module.tempfile, "TemporaryFile", refuse):
            self.assertEqual(len(self.package({"A": {"x": "1"}}, stored=False).component("A").files), 1)

    def test_missing_component(self):
        package = self.package({"A": {}})
        self.assertIsNone(package.component("B"))
        self.assertIsNone(package.component(""))

    def test_info(self):
        requirement = {"NAME": "r", "FileName": "f", "Method": "FileMustExist", "Parameters": None}
        path = make_package(self.folder / "p.zip", [group([item("A", fixed=True)], name="g", switch=True,
                                                          visibility="Hide")], {}, requirements=[requirement],
                            extra={"ValidateXWingDirectory": True, "Other": False})
        with Package(path) as package:
            info = package.info
        self.assertEqual((info.name, info.version, info.flags), ("p", "1", ("ValidateXWingDirectory",)))
        self.assertTrue(info.groups[0].is_switch and info.groups[0].hidden and info.groups[0].items[0].is_fixed)
        self.assertEqual((info.requirements[0].name, info.requirements[0].parameters), ("r", ()))

    def test_bad_package_json(self):
        bad = [b"{", b"[]", b"\xff\xff", b"[" * 100_000, json.dumps({"Groups": [1]}).encode(),
               json.dumps({"Groups": [{"IsSwitch": "yes"}]}).encode(),
               json.dumps({"Requirements": [{"Parameters": [1]}]}).encode()]
        for data in bad:
            path = self.folder / "bad.zip"
            path.write_bytes(make_zip({"script.nsi": "", "Package.json": data}))
            with self.subTest(data=data[:40]), self.assertRaises(PackageError):
                Package(path)

    def test_not_a_package(self):
        path = self.folder / "x.zip"
        for data in (b"", b"text", make_zip({"a": "b"}), make_zip({"Package.json": "{}"})):
            path.write_bytes(data)
            self.assertFalse(is_package(path))
            with self.assertRaises(PackageError):
                Package(path)
        self.assertFalse(is_package(self.folder / "none"))
        with self.assertRaises(PackageError):
            Package(self.folder / "none")
        self.assertTrue(is_package(make_package(path, [], {})))

    def test_refused_entries(self):
        plain = make_zip({"bad\x1bname": "content"})
        cases = {
            "encrypted": patched(plain, 8, "<H", 1, local=6),
            "Deflate64": patched(plain, 10, "<H", 9, local=8),
            "links": symlink_zip(),
        }
        for reason, data in cases.items():
            with self.subTest(reason), self.assertRaisesRegex(PackageError, reason) as caught:
                self.package({"A": data}).component("A")
            self.assertRegex(str(caught.exception), "Component A: (bad name|link)")

    def test_damaged_component(self):
        good = make_zip({"a.txt": "content" * 100, "script.txt": "DeleteFile x"})
        for size in range(0, len(good), 7):
            with self.subTest(size=size), self.assertRaises(PackageError):
                self.package({"A": good[:size]}).component("A")

    def test_damaged_content(self):
        for method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
            data = bytearray(make_zip({"a.bin": bytes(range(256)) * 40}, compression=method))
            for index in range(50, 90):
                data[index] ^= 0xA5
            component = self.package({"A": bytes(data)}).component("A")
            with self.subTest(method=method), self.assertRaisesRegex(PackageError, "Component A: a.bin"):
                with component.open(component.files[0]) as stream:
                    stream.read()

    def test_wrong_size_in_the_directory(self):
        data = patched(make_zip({"a": "content"}), 24, "<I", 5000)
        component = self.package({"A": data}).component("A")
        with self.assertRaises(PackageError), component.open(component.files[0]) as stream:
            stream.read()

    def test_invalid_date(self):
        data = patched(make_zip({"a": "x"}), 14, "<H", 0)
        self.assertIsNone(self.package({"A": data}).component("A").files[0].mtime)

    def test_package_cut_short(self):
        path = make_package(self.folder / "p.zip", [], {"A": {"x": "y"}})
        path.write_bytes(path.read_bytes()[:-30])
        with self.assertRaises(PackageError):
            Package(path)


class PlainZipTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "plain.zip"

    def test_extract(self):
        self.path.write_bytes(make_zip({"Empty/": "", "DATA\\a.txt": "a", "data/B.TXT": "b"}))
        target = self.folder / "new" / "target"
        extract_plain_zip(self.path, target, QUIET)
        self.assertEqual((target / "DATA/a.txt").read_bytes(), b"a")
        self.assertEqual((target / "DATA/B.TXT").stat().st_mtime, datetime(2025, 6, 1, 12).timestamp())
        self.assertTrue((target / "Empty").is_dir())

    def test_hostile(self):
        for data in (make_zip({"ok": "1", "../x": "2"}), make_zip({"ok": "1", "C:\\x": "2"}), symlink_zip(), b"no"):
            self.path.write_bytes(data)
            with self.assertRaises(XwaError):
                extract_plain_zip(self.path, self.folder / "target", QUIET)
            self.assertEqual([path.name for path in self.folder.iterdir()], ["plain.zip"])


if __name__ == "__main__":
    unittest.main()
