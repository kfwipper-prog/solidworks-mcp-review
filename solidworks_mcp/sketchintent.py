"""
Design intent for sketch locations (pure Python, no COM)
--------------------------------------------------------
Decides HOW each feature in a sketch is located, the way an engineer would, before SolidWorks'
Fully Define Sketch fills in whatever is left (which would otherwise measure everything from the
origin):

* a feature centred on the face it sits on goes on a construction centreline whose ends are at the
  midpoints of two opposite model edges (it stays centred when the face grows);
* two equal features mirrored about that centreline get a Symmetric relation and one spacing
  dimension;
* without a face (sketch on a plane), a pair mirrored through the origin gets a construction line
  with its midpoint on the origin;
* a full grid of equal features (rows x columns, 2 x 2 or more) is located as one pattern: the
  pitch dimensions run along one row and down one column from the corner hole nearest the outer
  edges, every other hole is held "in line" with the row and column it belongs to, and a grid
  centred on the face is made symmetric about the centreline instead of dimensioned from an edge;
* features in a row get "in line" relations and spacing (pitch) dimensions;
* anything else is located from the nearest outer edge of the face in each direction, not from
  the origin.

Input is plain data in sketch coordinates (metres):

    items: [{"id", "kind": "circle" | "point" | "rect", "x", "y", "size": r | (w, h),
             "bbox": (x0, y0, x1, y1)  # rect only}]
    refs:  [{"id", "p1": (x, y), "p2": (x, y)}]   model edges lying in the sketch plane

Output: {"centerlines": [...], "actions": [...], "located": {item_id: {"x": how, "y": how}},
         "patterns": [{"kind": "grid", "rows", "cols", "items": [[ids of row 0], ...],
                       "pitch": {"x": [...], "y": [...]}, "centred": {"x", "y"}, "anchor"}]}.
Grid rows run along x and are listed from the anchor corner outwards.
Action ops (applied in order by sketchdefine.SketchDefineOperations._apply_intent):

    centerline  {"id", "axis": "x"|"y", "at", "anchors": [ref_a, ref_b], "p1", "p2"}
                a construction line, end points at the midpoints of the two anchor edges.
                axis "x" = the line is vertical at x = at (it centres things in x).
    on_line     {"item", "line"}                     circle/point centre on it; rect: its two sides
                                                     symmetric about it
    symmetric   {"items": [a, b], "line"}            centres symmetric about a centreline
    origin_mid  {"items": [a, b]}                    construction line a-b, midpoint on the origin
                                                     (followed by in_line to keep the pair level)
    spacing     {"items": [a, b], "axis", "value"}   distance between the two centres along axis
    in_line     {"items": [a, b], "axis"}            same coordinate along axis (horizontal /
                                                     vertical points)
    edge_dist   {"item", "axis", "ref", "side": "lo"|"hi"|"center", "value"}
                distance from the item (its centre, or its rect side 'lo' = left/bottom,
                'hi' = right/top) to a model edge
    on_edge     {"item", "axis", "ref", "side"}      the same, when the distance is zero: rect side
                                                     collinear with the edge, centre/point
                                                     coincident with it
"""

from typing import Dict, List, Optional, Tuple

TOL = 1e-6          # 1 micron: tool-drawn coordinates are exact
_AX = {"x": 0, "y": 1}


def _other(axis: str) -> str:
    return "y" if axis == "x" else "x"


def _close(a: float, b: float, tol: float = TOL) -> bool:
    return abs(a - b) <= tol


