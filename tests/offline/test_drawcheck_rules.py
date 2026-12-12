"""
The drawing rule check (_dc_issues, check_drawing) fed with synthetic sheets: hand-made
annotation dicts, view outlines and model sizes instead of a live SolidWorks drawing. Each test
builds one clean drawing, breaks one rule, and checks that rule (and only that rule) fires with
the documented penalty.

Every sheet gets a general note (units, tolerances, Y14.5) at the bottom left, outside the title
block region, so the sheet-level rules S8/N1 stay quiet unless a test removes it.
"""

import ast
import math
import inspect
import re

import pytest

from solidworks_mcp.automation import drawcheck as dc
from solidworks_mcp.automation.drawcheck import _PENALTY, _RULES, _SEV_W, DrawingCheckOperations, _Hs

SHEET = (0.297, 0.210)                        # A4 landscape, metres
OUTLINE = (0.050, 0.050, 0.150, 0.120)        # the one view, 100 x 70 mm


class View:
    def __init__(self, name="Drawing View1", outline=OUTLINE, scale=1.0, type_=7, base=None,
                 direction=(0, 0, 1)):
        self.Name, self.GetOutline, self.ScaleDecimal = name, outline, scale
        self.Type, self.GetBaseView, self.direction = type_, base, direction


class Sheet:
    def __init__(self, size=SHEET):
        self.GetProperties2 = [0, 0, 0, 0, 0, size[0], size[1]]


class Drawing:
    def __init__(self, size=SHEET):
        self.GetCurrentSheet = Sheet(size)


class Model:
    GetType = 1     # a part


GENERAL_NOTE = ("UNITS: MILLIMETERS. TOLERANCES UNLESS OTHERWISE SPECIFIED: X.X ±0.1. "
                "INTERPRET DIMENSIONS AND TOLERANCES PER ASME Y14.5-2018")


class Check(DrawingCheckOperations):
    """DrawingCheckOperations with the COM-reading parts replaced by plain data."""

    def __init__(self, items=(), views=None, unit="mm", segs=(), circles=(), ext=(), holes=(),
                 view_circles=None, marks=None, empty_fields=(), general_note=GENERAL_NOTE, sheet=SHEET,
                 hole_groups=None):
        self.items = list(items)
        if general_note:
            self.items.append(note("GeneralNote@Sheet1", (0.010, 0.010, 0.090, 0.0135), kind="title_block",
                                   view="Sheet1", text=general_note))
        self.sheet, self.hole_groups = sheet, hole_groups
        self.views = list(views) if views is not None else [View()]
        self.unit, self.segs, self.circles = unit, list(segs), list(circles)
        self.ext, self.holes = list(ext), list(holes)
        self.view_circles = view_circles or {}
        self.marks = marks or {}
        self.empty_fields = list(empty_fields)

    # stand-ins for other mixins / COM reads
    def _lin_unit(self, drw):
        return self.unit

    def _views(self, drw):
        return self.views

    def _dc_items(self, drw):
        return self.items

    def _dc_geometry(self, drw):
        return self.segs, self.circles

    def _dc_model(self, drw):
        return (Model() if self.hole_groups is not None else None), self.ext, self.holes

    def _geo_holes(self, m):
        return [], list(self.hole_groups or [])

    def _view_dir(self, v):
        return v.direction

    def _pd_view_items(self, v):
        # a circle is (x, y) on the sheet, or (x, y, model radius)
        return [dict({"kind": "circle", "cs": tuple(c[:2])}, **({"r": c[2]} if len(c) > 2 else {}))
                for c in self.view_circles.get(v.Name, [])]

    def _dc_center_marks(self, v):
        return self.marks.get(v.Name, [])

    def _dc_empty_fields(self, drw):
        return self.empty_fields

    def _active_drawing(self):
        return Drawing(self.sheet), None

    def _result(self, success, message, error_code=None, data=None):
        return {"success": success, "message": message, "data": data}

    def run(self):
        return self._dc_issues(Drawing(self.sheet))


