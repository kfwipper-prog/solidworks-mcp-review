"""
ASME Y14.5 / Y14.1 rule IDs, severities and the sheet, note and format rules of the drawing check,
plus the held-back final rules (_dc_final_issues). Uses the synthetic-sheet harness of
test_drawcheck_rules.py.
"""

import math
import re
from pathlib import Path

import pytest
from test_drawcheck_rules import GENERAL_NOTE, OUTLINE, Check, H, View, W, dim, kinds, note

from solidworks_mcp.automation import drawcheck as dc
from solidworks_mcp.automation.drawcheck import _PENALTY, _RULES, _SEV_W

DOC = Path(__file__).resolve().parents[2] / "docs" / "DRAWING_RULES.md"
EXT = [0.1, 0.07]


def issues_of(*items, **kw):
    kw.setdefault("ext", EXT)
    return Check([W, H, *items], **kw).run()[1]


# ---------------------------------------------------------------- the rule table
def test_every_kind_has_rule_id_and_valid_severity():
    for kind, (rule, sev) in _RULES.items():
        assert re.fullmatch(r"[SVDNG]\d{1,2}", rule), (kind, rule)
        assert sev in _SEV_W, (kind, sev)


def test_issue_record():
    i = dc._issue("text_overlap", "msg", ["a", "b"], (0.01, 0.02, 0.03, 0.04), "fix it")
    assert i == {"kind": "text_overlap", "rule": "D22", "severity": "error", "message": "msg",
                 "items": ["a", "b"], "where_mm": [10.0, 20.0, 30.0, 40.0], "fix": "fix it"}
    unknown = dc._issue("made_up", "m", [], (0, 0, 0, 0), "f")
    assert unknown["rule"] == "" and unknown["severity"] == "warning"


def _doc_rows():
    rows = {}
    for line in DOC.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 4 or cells[0] in ("Kind", "---") or set(cells[0]) <= {"-"}:
            continue
        kinds_ = [k.strip() for k in re.split(r",|/", cells[0])]
        rules = [r.strip() for r in cells[1].split("/")]
        sevs = [s.strip() for s in cells[2].split("/")]
        for n, k in enumerate(kinds_):
            rows[k] = (rules[min(n, len(rules) - 1)], sevs[min(n, len(sevs) - 1)])
    return rows


def test_docs_list_every_kind_with_its_rule_and_severity():
    rows = _doc_rows()
    assert set(rows) == set(_RULES), (sorted(set(_RULES) - set(rows)), sorted(set(rows) - set(_RULES)))
    for kind, (rule, sev) in _RULES.items():
        assert rows[kind] == (rule, sev), kind


def test_doc_score_formula_matches_weights():
    text = DOC.read_text(encoding="utf-8")
    assert "5 per error" in text and "2 per warning" in text and "0.5 per info" in text
    assert _SEV_W["error"] == 5 and _SEV_W["warning"] == 2 and _SEV_W["info"] == 0.5


def test_score_uses_severity_weights():
    far = dim("D3@Drawing View1", (0.200, 0.160, 0.210, 0.1635), value=0.05)    # info, 0.5
    score, issues, *_ = Check([W, H, far], ext=EXT).run()
    assert kinds(issues) == ["far_from_view"] and score == 99.5


# ---------------------------------------------------------------- sheet rules (S1, S8, N1)
@pytest.mark.parametrize("size,odd", [
    ((0.2794, 0.2159), False),    # ANSI A landscape
    ((0.2159, 0.2794), False),    # ANSI A portrait
    ((0.4318, 0.2794), False),    # ANSI B
    ((0.420, 0.297), False),      # ISO A3
    ((1.189, 0.841), False),      # ISO A0
    ((0.300, 0.200), True),
    ((0.2804, 0.2159), False),    # within 1 mm
    ((0.2814, 0.2159), True),
])
def test_odd_sheet_size(size, odd):
    assert ("odd_sheet_size" in kinds(issues_of(sheet=size))) is odd


def test_missing_general_notes():
    assert kinds(issues_of(general_note=None)) == ["no_standard_note", "no_tolerance_block", "no_units_note"]


