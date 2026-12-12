"""Grouped annotation layout planner (solidworks_mcp/automation/layoutplan.py). Every drawing here is
synthetic; nothing talks to SolidWorks. The live tool is exercised through the snapshot's stand-in COM
objects (the same ones the layout study uses)."""

import copy
import json
import math

import pytest

from research import layout as L
from research import layout_fixtures as F
from research import plan_fixtures as P
from research import plan_report as R
from solidworks_mcp.automation import layoutplan as LP
from solidworks_mcp.drawstyle import HOUSE_STYLE


class Live(LP.SnapshotDrawing, LP.LayoutPlanOperations):
    """A sheet answered from a snapshot, with the plan_annotation_layout tool on it."""


def _apply(snap, moves):
    sd = LP.SnapshotDrawing(snap)
    by = {it["name"]: it for it in sd.anns()}
    for mv in moves:
        sd.place(by[mv["name"]], (mv["to_mm"][0] / 1000, mv["to_mm"][1] / 1000))
    return sd


def _all_snapshots():
    return [mk() for mk in P.PLAN_SNAPSHOTS] + [mk() for mk in F.HANDMADE] + \
        [F.random_snapshot(s) for s in range(1, 9)]


# ---------------------------------------------------------------------------- snapshots
def test_committed_plan_snapshots_match_the_generator():
    committed = {s["id"]: s for s in P.committed()}
    made = {s["id"]: json.loads(json.dumps(mk(), ensure_ascii=False)) for mk, s in
            zip(P.PLAN_SNAPSHOTS, P.committed())}
    assert committed == made, "research/layouts/plan/ is stale: run python -m research.plan_fixtures"
    assert all(s["synthetic"] is True for s in committed.values())
    assert {"ctc05_standin", "ctc04_standin", "plate_dims"} == set(committed)


def test_research_names_still_import():
    assert L.SnapshotDrawing is LP.SnapshotDrawing and L.validate_snapshot is LP.validate_snapshot


@pytest.mark.parametrize("field, value, ok", [("feature", "hole_A", True), ("feature", "", False),
                                              ("feature", 3, False), ("role", "size", True),
                                              ("role", "location", True), ("role", "other", True),
                                              ("role", "boss", False)])
def test_feature_and_role_tags_are_validated(field, value, ok):
    doc = copy.deepcopy(F.pair_overlap())
    doc["items"][0][field] = value
    if ok:
        LP.validate_snapshot(doc)
    else:
        with pytest.raises(LP.LayoutError, match=field):
            LP.validate_snapshot(doc)


# ---------------------------------------------------------------------------- clusters
def _clusters(snap):
    return {tuple(sorted(c["members"])): c for c in LP.feature_clusters(LP.SnapshotDrawing(snap))}


def test_a_holes_callout_and_its_two_locations_form_one_cluster():
    cl = _clusters(P.plate_dims())
    v = "@Drawing View1"
    for hole in ("A", "B"):
        key = tuple(sorted(f"{n}{v}" for n in (f"D-{hole}X", f"D-{hole}Y", f"Note-{hole}")))
        assert key in cl, sorted(cl)
        assert cl[key]["inferred"] and cl[key]["feature"].startswith("hole Ø6")
    assert (f"D-LEN{v}",) in cl and (f"D-WID{v}",) in cl          # overall sizes locate no hole


@pytest.mark.parametrize("snap", _all_snapshots(), ids=lambda s: s["id"])
def test_clusters_partition_the_annotations(snap):
    sd = LP.SnapshotDrawing(snap)
    names = [n for c in LP.feature_clusters(sd) for n in c["members"]]
    assert sorted(names) == sorted(it["name"] for it in sd.anns() if it["boxes"])


def test_feature_tags_win_over_geometry():
    snap = copy.deepcopy(P.plate_dims())
    for it in snap["items"]:
        if it["name"] in ("D-LEN@Drawing View1", "Note-A@Drawing View1"):
            it["feature"] = "outline"
    cl = _clusters(snap)
    tagged = cl[("D-LEN@Drawing View1", "Note-A@Drawing View1")]
    assert tagged["feature"] == "outline" and not tagged["inferred"]
    assert ("D-AX@Drawing View1", "D-AY@Drawing View1") in cl