def dim(name, box, value=0.1, type_=2, view="Drawing View1", texts=None, lines=(), height=0.0035,
        angles=None):
    return {"name": name, "view": view, "kind": "dimension", "type": type_, "value": value,
            "boxes": [box], "texts": texts if texts is not None else [f"{value * 1000:g}"],
            "lines": list(lines), "heights": [height], "angles": list(angles or [0.0])}


def note(name, box, kind="note", view="Drawing View1", text="NOTE", height=0.0035):
    return {"name": name, "view": view, "kind": kind, "type": 0, "value": None, "boxes": [box],
            "texts": [text], "lines": [], "heights": [height]}


# A width dimension 10 mm above the view and a height dimension 10 mm right of it.
W = dim("D1@Drawing View1", (0.095, 0.128, 0.105, 0.1315), value=0.100)
H = dim("D2@Drawing View1", (0.158, 0.083, 0.168, 0.0865), value=0.070)


def kinds(issues):
    return sorted(i["kind"] for i in issues)


def score_of(issues):
    return max(0, round(100 - sum(_PENALTY.get(i["kind"], 2) for i in issues), 1))


# ---------------------------------------------------------------- the penalty table
def test_penalty_table_values():
    assert _SEV_W == {"error": 5, "warning": 2, "info": 0.5, "reminder": 0}
    assert set(_PENALTY) == set(_RULES)
    for kind, (_, sev) in _RULES.items():
        assert _PENALTY[kind] == _SEV_W[sev]
    assert _PENALTY["empty_title_field"] == 0          # reminder, never scored
    assert {k for k, v in _PENALTY.items() if v == 0} == {"empty_title_field"}


def test_every_rule_the_check_emits_has_a_penalty():
    """add("kind", ...) calls in _dc_issues and the per-item problem kinds must all be in _PENALTY,
    otherwise they silently cost the default 2 points."""
    src = inspect.getsource(dc)
    emitted = set(re.findall(r'add\("([a-z_]+)"', src))
    emitted |= set(re.findall(r'out\.append\(\("([a-z_]+)"', src))
    assert emitted, "pattern found nothing; update this test"
    assert emitted <= set(_PENALTY), sorted(emitted - set(_PENALTY))
    unused = set(_PENALTY) - emitted
    assert not unused, f"penalties for rules nothing emits: {sorted(unused)}"


def test_fix_drawing_movable_kinds_are_known():
    tree = ast.parse(inspect.getsource(DrawingCheckOperations._fix_drawing).lstrip())
    sets = [n for n in ast.walk(tree) if isinstance(n, ast.Set)]
    movable = {e.value for s in sets for e in s.elts if isinstance(e, ast.Constant)}
    assert movable and movable <= set(_PENALTY), sorted(movable - set(_PENALTY))


def test_std_scales():
    s = dc._STD_SCALES
    assert 1 in s and all(x > 0 for x in s)
    assert s == sorted(s, reverse=True)
    assert len(set(s)) == len(s)


def test_split():
    issues = [{"kind": "text_overlap"}, {"kind": "empty_title_field"}, {"kind": "made_up_rule"}]
    scored, reminders = dc._split(issues)
    assert [i["kind"] for i in scored] == ["text_overlap", "made_up_rule"]   # unknown kinds still count
    assert [i["kind"] for i in reminders] == ["empty_title_field"]


# ---------------------------------------------------------------- clean baseline
def test_clean_drawing_scores_100():
    score, issues, items, size, tb_box, views, geo = Check([W, H], ext=[0.1, 0.07]).run()
    assert issues == [] and score == 100
    assert size == SHEET and tb_box is None
    assert views == [("Drawing View1", OUTLINE)]


# ---------------------------------------------------------------- one broken rule at a time
def test_text_overlap_reported_once_per_pair():
    b = dim("D3@Drawing View1", (0.100, 0.129, 0.110, 0.1325), value=0.05)
    score, issues, *_ = Check([W, H, b], ext=[0.1, 0.07]).run()
    assert kinds(issues) == ["text_overlap"]
    assert sorted(issues[0]["items"]) == sorted([W["name"], b["name"]])
    assert score == 100 - _PENALTY["text_overlap"]