@pytest.mark.parametrize("text,missing", [
    ("DIMENSIONS ARE IN INCHES. TOLERANCES ±.005. PER ASME Y14.5", []),
    ("UNITS MM; TOLERANCE ISO 2768-m", ["no_standard_note"]),
    ("INTERPRET PER ASME Y14.5-2018. ALL DIMENSIONS IN MILLIMETERS", ["no_tolerance_block"]),
    ("TOLERANCES ±0.1 ASME Y14.5", ["no_units_note"]),
])
def test_general_note_phrases(text, missing):
    assert kinds(issues_of(general_note=text)) == missing


def test_general_note_found_in_a_sheet_note_too():
    n = note("Note1@Drawing View1", (0.020, 0.170, 0.060, 0.1735), text=GENERAL_NOTE)
    assert kinds(issues_of(n, general_note=None)) == []


# ---------------------------------------------------------------- note rules (S11, D7)
@pytest.mark.parametrize("text,flag", [
    ("BREAK ALL EDGES", False),
    ("Break all edges", True),
    ("<FONT size=3.5>BREAK EDGES", False),     # lowercase inside a SolidWorks token does not count
    ("<MOD-DIAM>6 THRU", False),
])
def test_lowercase_note(text, flag):
    n = note("Note1@Drawing View1", (0.020, 0.170, 0.060, 0.1735), text=text)
    assert ("lowercase_note" in kinds(issues_of(n))) is flag


def test_lowercase_only_checks_notes():
    d = dim("D3@Drawing View1", (0.158, 0.060, 0.168, 0.0635), value=0.05, texts=["50 typ"])
    assert "lowercase_note" not in kinds(issues_of(d))


@pytest.mark.parametrize("text,flag", [
    ("DRILL <MOD-DIAM>6 THRU", True),
    ("REAM TO SIZE", True),
    ("MILL FLAT", True),
    ("BORE <MOD-DIAM>20", True),
    ("PUNCH 4X", True),
    ("ALL DIMENSIONS IN MILLIMETERS", False),    # MILL only as a whole word
    ("<HOLE-CBORE>12 COUNTERBORE", False),
    ("DRILLED", False),
])
def test_process_word(text, flag):
    n = note("Note1@Drawing View1", (0.020, 0.170, 0.080, 0.1735), text=text)
    assert ("process_word" in kinds(issues_of(n))) is flag


def test_process_word_in_dimension_text():
    d = dim("D3@Drawing View1", (0.158, 0.060, 0.168, 0.0635), value=0.006, texts=["<MOD-DIAM>6 DRILL"])
    assert "process_word" in kinds(issues_of(d))


# ---------------------------------------------------------------- number format (D10, D11)
@pytest.mark.parametrize("unit,text,kind", [
    ("inch", "0.250", "inch_format"),
    ("inch", ".250", None),
    ("inch", "<MOD-DIAM>0.25 THRU", "inch_format"),
    ("inch", "1.250", None),
    ("mm", ".5", "mm_format"),
    ("mm", "0.5", None),
    ("mm", "<MOD-DIAM>.8", "mm_format"),
    ("mm", "12.5", None),
])
def test_leading_zero(unit, text, kind):
    d = dim("D3@Drawing View1", (0.158, 0.060, 0.168, 0.0635), value=0.0005, texts=[text])
    found = {k for k in kinds(issues_of(d, unit=unit)) if k in ("inch_format", "mm_format")}
    assert found == ({kind} if kind else set())


# ---------------------------------------------------------------- unidirectional text (D12)
@pytest.mark.parametrize("angles,type_,flag", [
    ([0.0], 2, False),
    ([math.pi / 2], 2, True),
    ([0.0, 0.3], 2, True),            # any text of the dimension
    ([math.pi / 2], 1, False),        # ordinate dimensions are exempt
    ([0.01], 2, False),               # within 0.02 of horizontal
])
def test_not_unidirectional(angles, type_, flag):
    d = dim("D3@Drawing View1", (0.158, 0.060, 0.168, 0.0635), value=0.05, type_=type_, angles=angles)
    assert ("not_unidirectional" in kinds(issues_of(d))) is flag