def test_a_hole_to_hole_dimension_goes_to_one_hole():
    v = "Drawing View1"
    holes = [(80, 100, 3), (120, 100, 3)]
    items = [P.loc_dim("X1", v, "x", 60, 70, 80, 99, 60),
             P.loc_dim("X2", v, "x", 80, 99, 120, 99, 55)]       # from the first hole to the second
    snap = P.snapshot("h2h", "hole to hole", P.A4, [P.view(v, 60, 70, 120, 70, holes)], items)
    cl = LP.feature_clusters(LP.SnapshotDrawing(snap))
    owners = {n: c["feature"] for c in cl for n in c["members"]}
    assert owners["X1@Drawing View1"] != owners["X2@Drawing View1"]     # spread: one location each


# ---------------------------------------------------------------------------- candidates
def _members(snap, names):
    sd = LP.SnapshotDrawing(snap)
    return sd, [it for it in sd.anns() if it["name"] in names]


def test_every_candidate_moves_the_cluster_as_one_unit():
    snap = P.plate_dims()
    names = {"D-BX@Drawing View1", "D-BY@Drawing View1", "Note-B@Drawing View1"}
    sd, ms = _members(snap, names)
    outline = sd.views[0].GetOutline
    st = LP.plan_style()
    cands = LP.cluster_candidates(sd, ms, st, outline)
    p0 = [tuple(m["ann"].pos[:2]) for m in ms]
    shifts = [c for c in cands if c[0].startswith("shift")]
    centre = (sum(p[0] for p in p0) / len(p0), sum(p[1] for p in p0) / len(p0))
    assert len(shifts) == len(LP.candidate_offsets(centre, outline)) > 0
    for _, xys in shifts:
        d = [(x - p[0], y - p[1]) for (x, y), p in zip(xys, p0)]
        assert all(math.dist(d[0], e) < 1e-12 for e in d)
    sides = [c for c in cands if "row" in c[0]]
    assert len(sides) == 2 * 2 * LP.ROWS
    for label, xys in sides:
        moved = {m["name"]: LP._at(m, xy) for m, xy in zip(ms, xys)}
        bx = moved["D-BX@Drawing View1"]
        by_ = moved["D-BY@Drawing View1"]
        note = moved["Note-B@Drawing View1"]["boxes"][0]
        x_level, y_level = LP._dim_level(bx), LP._dim_level(by_)
        bottom, left = "bottom" in label, "left" in label
        assert (x_level < outline[1]) == bottom and (y_level < outline[0]) == left
        # the callout goes outside the view at the corner of the same two sides
        assert (note[3] <= outline[1]) == bottom or (note[1] >= outline[3]) == (not bottom)
        assert (note[2] <= outline[0]) == left or (note[0] >= outline[2]) == (not left)
        row = int(label.rsplit(" ", 1)[1]) - 1
        gap = (st["first_row_mm"] + row * st["row_gap_mm"]) / 1000
        assert abs(abs(x_level - (outline[1] if bottom else outline[3])) - gap) < 1e-9


def test_side_rows_put_the_shortest_location_nearest_the_part():
    v = "Drawing View1"
    holes = [(90, 120, 3)]
    items = [P.loc_dim("Long", v, "x", 60, 70, 150, 70, 60), P.loc_dim("Short", v, "x", 60, 70, 90, 119, 55)]
    for it in items:
        it["feature"] = "f"
    snap = P.snapshot("two", "two x dims of one feature", P.A4, [P.view(v, 60, 70, 120, 70, holes)], items)
    sd, ms = _members(snap, {"Long@Drawing View1", "Short@Drawing View1"})
    for label, xys in LP.cluster_candidates(sd, ms, LP.plan_style(), sd.views[0].GetOutline):
        if "row" not in label:
            continue
        lv = {m["name"]: LP._dim_level(LP._at(m, xy)) for m, xy in zip(ms, xys)}
        o = sd.views[0].GetOutline
        dist = {n: (o[1] - y) if "bottom" in label else (y - o[3]) for n, y in lv.items()}
        assert dist["Short@Drawing View1"] < dist["Long@Drawing View1"], label


# ---------------------------------------------------------------------------- rows
def _dims(spans):
    out = []
    for i, (a, b) in enumerate(spans):
        out.append({"name": f"D{i}", "_axis": "x", "_lines0": [("ext", ((a, 0.0), (a, 1.0))),
                                                                ("ext", ((b, 0.0), (b, 1.0)))]})
    return out


