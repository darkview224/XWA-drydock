import struct
import unittest

from fakes import make_202
from xwa_drydock import patch202
from xwa_drydock.errors import PackageError


class Patch202Test(unittest.TestCase):
    def test_parse_and_apply(self):
        patch = patch202.parse(make_202("GAME.EXE", [(2, b"XY"), (0, b"Z")], "a comment"))
        self.assertEqual((patch.target, patch.comment), ("GAME.EXE", "a comment"))
        content = bytearray(b"012345")
        patch202.apply(patch, content)
        self.assertEqual(content, b"Z1XY45")

    def test_every_cut_is_noticed(self):
        data = make_202("GAME.EXE", [(2, b"XY"), (0, b"Z")])
        for size in range(len(data)):
            with self.subTest(size=size), self.assertRaises(PackageError):
                patch202.parse(data[:size])

    def test_negative_offset(self):
        data = b"A".ljust(13, b"\0") + struct.pack("<HiB", 1, -1, 1) + b"x"
        with self.assertRaisesRegex(PackageError, "negative"):
            patch202.parse(data)

    def test_short_target_is_untouched(self):
        content = bytearray(b"0123")
        with self.assertRaises(PackageError):
            patch202.apply(patch202.parse(make_202("A", [(0, b"X"), (3, b"YZ")])), content)
        self.assertEqual(content, b"0123")

    def test_last_byte_can_be_patched(self):
        content = bytearray(b"0123")
        patch202.apply(patch202.parse(make_202("A", [(2, b"YZ")])), content)
        self.assertEqual(content, b"01YZ")


if __name__ == "__main__":
    unittest.main()