def test_upside_down_text_is_not_unidirectional():
    d = dim("D3@Drawing View1", (0.158, 0.060, 0.168, 0.0635), value=0.05, angles=[math.pi])
    assert "not_unidirectional" in kinds(issues_of(d))


# ---------------------------------------------------------------- hole counts (D18)
def _callout(text):
    return dim("D3@Drawing View1", (0.020, 0.170, 0.040, 0.1735), value=0.0065, type_=6, texts=[text])


@pytest.mark.parametrize("text,groups,unit,flag", [
    ("2X <MOD-DIAM>6.5 THRU", [{"diameter_mm": 6.5, "count": 4}], "mm", True),
    ("4X <MOD-DIAM>6.5 THRU", [{"diameter_mm": 6.5, "count": 4}], "mm", False),
    ("4X<MOD-DIAM>6.5", [{"diameter_mm": 6.5, "count": 4}], "mm", False),
    ("2X <MOD-DIAM>8 THRU", [{"diameter_mm": 6.5, "count": 4}], "mm", False),   # no hole of that size
    ("<MOD-DIAM>6.5 THRU", [{"diameter_mm": 6.5, "count": 4}], "mm", False),    # no count given
    ("3X <MOD-DIAM>.250", [{"diameter_mm": 6.35, "count": 2}], "inch", True),
    ("2X <MOD-DIAM>.250", [{"diameter_mm": 6.35, "count": 2}], "inch", False),
    # two groups of the same size (e.g. a counterbore and a plain hole of one diameter) add up
    ("5X <MOD-DIAM>6.5", [{"diameter_mm": 6.5, "count": 2}, {"diameter_mm": 6.5, "count": 3}], "mm", False),
])
def test_count_mismatch(text, groups, unit, flag):
    ks = kinds(issues_of(_callout(text), unit=unit, hole_groups=groups))
    assert ("count_mismatch" in ks) is flag


def test_count_mismatch_needs_a_part():
    ks = kinds(issues_of(_callout("2X <MOD-DIAM>6.5"), hole_groups=None))
    assert "count_mismatch" not in ks


# ---------------------------------------------------------------- view rules (V1, V8)
def test_projected_view_alignment():
    base = View()
    right = View("Drawing View2", (0.180, 0.050, 0.230, 0.120), type_=4, base=base)   # same height
    off = View("Drawing View3", (0.180, 0.130, 0.230, 0.200), type_=4, base=base)     # moved both ways
    ks = kinds(Check([W, H], views=[base, right], ext=EXT).run()[1])
    assert "view_misaligned" not in ks
    iss = Check([W, H], views=[base, off], ext=EXT).run()[1]
    assert [i["items"] for i in iss if i["kind"] == "view_misaligned"] == [["Drawing View3"]]


def test_dimensions_on_pictorial_view():
    iso = View(direction=(0.577, 0.577, 0.577))
    iss = Check([W, H], views=[iso], ext=EXT).run()[1]
    assert [i["kind"] for i in iss] == ["pictorial_dimension"]
    assert "2 dimension(s)" in iss[0]["message"]


# ---------------------------------------------------------------- final rules (D5, D2)
def final(items, **kw):
    chk = Check(items, **kw)
    return chk._dc_final_issues(None, chk.items)


@pytest.mark.parametrize("value,text,unit,type_,flag", [
    (0.100, "100", "mm", 2, False),
    (0.100, "105", "mm", 2, True),           # overridden text
    (0.100, "100.4", "mm", 2, True),         # one decimal: must be within 0.05
    (0.10004, "100", "mm", 2, False),        # rounding to the shown places is fine
    (0.0254, "1.000", "inch", 2, False),
    (0.0254, "1.010", "inch", 2, True),
    (0.0065, "<MOD-DIAM>6.5", "mm", 6, False),
    (0.0065, "<MOD-DIAM>7", "mm", 6, False),   # 6.5 shown to 0 places may read 7
    (0.0065, "<MOD-DIAM>8", "mm", 6, True),
    (0.0065, "2X <MOD-DIAM>6.5 THRU", "mm", 6, False),   # the count is not the size
    (0.100, "105", "mm", 3, False),          # angular dimensions are not compared
    (0.100, "TYP", "mm", 2, False),          # no number shown
])
def test_text_mismatch(value, text, unit, type_, flag):
    d = dim("D1@Drawing View1", (0.095, 0.128, 0.105, 0.1315), value=value, type_=type_, texts=[text])
    out = final([d], unit=unit)
    assert ([i["kind"] for i in out] == ["text_mismatch"]) is flag
    if flag:
        assert out[0]["rule"] == "D5" and out[0]["severity"] == "error"


