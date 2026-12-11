"""Layout research harness (research/layout.py): snapshots, the text-movement model, the scorer and
the four strategies. Every drawing here is synthetic; nothing talks to SolidWorks."""

import copy
import json
import math
import os
import random

import pytest

from research import layout as L
from research import layout_fixtures as F
from solidworks_mcp.automation.drawcheck import DrawingCheckOperations


def _flat(pts):
    return [c for p in pts for c in p]


def _handmade():
    return [mk() for mk in F.HANDMADE]


# ------------------------------------------------------------------------------------ snapshots
def test_committed_snapshots_match_the_generator():
    committed = {s["id"]: s for s in L.committed_snapshots()}
    made = {s["id"]: json.loads(json.dumps(s, ensure_ascii=False)) for s in _handmade()}
    assert committed == made, "research/layouts/ is stale: run python -m research.layout_fixtures"
    assert all(s["synthetic"] is True for s in committed.values())


def _bad(mutate):
    doc = copy.deepcopy(F.pair_overlap())
    mutate(doc)
    return doc


@pytest.mark.parametrize("mutate, msg", [
    (lambda d: d.update(schema="other@1"), "schema"),
    (lambda d: d.pop("synthetic"), "synthetic"),
    (lambda d: d["sheet"].update(size_mm=[297]), "sheet.size_mm"),
    (lambda d: d.update(views=[]), "views"),
    (lambda d: d["views"][0].update(outline_mm=[10, 10, 5, 20]), "x0 < x1"),
    (lambda d: d["items"][0].update(view="nope"), "not in views"),
    (lambda d: d["items"][1].update(name=d["items"][0]["name"]), "duplicate"),
    (lambda d: d["items"][0].update(kind="table"), "kind"),
    (lambda d: d["items"][0].update(axis="z"), "axis"),
    (lambda d: d["items"][0]["lines_mm"][0].update(role="arrow"), "role"),
    (lambda d: d["items"][0].update(boxes_mm=[[0, 0, 0, 1]]), "x0 < x1"),
    (lambda d: d["items"][0].update(position_mm=[1, float("nan")]), "position_mm"),
    (lambda d: d["geometry"].update(circles_mm=[[1, 1, 0]]), "radius"),
])
def test_validate_snapshot_rejects(mutate, msg):
    with pytest.raises(L.LayoutError, match=msg):
        L.validate_snapshot(_bad(mutate))


def test_load_snapshot_from_file(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps(F.pair_overlap()), encoding="utf-8")
    assert L.load_snapshot(str(p))["id"] == "pair_overlap"


# ------------------------------------------------------------------------------ movement model
def test_x_dimension_moves_its_line_across_only_and_stretches_extension_lines():
    sd = L.SnapshotDrawing(F.pair_overlap())
    d1 = next(it for it in sd.items if it["name"].startswith("D1"))
    x0, y0 = d1["_p0"]
    (e1p, e1q), (e2p, e2q), (dp, dq) = d1["lines"]
    boxes, lines = L.geometry_at(d1, x0 + 0.010, y0 + 0.004)
    b0 = d1["boxes"][0]
    assert boxes[0] == pytest.approx((b0[0] + 0.010, b0[1] + 0.004, b0[2] + 0.010, b0[3] + 0.004))
    assert lines[0][0] == e1p                               # extension line stays on the part
    assert lines[0][1] == pytest.approx((e1q[0], e1q[1] + 0.004))
    assert lines[2][0] == pytest.approx((dp[0], dp[1] + 0.004))   # dimension line: up only
    assert lines[2][1] == pytest.approx((dq[0], dq[1] + 0.004))