def test_off_sheet():
    a = dim("D3@Drawing View1", (0.001, 0.08, 0.011, 0.0835), value=0.05)
    _, issues, *_ = Check([W, H, a], ext=[0.1, 0.07]).run()
    assert "off_sheet" in kinds(issues)


def test_text_over_title_block():
    tb = note("Title@Sheet1", (0.200, 0.010, 0.280, 0.040), kind="title_block", view="Sheet1")
    n = note("Note1@Drawing View1", (0.210, 0.020, 0.230, 0.0235))
    score, issues, _, _, tb_box, *_ = Check([W, H, tb, n], ext=[0.1, 0.07]).run()
    assert tb_box == pytest.approx((0.197, 0, SHEET[0], 0.043))
    assert kinds(issues) == ["over_title_block"]
    assert issues[0]["items"] == [n["name"]]


def test_title_block_text_is_not_checked_against_itself():
    tb1 = note("T1@Sheet1", (0.200, 0.010, 0.280, 0.020), kind="title_block", view="Sheet1")
    tb2 = note("T2@Sheet1", (0.200, 0.015, 0.280, 0.025), kind="title_block", view="Sheet1")
    _, issues, *_ = Check([W, H, tb1, tb2], ext=[0.1, 0.07]).run()
    assert issues == []


def test_text_crosses_another_items_line():
    crossing = dim("D3@Drawing View1", (0.030, 0.140, 0.040, 0.1435), value=0.05,
                   lines=[((0.090, 0.130), (0.110, 0.130))])   # runs through W's text
    _, issues, *_ = Check([W, H, crossing], ext=[0.1, 0.07]).run()
    hits = [i for i in issues if i["kind"] == "text_crosses_line"]
    assert len(hits) == 1 and hits[0]["items"] == [W["name"], crossing["name"]]


def test_text_over_part_edges_and_circles():
    on_edge = dim("D3@Drawing View1", (0.07, 0.10, 0.08, 0.1035), value=0.05)
    _, issues, *_ = Check([W, H, on_edge], ext=[0.1, 0.07], segs=[((0.05, 0.102), (0.15, 0.102))]).run()
    assert kinds(issues) == ["text_over_part"]
    _, issues, *_ = Check([W, H, on_edge], ext=[0.1, 0.07], circles=[(0.075, 0.1017, 0.001)]).run()
    assert kinds(issues) == ["text_over_part"]


def test_dimension_lines_running_across_the_part():
    across = dim("D3@Drawing View1", (0.158, 0.060, 0.168, 0.0635), value=0.05,
                 lines=[((0.052, 0.062), (0.165, 0.062))])    # 98 of 100 mm inside the view
    _, issues, *_ = Check([W, H, across], ext=[0.1, 0.07]).run()
    assert "line_over_part" in kinds(issues)
    short = dict(across, lines=[((0.140, 0.062), (0.165, 0.062))])
    _, issues, *_ = Check([W, H, short], ext=[0.1, 0.07]).run()
    assert "line_over_part" not in kinds(issues)


def test_far_from_view():
    far = dim("D3@Drawing View1", (0.200, 0.160, 0.210, 0.1635), value=0.05)
    _, issues, *_ = Check([W, H, far], ext=[0.1, 0.07]).run()
    assert kinds(issues) == ["far_from_view"]
    near = dim("D3@Drawing View1", (0.180, 0.083, 0.190, 0.0865), value=0.05)   # 30 mm away
    _, issues, *_ = Check([W, H, near], ext=[0.1, 0.07]).run()
    assert issues == []


def test_notes_are_never_far_from_view():
    n = note("Note1@Drawing View1", (0.020, 0.180, 0.060, 0.1835))
    _, issues, *_ = Check([W, H, n], ext=[0.1, 0.07]).run()
    assert issues == []