def test_row_order_shortest_first_and_chains_share_a_row():
    rows = LP.row_order(_dims([(0, 0.09), (0, 0.03), (0, 0.06)]))
    assert rows == {"D1": 0, "D2": 1, "D0": 2}
    rows = LP.row_order(_dims([(0, 0.03), (0.03, 0.05), (0, 0.05)]))     # chain pieces, then the overall
    assert rows == {"D1": 0, "D0": 0, "D2": 1}


@pytest.mark.parametrize("gap", [9.0, 7.0])
def test_the_plan_leaves_stacks_on_the_styles_rows(gap):
    snap = F.baseline_stack()
    plan = LP.plan_layout(snap, style={"row_gap_mm": gap}, clusters=False)
    stack = [r for r in plan["rows"] if r["stack"] == "Drawing View1:top"]
    assert stack and stack[0]["applied"]
    sd = _apply(snap, plan["moves"])
    o = sd.views[0].GetOutline
    dims = sorted(sd.anns(), key=LP._span_len)
    offs = [round((LP._dim_level(d) - o[3]) * 1000, 6) for d in dims]
    assert offs == [HOUSE_STYLE["first_row_mm"] + k * gap for k in range(len(dims))]
    assert plan["after"]["counts"].get("lines_cross", 0) == 0


def test_rows_that_would_make_the_drawing_worse_are_not_applied():
    snap = F.corner_squeeze()      # rows 60 mm out on the right run off the sheet
    plan = LP.plan_layout(snap, style={"first_row_mm": 60}, clusters=False)
    assert any(not r["applied"] and "worse" in (r.get("note") or "") for r in plan["rows"])
    assert plan["after"]["penalty"] <= plan["before"]["penalty"]


@pytest.mark.parametrize("style", [{"row_gap_mm": 0}, {"first_row_mm": -1}, {"row_gap_mm": "9"},
                                   {"first_row_mm": True}, {"row_gap_mm": float("nan")}])
def test_bad_styles_are_refused(style):
    with pytest.raises(LP.LayoutError):
        LP.plan_style(style)
    r = Live(F.pair_overlap()).plan_annotation_layout(**style)
    assert not r["success"]


# ---------------------------------------------------------------------------- the plan
EXPECTED = {"ctc05_standin": (27, 2), "ctc04_standin": (10, 0), "plate_dims": (44, 5.5)}


@pytest.mark.parametrize("mk", P.PLAN_SNAPSHOTS, ids=lambda m: m.__name__)
def test_before_and_after_penalties(mk):
    snap = mk()
    plan = LP.plan_layout(snap)
    assert (plan["before"]["penalty"], plan["after"]["penalty"]) == EXPECTED[snap["id"]]
    sd = LP.SnapshotDrawing(snap)
    sd.fix_drawing(passes=3, budget_s=None)
    _, issues, _ = sd.check()
    assert plan["after"]["penalty"] < LP.rule_penalty(issues)          # better than the fix loop
    assert plan["new_sheet"] is None


@pytest.mark.parametrize("snap", _all_snapshots(), ids=lambda s: s["id"])
def test_the_plan_is_what_the_rule_check_measures_and_never_worse(snap):
    plan = LP.plan_layout(snap)
    sd = _apply(snap, plan["moves"])
    _, issues, _ = sd.check()
    assert LP.rule_penalty(issues) == plan["after"]["penalty"]
    assert LP.layout_pen(issues) == plan["after"]["layout_penalty"]
    assert LP.pen(issues) <= LP.pen(LP.SnapshotDrawing(snap).check()[1])
    assert plan["schema"] == LP.PLAN_SCHEMA and plan["work"]["positions_to_set"] == len(plan["moves"])


def test_a_plan_is_deterministic():
    a, b = LP.plan_layout(P.ctc05_standin()), LP.plan_layout(P.ctc05_standin())
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_rows_and_clusters_can_be_switched_off():
    snap = P.ctc05_standin()
    none = LP.plan_layout(snap, rows=False, clusters=False)
    assert none["moves"] == [] and none["after"] == none["before"]
    assert LP.plan_layout(snap, clusters=False)["rows"]
    assert LP.plan_layout(snap, rows=False)["rows"] == []