def test_y_dimension_moves_sideways_and_leader_keeps_its_feature_end():
    snap = F.two_views()
    sd = L.SnapshotDrawing(snap)
    d1 = next(it for it in sd.items if it["name"].startswith("D1@"))
    x0, y0 = d1["_p0"]
    _, lines = L.geometry_at(d1, x0 + 0.003, y0 + 0.007)
    for (p, q), (role, (p0, q0)) in zip(lines, d1["_lines0"]):
        if role == "dim":
            assert p == pytest.approx((p0[0] + 0.003, p0[1])) and q == pytest.approx((q0[0] + 0.003, q0[1]))
    note = next(it for it in L.SnapshotDrawing(F.hole_callouts()).items if it["kind"] == "note")
    (lp, lq), = L.geometry_at(note, note["_p0"][0] - 0.02, note["_p0"][1] + 0.01)[1]
    (_, (p0, q0)), = note["_lines0"]
    assert lq == q0 and lp == pytest.approx((p0[0] - 0.02, p0[1] + 0.01))


def test_set_position_reads_back_and_refreshes_like_solidworks():
    sd = L.SnapshotDrawing(F.pair_overlap())
    it = sd.anns()[0]
    x, y = it["_p0"]
    sd.place(it, (x + 0.005, y))
    assert it["ann"].GetPosition[:2] == pytest.approx([x + 0.005, y])
    assert it["boxes"] == L.geometry_at(it, x + 0.005, y)[0]
    assert sd.counter["set_position"] == 1


# -------------------------------------------------------------------------- candidates and score
def test_candidate_offsets_are_the_ones_the_live_loop_tries():
    for snap in _handmade():
        sd = L.SnapshotDrawing(snap)
        _, issues, tb = sd.check()
        outlines = {v.Name: v.GetOutline for v in sd.views}
        for it in sd.anns():
            tried = []
            real = it["ann"].SetPosition2

            def spy(x, y, z, real=real):
                tried.append((x, y))
                return real(x, y, z)
            it["ann"].SetPosition2 = spy
            p0 = tuple(it["ann"].pos[:2])
            ctx = (sd.size, tb, sd.segs, sd.circles, outlines.get(it["view"]))
            sd._dc_relocate(it, [o for o in sd.anns() if o is not it], ctx, deadline=math.inf)
            want = [(p0[0] + dx, p0[1] + dy) for dx, dy in L.candidate_offsets(p0, outlines.get(it["view"]))]
            assert _flat(tried[:len(want)]) == pytest.approx(_flat(want))
            assert len(tried) - len(want) in (0, 1)            # then one commit or restore at most
            del it["ann"].SetPosition2


def _layout_pen_of_check(sd):
    return L.layout_pen(sd.check()[1])


@pytest.mark.parametrize("seed", range(6))
def test_scorer_terms_add_up_to_the_rule_checks_layout_penalty(seed):
    rnd = random.Random(seed)
    snaps = _handmade() + [F.random_snapshot(s) for s in (1, 3, 7)]
    for snap in snaps:
        sd = L.SnapshotDrawing(snap)
        for it in sd.anns():                       # scramble the layout, then compare
            x, y = it["ann"].pos[:2]
            sd.place(it, (x + rnd.uniform(-0.02, 0.02), y + rnd.uniform(-0.02, 0.02)))
        _, _, tb = sd.check()
        assert L._Scorer(sd, tb).layout_pen(sd.anns()) == pytest.approx(_layout_pen_of_check(sd)), snap["id"]


def test_beam_search_matches_exhaustive_when_the_beam_holds_everything():
    sd = L.SnapshotDrawing(F.baseline_stack())
    _, _, tb = sd.check()
    sc = L._Scorer(sd, tb)
    members = [it for it in sd.anns() if it["name"][:2] in ("D1", "D2", "D3")]
    others = [o for o in sd.anns() if o not in members]
    exact, c_exact = L._search(sc, members, others, k=5, max_joint=10 ** 6, beam=1)
    beam, c_beam = L._search(sc, members, others, k=5, max_joint=0, beam=5 ** 3)
    assert c_beam == pytest.approx(c_exact)
    assert _flat(exact) == pytest.approx(_flat(beam))
    assert sd.counter["set_position"] == 0          # searching moves nothing


