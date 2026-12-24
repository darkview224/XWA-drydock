import unittest

from xwa_drydock.errors import PackageError
from xwa_drydock.textedit import IniFile, TextFile, decode_1252, encode_1252


def edited(data: bytes, method: str, *arguments) -> bytes:
    file = IniFile(data)
    getattr(file, method)(*arguments)
    return file.to_bytes()


class TextFileTest(unittest.TestCase):
    def test_all_bytes_survive(self):
        data = bytes(range(256)) * 2
        self.assertEqual(TextFile(data).to_bytes(), data)
        self.assertEqual(encode_1252(decode_1252(data)), data)
        self.assertEqual(decode_1252(b"\x80\x81"), "\u20ac\x81")

    def test_odd_line_ends_and_missing_last_one_survive(self):
        for data in (b"", b"a", b"a\r\nb\nc\rd", b"\r\n\n\r", b"\xef\xbb\xbfa\n"):
            with self.subTest(data=data):
                self.assertEqual(TextFile(data).to_bytes(), data)

    def test_append(self):
        self.assertEqual(edited(b"", "append", "x"), b"x\r\n")
        self.assertEqual(edited(b"a", "append", "x"), b"a\r\nx\r\n")
        self.assertEqual(edited(b"a\nb", "append", "x"), b"a\nb\nx\n")
        self.assertEqual(edited(b"a\nb\r\nc\n", "append", "\u20ac"), b"a\nb\r\nc\n\x80\n")

    def test_insert(self):
        self.assertEqual(edited(b"a\nb", "insert", 0, "x"), b"x\na\nb")
        self.assertEqual(edited(b"a\nb", "insert", 2, "x"), b"a\nb\nx\n")
        self.assertEqual(edited(b"a", "insert", 3, "x"), b"a\r\n\r\n\r\nx\r\n")

    def test_replace(self):
        self.assertEqual(edited(b"a\nb", "replace", 1, "x"), b"a\nx")
        self.assertEqual(edited(b"a\n", "replace", 2, "x"), b"a\n\nx\n")

    def test_delete(self):
        self.assertEqual(edited(b"a\nb", "delete", 1), b"a")
        self.assertEqual(edited(b"a\nb\n", "delete", 0), b"b\n")
        self.assertEqual(edited(b"a\nb\n", "delete", 2), b"a\nb\n")
        self.assertEqual(edited(b"a", "delete", 0), b"")

    def test_remove_text_ignores_case(self):
        self.assertEqual(edited(b"A\nb\na \na\n\x8a\n", "remove_text", "a"), b"b\na \n\x8a\n")
        self.assertEqual(edited(b"\x8a\n", "remove_text", "\u0161"), b"")

    def test_utf16_is_refused(self):
        with self.assertRaises(PackageError):
            TextFile("x".encode("utf-16"))


class IniFileTest(unittest.TestCase):
    DATA = b"; top\r\n\r\n[One]\r\na=1\r\n;b=2\r\n\r\n [ two ] \r\nB = 2\r\n"

    def test_set_existing_value(self):
        self.assertEqual(edited(self.DATA, "set_value", "ONE", "A", "5"), self.DATA.replace(b"a=1", b"A = 5"))
        self.assertEqual(edited(self.DATA, "set_value", "Two", "b", "x y"), self.DATA.replace(b"B = 2", b"b = x y"))

    def test_new_key_goes_before_the_trailing_empty_lines(self):
        self.assertEqual(edited(self.DATA, "set_value", "One", "b", "3"),
                         self.DATA.replace(b";b=2\r\n", b";b=2\r\nb = 3\r\n"))

    def test_value_before_the_first_section(self):
        self.assertEqual(edited(self.DATA, "set_value", "", "a", "1"), self.DATA.replace(b"top\r\n", b"top\r\na = 1\r\n"))
        self.assertEqual(edited(b"[x]\n", "set_value", "", "a", "1"), b"a = 1\n[x]\n")

    def test_new_section(self):
        self.assertEqual(edited(b"[x]", "set_value", "y", "a", "1"), b"[x]\r\n[y]\r\na = 1\r\n")
        self.assertEqual(edited(b"", "add_line", "y", "line"), b"[y]\r\nline\r\n")

    def test_bom_before_a_section(self):
        self.assertEqual(edited(b"\xef\xbb\xbf[x]\n", "add_line", "X", "a"), b"\xef\xbb\xbf[x]\na\n")

    def test_duplicate_sections(self):
        data = b"[x]\na\n[y]\nb\n[X]\nc\n"
        self.assertEqual(edited(data, "add_line", "x", "n"), b"[x]\na\nn\n[y]\nb\n[X]\nc\n")
        self.assertEqual(edited(data, "clear_section", "x"), b"[y]\nb\n")
        self.assertEqual(edited(b"[x]\na\n[x]\nb", "clear_section", "x"), b"")

    def test_clear_missing_section(self):
        file = IniFile(self.DATA)
        self.assertFalse(file.clear_section("three"))
        self.assertEqual(file.to_bytes(), self.DATA)

    def test_copy_section(self):
        data = b"[a]\n1\n2\n\n[b]\n3\n\n[c]"
        self.assertEqual(edited(data, "copy_section", "a", "B"), b"[a]\n1\n2\n\n[b]\n1\n2\n\n[c]")
        self.assertEqual(edited(data, "copy_section", "a", "c"), b"[a]\n1\n2\n\n[b]\n3\n\n[c]\n1\n2\n")
        self.assertEqual(edited(data, "copy_section", "b", "d"), data + b"\n[d]\n3\n")
        self.assertEqual(edited(data, "copy_section", "a", "A"), data)
        self.assertEqual(edited(data, "copy_section", "none", "a"), data)

    def test_remove_beginning_with(self):
        self.assertEqual(edited(b"[a]\nAbc=1\nxabc\nab\n[b]\nabc\n", "remove_beginning_with", "A", "aB"),
                         b"[a]\nxabc\n[b]\nabc\n")


if __name__ == "__main__":
    unittest.main()
