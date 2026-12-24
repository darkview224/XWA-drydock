"""Plain-text tables."""

from __future__ import annotations

from collections.abc import Collection

from .ui import clean

GAP = "  "
NARROWEST = 8   # a column isn't cut to less than this


def _fit(widths: list[int], right: Collection[int], width: int) -> list[int]:
    """Narrow the widest left-aligned columns, never the first, until the table fits."""
    widths = list(widths)
    columns = [i for i in range(1, len(widths)) if i not in right]
    excess = sum(widths) + len(GAP) * (len(widths) - 1) - width
    for _ in range(excess):
        widest = max(columns, key=lambda i: widths[i], default=None)
        if widest is None or widths[widest] <= NARROWEST:
            break
        widths[widest] -= 1
    return widths


def render(headers: list[str], rows: list[list[str]], right: Collection[int] = (), width: int | None = None) -> str:
    """The table, without a line end after the last row.

    `right` has the indexes of right-aligned columns. With `width`, long
    left-aligned columns are cut to make the lines fit, as far as possible.
    """
    table = [[clean(cell) for cell in row] for row in [headers, *rows]]
    widths = [max(map(len, column)) for column in zip(*table, strict=True)]
    if width is not None:
        widths = _fit(widths, right, width)

    def line(cells: list[str]) -> str:
        parts = []
        for index, (cell, size) in enumerate(zip(cells, widths)):
            if len(cell) > size:
                cell = cell[:size - 1].rstrip() + "…"
            parts.append(cell.rjust(size) if index in right else cell.ljust(size))
        return GAP.join(parts).rstrip()

    header, *body = table
    return "\n".join(line(cells) for cells in [header, ["-" * size for size in widths], *body])