# ---------------------------------------------------------------------------------- strategies
def test_live_strategy_is_the_real_fix_loop():
    snap = F.pair_overlap()
    r = L.run_live(snap)
    assert r["start_penalty"] == 5 and r["end_penalty"] == 0
    assert r["set_position_calls"] == r["positions_measured"] > 0
    sd = L.SnapshotDrawing(snap)
    assert type(sd).fix_drawing is DrawingCheckOperations.fix_drawing
    assert type(sd)._fix_drawing is DrawingCheckOperations._fix_drawing
    assert type(sd)._dc_relocate is DrawingCheckOperations._dc_relocate


@pytest.mark.parametrize("snap", _handmade(), ids=lambda s: s["id"])
def test_no_strategy_leaves_a_drawing_worse(snap):
    for name in L.STRATEGIES:
        r = L.run_live(snap) if name == "live" else L.run_search(snap, name)
        assert r["end_penalty"] <= r["start_penalty"], name
        assert r["penalties"][0] == r["start_penalty"]


def test_search_is_deterministic():
    snap = F.random_snapshot(5)
    a, b = L.run_search(snap, "cluster"), L.run_search(snap, "cluster")
    for k in ("end_penalty", "movement_mm", "items_moved", "positions_measured", "problem_evals"):
        assert a[k] == b[k]


def test_clusters_join_items_that_share_a_problem():
    issues = [{"kind": "text_overlap", "items": ["A", "B"]}, {"kind": "text_crosses_line", "items": ["B", "C"]},
              {"kind": "off_sheet", "items": ["D"]}, {"kind": "lines_cross", "items": ["E", "F"]},
              {"kind": "duplicate", "items": ["G", "H"]}]
    names = list("ABCDEFGH")
    assert sorted(L._clusters(issues, names)) == [["A", "B", "C"], ["D"], ["E", "F"]]
    assert sorted(L._clusters(issues, names, join_lines_cross=False)) == [["A", "B", "C"], ["D"]]


def test_finding_on_the_stacked_baseline_dimensions():
    # the case the research was asked about: a stack of dimensions whose text and lines collide
    snap = F.baseline_stack()
    live, cluster = L.run_live(snap), L.run_search(snap, "cluster")
    assert live["end_penalty"] > 0 and cluster["end_penalty"] == 0
    assert cluster["set_position_calls"] < live["set_position_calls"]


def test_unknown_mode_is_refused():
    with pytest.raises(ValueError):
        L.run_search(F.pair_overlap(), "annealing")


# -------------------------------------------------------------------------------------- report
def test_report_and_cli(tmp_path):
    snap_path = tmp_path / "pair.json"
    snap_path.write_text(json.dumps(F.pair_overlap()), encoding="utf-8")
    out = tmp_path / "report.md"
    assert L.main([str(snap_path), "--random", "1", "--passes", "2", "-o", str(out)]) == 0
    md = out.read_text(encoding="utf-8")
    assert "SYNTHETIC" in md and "pair_overlap" in md and "random_01" in md
    for name in L.STRATEGIES:
        assert f"| {name} |" in md
    assert L.main([str(tmp_path / "missing.json")]) == 1


def test_random_snapshots_are_seeded():
    assert F.random_snapshot(4) == F.random_snapshot(4)
    assert F.random_snapshot(4) != F.random_snapshot(5)
    assert os.path.isdir(L.LAYOUT_DIR)


def test_a_joint_move_that_makes_the_drawing_worse_is_undone(monkeypatch):
    # a search that proposes pushing every member off the sheet: the whole-drawing check must refuse it
    def bad(scorer, members, others, k, max_joint, beam):
        return [(m["ann"].pos[0] + 0.5, m["ann"].pos[1]) for m in members], 0.0
    monkeypatch.setattr(L, "_search", bad)
    snap = F.baseline_stack()
    start = L.SnapshotDrawing(snap).positions()
    r = L.run_search(snap, "cluster")
    assert r["end_penalty"] == r["start_penalty"]
    assert max(r["penalties"]) == r["start_penalty"]          # never kept, not even for a pass
    assert r["items_moved"] == 0 and r["movement_mm"] == 0
    assert r["set_position_calls"] > 0                       # it was tried, then put back
    assert start == L.SnapshotDrawing(snap).positions()
