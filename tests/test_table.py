import pytest

from xwa_drydock.table import render


def test_columns_are_aligned_without_trailing_spaces():
    text = render(["Mod", "Size", "Note"], [["NOVA", "5", "x"], ["COMETS-R", "1234", ""]], right={1})
    assert text.split("\n") == [
        "Mod       Size  Note",
        "--------  ----  ----",
        "NOVA         5  x",
        "COMETS-R  1234",
    ]


def test_no_rows():
    assert render(["A", "Bcd"], []) == "A  Bcd\n-  ---"


def test_control_characters_are_replaced():
    text = render(["A"], [["x\x1b[31m\ny"]])
    assert "\x1b" not in text
    assert len(text.split("\n")) == 3


def test_width_cuts_the_longest_left_column():
    text = render(["Mod", "Name", "Kind", "Size"], [["M" * 20, "n" * 60, "update", "9" * 12]], right={3}, width=60)
    row = text.split("\n")[-1]
    assert max(map(len, text.split("\n"))) == 60
    assert "M" * 20 in row and "update" in row and "9" * 12 in row
    assert "n…  update" in row


@pytest.mark.parametrize("right", [set(), {1}])
def test_width_never_cuts_the_first_or_right_columns(right):
    text = render(["Mod", "Size"], [["M" * 30, "1234"]], right=right, width=10)
    assert "M" * 30 + "  1234" in text


def test_width_that_is_enough_changes_nothing():
    rows = [["a", "b" * 20]]
    assert render(["A", "B"], rows, width=23) == render(["A", "B"], rows)