def _axis_refs(refs: List[Dict], tol: float = TOL) -> Dict[str, List[Dict]]:
    """Split model edges into those that fix an x position (vertical lines) and a y position
    (horizontal lines). Each entry: {"id", "at", "lo", "hi", "mid"} (mid = the midpoint)."""
    out = {"x": [], "y": []}
    for r in refs or []:
        (x1, y1), (x2, y2) = r["p1"], r["p2"]
        if _close(x1, x2, tol) and not _close(y1, y2, tol):
            out["x"].append({"id": r["id"], "at": (x1 + x2) / 2, "lo": min(y1, y2), "hi": max(y1, y2),
                             "mid": ((x1 + x2) / 2, (y1 + y2) / 2)})
        elif _close(y1, y2, tol) and not _close(x1, x2, tol):
            out["y"].append({"id": r["id"], "at": (y1 + y2) / 2, "lo": min(x1, x2), "hi": max(x1, x2),
                             "mid": ((x1 + x2) / 2, (y1 + y2) / 2)})
    return out


def _bounds(ax_refs: List[Dict]) -> Optional[Tuple[float, float]]:
    if not ax_refs:
        return None
    lo, hi = min(r["at"] for r in ax_refs), max(r["at"] for r in ax_refs)
    return (lo, hi) if hi - lo > TOL else None


def _centerline(axis: str, ar: Dict[str, List[Dict]], tol: float) -> Optional[Dict]:
    """Construction centreline that centres along `axis`: for axis x, a vertical line at the middle
    of the outer vertical edges, anchored on the midpoints of the outermost horizontal edges whose
    midpoints are on that middle (a rectangular face's top and bottom edges)."""
    b = _bounds(ar[axis])
    if b is None:
        return None
    c = (b[0] + b[1]) / 2
    k = _AX[axis]
    cross = [r for r in ar[_other(axis)] if _close(r["mid"][k], c, tol)]
    if len(cross) < 2:
        return None
    lo = min(cross, key=lambda r: r["at"])
    hi = max(cross, key=lambda r: r["at"])
    if _close(lo["at"], hi["at"], tol):
        return None
    return {"op": "centerline", "id": f"CL{axis}", "axis": axis, "at": c,
            "anchors": [lo["id"], hi["id"]], "p1": lo["mid"], "p2": hi["mid"]}


def _same_size(a: Dict, b: Dict, tol: float) -> bool:
    if a["kind"] != b["kind"]:
        return False
    if a["kind"] == "point":
        return True
    sa, sb = a.get("size"), b.get("size")
    if isinstance(sa, (tuple, list)):
        return all(_close(p, q, tol) for p, q in zip(sa, sb))
    return sa is not None and sb is not None and _close(sa, sb, tol)


def _clusters(values: List[float], tol: float) -> List[float]:
    """Distinct values (each the first of a run of values within tol of each other), ascending."""
    out: List[float] = []
    for v in sorted(values):
        if not out or v - out[-1] > tol:
            out.append(v)
    return out


def _index(v: float, keys: List[float], tol: float) -> Optional[int]:
    for i, k in enumerate(keys):
        if _close(v, k, tol):
            return i
    return None


def find_grids(items: List[Dict], tol: float = TOL) -> List[Dict]:
    """Full rectangular grids (2 rows x 2 columns or more) of same-size circles / points.

    Every row/column crossing of a grid has an item; items that do not fit (an extra hole in one
    row, a different size) are left out. Largest grid first; the rest are searched again.
    Each grid: {"xs": [...], "ys": [...], "cells": {(row, col): item}} with xs, ys ascending."""
    groups: List[List[Dict]] = []
    for it in items:
        if it["kind"] not in ("circle", "point"):
            continue
        for g in groups:
            if _same_size(g[0], it, tol):
                g.append(it)
                break
        else:
            groups.append([it])
    grids = []
    for g in groups:
        left = list(g)
        while len(left) >= 4:
            xs = _clusters([it["x"] for it in left], tol)
            ys = _clusters([it["y"] for it in left], tol)
            cell: Dict[Tuple[int, int], Dict] = {}
            for it in left:
                cell.setdefault((_index(it["y"], ys, tol), _index(it["x"], xs, tol)), it)
            row_cols = [frozenset(c for (r, c) in cell if r == ri) for ri in range(len(ys))]
            cands = {rc for rc in row_cols if len(rc) >= 2}
            cands |= {a & b for a in row_cols for b in row_cols if len(a & b) >= 2}
            best = None
            for cols in cands:
                rows = [ri for ri, rc in enumerate(row_cols) if cols <= rc]
                if len(rows) < 2:
                    continue
                key = (len(cols) * len(rows), len(cols), -min(cols), -rows[0])
                if best is None or key > best[0]:
                    best = (key, sorted(cols), rows)
            if best is None:
                break
            _, cols, rows = best
            grid = {"xs": [xs[c] for c in cols], "ys": [ys[r] for r in rows],
                    "cells": {(i, j): cell[(r, c)] for i, r in enumerate(rows) for j, c in enumerate(cols)}}
            grids.append(grid)
            taken = {id(it) for it in grid["cells"].values()}
            left = [it for it in left if id(it) not in taken]
    grids.sort(key=lambda gr: -len(gr["cells"]))
    return grids


