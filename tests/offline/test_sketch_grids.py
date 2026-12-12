"""Hole-grid design intent (sketchintent.find_grids / plan_intent), planner only, no SolidWorks.

Besides checking the planned actions, every plan here is turned into linear equations in the hole
centres (the relations and dimensions are all linear in them) and checked: the sketch must come
out fully defined (rank = 2 x holes) with no redundant relation or dimension (as many equations as
the rank: SolidWorks rejects a redundant one as over-defining), and every planned dimension value
must match the drawn geometry.
"""
import itertools

import numpy as np
import pytest

from solidworks_mcp import sketchintent as si

MM = 0.001


def face(w, h, x0=0.0, y0=0.0):
    a, b = x0 * MM, y0 * MM
    c, d = (x0 + w) * MM, (y0 + h) * MM
    return [{"id": "B", "p1": (a, b), "p2": (c, b)}, {"id": "T", "p1": (a, d), "p2": (c, d)},
            {"id": "L", "p1": (a, b), "p2": (a, d)}, {"id": "R", "p1": (c, b), "p2": (c, d)}]


def circle(iid, x, y, r=3):
    return {"id": iid, "kind": "circle", "x": x * MM, "y": y * MM, "size": r * MM}


def point(iid, x, y):
    return {"id": iid, "kind": "point", "x": x * MM, "y": y * MM}


def grid(xs, ys, r=3, prefix="h", kind="circle"):
    out = []
    for j, y in enumerate(ys):
        for i, x in enumerate(xs):
            iid = f"{prefix}{j}{i}"
            out.append(point(iid, x, y) if kind == "point" else circle(iid, x, y, r))
    return out


def ops(plan, op):
    return [a for a in plan["actions"] if a["op"] == op]


def equations(plan, items, refs):
    """Rows of the linear system the plan puts on the hole centres, and its right-hand sides."""
    idx = {it["id"]: n for n, it in enumerate(items)}
    lines = {c["id"]: c for c in plan["centerlines"]}
    edge_at = {}
    for r in refs:
        (x1, y1), (x2, _) = r["p1"], r["p2"]
        edge_at[r["id"]] = x1 if abs(x1 - x2) < 1e-12 else y1
    pos = {it["id"]: (it["x"], it["y"]) for it in items}
    n = 2 * len(items)
    rows, rhs = [], []

    def var(iid, axis):
        return 2 * idx[iid] + (0 if axis == "x" else 1)

    def eq(coeffs, value):
        row = np.zeros(n)
        for v, c in coeffs:
            row[v] += c
        rows.append(row)
        rhs.append(value)

    for a in plan["actions"]:
        op = a["op"]
        if op == "centerline":
            continue
        if op == "spacing":
            p, q = a["items"]
            k = 0 if a["axis"] == "x" else 1
            sgn = 1.0 if pos[q][k] >= pos[p][k] else -1.0
            eq([(var(q, a["axis"]), sgn), (var(p, a["axis"]), -sgn)], a["value"])
        elif op == "in_line":
            p, q = a["items"]
            eq([(var(p, a["axis"]), 1), (var(q, a["axis"]), -1)], 0.0)
        elif op == "symmetric":
            p, q = a["items"]
            cl = lines[a["line"]]
            ax = cl["axis"]
            o = "y" if ax == "x" else "x"
            eq([(var(p, ax), 0.5), (var(q, ax), 0.5)], cl["at"])
            eq([(var(p, o), 1), (var(q, o), -1)], 0.0)
        elif op == "on_line":
            cl = lines[a["line"]]
            eq([(var(a["item"], cl["axis"]), 1)], cl["at"])
        elif op in ("edge_dist", "on_edge"):
            k = 0 if a["axis"] == "x" else 1
            at = edge_at[a["ref"]]
            if op == "on_edge":
                eq([(var(a["item"], a["axis"]), 1)], at)
            else:
                sgn = 1.0 if pos[a["item"]][k] >= at else -1.0
                eq([(var(a["item"], a["axis"]), 1)], at + sgn * a["value"])
        elif op == "origin_mid":
            p, q = a["items"]
            for ax in ("x", "y"):
                eq([(var(p, ax), 0.5), (var(q, ax), 0.5)], 0.0)
        else:
            raise AssertionError(f"unexpected op {op}")
    return np.array(rows).reshape(-1, n), np.array(rhs), n


def assert_fully_defined(plan, items, refs, free=0):
    A, b, n = equations(plan, items, refs)
    rank = np.linalg.matrix_rank(A) if len(A) else 0
    assert len(A) == rank, f"{len(A) - rank} redundant relation(s) or dimension(s)"
    assert rank == n - free, f"{n - free - rank} degree(s) of freedom left"
    x = np.array([v for it in items for v in (it["x"], it["y"])])
    assert np.allclose(A @ x, b, atol=1e-9), "a planned value does not match the geometry"


# ---------------------------------------------------------------- finding grids