def test_dimension_lines_cross():
    a = dim("D3@Drawing View1", (0.020, 0.170, 0.030, 0.1735), value=0.05,
            lines=[((0.160, 0.140), (0.190, 0.170))])
    b = dim("D4@Drawing View1", (0.020, 0.180, 0.030, 0.1835), value=0.04,
            lines=[((0.160, 0.170), (0.190, 0.140))])
    _, issues, *_ = Check([W, H, a, b], ext=[0.1, 0.07]).run()
    assert "lines_cross" in kinds(issues)
    # the same lines in different views never count
    b2 = dict(b, view="Drawing View2")
    v2 = View("Drawing View2", (0.200, 0.050, 0.260, 0.100))
    _, issues, *_ = Check([W, H, a, b2], views=[View(), v2], ext=[0.1, 0.07]).run()
    assert "lines_cross" not in kinds(issues)


def test_small_text():
    small = dict(H, heights=[0.0018])
    _, issues, *_ = Check([W, small], ext=[0.1, 0.07]).run()
    assert kinds(issues) == ["small_text"]
    assert "1.8 mm" in issues[0]["message"]
    ok = dict(H, heights=[0.0025])
    assert Check([W, ok], ext=[0.1, 0.07]).run()[1] == []


@pytest.mark.parametrize("scale,odd", [(1, False), (0.5, False), (1 / 3, False), (2, False),
                                        (0.3, True), (0.6, True), (0.5005, False)])
def test_odd_scale(scale, odd):
    _, issues, *_ = Check([W, H], views=[View(scale=scale)], ext=[0.1, 0.07]).run()
    assert ("odd_scale" in kinds(issues)) is odd


def test_center_marks():
    c = (0.100, 0.085)
    _, issues, *_ = Check([W, H], ext=[0.1, 0.07], view_circles={"Drawing View1": [c, c]}).run()
    nc = [i for i in issues if i["kind"] == "no_center_mark"]
    assert len(nc) == 1 and nc[0]["message"].startswith("Drawing View1: 1 circle")
    _, issues, *_ = Check([W, H], ext=[0.1, 0.07], view_circles={"Drawing View1": [c]},
                          marks={"Drawing View1": [(0.1002, 0.0851)]}).run()
    assert issues == []


def test_empty_title_field_is_a_reminder_not_a_penalty():
    chk = Check([W, H], ext=[0.1, 0.07], empty_fields=[('$PRP:"PartNo"', "Note5")])
    score, issues, *_ = chk.run()
    assert kinds(issues) == ["empty_title_field"] and score == 100
    r = chk.check_drawing()
    assert r["success"] and r["data"]["score"] == 100
    assert r["data"]["issues"] == [] and len(r["data"]["reminders"]) == 1


def test_views_overlap_and_off_sheet():
    v2 = View("Drawing View2", (0.140, 0.060, 0.200, 0.110))
    v3 = View("Drawing View3", (0.250, 0.150, 0.320, 0.200))
    _, issues, *_ = Check([W, H], views=[View(), v2, v3], ext=[0.1, 0.07]).run()
    assert kinds(issues) == ["view_off_sheet", "view_overlap"]


def test_view_over_title_block():
    tb = note("Title@Sheet1", (0.200, 0.010, 0.280, 0.040), kind="title_block", view="Sheet1")
    v2 = View("Drawing View2", (0.210, 0.030, 0.260, 0.080))
    _, issues, *_ = Check([W, H, tb], views=[View(), v2], ext=[0.1, 0.07]).run()
    assert kinds(issues) == ["over_title_block"] and issues[0]["items"] == ["Drawing View2"]


# ---------------------------------------------------------------- duplicates and missing sizes
def test_duplicate_same_value_type_view():
    dup = dim("D3@Drawing View1", (0.095, 0.140, 0.105, 0.1435), value=0.100)
    _, issues, *_ = Check([W, H, dup], ext=[0.1, 0.07]).run()
    assert kinds(issues) == ["duplicate"]
    assert issues[0]["items"] == [W["name"], dup["name"]]


@pytest.mark.parametrize("change", [{"type_": 3}, {"view": "Drawing View2"}, {"value": 0.1001}])
def test_not_duplicate(change):
    v2 = View("Drawing View2", (0.200, 0.050, 0.260, 0.100))
    other = dim("D3@Drawing View1", (0.095, 0.140, 0.105, 0.1435), **{"value": 0.100, **change})
    if change.get("view") == "Drawing View2":
        other["boxes"] = [(0.225, 0.105, 0.235, 0.1085)]
    _, issues, *_ = Check([W, H, other], views=[View(), v2], ext=[0.1, 0.07]).run()
    assert "duplicate" not in kinds(issues)