def _overfull():
    """A view that fills the sheet, hatched so any text inside crosses a line: nothing fits."""
    v = "Drawing View1"
    x0, y0, x1, y1 = 4.0, 4.0, 293.0, 206.0
    segs = [[x0, y, x1, y] for y in range(int(y0), int(y1) + 1, 2)]
    vw = ({"name": v, "outline_mm": [x0, y0, x1, y1], "scale": 1}, segs, [[150.0, 120.0, 3.0]])
    note = F.leader_note("Note1", v, "Ø6 THRU", (160, 130), (153, 120))
    return P.snapshot("overfull", "nothing fits", P.A4, [vw], [note])


def test_another_sheet_is_suggested_only_when_nothing_fits():
    plan = LP.plan_layout(_overfull())
    assert plan["new_sheet"] and plan["new_sheet"]["clusters"] == ["Drawing View1:hole Ø6 at (150.0, 120.0)"]
    assert not next(c for c in plan["clusters"] if c["id"] == plan["new_sheet"]["clusters"][0])["fits"]
    for mk in (*P.PLAN_SNAPSHOTS, *F.HANDMADE):
        assert LP.plan_layout(mk())["new_sheet"] is None, mk.__name__


def test_pair_prefilter_changes_no_score(monkeypatch):
    snaps = [P.ctc05_standin(), P.plate_dims(), F.hole_callouts()]
    fast = [LP.plan_layout(s) for s in snaps]
    monkeypatch.setattr(LP, "_reach", lambda it, pad=0.001: (-1e9, -1e9, 1e9, 1e9))
    slow = [LP.plan_layout(s) for s in snaps]
    assert [json.dumps(p, sort_keys=True) for p in fast] == [json.dumps(p, sort_keys=True) for p in slow]


# ---------------------------------------------------------------------------- the live tool
@pytest.mark.parametrize("mk", P.PLAN_SNAPSHOTS, ids=lambda m: m.__name__)
def test_the_sheet_snapshot_round_trips(mk, tmp_path):
    snap = mk()
    out = tmp_path / "sheet.json"
    r = Live(snap).plan_annotation_layout(snapshot_path=str(out))
    assert r["success"], r["message"]
    exp = LP.load_snapshot(str(out))
    assert exp["synthetic"] is False and exp["id"] == "Sheet1"
    orig = {i["name"]: i for i in snap["items"]}
    for it in exp["items"]:
        o = orig[it["name"]]
        assert it["kind"] == o["kind"] and it.get("axis") == o.get("axis")
        assert [ln["role"] for ln in it["lines_mm"]] == [ln["role"] for ln in o.get("lines_mm") or []], it["name"]
        for a, b in zip(it["lines_mm"], o.get("lines_mm") or []):
            assert max(abs(x - y) for x, y in zip(a["points"], b["points"])) < 1e-3, it["name"]
    assert LP.plan_layout(exp)["after"]["penalty"] == r["data"]["plan"]["after"]["penalty"]


def test_planning_alone_moves_nothing():
    lv = Live(P.ctc05_standin())
    r = lv.plan_annotation_layout()
    assert r["success"] and not r["data"]["applied"] and r["data"]["plan"]["moves"]
    assert lv.counter["set_position"] == 0


def test_apply_sends_only_the_plans_moves_and_measures_them():
    lv = Live(P.ctc05_standin())
    r = lv.plan_annotation_layout(apply=True)
    plan = r["data"]["plan"]
    assert r["success"] and r["data"]["applied"]
    assert lv.counter["set_position"] == len(plan["moves"])
    assert r["data"]["measured"]["after"]["penalty"] == plan["after"]["penalty"]
    assert r["data"]["measured"]["before"]["penalty"] == plan["before"]["penalty"]


def test_a_plan_that_measures_worse_is_undone(monkeypatch):
    snap = P.plate_dims()
    lv = Live(snap)
    start = lv.positions()
    real = LP.plan_layout

    def bad(s, style=None, passes=2):
        plan = real(s, style, passes)
        plan["moves"] = [{"name": "Note-A@Drawing View1", "cluster": None, "from_mm": [0, 0],
                          "to_mm": [250.0, 20.0]}]             # onto the title block
        return plan
    monkeypatch.setattr(LP, "plan_layout", bad)
    r = lv.plan_annotation_layout(apply=True)
    assert r["success"] and r["data"].get("undone") and not r["data"]["applied"]
    assert lv.positions() == start