def test_find_grids_full_grid():
    gs = si.find_grids(grid([20, 40, 60, 80], [10, 30, 50]))
    assert len(gs) == 1
    assert len(gs[0]["xs"]) == 4 and len(gs[0]["ys"]) == 3 and len(gs[0]["cells"]) == 12


def test_find_grids_leaves_out_an_extra_hole_in_one_row():
    items = grid([20, 40, 60], [10, 30, 50]) + [circle("x", 90, 30)]
    gs = si.find_grids(items)
    assert len(gs) == 1 and len(gs[0]["cells"]) == 9
    assert "x" not in {it["id"] for it in gs[0]["cells"].values()}


def test_find_grids_missing_corner_takes_the_largest_full_grid():
    items = [it for it in grid([20, 40, 60], [10, 30, 50]) if it["id"] != "h22"]
    gs = si.find_grids(items)
    assert len(gs[0]["cells"]) == 6        # 2 x 3 or 3 x 2 of the 8 left
    assert "h22" not in {it["id"] for g in gs for it in g["cells"].values()}


def test_find_grids_needs_same_size():
    items = grid([20, 40], [10, 30], r=3)
    items[3] = circle("h11", 40, 30, r=4)
    assert si.find_grids(items) == []


def test_find_grids_two_sizes_two_grids():
    items = grid([10, 20], [10, 20], r=2, prefix="s") + grid([60, 80, 100], [10, 40], r=5, prefix="b")
    gs = si.find_grids(items)
    assert sorted(len(g["cells"]) for g in gs) == [4, 6]


def test_find_grids_ignores_rectangles_and_single_rows():
    items = grid([20, 40, 60, 80], [10])
    items.append({"id": "r", "kind": "rect", "x": 0.05, "y": 0.05, "bbox": (0.04, 0.04, 0.06, 0.06),
                  "size": (0.02, 0.02)})
    assert si.find_grids(items) == []


# ---------------------------------------------------------------- planning a grid

def test_grid_near_lower_left_is_dimensioned_from_left_and_bottom():
    items = grid([20, 40, 60, 80], [10, 30, 50])
    refs = face(200, 100)
    plan = si.plan_intent(items, refs)
    g = plan["patterns"][0]
    assert (g["kind"], g["rows"], g["cols"], g["anchor"]) == ("grid", 3, 4, "h00")
    assert g["pitch"] == {"x": pytest.approx([0.02] * 3), "y": pytest.approx([0.02] * 2)}
    edges = {(a["item"], a["ref"]): a["value"] for a in ops(plan, "edge_dist")}
    assert edges == {("h00", "L"): pytest.approx(0.02), ("h00", "B"): pytest.approx(0.01)}
    assert len(ops(plan, "spacing")) == 3 + 2      # one pitch chain per direction, no more
    assert not ops(plan, "symmetric") and not plan["centerlines"]
    assert_fully_defined(plan, items, refs)


def test_grid_near_upper_right_is_anchored_at_that_corner():
    items = grid([150, 170, 190], [70, 90])
    refs = face(200, 100)
    plan = si.plan_intent(items, refs)
    g = plan["patterns"][0]
    assert g["anchor"] == "h12"                    # x=190, y=90
    edges = {(a["item"], a["ref"]): a["value"] for a in ops(plan, "edge_dist")}
    assert edges == {("h12", "R"): pytest.approx(0.01), ("h12", "T"): pytest.approx(0.01)}
    assert_fully_defined(plan, items, refs)


def test_four_corner_holes_centred_on_the_face_are_symmetric_both_ways():
    items = grid([10, 90], [10, 50])
    refs = face(100, 60)
    plan = si.plan_intent(items, refs)
    assert plan["patterns"][0]["centred"] == {"x": True, "y": True}
    assert {c["id"] for c in plan["centerlines"]} == {"CLx", "CLy"}
    assert len(ops(plan, "symmetric")) == 2
    assert not ops(plan, "edge_dist")
    assert sorted(a["value"] for a in ops(plan, "spacing")) == pytest.approx([0.04, 0.08])
    assert_fully_defined(plan, items, refs)


def test_grid_centred_in_x_only():
    items = grid([30, 50, 70], [10, 25])
    refs = face(100, 60)
    plan = si.plan_intent(items, refs)
    assert plan["patterns"][0]["centred"] == {"x": True, "y": False}
    sym = ops(plan, "symmetric")
    assert len(sym) == 1 and sym[0]["line"] == "CLx"
    assert [(a["ref"], a["axis"]) for a in ops(plan, "edge_dist")] == [("B", "y")]
    assert_fully_defined(plan, items, refs)


def test_irregular_pitch_is_still_a_grid():
    items = grid([10, 25, 55], [10, 20, 45])
    refs = face(100, 60)
    plan = si.plan_intent(items, refs)
    g = plan["patterns"][0]
    assert g["pitch"]["x"] == pytest.approx([0.015, 0.03]) and g["pitch"]["y"] == pytest.approx([0.01, 0.025])
    assert_fully_defined(plan, items, refs)