def test_ordinate_dimensions_are_not_duplicates_and_cover_spans():
    o = [dim(f"O{i}@Drawing View1", (0.06 + 0.03 * i, 0.128, 0.065 + 0.03 * i, 0.1315),
             value=v, type_=1, texts=[f"{v * 1000:g}"]) for i, v in enumerate((0.0, 0.03, 0.1, 0.1))]
    _, issues, *_ = Check(o + [H], ext=[0.1, 0.07]).run()
    assert "duplicate" not in kinds(issues)
    assert "missing_extent" not in kinds(issues)


def test_ordinate_span_counts_as_overall_size():
    o = [dim(f"O{i}@Drawing View1", (0.06 + 0.03 * i, 0.128, 0.065 + 0.03 * i, 0.1315),
             value=v, type_=1, texts=[""]) for i, v in enumerate((0.02, 0.05, 0.12))]
    _, issues, *_ = Check(o + [H], ext=[0.1, 0.07]).run()   # 0.12 - 0.02 = 0.1
    assert "missing_extent" not in kinds(issues)


def test_missing_extent():
    _, issues, *_ = Check([W, H], ext=[0.1, 0.07, 0.02]).run()
    assert kinds(issues) == ["missing_extent"]
    assert "20.000 mm (Z)" in issues[0]["message"]


def test_extent_tolerance():
    # 0.2 % relative tolerance: 100.15 mm is matched by a 100 mm dimension, 100.3 mm is not
    assert Check([W, H], ext=[0.10015, 0.07]).run()[1] == []
    _, issues, *_ = Check([W, H], ext=[0.1003, 0.07]).run()
    assert kinds(issues) == ["missing_extent"]


@pytest.mark.parametrize("text,unit,hole,found", [
    ("<MOD-DIAM>6.5 THRU", "mm", 0.0065, True),
    ("2X <MOD-DIAM>6.5", "mm", 0.0065, True),       # "2X" is a count, 6.5 is the size
    ("2X <MOD-DIAM>6.5", "mm", 0.002, False),       # ... so 2 mm is not shown
    ("<MOD-DIAM>.250 THRU", "inch", 0.00635, True),
    ("<MOD-DIAM>0.25", "inch", 0.00635, True),
    ("M6x1.0", "mm", 0.006, False),                 # thread callouts are not read as sizes
    ("R3", "mm", 0.003, False),                     # "R3": 3 is glued to R
    ("<MOD-DIAM>12", "mm", 0.012, True),
])
def test_hole_sizes_read_from_callout_text(text, unit, hole, found):
    callout = dim("D3@Drawing View1", (0.020, 0.170, 0.030, 0.1735), value=0.5, texts=[text])
    w = dict(W, texts=[""])
    h = dict(H, texts=[""])
    _, issues, *_ = Check([w, h, callout], unit=unit, ext=[0.1, 0.07], holes=[hole]).run()
    assert ("missing_hole" not in kinds(issues)) is found, kinds(issues)


def test_hole_matched_by_dimension_value():
    d = dim("D3@Drawing View1", (0.020, 0.170, 0.030, 0.1735), value=0.008, texts=[""])
    _, issues, *_ = Check([W, H, d], ext=[0.1, 0.07], holes=[0.008]).run()
    assert "missing_hole" not in kinds(issues)


# ---------------------------------------------------------------- score and check_drawing output
def test_score_is_sum_of_penalties_and_floors_at_zero():
    many = [dim(f"D{i}@Drawing View1", (0.001, 0.08, 0.011, 0.0835), value=0.001 * (i + 1),
                texts=[""]) for i in range(20)]
    score, issues, *_ = Check(many, ext=[0.1, 0.07]).run()
    assert score == score_of(issues) == 0


