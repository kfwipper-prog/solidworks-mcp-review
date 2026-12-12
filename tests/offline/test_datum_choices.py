"""Datum choices on the drawing tool: create_detailed_drawing takes `datums`, passes them to the
dimension planner, and returns the planner's open datum questions instead of dropping them."""
import ast
import copy
import inspect
import textwrap

import pytest

from solidworks_mcp import dimplan as dp
from solidworks_mcp.automation import partdrawing as pdw
from solidworks_mcp.automation.partdrawing import _parse_datums, _plan_summary

from dimplan_parts import _res, analyze, box_faces, cube, group


def bracket():
    """100 x 40 x 6 bracket, one Ø6 thru hole 20 mm from the left (-x) face."""
    lo, hi = [0, 0, 0], [100, 40, 6]
    return {"analyze_part": _res(analyze(lo, hi, [group(6, [(20, 20, 6)], depth=6)])),
            "list_faces": _res(box_faces(lo, hi))}


def x_location(plan):
    return [d["text"] for d in plan["dimensions"] if d.get("axis") == "x" and d.get("purpose") == "location"]


# ---- the bracket brief: left stop vs right stop ----------------------------------------------------

@pytest.mark.parametrize("brief, expect", [
    (None, "20"),
    ("B=-x", "20"),                 # left-hand stop
    ({"B": "-x"}, "20"),
    ("B=+x", "80"),                 # right-hand stop
    ({"B": "+x"}, "80"),
    ('{"B": {"axis": "x", "level_mm": 100, "sign": 1}}', "80"),
])
def test_bracket_hole_measured_from_the_chosen_stop(brief, expect):
    obs = bracket()
    before = copy.deepcopy(obs)
    datums, err = _parse_datums(brief)
    assert err is None
    plan = dp.plan_dimensions(obs, datums=datums)
    assert x_location(plan) == [expect]
    assert obs == before                     # the geometry is unchanged; only the datum moved


def test_right_stop_moves_the_origin_not_the_part():
    left = dp.plan_dimensions(bracket(), datums=_parse_datums("B=-x")[0])
    right = dp.plan_dimensions(bracket(), datums=_parse_datums("B=+x")[0])
    assert left["envelope_mm"] == right["envelope_mm"]
    assert left["origin_mm"][0] == 0 and right["origin_mm"][0] == 100
    assert _plan_summary(right)["datums"]["B"]["side"] == "+x"
    assert _plan_summary(left)["datums"]["B"]["side"] == "-x"


# ---- parsing ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("val, out", [
    (None, None), ("", None), ({}, None),
    ("A=-z, B=+x", {"A": "-z", "B": "+x"}),
    ("a: -Z; c=+y", {"A": "-z", "C": "+y"}),
    ({"b": "+X"}, {"B": "+x"}),
    ('{"A": "-z", "B": "+x"}', {"A": "-z", "B": "+x"}),
    ({"B": {"axis": "X", "level_mm": 12}}, {"B": {"axis": "x", "level_mm": 12.0}}),
    ({"B": {"axis": "x", "level_mm": 12, "sign": 1}}, {"B": {"axis": "x", "level_mm": 12.0, "sign": 1}}),
])
def test_parse_datums_accepts(val, out):
    assert _parse_datums(val) == (out, None)


@pytest.mark.parametrize("val", [
    "D=-z",                         # no datum D
    "A=sideways",
    "A -z",
    "{not json",
    ["-z"],
    {"A": 3},
    {"B": {"axis": "w", "level_mm": 1}},
    {"B": {"axis": "x"}},
    {"B": {"axis": "x", "level_mm": True}},
    {"B": {"axis": "x", "level_mm": 1, "sign": 2}},
    "A=-z, B=+z",                   # two datums on one axis
])
def test_parse_datums_rejects(val):
    out, err = _parse_datums(val)
    assert out is None and err and err.startswith("datums")


# ---- the planner's questions come back ---------------------------------------------------------------

def test_open_datum_question_is_returned():
    plan = dp.plan_dimensions(cube())       # every face of a cube scores the same
    s = _plan_summary(plan)
    assert [q["id"] for q in s["datum_questions"]] == ["datum_A"]
    q = s["datum_questions"][0]
    assert "datum A" in q["question"] and len(q["options"]) == 2 and q["chosen"] == 0
    assert set(s["datums"]) == {"A", "B", "C"}


def test_answering_the_question_closes_it():
    plan = dp.plan_dimensions(cube(), datums=_parse_datums("A=-y")[0])
    s = _plan_summary(plan)
    assert s["datum_questions"] == []
    assert s["datums"]["A"]["side"] == "-y" and s["datums"]["A"]["source"] == "override"


def test_plan_summary_without_a_plan():
    assert _plan_summary(None) == {"datums": {}, "datum_questions": []}


# ---- the drawing tool --------------------------------------------------------------------------------

class _NoCom:
    """Any COM access fails the test: a bad datum must be refused before SolidWorks is touched."""
    def __getattr__(self, name):
        raise AssertionError(f"touched SolidWorks: {name}")


def test_bad_datums_refused_before_any_com_call():
    ops = pdw.PartDrawingOperations.__new__(pdw.PartDrawingOperations)
    ops._result = lambda ok, msg, code, data=None: {"success": ok, "message": msg, "error_code": code}
    ops.__dict__["_sw_app"] = _NoCom()
    r = pdw.PartDrawingOperations._create_detailed_drawing(ops, "C:/x.SLDPRT", datums="A=-z, B=-z")
    assert r["success"] is False and "different axes" in r["message"]


def _src(fn):
    return ast.parse(textwrap.dedent(inspect.getsource(fn)))


def test_drawing_tool_passes_datums_to_the_planner():
    tree = _src(pdw.PartDrawingOperations._create_detailed_drawing)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "plan_dimensions"]
    assert calls, "plan_dimensions is not called"
    for c in calls:
        kws = {k.arg: k.value for k in c.keywords}
        assert isinstance(kws.get("datums"), ast.Name) and kws["datums"].id == "datums"
    names = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert {"_parse_datums", "_plan_summary"} <= names


def test_split_sheets_keep_the_datum_choice():
    src = inspect.getsource(pdw.PartDrawingOperations._pd_maybe_split)
    assert '"datums"' in src


def test_tool_schema_offers_datums():
    from solidworks_mcp import server
    src = inspect.getsource(server)
    i = src.index("name='create_detailed_drawing'") if "name='create_detailed_drawing'" in src \
        else src.index('create_detailed_drawing')
    assert "'datums'" in src[i:i + 8000]