def test_hole_wizard_points_form_a_grid():
    items = grid([20, 40, 60], [15, 35], kind="point")
    refs = face(100, 60)
    plan = si.plan_intent(items, refs)
    assert plan["patterns"][0]["rows"] == 2 and plan["patterns"][0]["cols"] == 3
    assert_fully_defined(plan, items, refs)


def test_grid_and_other_features_together():
    items = grid([20, 40, 60], [10, 30, 50]) + [circle("x", 90, 30), circle("c", 50, 30, 8)]
    refs = face(100, 60)
    plan = si.plan_intent(items, refs)
    assert len(plan["patterns"]) == 1 and plan["patterns"][0]["rows"] == 3
    assert {"x", "y"} == set(plan["located"]["x"])
    for iid, loc in plan["located"].items():
        assert set(loc) == {"x", "y"}, (iid, loc)
    assert_fully_defined(plan, items, refs)


def test_without_a_face_the_anchor_is_left_to_fully_define():
    items = grid([20, 40], [10, 30, 50])
    plan = si.plan_intent(items, [])
    assert plan["patterns"][0]["anchor"] == "h00"
    assert plan["located"]["h00"] == {}
    assert_fully_defined(plan, items, [], free=2)


def test_two_holes_are_still_a_mirrored_pair_not_a_grid():
    plan = si.plan_intent([circle("a", 20, 10), circle("b", 80, 10)], face(100, 60))
    assert plan["patterns"] == []
    assert ops(plan, "symmetric")


@pytest.mark.parametrize("nr,nc", [(2, 2), (2, 3), (3, 2), (3, 3), (2, 5), (4, 4)])
@pytest.mark.parametrize("where", ["lower_left", "upper_right", "centred", "centred_x", "centred_y"])
@pytest.mark.parametrize("kind", ["circle", "point"])
def test_every_grid_comes_out_fully_defined_without_redundancy(nr, nc, where, kind):
    W, H, p = 300.0, 200.0, 15.0
    span_x, span_y = p * (nc - 1), p * (nr - 1)
    x0 = {"lower_left": 12, "upper_right": W - 12 - span_x, "centred": (W - span_x) / 2,
          "centred_x": (W - span_x) / 2, "centred_y": 30}[where]
    y0 = {"lower_left": 9, "upper_right": H - 9 - span_y, "centred": (H - span_y) / 2,
          "centred_x": 40, "centred_y": (H - span_y) / 2}[where]
    items = grid([x0 + p * i for i in range(nc)], [y0 + p * j for j in range(nr)], kind=kind)
    refs = face(W, H)
    plan = si.plan_intent(items, refs)
    g = plan["patterns"][0]
    assert (g["rows"], g["cols"]) == (nr, nc)
    assert g["centred"] == {"x": where in ("centred", "centred_x"), "y": where in ("centred", "centred_y")}
    assert len(ops(plan, "spacing")) == (nc - 1) + (nr - 1)
    assert_fully_defined(plan, items, refs)


def test_grid_on_a_face_away_from_the_origin():
    items = grid([80, 100, 120], [210, 230])
    refs = face(120, 50, x0=40, y0=200)
    plan = si.plan_intent(items, refs)
    assert plan["patterns"][0]["centred"]["x"] is True
    assert_fully_defined(plan, items, refs)


def test_every_action_references_known_ids_with_grids():
    items = grid([20, 40, 60], [10, 30]) + grid([80, 90], [40, 50], r=1, prefix="s")
    refs = face(100, 60)
    plan = si.plan_intent(items, refs)
    item_ids = {i["id"] for i in items}
    lines = {c["id"] for c in plan["centerlines"]}
    for a in plan["actions"]:
        for i in a.get("items", []) + ([a["item"]] if "item" in a else []):
            assert i in item_ids
        if "line" in a:
            assert a["line"] in lines
    first_use = min((i for i, a in enumerate(plan["actions"]) if a.get("line")), default=len(plan["actions"]))
    assert all(i < first_use for i, a in enumerate(plan["actions"]) if a["op"] == "centerline")
    assert len(plan["patterns"]) == 2
    assert_fully_defined(plan, items, refs)


def test_existing_mixed_layout_has_no_redundant_constraints():
    """The equation check also holds for the pre-grid cases (rows, pairs, centred holes)."""
    items = [circle("a", 20, 10), circle("b", 80, 10), circle("c", 50, 30, 5), point("p", 93, 52)] + \
        [circle(f"q{i}", 10 + 10 * i, 50, 1) for i in range(3)]
    refs = face(100, 60)
    assert_fully_defined(si.plan_intent(items, refs), items, refs)


def test_grid_order_of_input_does_not_matter():
    base = grid([20, 40, 60], [10, 30])
    plans = []
    for perm in itertools.islice(itertools.permutations(base), 0, 720, 97):
        plan = si.plan_intent(list(perm), face(100, 60))
        plans.append((plan["patterns"][0]["anchor"], len(plan["actions"])))
    assert len(set(plans)) == 1