def test_check_drawing_result_shape():
    b = dim("D3@Drawing View1", (0.100, 0.129, 0.110, 0.1325), value=0.05)
    r = Check([W, H, b], ext=[0.1, 0.07, 0.02]).check_drawing()
    d = r["data"]
    assert r["success"]
    assert d["score"] == 100 - _PENALTY["text_overlap"] - _PENALTY["missing_extent"]
    assert d["counts"] == {"text_overlap": 1, "missing_extent": 1}
    assert d["dimensions"] == 3 and d["notes"] == 0 and d["views"] == 1
    assert d["sheet_mm"] == [297.0, 210.0]
    assert r["message"].startswith(f"Score {d['score']}/100, 2 issue(s)")
    for i in d["issues"]:
        assert set(i) == {"kind", "rule", "severity", "message", "items", "where_mm", "fix"}
        assert i["fix"]


def test_check_drawing_reports_errors():
    class Broken(Check):
        def _dc_items(self, drw):
            raise RuntimeError("boom")
    r = Broken().check_drawing()
    assert not r["success"] and "boom" in r["message"]


# ---------------------------------------------------------------- reading text boxes
class DisplayData:
    def __init__(self, texts, lines=()):
        self.texts, self.lines = texts, list(lines)

    def GetTextCount(self):
        return len(self.texts)

    def GetTextAtIndex(self, i):
        return self.texts[i][0]

    def GetTextPositionAtIndex(self, i):
        return self.texts[i][1]

    def GetTextHeightAtIndex(self, i):
        return self.texts[i][2]

    def GetTextAngleAtIndex(self, i):
        return self.texts[i][3]

    def GetTextRefPositionAtIndex(self, i):
        return self.texts[i][4]

    def GetLineCount(self):
        return len(self.lines)

    def GetLineAtIndex(self, i):
        return self.lines[i]


class Ann:
    def __init__(self, data):
        self.data = data

    def GetDisplayData(self):
        return self.data


def test_text_box_from_display_data():
    h = 0.005
    hs = _Hs()
    data = DisplayData([("100", (0.1, 0.1, 0), h, 0.0, 1),            # bottom-left reference
                        ("<MOD-DIAM>6", (0.1, 0.2, 0), h, 0.0, 0),    # 2 chars, top-left reference
                        ("", (0, 0, 0), h, 0, 1),                    # empty: skipped
                        ("X", (0, 0, 0), 0, 0, 1),                   # zero height: skipped
                        ("90", (0.2, 0.1, 0), h, math.pi / 2, 1)],   # rotated 90 degrees
                       lines=[[1, 0, 0, 0, 0.01, 0.02, 0], [0, 0, 0, 0.03, 0.04, 0], [1, 2]])
    boxes, texts, lines = Check()._dc_text_boxes(Ann(data), hs)
    assert hs.angles == pytest.approx([0.0, 0.0, math.pi / 2])
    w3, w2 = 3 * h * dc._W, 2 * h * dc._W
    assert texts == ["100", "<MOD-DIAM>6", "90"] and hs == [h, h, h]
    assert boxes[0] == pytest.approx((0.1, 0.1, 0.1 + w3, 0.1 + h))
    assert boxes[1] == pytest.approx((0.1, 0.2 - h, 0.1 + w2, 0.2))
    assert boxes[2] == pytest.approx((0.2 - h, 0.1, 0.2, 0.1 + w2))
    assert lines == [((0, 0), (0.01, 0.02)), ((0, 0), (0.03, 0.04))]


def test_text_box_without_display_data():
    assert Check()._dc_text_boxes(Ann(None)) == ([], [], [])




def test_check_drawing_reports_final_and_skipped_checks():
    """A check that raised is reported in checks_skipped (the benchmark then withholds credit for its
    rule) instead of silently looking like a pass; final tells a final check from a fix-loop check."""
    class CountBreaks(Check):
        def _geo_holes(self, m):
            raise RuntimeError("model read failed")
    d = Check([W, H], ext=[0.1, 0.07]).check_drawing()["data"]
    assert d["final"] is False and d["checks_skipped"] == []
    d = CountBreaks([W, H], ext=[0.1, 0.07], hole_groups=[]).check_drawing(final=True)["data"]
    assert d["final"] is True and "count_mismatch" in d["checks_skipped"]
