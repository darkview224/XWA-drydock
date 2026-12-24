import pytest

from xwa_drydock.rtf import is_rtf, to_text


@pytest.mark.parametrize("body, text", [
    (rb"One\par\par\par\par Two \b bold\b0  end", "One\n\nTwo bold end"),
    (rb"\'a9 2025 \ldblquote x\rdblquote  it\rquote s \{ok\} a\\b\~c", "\u00a9 2025 \u201cx\u201d it\u2019s {ok} a\\b c"),
    (rb"\u8220\'93quoted\u8221\'94 \u-10179?\u-8704?", "\u201cquoted\u201d \U0001f600"),
    (rb"{\uc2\u8364ab}c", "\u20acc"),
    (rb"\ansicpg1251\'c4\'e0", "\u0414\u0430"),
    (rb"\ansicpg932\'82\'a0", "\u3042"),
    (rb"\ansicpg99999\'e9", "\u00e9"),
    (b"split\r\n words", "split words"),
    (rb"a\cell b\row c", "a\tb\nc"),
    (rb'{\field{\*\fldinst HYPERLINK "http://x"}{\fldrslt the link}}', "the link"),
    (rb"{\fonttbl{\f0 Arial;}}{\*\generator W;}{\info{\title T}}{\pict\pngblip 89504e}x", "x"),
    (rb"a\bin5 }}{{\b", "ab"),
    (rb"open {{{ groups", "open  groups"),
    (rb"}}} closed", " closed"),
    (b"end \\", "end }"),
])
def test_text(body, text):
    assert to_text(b"{\\rtf1\\ansi " + body + b"}") == text


def test_big_pictures():
    picture = b"0123456789abcdef" * 8 + b"\r\n"
    assert to_text(b"{\\rtf1 before {\\*\\shppict{\\pict " + picture * 100_000 + b"}} after}") == "before  after"


def test_is_rtf():
    assert is_rtf(b" {\\rtf1 x}") and not is_rtf(b"plain") and not is_rtf(b"")