def plan_intent(items: List[Dict], refs: List[Dict] = None, tol: float = TOL) -> Dict:
    """Plan how to locate each item (see module docstring)."""
    items = [dict(it) for it in (items or [])]
    for it in items:
        if it["kind"] == "rect" and ("x" not in it or "y" not in it):
            x0, y0, x1, y1 = it["bbox"]
            it["x"], it["y"] = (x0 + x1) / 2, (y0 + y1) / 2
    ar = _axis_refs(refs or [], tol)
    has_face = bool(ar["x"] or ar["y"])
    centerlines = {ax: _centerline(ax, ar, tol) for ax in ("x", "y")}
    actions: List[Dict] = [c for c in (centerlines["x"], centerlines["y"]) if c]
    used_lines = set()
    located: Dict[str, Dict[str, str]] = {it["id"]: {} for it in items}

    def done(iid, axis, how):
        located[iid].setdefault(axis, how)

    in_row = set()

    def rows(min_len):
        """Same-size circles / points sharing a coordinate: in line + spacing (pitch)."""
        for axis in ("x", "y"):
            o = _other(axis)
            groups: List[List[Dict]] = []
            for it in sorted(pairable, key=lambda t: t[axis]):
                if it["id"] in paired or it["id"] in in_row or axis in located[it["id"]]:
                    continue
                for g in groups:
                    if _same_size(g[0], it, tol) and _close(g[0][o], it[o], tol):
                        g.append(it)
                        break
                else:
                    groups.append([it])
            for g in groups:
                if len(g) < min_len:
                    continue
                g.sort(key=lambda t: t[axis])
                for a, b in zip(g, g[1:]):
                    actions.append({"op": "in_line", "items": [a["id"], b["id"]], "axis": o})
                    actions.append({"op": "spacing", "items": [a["id"], b["id"]], "axis": axis,
                                    "value": abs(b[axis] - a[axis])})
                    done(b["id"], o, "in line")
                    done(b["id"], axis, "spacing")
                in_row.update(t["id"] for t in g)

    pairable = [it for it in items if it["kind"] in ("circle", "point")]
    paired = set()
    patterns: List[Dict] = []

    # ---- 0. full grids (rows x columns): the strongest pattern intent
    for gr in find_grids(pairable, tol):
        nr, nc = len(gr["ys"]), len(gr["xs"])
        rows_i, cols_j = list(range(nr)), list(range(nc))
        sym = {}
        for axis, idx, vals in (("x", cols_j, gr["xs"]), ("y", rows_i, gr["ys"])):
            cl = centerlines[axis]
            sym[axis] = cl is not None and _close((vals[0] + vals[-1]) / 2, cl["at"], tol)
            if not sym[axis] and ar[axis] and _bounds(ar[axis]) is not None:
                # start the chain at the end nearest an outer edge (that edge locates the grid)
                lo_e = min(r["at"] for r in ar[axis])
                hi_e = max(r["at"] for r in ar[axis])
                if hi_e - vals[-1] < (vals[0] - lo_e) - tol:
                    idx.reverse()
        G = [[gr["cells"][(r, c)]["id"] for c in cols_j] for r in rows_i]
        pos = {gr["cells"][(r, c)]["id"]: (gr["xs"][c], gr["ys"][r]) for r in rows_i for c in cols_j}

        def chain(line, axis, mirrored):
            o = _other(axis)
            k = _AX[axis]
            for n, (a, b) in enumerate(zip(line, line[1:])):
                last = n == len(line) - 2
                if not (mirrored and last):     # the symmetric relation keeps the far end in line
                    actions.append({"op": "in_line", "items": [a, b], "axis": o})
                    done(b, o, "in line")
                actions.append({"op": "spacing", "items": [a, b], "axis": axis,
                                "value": abs(pos[b][k] - pos[a][k])})
                done(b, axis, "grid pitch")
            if mirrored:
                cl = centerlines[axis]
                actions.append({"op": "symmetric", "items": [line[0], line[-1]], "line": cl["id"]})
                used_lines.add(cl["id"])
                done(line[0], axis, "symmetric grid")
                done(line[-1], o, "symmetric grid")

        chain(G[0], "x", sym["x"])
        chain([row[0] for row in G], "y", sym["y"])
        for r in range(1, nr):
            for c in range(1, nc):
                actions.append({"op": "in_line", "items": [G[r][0], G[r][c]], "axis": "y"})
                actions.append({"op": "in_line", "items": [G[0][c], G[r][c]], "axis": "x"})
                done(G[r][c], "y", "in line")
                done(G[r][c], "x", "in line")
        in_row.update(i for row in G for i in row)

        def pitches(vals, order):
            return [abs(vals[b] - vals[a]) for a, b in zip(order, order[1:])]
        patterns.append({"kind": "grid", "rows": nr, "cols": nc, "items": G,
                         "pitch": {"x": pitches(gr["xs"], cols_j), "y": pitches(gr["ys"], rows_i)},
                         "centred": dict(sym), "anchor": G[0][0]})

    # ---- 1. rows of three or more (a pattern is stronger intent than one mirrored pair in it)
    rows(3)

    # ---- 2. mirrored pairs (circles / points of one size) not in a row
    for axis in ("x", "y"):
        cl = centerlines[axis]
        k, o = _AX[axis], _AX[_other(axis)]
        for i, a in enumerate(pairable):
            for b in pairable[i + 1:]:
                if a["id"] in paired or b["id"] in paired or a["id"] in in_row or b["id"] in in_row \
                        or not _same_size(a, b, tol):
                    continue
                pa, pb = (a["x"], a["y"]), (b["x"], b["y"])
                if not _close(pa[o], pb[o], tol) or _close(pa[k], pb[k], tol):
                    continue
                mid = (pa[k] + pb[k]) / 2
                if cl is not None and _close(mid, cl["at"], tol):
                    actions.append({"op": "symmetric", "items": [a["id"], b["id"]], "line": cl["id"]})
                    used_lines.add(cl["id"])
                elif not has_face and _close(mid, 0.0, tol) and _close(pa[o], 0.0, tol):
                    # midpoint on the origin alone leaves the pair free to tilt: keep it level too
                    actions.append({"op": "origin_mid", "items": [a["id"], b["id"]]})
                    actions.append({"op": "in_line", "items": [a["id"], b["id"]], "axis": _other(axis)})
                else:
                    continue
                actions.append({"op": "spacing", "items": [a["id"], b["id"]], "axis": axis,
                                "value": abs(pa[k] - pb[k])})
                paired.update((a["id"], b["id"]))
                done(a["id"], axis, "symmetric pair")
                done(b["id"], axis, "symmetric pair")
                # b's other coordinate follows from the relation (symmetric keeps it level;
                # origin_mid puts the pair through the origin)
                done(b["id"], _other(axis), "symmetric pair")
                if not has_face:
                    done(a["id"], _other(axis), "through origin")

    # ---- 3. two of a kind side by side
    rows(2)

    # ---- 4. each remaining coordinate: centreline, nearest outer edge, or left to Fully Define
    for it in items:
        for axis in ("x", "y"):
            if axis in located[it["id"]]:
                continue
            k = _AX[axis]
            pos = it[axis]
            cl = centerlines[axis]
            if cl is not None and _close(pos, cl["at"], tol):
                actions.append({"op": "on_line", "item": it["id"], "line": cl["id"]})
                used_lines.add(cl["id"])
                done(it["id"], axis, "centred on face")
                continue
            b = _bounds(ar[axis])
            edges = ar[axis]
            if edges:
                lo_e = min(edges, key=lambda r: r["at"])
                hi_e = max(edges, key=lambda r: r["at"])
                if it["kind"] == "rect":
                    x0, y0, x1, y1 = it["bbox"]
                    s_lo, s_hi = (x0, x1) if axis == "x" else (y0, y1)
                    d_lo, d_hi = abs(s_lo - lo_e["at"]), abs(hi_e["at"] - s_hi)
                    if b is None or d_lo <= d_hi + tol:
                        actions.append({"op": "edge_dist", "item": it["id"], "axis": axis, "ref": lo_e["id"],
                                        "side": "lo", "value": d_lo})
                    else:
                        actions.append({"op": "edge_dist", "item": it["id"], "axis": axis, "ref": hi_e["id"],
                                        "side": "hi", "value": d_hi})
                else:
                    d_lo, d_hi = abs(pos - lo_e["at"]), abs(hi_e["at"] - pos)
                    ref = lo_e if (b is None or d_lo <= d_hi + tol) else hi_e
                    actions.append({"op": "edge_dist", "item": it["id"], "axis": axis, "ref": ref["id"],
                                    "side": "center", "value": abs(pos - ref["at"])})
                last = actions[-1]
                if last["value"] <= tol:
                    # on the edge itself: a relation, never a zero dimension
                    last["op"] = "on_edge"
                    del last["value"]
                    done(it["id"], axis, "on edge")
                else:
                    done(it["id"], axis, "from edge")
            # no model edge along this axis: Fully Define Sketch locates it from the origin

    # drop centrelines nothing uses (they would only add under-defined clutter)
    actions = [a for a in actions if a["op"] != "centerline" or a["id"] in used_lines]
    return {"centerlines": [c for c in centerlines.values() if c and c["id"] in used_lines],
            "actions": actions, "located": located, "patterns": patterns}


