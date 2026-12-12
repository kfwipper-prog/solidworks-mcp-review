"""
Hole tables in the held-back unlocated_hole rule (drawcheck._dc_final_issues), with fake COM tables.

A hole table locates only the holes its rows land on, by position, in its own view on its own
sheet. Before, one Ø6 row excused every Ø6 circle on every sheet. Without a SIZE header, the X/Y
columns are never read as sizes.
"""

import pytest
from test_drawcheck_rules import Check, View, dim

from solidworks_mcp.automation import drawcheck as dc

R6, R5 = 0.003, 0.0025                       # model radii, m
ORIGIN = (0.050, 0.050)                      # the table's origin on the sheet: the view's lower-left corner


class Table:
    Type = 1                                  # swTableAnnotation_HoleChart

    def __init__(self, cells):
        self.cells = cells
        self.RowCount, self.ColumnCount = len(cells), len(cells[0])

    def Text(self, r, c):
        return self.cells[r][c]


class SheetView:
    def __init__(self, name, tables=()):
        self.Name, self.GetTableAnnotations = name, list(tables)


class Drw:
    def __init__(self, sheets):
        self.GetViews = [[sv, *views] for sv, views in sheets]


def table(rows, header=("TAG", "X LOC", "Y LOC", "SIZE")):
    return Table([list(header)] + [list(r) for r in rows])


def at(x_mm, y_mm, origin=ORIGIN, scale=1.0, sy=1):
    return (origin[0] + x_mm / 1000 * scale, origin[1] + sy * y_mm / 1000 * scale)


NOLOC = dim("D9@Drawing View1", (0.020, 0.170, 0.030, 0.1735), value=0.03)


def unlocated(chk, drw):
    out = chk._dc_final_issues(drw, chk.items)
    return sorted((i["items"][0], i["where_mm"][0], i["where_mm"][1]) for i in out if i["kind"] == "unlocated_hole")


# ---------------------------------------------------------------- columns and sizes
@pytest.mark.parametrize("header,size_cols", [
    (["TAG", "X LOC", "Y LOC", "SIZE"], [3]),
    (["TAG", "X", "Y", "SIZE", "QTY"], [3]),
    (["TAG", "X LOC", "Y LOC"], []),          # no SIZE header: X/Y are not sizes
    (["TAG", "X", "Y", "QTY"], []),
    (["TAG", "X LOC", "Y LOC", "DIA"], [3]),  # an unknown header may still hold the size
])
def test_columns(header, size_cols):
    assert dc._hole_table_columns(header)["size"] == size_cols


def test_xy_columns_are_not_read_as_sizes_without_a_size_header():
    chk = Check([])
    drw = Drw([(SheetView("Sheet1", [table([("A1", "30", "6", "")], header=("TAG", "X LOC", "Y LOC", "NOTE"))]),
                [View()])])
    t = Table([["TAG", "X LOC", "Y LOC"], ["A1", "30", "6"]])
    drw.GetViews[0][0].GetTableAnnotations = [t]
    assert chk._dc_hole_tables(drw, 0.001) == {}
    t2 = table([("A1", "30", "12", "Ø6 THRU")])
    drw.GetViews[0][0].GetTableAnnotations = [t2]
    assert chk._dc_hole_tables(drw, 0.001) == {"*": {0.006}}


def test_parse_rows_in_inch():
    rows = dc._parse_hole_table([["TAG", "X LOC", "Y LOC", "SIZE"], ["A1", ".750", "1.500", "Ø.250 THRU"]], 0.0254)
    assert rows[0]["tag"] == "A1"
    assert rows[0]["x"] == pytest.approx(0.01905) and rows[0]["y"] == pytest.approx(0.0381)
    assert rows[0]["sizes"] == [pytest.approx(0.00635)]