def test_snapshot_path_must_be_json():
    r = Live(P.plate_dims()).plan_annotation_layout(snapshot_path="sheet.txt")
    assert not r["success"] and ".json" in r["message"]


def test_the_report_renders():
    snap = P.ctc04_standin()
    study = [{"id": "x", "start": 4, "live": 2, "cluster+": 0, "plan": 0}]
    md = R.render([(snap, R.run(snap))], study)
    assert "SYNTHETIC" in md and "| ctc04_standin | 10 (10) |" in md and "| 4 | 2 | 0 | 0 |" in md


# ---------------------------------------------------------------------------- saved sheets and the live test
def test_report_replays_saved_sheets(tmp_path):
    for mk in (P.ctc04_standin, P.plate_dims):
        assert Live(mk()).plan_annotation_layout(snapshot_path=str(tmp_path / f"{mk.__name__}.json"))["success"]
    rows = R.captured_rows(str(tmp_path))
    assert [n for n, _, _ in rows] == ["ctc04_standin", "plate_dims"]
    assert all(s["synthetic"] is False for _, s, _ in rows)
    md = R.render_captured(rows, "saved")
    assert "| ctc04_standin | 10 (10) |" in md and "| **total** | 54 |" in md
    assert "no *.json" in R.render_captured(R.captured_rows(str(tmp_path / "empty")), "empty")


def test_report_cli_snapshot_mode(tmp_path, capsys):
    Live(P.ctc04_standin()).plan_annotation_layout(snapshot_path=str(tmp_path / "a.json"))
    out = tmp_path / "r.md"
    assert R.main(["--snapshots", str(tmp_path), "-o", str(out)]) == 0
    assert "| a | 10 (10) |" in out.read_text(encoding="utf-8")


def _live_module():
    import importlib.util
    from pathlib import Path
    p = Path(__file__).resolve().parents[1] / "live" / "test_layout_plan_live.py"
    spec = importlib.util.spec_from_file_location("layout_plan_live", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeScratch:
    """Just enough of tests/live/conftest.py's Scratch to run the live test on a stand-in sheet."""

    def __init__(self, snap):
        lv = Live(snap)
        lv.create_detailed_drawing = lambda part: {"success": True, "message": "stand-in"}
        lv.list_sheets = lambda: {"success": True, "data": {"sheets": ["Sheet1"], "active": "Sheet1"}}
        lv.activate_sheet = lambda name: {"success": name == "Sheet1", "message": name, "data": {}}
        self.a = lv

    def open_copy(self, src):
        return "part"

    def _note_new_docs(self):
        pass

    @property
    def doc(self):
        return self.a._active_drawing()[0]

    def do(self, method, *args, **kwargs):
        r = getattr(self.a, method)(*args, **kwargs)
        assert r.get("success"), r.get("message")
        return r

    def data(self, method, *args, **kwargs):
        return self.do(method, *args, **kwargs).get("data", {})


def test_live_layout_test_runs_on_a_stand_in(tmp_path, monkeypatch):
    mod = _live_module()
    monkeypatch.setattr(mod, "_file", lambda key: "part.SLDPRT")
    out = tmp_path / "run"
    out.mkdir()
    fake = _FakeScratch(P.ctc05_standin())
    mod.test_layout_plan_on_nist_drawing(fake, out, "ctc_05")
    rec = json.loads((tmp_path / "layout_plan_scores.json").read_text())["ctc_05"]
    sheet = rec["sheets"][0]
    assert (sheet["plan_before"], sheet["plan_after"], sheet["applied"], sheet["undone"]) == (27, 2, True, False)
    assert sheet["measured"]["after"]["penalty"] == 2
    assert rec["accept_after"] < rec["accept_before"]
    saved = LP.load_snapshot(str(tmp_path / "layout_snapshots" / "ctc_05_Sheet1.json"))
    assert LP.plan_layout(saved)["after"]["penalty"] == 2
    assert fake.a.counter["set_position"] == 14


def test_live_layout_test_skips_missing_parts(tmp_path, monkeypatch):
    mod = _live_module()
    monkeypatch.setattr(mod, "_file", lambda key: None)
    with pytest.raises(pytest.skip.Exception):
        mod.test_layout_plan_on_nist_drawing(None, tmp_path, "ctc_04")