def summarize(plan: Dict) -> Dict[str, int]:
    """Counts of each action kind (for tool results)."""
    out: Dict[str, int] = {}
    for a in plan.get("actions", []):
        out[a["op"]] = out.get(a["op"], 0) + 1
    return out


def model_to_sketch(T, p) -> Tuple[float, float, float]:
    """Apply a SolidWorks MathTransform ArrayData (ISketch.ModelToSketchTransform) to a model point.
    Same row-vector convention partdrawing._pd_sketch_xy uses (checked live there for view
    sketches): p' = scale * (p . R) + t, with R = ArrayData[0:9] row-major, t = [9:12],
    scale = [12]. A result whose z is not ~0 is not in the sketch plane."""
    R, t, k = list(T[0:9]), list(T[9:12]), T[12]
    x, y, z = p
    return (k * (x * R[0] + y * R[3] + z * R[6]) + t[0],
            k * (x * R[1] + y * R[4] + z * R[7]) + t[1],
            k * (x * R[2] + y * R[5] + z * R[8]) + t[2])


def standalone_points(points: List[Tuple[float, float]], used: List[Tuple[float, float]],
                      tol: float = 1e-9) -> List[int]:
    """Indexes of `points` that are not an end or centre point of any segment (`used`): the
    position points a Hole Wizard sketch or sketch_point makes."""
    out = []
    for i, p in enumerate(points):
        if not any(abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol for q in used):
            out.append(i)
    return out