# ---------------------------------------------------------------- matching rows to holes by position
def test_two_6mm_holes_on_different_sheets_only_one_tabled():
    """The table on sheet 1 lists hole A; the Ø6 hole on sheet 2 still needs a location."""
    v1, v2 = View("Drawing View1"), View("Drawing View2")
    drw = Drw([(SheetView("Sheet1", [table([("A1", "20", "30", "Ø6 THRU")])]), [v1]),
               (SheetView("Sheet2"), [v2])])
    chk = Check([NOLOC], views=[v1, v2], view_circles={"Drawing View1": [(*at(20, 30), R6)],
                                                         "Drawing View2": [(*at(40, 10), R6)]})
    assert unlocated(chk, drw) == [("Drawing View2", 90.0, 60.0)]


def test_untabled_6mm_hole_in_the_same_view_still_needs_a_location():
    v = View()
    drw = Drw([(SheetView("Sheet1", [table([("A1", "20", "30", "Ø6 THRU"), ("B1", "60", "25", "Ø5 THRU")])]), [v])])
    circles = [(*at(20, 30), R6), (*at(70, 40), R6), (*at(60, 25), R5)]
    chk = Check([NOLOC], views=[v], view_circles={"Drawing View1": circles})
    assert unlocated(chk, drw) == [("Drawing View1", 120.0, 90.0)]


def test_table_on_one_view_does_not_locate_the_same_size_in_another_view_on_the_sheet():
    v1 = View("Drawing View1")
    v2 = View("Drawing View2", (0.180, 0.050, 0.260, 0.120))
    drw = Drw([(SheetView("Sheet1", [table([("A1", "20", "30", "Ø6 THRU"), ("A2", "40", "10", "Ø6 THRU")])]),
                [v1, v2])])
    circles1 = [(*at(20, 30), R6), (*at(40, 10), R6)]
    circles2 = [(*at(20, 30, origin=(0.180, 0.050)), R6)]
    chk = Check([NOLOC], views=[v1, v2], view_circles={"Drawing View1": circles1, "Drawing View2": circles2})
    assert unlocated(chk, drw) == [("Drawing View2", 200.0, 80.0)]


@pytest.mark.parametrize("scale,sy,unit", [(1.0, 1, "mm"), (0.5, 1, "mm"), (2.0, -1, "mm"), (1.0, 1, "inch")])
def test_all_tabled_holes_are_located(scale, sy, unit):
    """Every row lands on its hole: at any view scale, with Y measured down, and in an inch table."""
    origin = (0.050, 0.120) if sy < 0 else ORIGIN
    v = View(scale=scale)
    holes = [(20, 30, R6), (40, 10, R6), (60, 25, R5)]

    def txt(mm):
        return f"{mm / 25.4:.3f}" if unit == "inch" else f"{mm:g}"
    rows = [(f"A{i}", txt(x), txt(y), f"Ø{txt(2 * r * 1000)} THRU") for i, (x, y, r) in enumerate(holes, 1)]
    drw = Drw([(SheetView("Sheet1", [table(rows)]), [v])])
    circles = [(*at(x, y, origin, scale, sy), r) for x, y, r in holes]
    circles.append((*at(20, 30, origin, scale, sy), 0.0055))       # a counterbore around hole A
    chk = Check([NOLOC], views=[v], unit=unit, view_circles={"Drawing View1": circles})
    assert unlocated(chk, drw) == []


def test_single_row_table_with_two_candidate_holes_locates_neither():
    """One Ø6 row and two Ø6 circles on the view: which hole the row means can't be told."""
    v = View()
    drw = Drw([(SheetView("Sheet1", [table([("A1", "20", "30", "Ø6 THRU")])]), [v])])
    chk = Check([NOLOC], views=[v], view_circles={"Drawing View1": [(*at(20, 30), R6), (*at(70, 40), R6)]})
    assert len(unlocated(chk, drw)) == 2


def test_match_table_pure():
    rows = [{"x": 0.02, "y": 0.03, "sizes": [0.006]}, {"x": 0.04, "y": 0.01, "sizes": [0.006]}]
    circ = [(at(20, 30), R6), (at(40, 10), R6), (at(70, 40), R6)]
    idx, n = dc._match_table(rows, circ, 1.0)
    assert n == 2 and idx == {0, 1}
    assert dc._match_table(rows, [], 1.0) == (set(), 0)
    # a size that matches no row never matches
    assert dc._match_table(rows[:1], [(at(20, 30), R5)], 1.0) == (set(), 0)