def test_text_mismatch_skips_multi_line_text():
    d = dim("D1@Drawing View1", (0.095, 0.128, 0.105, 0.1315), value=0.1, texts=["105", "+0.1"])
    assert final([d]) == []


HOLE = (0.080, 0.070)
CENTRE = ((OUTLINE[0] + OUTLINE[2]) / 2, (OUTLINE[1] + OUTLINE[3]) / 2)
V_LINE = ((HOLE[0], 0.050), (HOLE[0], 0.130))     # vertical extension line through the hole: locates x
H_LINE = ((0.030, HOLE[1]), (0.050, HOLE[1]))     # horizontal one: locates y


def _loc(lines):
    return dim("D5@Drawing View1", (0.020, 0.170, 0.030, 0.1735), value=0.03, lines=lines)


@pytest.mark.parametrize("lines,expect", [
    ([V_LINE, H_LINE], None),
    ([V_LINE], "vertically"),
    ([H_LINE], "horizontally"),
    ([], "horizontally"),
])
def test_unlocated_hole(lines, expect):
    out = final([_loc(lines)], view_circles={"Drawing View1": [HOLE, HOLE]})   # same circle twice
    got = [i for i in out if i["kind"] == "unlocated_hole"]
    if expect is None:
        assert got == []
    else:
        assert len(got) == 1 and got[0]["message"].endswith(f"not located {expect}")


def test_hole_at_the_middle_of_a_plate_is_not_exempt():
    """The outline centre is not a datum: a plate's centre hole still needs a location."""
    out = final([_loc([])], view_circles={"Drawing View1": [(*CENTRE, 0.003)]})
    assert [i["kind"] for i in out] == ["unlocated_hole"]


def test_circle_on_a_turned_parts_axis_is_exempt():
    """End view of a turned part with a lug: the outline circle's centre is the axis, not the outline
    centre. A bore on the axis is exempt; the lug's hole is not."""
    ol = (0.050, 0.050, 0.170, 0.150)               # Ø100 body plus a 20 mm lug to the right
    axis = (0.100, 0.100)
    v = View(outline=ol)
    circles = [(*axis, 0.050), (*axis, 0.010), (0.160, 0.100, 0.002)]
    out = final([_loc([])], views=[v], view_circles={"Drawing View1": circles})
    msgs = [i["message"] for i in out if i["kind"] == "unlocated_hole"]
    assert len(msgs) == 1 and "[160.0, 100.0]" in msgs[0]


def test_no_axis_exemption_without_circle_sizes():
    assert [i["kind"] for i in final([_loc([])], view_circles={"Drawing View1": [CENTRE]})] == ["unlocated_hole"]


def test_lines_in_another_view_do_not_locate():
    other = dict(_loc([V_LINE, H_LINE]), view="Drawing View2")
    v2 = View("Drawing View2", (0.200, 0.050, 0.260, 0.100))
    out = final([other], views=[View(), v2], view_circles={"Drawing View1": [HOLE]})
    assert [i["kind"] for i in out] == ["unlocated_hole"]


def test_check_drawing_final_adds_held_back_rules():
    bad = dim("D3@Drawing View1", (0.020, 0.170, 0.030, 0.1735), value=0.05, texts=["55"])
    chk = Check([W, H, bad], ext=EXT)
    plain = chk.check_drawing()["data"]
    full = chk.check_drawing(final=True)["data"]
    assert "text_mismatch" not in plain["counts"]
    assert full["counts"].get("text_mismatch") == 1
    assert full["score"] == plain["score"] - _PENALTY["text_mismatch"]
