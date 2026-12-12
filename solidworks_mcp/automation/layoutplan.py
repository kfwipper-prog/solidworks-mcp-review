"""
Annotation layout planning on a sheet snapshot: place each feature's annotations as one group.
------------------------------------------------------------------------------------------------

``fix_drawing`` moves one flagged annotation at a time and scores each spot on that annotation's own
problems. A hole's size callout and its two location dimensions then drift apart, and crossing
dimension lines are never fixed. This module plans the layout offline instead:

  1. group annotations by feature: a size callout plus the dimensions that locate the same feature
     (a hole's diameter and its two location dimensions) form one cluster;
  2. for each cluster, score candidate placements on the snapshot with the rule check's penalty:
     each side of the view, rows further out, outside the view, and the nearby spots fix_drawing
     tries; keep the lowest;
  3. move a cluster as one unit, so its dimensions stay together;
  4. reorder stacked (baseline) rows so the shortest dimension is nearest the part, with the first
     row and the row gap of the style profile (drawstyle.HOUSE_STYLE);
  5. suggest another sheet only when no candidate leaves a cluster free of warnings and errors.

Nothing here talks to SolidWorks. ``plan_layout`` returns a plan (the moves); only that plan is sent
to SolidWorks, by ``LayoutPlanOperations.plan_annotation_layout(apply=True)``, which then runs the
real rule check and undoes every move if the drawing got worse.

Snapshot format ``solidworks-mcp/layout@1`` (lengths in mm, sheet origin bottom-left)::

    {"schema": "solidworks-mcp/layout@1", "id": "...", "synthetic": true, "description": "...",
     "sheet": {"size_mm": [297, 210]},
     "views": [{"name": "Drawing View1", "outline_mm": [x0, y0, x1, y1], "scale": 1}],
     "geometry": {"segments_mm": [[x1, y1, x2, y2], ...], "circles_mm": [[cx, cy, r], ...]},
     "items": [{"name": "D1@Drawing View1", "view": "Drawing View1",
                "kind": "dimension" | "note" | "title_block", "type": 2, "value_mm": 100,
                "axis": "x" | "y" | null, "text": "100", "height_mm": 3.5,
                "position_mm": [x, y], "boxes_mm": [[x0, y0, x1, y1]],
                "lines_mm": [{"role": "dim" | "ext" | "leader" | "rigid", "points": [x1, y1, x2, y2]}],
                "feature": "hole_A", "role": "size" | "location" | "other"}]}

``feature`` and ``role`` are optional. Without them the feature is found from the geometry: a leader
or diameter dimension ending on a circle is that circle's size callout; a linear dimension with an
extension line from a circle's centre locates it.

How text moves in a snapshot (an approximation of SolidWorks):
  * text boxes move with the annotation;
  * a dimension line ("dim") moves across its measured direction only (axis x: up / down);
  * an extension line ("ext") keeps its first point on the part; its second point follows the
    dimension line;
  * a leader ("leader") keeps its second point on the feature; its first point follows the text;
  * any other line moves with the text.
"""

import json
import math
from typing import Dict

from ..drawstyle import HOUSE_STYLE
from . import drawcheck as dc
from .drawcheck import _PENALTY, DrawingCheckOperations, _Hs

SCHEMA = "solidworks-mcp/layout@1"

# the live loop's movable kinds and its acceptance penalty
MOVABLE = {"text_overlap", "text_crosses_line", "off_sheet", "over_title_block", "text_over_part",
           "line_over_part", "far_from_view", "too_close"}
LAYOUT_KINDS = MOVABLE | {"lines_cross"}
_PAIR_KINDS = {"text_overlap", "text_crosses_line"}
_ROLES = {"dim", "ext", "leader", "rigid"}
_ITEM_ROLES = {"size", "location", "other"}   # optional: what an annotation says about its feature


class LayoutError(ValueError):
    pass


def pen(issues):
    """fix_drawing's acceptance penalty: issue weights, text over the part counted double."""
    return sum(_PENALTY.get(i["kind"], 0) * (2 if i["kind"] == "text_over_part" else 1) for i in issues)


def layout_pen(issues):
    """pen() of the issues text placement can change (what the strategies are compared on)."""
    return pen([i for i in issues if i["kind"] in LAYOUT_KINDS])


def _kind_pen(kind):
    return _PENALTY.get(kind, 0) * (2 if kind == "text_over_part" else 1)


# ---------------------------------------------------------------------------------------- snapshots
def _nums(v, n, where):
    if not isinstance(v, (list, tuple)) or len(v) != n or \
            not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v):
        raise LayoutError(f"{where}: expected {n} numbers, got {v!r}")
    return [float(x) for x in v]


def validate_snapshot(doc):
    """Raise LayoutError on a malformed snapshot; return it unchanged otherwise."""
    if not isinstance(doc, dict):
        raise LayoutError("snapshot must be an object")
    if doc.get("schema") != SCHEMA:
        raise LayoutError(f"schema must be {SCHEMA!r}, got {doc.get('schema')!r}")
    if not isinstance(doc.get("id"), str) or not doc["id"]:
        raise LayoutError("id must be a non-empty string")
    if not isinstance(doc.get("synthetic"), bool):
        raise LayoutError("synthetic must be true or false (true: made up, not read from a real drawing)")
    size = _nums((doc.get("sheet") or {}).get("size_mm"), 2, "sheet.size_mm")
    if min(size) <= 0:
        raise LayoutError("sheet.size_mm must be positive")
    views = doc.get("views")
    if not isinstance(views, list) or not views:
        raise LayoutError("views must be a non-empty list")
    vnames = set()
    for i, v in enumerate(views):
        if not isinstance(v, dict) or not isinstance(v.get("name"), str):
            raise LayoutError(f"views[{i}] needs a name")
        o = _nums(v.get("outline_mm"), 4, f"views[{i}].outline_mm")
        if o[0] >= o[2] or o[1] >= o[3]:
            raise LayoutError(f"views[{i}].outline_mm must be [x0, y0, x1, y1] with x0 < x1, y0 < y1")
        vnames.add(v["name"])
    geo = doc.get("geometry") or {}
    for i, s in enumerate(geo.get("segments_mm") or []):
        _nums(s, 4, f"geometry.segments_mm[{i}]")
    for i, c in enumerate(geo.get("circles_mm") or []):
        if _nums(c, 3, f"geometry.circles_mm[{i}]")[2] <= 0:
            raise LayoutError(f"geometry.circles_mm[{i}]: radius must be positive")
    items = doc.get("items")
    if not isinstance(items, list) or not items:
        raise LayoutError("items must be a non-empty list")
    names = set()
    for i, it in enumerate(items):
        where = f"items[{i}]"
        if not isinstance(it, dict) or not isinstance(it.get("name"), str) or not it["name"]:
            raise LayoutError(f"{where} needs a name")
        if it["name"] in names:
            raise LayoutError(f"{where}: duplicate name {it['name']!r}")
        names.add(it["name"])
        if it.get("kind") not in ("dimension", "note", "title_block"):
            raise LayoutError(f"{where}: kind must be dimension, note or title_block")
        if it["kind"] != "title_block" and it.get("view") not in vnames:
            raise LayoutError(f"{where}: view {it.get('view')!r} is not in views")
        if it.get("axis") not in (None, "x", "y"):
            raise LayoutError(f"{where}: axis must be x, y or null")
        _nums(it.get("position_mm"), 2, f"{where}.position_mm")
        boxes = it.get("boxes_mm")
        if not isinstance(boxes, list) or not boxes:
            raise LayoutError(f"{where}: boxes_mm must be a non-empty list")
        for j, b in enumerate(boxes):
            b = _nums(b, 4, f"{where}.boxes_mm[{j}]")
            if b[0] >= b[2] or b[1] >= b[3]:
                raise LayoutError(f"{where}.boxes_mm[{j}] must be [x0, y0, x1, y1] with x0 < x1, y0 < y1")
        for j, ln in enumerate(it.get("lines_mm") or []):
            if not isinstance(ln, dict) or ln.get("role") not in _ROLES:
                raise LayoutError(f"{where}.lines_mm[{j}]: role must be one of {sorted(_ROLES)}")
            _nums(ln.get("points"), 4, f"{where}.lines_mm[{j}].points")
        h = it.get("height_mm", 3.5)
        if not isinstance(h, (int, float)) or isinstance(h, bool) or h <= 0:
            raise LayoutError(f"{where}: height_mm must be a positive number")
        if "feature" in it and (not isinstance(it["feature"], str) or not it["feature"]):
            raise LayoutError(f"{where}: feature must be a non-empty string when given")
        if it.get("role", "other") not in _ITEM_ROLES:
            raise LayoutError(f"{where}: role must be one of {sorted(_ITEM_ROLES)}")
    return doc


def load_snapshot(src):
    """A snapshot from a path or a dict, validated."""
    if isinstance(src, str):
        with open(src, encoding="utf-8") as f:
            src = json.load(f)
    return validate_snapshot(src)



# ---------------------------------------------------------------------------- stand-in drawing
def _m(v):
    return tuple(x / 1000.0 for x in v)


class _Ann:
    """IAnnotation stand-in: a position that the owning item turns into boxes and lines."""

    def __init__(self, item, counter):
        self.item, self.counter = item, counter
        self.pos = [item["_p0"][0], item["_p0"][1], 0.0]

    @property
    def GetPosition(self):
        return list(self.pos)

    def SetPosition2(self, x, y, z):
        self.counter["set_position"] += 1
        self.pos = [x, y, z]
        return True


def geometry_at(item, x, y):
    """(boxes, lines) of an item with its text at (x, y) metres; see the module doc for the model."""
    dx, dy = x - item["_p0"][0], y - item["_p0"][1]
    ax = item.get("_axis")
    px, py = (0.0, dy) if ax == "x" else ((dx, 0.0) if ax == "y" else (dx, dy))
    boxes = [(b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy) for b in item["_boxes0"]]
    lines = []
    for role, (p, q) in item["_lines0"]:
        if role == "dim":
            lines.append(((p[0] + px, p[1] + py), (q[0] + px, q[1] + py)))
        elif role == "ext":
            lines.append((p, (q[0] + px, q[1] + py)))
        elif role == "leader":
            lines.append(((p[0] + dx, p[1] + dy), q))
        else:
            lines.append(((p[0] + dx, p[1] + dy), (q[0] + dx, q[1] + dy)))
    return boxes, lines


class _View:
    def __init__(self, v):
        self.Name = v["name"]
        self.GetOutline = _m(v["outline_mm"])
        self.ScaleDecimal = float(v.get("scale", 1.0))
        self.Type, self.GetBaseView, self.direction = 7, None, (0, 0, 1)


class _Sheet:
    GetName = "Sheet1"

    def __init__(self, size):
        self.GetProperties2 = [0, 0, 0, 0, 0, size[0], size[1]]


class _Drawing:
    def __init__(self, size):
        self.GetCurrentSheet = _Sheet(size)
        self.redraws = 0

    def ActivateSheet(self, name):
        return True

    def GraphicsRedraw2(self):
        self.redraws += 1


class SnapshotDrawing(DrawingCheckOperations):
    """The live rule check and fix loop, reading a snapshot instead of SolidWorks. Counts the work:
    set_position (a SolidWorks round trip each, live), problems (pure-Python item checks) and
    checks (whole-drawing rule checks)."""

    def __init__(self, snap):
        self.snap = validate_snapshot(snap)
        self.counter = {"set_position": 0, "problems": 0, "checks": 0, "candidates": 0}
        self.size = _m(snap["sheet"]["size_mm"])
        self._drw = _Drawing(self.size)
        self.views = [_View(v) for v in snap["views"]]
        geo = snap.get("geometry") or {}
        self.segs = [(_m(s[:2]), _m(s[2:])) for s in geo.get("segments_mm") or []]
        self.circles = [_m(c) for c in geo.get("circles_mm") or []]
        self.items = []
        for raw in snap["items"]:
            it = {"name": raw["name"], "view": raw.get("view", "Sheet1"), "kind": raw["kind"],
                  "type": int(raw.get("type", 2 if raw["kind"] == "dimension" else 0)),
                  "value": raw["value_mm"] / 1000.0 if raw.get("value_mm") is not None else None,
                  "texts": [raw.get("text", "")],
                  "_p0": _m(raw["position_mm"]), "_axis": raw.get("axis"),
                  "feature": raw.get("feature"), "role": raw.get("role"),
                  "_boxes0": [_m(b) for b in raw["boxes_mm"]],
                  "_lines0": [(ln["role"], (_m(ln["points"][:2]), _m(ln["points"][2:])))
                              for ln in raw.get("lines_mm") or []]}
            hs = _Hs([raw.get("height_mm", 3.5) / 1000.0] * len(it["_boxes0"]))
            hs.angles = [0.0] * len(it["_boxes0"])
            it["heights"], it["angles"] = hs, list(hs.angles)
            it["ann"] = it["obj"] = _Ann(it, self.counter)
            it["boxes"], it["lines"] = geometry_at(it, *it["_p0"])
            self.items.append(it)
        self._vi_cache = None
        self._circ_cache = None

    # COM reads the rule check makes, answered from the snapshot
    def _active_drawing(self):
        return self._drw, None

    def _lin_unit(self, drw):
        return "mm"

    def _views(self, drw):
        return self.views

    def _view_dir(self, v):
        return v.direction

    def _dc_items(self, drw):
        return self.items

    def _dc_geometry(self, drw):
        return self.segs, self.circles

    def _dc_model(self, drw):
        return None, [], []

    def _geo_holes(self, m):
        return [], []

    def _pd_view_items(self, v):
        return []

    def _dc_center_marks(self, v):
        return []

    def _dc_empty_fields(self, drw):
        return []

    def _dc_refresh(self, it):
        it["boxes"], it["lines"] = geometry_at(it, *it["ann"].pos[:2])

    def _result(self, success, message, error_code=None, data=None):
        return {"success": success, "message": message, "data": data}

    def _dc_item_problems(self, it, others, ctx):
        self.counter["problems"] += 1
        return DrawingCheckOperations._dc_item_problems(self, it, others, ctx)

    def _dc_issues(self, drw):
        self.counter["checks"] += 1
        return DrawingCheckOperations._dc_issues(self, drw)

    # helpers for the research strategies
    def anns(self):
        return [it for it in self.items if it["kind"] != "title_block"]

    def check(self):
        score, issues, items, size, tb_box, views, geo = self._dc_issues(self._drw)
        return score, issues, tb_box

    def positions(self):
        return {it["name"]: tuple(it["ann"].pos[:2]) for it in self.anns()}

    def place(self, it, xy):
        """Move for real (counted as a SolidWorks round trip, read back like the live loop)."""
        self._dc_move(it, (xy[0], xy[1], 0.0))


# --------------------------------------------------------------------------------- candidates
def candidate_offsets(p0, outline):
    """The offsets fix_drawing's _dc_relocate tries, in its order (kept equal by a test)."""
    cands = []
    for r in (0.003, 0.006, 0.009, 0.012, 0.016, 0.02, 0.025, 0.03, 0.04, 0.05):
        for k in range(8):
            a = k * math.pi / 4
            cands.append((r * math.cos(a), r * math.sin(a)))
    if outline:
        gx = p0[0] - outline[2] if p0[0] > outline[2] else (outline[0] - p0[0] if p0[0] < outline[0] else None)
        gy = p0[1] - outline[3] if p0[1] > outline[3] else (outline[1] - p0[1] if p0[1] < outline[1] else None)
        for g in ((gx,) if gx is not None else ()) + (0.004, 0.008, 0.012, 0.016):
            if gx is None:
                break
            nx = outline[0] - g if p0[0] > outline[2] else outline[2] + g
            cands.append((nx - p0[0], 0.0))
        for g in ((gy,) if gy is not None else ()) + (0.004, 0.008, 0.012, 0.016):
            if gy is None:
                break
            ny = outline[1] - g if p0[1] > outline[3] else outline[3] + g
            cands.append((0.0, ny - p0[1]))
        cx, cy = (outline[0] + outline[2]) / 2, (outline[1] + outline[3]) / 2
        d = math.hypot(cx - p0[0], cy - p0[1])
        if d > 0.03:
            for f in (0.3, 0.5, 0.6, 0.7):
                cands.append(((cx - p0[0]) * f, (cy - p0[1]) * f))
    return cands


# ------------------------------------------------------------------------- layout penalty, exact
class _Scorer:
    """The layout part of the drawing penalty, split into per-item and per-pair terms so a search
    can score positions without moving anything. layout_pen(all items) equals pen() of the rule
    check's layout issues (tested)."""

    def __init__(self, sd, tb_box):
        self.sd, self.tb_box = sd, tb_box
        self.outlines = {v.Name: v.GetOutline for v in sd.views}

    def _ctx(self, it):
        return (self.sd.size, self.tb_box, self.sd.segs, self.sd.circles, self.outlines.get(it["view"]))

    def own(self, it):
        """Problems of the item alone (sheet, title block, part, its own view)."""
        return sum(_kind_pen(k) for k, o in self.sd._dc_item_problems(it, [], self._ctx(it)) if o is None)

    def pair(self, a, b):
        """Problems between two items, counted the way the rule check counts them."""
        ra, rb = _reach(a), _reach(b)
        if ra is None or rb is None or ra[0] > rb[2] or rb[0] > ra[2] or ra[1] > rb[3] or rb[1] > ra[3]:
            return 0.0           # nothing of one comes near the other: no pair problem is possible
        total = 0.0
        overlap = False
        for x, y in ((a, b), (b, a)):
            for k, o in self.sd._dc_item_problems(x, [y], self._ctx(x)):
                if o is None:
                    continue
                if k == "text_overlap":
                    overlap = True
                else:
                    total += _kind_pen(k)
        if overlap:
            total += _kind_pen("text_overlap")
        if a["kind"] == "dimension" and b["kind"] == "dimension" and a["view"] == b["view"]:
            la, lb = dc._dim_line_flags(a), dc._dim_line_flags(b)
            if any(dc._seg_cross(p, q, u, w) and dc._seg_cross(u, w, p, q)
                   for (p, q), fa in zip(a["lines"], la) for (u, w), fb in zip(b["lines"], lb) if fa or fb):
                total += _kind_pen("lines_cross")
        return total

    def layout_pen(self, items):
        items = list(items)
        return sum(self.own(it) for it in items) + \
            sum(self.pair(a, b) for i, a in enumerate(items) for b in items[i + 1:])


def _reach(it, pad=0.001):
    """Bounding box (m) of an item's text and lines, padded; every pair rule needs two of these to meet."""
    pts = [(b[0], b[1]) for b in it["boxes"]] + [(b[2], b[3]) for b in it["boxes"]] + \
        [p for ln in it["lines"] for p in ln]
    if not pts:
        return None
    return (min(p[0] for p in pts) - pad, min(p[1] for p in pts) - pad,
            max(p[0] for p in pts) + pad, max(p[1] for p in pts) + pad)


def _at(it, xy):
    """A copy of item `it` with its text at xy (metres), for scoring only."""
    b, ln = geometry_at(it, *xy)
    return dict(it, boxes=b, lines=ln)



# ======================================================================================= planning
PLAN_SCHEMA = "solidworks-mcp/layout-plan@1"
ROWS = 4                   # rows tried on each side of the view for a cluster
FIT_LIMIT = 2.0            # a cluster fits when less than a warning is left on it (info may stay)
_DIAM_TYPES = {5, 6}       # swRadialDimension, swDiameterDimension
_SQ2 = math.sqrt(2.0)


def rule_penalty(issues):
    """The rule check's penalty: the sum of every issue's weight (what the NIST benchmark totals)."""
    return sum(_PENALTY.get(i["kind"], 0) for i in issues)


def _counts(issues):
    out = {}
    for i in issues:
        out[i["kind"]] = out.get(i["kind"], 0) + 1
    return dict(sorted(out.items()))


def plan_style(style=None):
    """First row and row gap (sheet mm): the house style, with any overrides checked."""
    st = {"first_row_mm": float(HOUSE_STYLE["first_row_mm"]), "row_gap_mm": float(HOUSE_STYLE["row_gap_mm"])}
    for k in st:
        v = (style or {}).get(k)
        if v is None:
            continue
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or v <= 0:
            raise LayoutError(f"{k} must be a positive number of millimetres")
        st[k] = float(v)
    return st


def _roles(it):
    return [r for r, _ in it["_lines0"]]


def _dim_level(it):
    """Where the dimension line runs now, across its measured direction (m), or None."""
    for role, (p, q) in zip(_roles(it), it["lines"]):
        if role == "dim":
            return p[1] if it["_axis"] == "x" else p[0]
    return None


def _feet(it):
    """Extension-line points on the part (they never move)."""
    return [p for role, (p, q) in it["_lines0"] if role == "ext"]


def _span_of(it):
    """(lo, hi) a linear dimension measures, from its extension-line feet (m), or None."""
    if it.get("_axis") not in ("x", "y"):
        return None
    k = 0 if it["_axis"] == "x" else 1
    fs = sorted(p[k] for p in _feet(it))
    return (fs[0], fs[-1]) if len(fs) >= 2 and fs[-1] - fs[0] > 1e-7 else None


def _span_len(it):
    sp = _span_of(it)
    return sp[1] - sp[0] if sp else 0.0


def _centre(it):
    b = it["boxes"][0]
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _linear(it):
    return it["kind"] == "dimension" and it.get("_axis") in ("x", "y") and _dim_level(it) is not None \
        and _span_of(it) is not None


def _leader_end(it):
    for role, (p, q) in it["_lines0"]:
        if role == "leader":
            return q
    return None


# ------------------------------------------------------------------------------- feature clusters
def _view_circles(sd, outline):
    if not outline:
        return []
    return [(i, c) for i, c in enumerate(sd.circles)
            if outline[0] - 1e-6 <= c[0] <= outline[2] + 1e-6 and outline[1] - 1e-6 <= c[1] <= outline[3] + 1e-6]


def _size_target(it, circles, tol=0.0006):
    """The circle a size callout points at: a leader ending on its rim or at its centre."""
    if not (it["kind"] == "note" or (it["kind"] == "dimension" and it.get("type") in _DIAM_TYPES)):
        return None
    best = None
    for role, (p, q) in it["_lines0"]:
        if role != "leader":
            continue
        for i, (cx, cy, r) in circles:
            d = math.hypot(q[0] - cx, q[1] - cy)
            e = min(abs(d - r), d)
            if e <= tol and (best is None or e < best[0]):
                best = (e, i)
    return best[1] if best else None


def _located(it, circles, tol=0.0003):
    """Circles a linear dimension locates: an extension line from the circle's centre."""
    if it["kind"] != "dimension" or it.get("_axis") not in ("x", "y"):
        return []
    k = 0 if it["_axis"] == "x" else 1
    out = []
    for i, c in circles:
        if any(abs(f[k] - c[k]) <= tol and abs(f[1 - k] - c[1 - k]) <= c[2] + 0.003 for f in _feet(it)):
            out.append(i)
    return out


def feature_clusters(sd):
    """Annotations grouped by the feature they size or locate: [{id, view, feature, members, inferred}].
    A snapshot's own `feature` tags win; untagged annotations are matched to the circles of their view
    (a size callout plus up to two location dimensions per hole). Anything else stands alone."""
    outlines = {v.Name: v.GetOutline for v in sd.views}
    anns = [it for it in sd.anns() if it["boxes"]]
    groups = {}

    def add(key, view, feature, name, inferred):
        g = groups.setdefault(key, {"id": None, "view": view, "feature": feature, "members": [], "inferred": inferred})
        g["members"].append(name)

    untagged = []
    for it in anns:
        if it.get("feature"):
            add(("tag", it["view"], it["feature"]), it["view"], it["feature"], it["name"], False)
        else:
            untagged.append(it)
    target, located = {}, {}
    for it in untagged:
        ci = _size_target(it, _view_circles(sd, outlines.get(it["view"])))
        if ci is not None:
            target[it["name"]] = ci
    for it in sorted(untagged, key=lambda i: i["name"]):
        if it["name"] in target:
            continue
        cands = _located(it, _view_circles(sd, outlines.get(it["view"])))
        if cands:      # a hole-to-hole dimension goes to the hole with fewer locations so far, then the later one
            ci = min(reversed(cands), key=lambda c: located.get(c, 0))
            target[it["name"]] = ci
            located[ci] = located.get(ci, 0) + 1
    for it in untagged:
        ci = target.get(it["name"])
        if ci is None:
            add(("item", it["name"]), it["view"], None, it["name"], False)
        else:
            cx, cy, r = sd.circles[ci]
            add(("hole", it["view"], ci), it["view"],
                f"hole Ø{2 * r * 1000:g} at ({cx * 1000:.1f}, {cy * 1000:.1f})", it["name"], True)
    out = []
    for key, g in groups.items():
        g["id"] = g["feature"] if key[0] != "item" else key[1]
        if key[0] == "hole":
            g["id"] = f"{g['view']}:{g['feature']}"
        out.append(g)
    out.sort(key=lambda g: g["id"])
    return out


# ------------------------------------------------------------------------------- candidates
def cluster_candidates(sd, members, style, outline):
    """Placements for a cluster, each as (label, [xy per member], metres). The cluster always moves as
    one unit: staying put; the same shift for every member (the spots fix_drawing tries); and each
    side of the view at rows further out, with the location dimensions on that side's rows (shortest
    nearest the part) and the size callout outside the view at the matching corner."""
    p0s = [tuple(m["ann"].pos[:2]) for m in members]
    out = [("stay", p0s)]
    cx = sum(p[0] for p in p0s) / len(p0s)
    cy = sum(p[1] for p in p0s) / len(p0s)
    for dx, dy in candidate_offsets((cx, cy), outline):
        out.append((f"shift {dx * 1000:+.0f}, {dy * 1000:+.0f} mm", [(p[0] + dx, p[1] + dy) for p in p0s]))
    if not outline:
        return out
    xs = sorted((m for m in members if _linear(m) and m["_axis"] == "x"), key=lambda m: (_span_len(m), m["name"]))
    ys = sorted((m for m in members if _linear(m) and m["_axis"] == "y"), key=lambda m: (_span_len(m), m["name"]))
    calls = [m for m in members if m not in xs and m not in ys and _leader_end(m) is not None]
    if not (xs or ys or calls):
        return out
    first, gap = style["first_row_mm"] / 1000.0, style["row_gap_mm"] / 1000.0
    for sx in (("bottom", "top") if xs or calls else (None,)):
        for sy in (("left", "right") if ys or calls else (None,)):
            for r in range(ROWS):
                pos = {}
                for k, m in enumerate(xs):
                    lvl = outline[1] - (first + (r + k) * gap) if sx == "bottom" else outline[3] + first + (r + k) * gap
                    lo, hi = _span_of(m)
                    p, c = m["ann"].pos, _centre(m)
                    pos[m["name"]] = (p[0] + (lo + hi) / 2 - c[0], p[1] + lvl - _dim_level(m))
                for k, m in enumerate(ys):
                    lvl = outline[0] - (first + (r + k) * gap) if sy == "left" else outline[2] + first + (r + k) * gap
                    lo, hi = _span_of(m)
                    p, c = m["ann"].pos, _centre(m)
                    pos[m["name"]] = (p[0] + lvl - _dim_level(m), p[1] + (lo + hi) / 2 - c[1])
                stack = 0.0
                for m in calls:
                    a = _leader_end(m)
                    p, c = m["ann"].pos, _centre(m)
                    ux = (-1 if sy == "left" else 1) if sy else (1 if c[0] >= a[0] else -1)
                    uy = (-1 if sx == "bottom" else 1) if sx else (1 if c[1] >= a[1] else -1)
                    tx = max(0.0, ((outline[2] if ux > 0 else outline[0]) - a[0]) * ux)
                    ty = max(0.0, ((outline[3] if uy > 0 else outline[1]) - a[1]) * uy)
                    d = min(tx, ty) * _SQ2 + first * 0.7 + r * gap * 0.5
                    ex, ey = a[0] + ux * d / _SQ2, a[1] + uy * d / _SQ2 + uy * stack
                    b = m["boxes"][0]
                    bw, bh = b[2] - b[0], b[3] - b[1]
                    pos[m["name"]] = (p[0] + ex + ux * bw / 2 - c[0], p[1] + ey + uy * bh / 2 - c[1])
                    stack += bh + 0.001
                label = " ".join(s for s in (sx, sy) if s) + f", row {r + 1}"
                out.append((label, [pos.get(m["name"], p) for m, p in zip(members, p0s)]))
    return out


def _cost(scorer, members, xys, others):
    moved = [_at(m, xy) for m, xy in zip(members, xys)]
    c = sum(scorer.own(a) for a in moved)
    c += sum(scorer.pair(a, b) for i, a in enumerate(moved) for b in moved[i + 1:])
    c += sum(scorer.pair(a, o) for a in moved for o in others)
    return c


def _best(scorer, sd, cluster, style, work):
    """Score every placement of a cluster: (stay penalty, (penalty, movement, label, xys) of the best)."""
    names = set(cluster["members"])
    members = [it for it in sd.anns() if it["name"] in names and it["boxes"]]
    others = [o for o in sd.anns() if o["name"] not in names and o["boxes"]]
    if not members:
        return members, 0.0, None
    outline = scorer.outlines.get(cluster["view"])
    scored = []
    for label, xys in cluster_candidates(sd, members, style, outline):
        work["candidates_scored"] += 1
        mv = sum(math.dist(xy, m["ann"].pos[:2]) for m, xy in zip(members, xys))
        scored.append((_cost(scorer, members, xys, others), mv, label, xys))
    best = min(scored, key=lambda s: (round(s[0], 9), s[1]))
    return members, scored[0][0], best


def _move_all(sd, members, xys):
    for m, xy in zip(members, xys):
        if math.dist(xy, m["ann"].pos[:2]) > 1e-9:
            sd.place(m, xy)


def _place_clusters(sd, scorer, clusters, style, passes, work):
    """Greedy: the clusters with the most layout penalty first; each takes its best placement when that
    lowers its penalty and the whole drawing does not get worse."""
    for _ in range(max(0, int(passes))):
        _, issues, _ = sd.check()
        cur = pen(issues)
        weight = {}
        for i in issues:
            if i["kind"] in LAYOUT_KINDS:
                for n in i["items"]:
                    weight[n] = weight.get(n, 0.0) + _kind_pen(i["kind"])
        todo = [c for c in clusters if any(weight.get(n, 0) > 0 for n in c["members"])]
        todo.sort(key=lambda c: (-sum(weight.get(n, 0) for n in c["members"]), c["id"]))
        changed = 0
        for c in todo:
            members, stay, best = _best(scorer, sd, c, style, work)
            if best is None or best[0] >= stay - 1e-9:
                continue
            before = [tuple(m["ann"].pos[:2]) for m in members]
            _move_all(sd, members, best[3])
            _, iss2, _ = sd.check()
            if pen(iss2) > cur + 1e-9:            # never accept a worse drawing
                _move_all(sd, members, before)
                continue
            cur = pen(iss2)
            c["choice"] = best[2]
            changed += 1
        if not changed:
            break


# ------------------------------------------------------------------------------- stacked rows
def _stacks(sd, outlines):
    """Linear dimensions outside their view, per (view, side)."""
    st = {}
    for it in sd.anns():
        if not _linear(it) or not it["boxes"]:
            continue
        o, lvl = outlines.get(it["view"]), _dim_level(it)
        if not o:
            continue
        if it["_axis"] == "x":
            side = "bottom" if lvl < o[1] else ("top" if lvl > o[3] else None)
        else:
            side = "left" if lvl < o[0] else ("right" if lvl > o[2] else None)
        if side:
            st.setdefault((it["view"], side), []).append(it)
    return st


def row_order(dims):
    """Rows for a stack: shortest first, each on the first row free of every overlapping span (as the
    dimension planner places them). {name: row}"""
    rows, placed = {}, []
    for d in sorted(dims, key=lambda d: (_span_len(d), d["name"])):
        lo, hi = _span_of(d)
        r = 0
        for q in placed:
            qlo, qhi = _span_of(q)
            if lo < qhi - 1e-6 and qlo < hi - 1e-6:
                r = max(r, rows[q["name"]] + 1)
        rows[d["name"]] = r
        placed.append(d)
    return rows


def _hard(issues):
    """pen() without info-level issues: the warnings and errors."""
    return pen([i for i in issues if _kind_pen(i["kind"]) >= 2])


def _untangle_rows(sd, style, outlines, phase, firm=False, ceiling=None):
    """Put each stack's dimensions on the style's rows, shortest nearest the part; kept only when the
    drawing does not get worse. Two text placements are tried: centred on the span, or left where it is
    along the line. firm (the last pass) makes the style's spacing win over info-level notes: the rows
    are kept when they add no warning or error and the drawing stays under ceiling (where it started)."""
    first, gap = style["first_row_mm"] / 1000.0, style["row_gap_mm"] / 1000.0
    report = []
    for (view, side), ds in sorted(_stacks(sd, outlines).items(), key=lambda kv: kv[0]):
        if len(ds) < 2:
            continue
        o = outlines[view]
        rows = row_order(ds)
        sign = -1 if side in ("bottom", "left") else 1
        edge = {"bottom": o[1], "top": o[3], "left": o[0], "right": o[2]}[side]
        level = {n: edge + sign * (first + r * gap) for n, r in rows.items()}
        entry = {"stack": f"{view}:{side}", "phase": phase,
                 "order": sorted(rows, key=lambda n: (rows[n], n)), "rows": dict(sorted(rows.items())),
                 "offsets_mm": {n: round((first + r * gap) * 1000, 2) for n, r in sorted(rows.items())}}
        if all(abs(_dim_level(d) - level[d["name"]]) < 2e-4 for d in ds):
            entry.update(applied=False, note="already on the style's rows")
            report.append(entry)
            continue
        _, iss, _ = sd.check()
        cur, cur_hard = pen(iss), _hard(iss)
        before = [tuple(d["ann"].pos[:2]) for d in ds]
        best = None
        for variant in ("centred", "kept"):
            xys = []
            for d in ds:
                p, c, lo_hi = d["ann"].pos, _centre(d), _span_of(d)
                shift = level[d["name"]] - _dim_level(d)
                along = ((lo_hi[0] + lo_hi[1]) / 2 - (c[0] if d["_axis"] == "x" else c[1])) if variant == "centred" else 0.0
                xys.append((p[0] + along, p[1] + shift) if d["_axis"] == "x" else (p[0] + shift, p[1] + along))
            _move_all(sd, ds, xys)
            _, iss2, _ = sd.check()
            if best is None or pen(iss2) < best[0] - 1e-9:
                best = (pen(iss2), variant, xys, _hard(iss2))
            _move_all(sd, ds, before)
        ok = best[0] <= cur + 1e-9
        if firm and not ok:
            ok = best[3] <= cur_hard + 1e-9 and (ceiling is None or best[0] <= ceiling + 1e-9)
        if ok:
            _move_all(sd, ds, best[2])
            entry.update(applied=True, text=best[1], penalty_before=cur, penalty_after=best[0])
        else:
            entry.update(applied=False, penalty_before=cur, penalty_would_be=best[0],
                         note="not applied: the style's rows would make the drawing worse")
        report.append(entry)
    return report


# ------------------------------------------------------------------------------- the plan
def _summary(sd):
    score, issues, _ = sd.check()
    return {"score": score, "penalty": rule_penalty(issues), "layout_penalty": layout_pen(issues),
            "counts": _counts(issues)}, issues


def plan_layout(snap, style=None, passes=2, rows=True, clusters=True):
    """Plan where every annotation of a snapshot should go. Returns a layout-plan@1 dict: penalties
    before and after, the clusters and where each went, the stacked rows, the moves (only these would
    be sent to SolidWorks) and, only when no placement fits a cluster, a suggestion to use another sheet.
    rows / clusters switch the two steps off one at a time (for comparing them)."""
    st = plan_style(style)
    sd = SnapshotDrawing(snap)
    start = sd.positions()
    before, issues0 = _summary(sd)
    _, _, tb_box = sd.check()
    scorer = _Scorer(sd, tb_box)
    outlines = scorer.outlines
    use_rows, use_clusters = rows, clusters
    clusters = feature_clusters(sd)
    work = {"candidates_scored": 0}
    for c in clusters:
        c["choice"] = None
        names = set(c["members"])
        members = [it for it in sd.anns() if it["name"] in names and it["boxes"]]
        others = [o for o in sd.anns() if o["name"] not in names and o["boxes"]]
        c["penalty_before"] = _cost(scorer, members, [tuple(m["ann"].pos[:2]) for m in members], others) \
            if members else 0.0
    rows = _untangle_rows(sd, st, outlines, "before clusters") if use_rows else []
    if use_clusters:
        _place_clusters(sd, scorer, clusters, st, passes, work)
    if use_rows:
        rows += _untangle_rows(sd, st, outlines, "after clusters", firm=True, ceiling=pen(issues0))
    after, issues1 = _summary(sd)
    if pen(issues1) > pen(issues0) + 1e-9:           # cannot happen (every step checks), but never worse
        for it in sd.anns():
            if math.dist(start[it["name"]], it["ann"].pos[:2]) > 1e-9:
                sd.place(it, start[it["name"]])
        after, issues1 = _summary(sd)
    no_fit = []
    for c in clusters:
        members, stay, best = _best(scorer, sd, c, st, work)
        c["penalty_after"] = stay
        c["fits"] = stay < FIT_LIMIT or (best is not None and best[0] < FIT_LIMIT)
        if not c["fits"]:
            no_fit.append(c["id"])
    cluster_of = {n: c["id"] for c in clusters for n in c["members"]}
    end = sd.positions()
    moves = [{"name": n, "cluster": cluster_of.get(n),
              "from_mm": [round(v * 1000, 3) for v in start[n]], "to_mm": [round(v * 1000, 3) for v in end[n]]}
             for n in start if math.dist(start[n], end[n]) > 1e-6]
    new_sheet = None
    if no_fit:
        new_sheet = {"clusters": no_fit,
                     "reason": "no placement on this sheet leaves these annotations free of warnings and errors; "
                               "put them (or their view) on another sheet, or use a detail view"}
    return {"schema": PLAN_SCHEMA, "snapshot": snap["id"], "synthetic": bool(snap.get("synthetic")),
            "style": st, "before": before, "after": after,
            "clusters": [{k: (round(v, 3) if isinstance(v, float) else v) for k, v in c.items()} for c in clusters],
            "rows": rows, "moves": moves, "new_sheet": new_sheet,
            "work": {"candidates_scored": work["candidates_scored"], "positions_to_set": len(moves)}}


# ------------------------------------------------------------------------------- live sheets
def _line_roles(it):
    """layout@1 lines of an item the rule check read: the dimension line from drawcheck's own test,
    extension lines with their part end first, leaders with their feature end last."""
    lines = [(tuple(p), tuple(q)) for p, q in it.get("lines") or [] if math.dist(p, q) > 1e-7]
    if not lines or not it.get("boxes"):
        return []
    def to_text(pt):           # distance from a point to the nearest text box
        return min(math.hypot(max(b[0] - pt[0], 0, pt[0] - b[2]), max(b[1] - pt[1], 0, pt[1] - b[3]))
                   for b in it["boxes"])

    out = []
    if it["kind"] == "note" or (it["kind"] == "dimension" and it.get("type") in _DIAM_TYPES):
        # a leader starts at the text and ends on the feature
        out = [("leader", (p, q) if to_text(p) <= to_text(q) else (q, p)) for p, q in lines]
    elif it["kind"] == "dimension" and it.get("type") == 2:
        flags = dc._dim_line_flags(dict(it, lines=lines))
        dims = [ln for ln, f in zip(lines, flags) if f]

        def to_dim(pt):        # distance from a point to the dimension line (as an infinite line)
            ds = []
            for u, w in dims:
                n = math.dist(u, w)
                if n > 1e-9:
                    ds.append(abs((pt[0] - u[0]) * (w[1] - u[1]) - (pt[1] - u[1]) * (w[0] - u[0])) / n)
            return min(ds) if ds else to_text(pt)
        for (p, q), f in zip(lines, flags):
            # an extension line starts on the part: its end further from the dimension line
            out.append(("dim", (p, q)) if f else ("ext", (p, q) if to_dim(p) >= to_dim(q) else (q, p)))
    else:
        out = [("rigid", (p, q)) for p, q in lines]
    return [{"role": r, "points": [round(v * 1000, 4) for v in (*p, *q)]} for r, (p, q) in out]


def snapshot_from_sheet(items, size, views, geo, id_="sheet", description=""):
    """A layout@1 snapshot of a sheet from what the rule check read (all lengths in metres).
    views: [(name, outline, scale)]; geo: (segments, circles)."""
    def mm(v):
        return [round(x * 1000, 4) for x in v]
    segs, circles = geo
    out = []
    for it in items:
        if not it.get("boxes"):
            continue
        try:
            pos = list(it["ann"].GetPosition)[:2]
        except Exception:
            pos = []
        if len(pos) < 2:
            pos = [(it["boxes"][0][0] + it["boxes"][0][2]) / 2, (it["boxes"][0][1] + it["boxes"][0][3]) / 2]
        axis = None
        if it["kind"] == "dimension" and it.get("type") == 2:
            sp = dc._span(it)
            axis = ("x", "y")[sp[0]] if sp else None
        hs = [h for h in (it.get("heights") or []) if h > 0]
        raw = {"name": it["name"], "view": it.get("view") or "Sheet1", "kind": it["kind"], "type": int(it.get("type") or 0),
               "value_mm": round(it["value"] * 1000, 6) if it.get("value") is not None else None, "axis": axis,
               "text": " ".join(str(t) for t in it.get("texts") or []), "height_mm": round(hs[0] * 1000, 3) if hs else 3.5,
               "position_mm": mm(pos), "boxes_mm": [mm(b) for b in it["boxes"]], "lines_mm": _line_roles(it)}
        out.append(raw)
    doc = {"schema": SCHEMA, "id": id_, "synthetic": False, "description": description,
           "sheet": {"size_mm": mm(size)},
           "views": [{"name": n, "outline_mm": mm(o), "scale": float(s)} for n, o, s in views],
           "geometry": {"segments_mm": [mm((*p, *q)) for p, q in segs], "circles_mm": [mm(c) for c in circles]},
           "items": out}
    return validate_snapshot(doc)


class LayoutPlanOperations:
    """Mixin: plan the annotation layout of the active sheet offline, and send only the winning plan.
    Uses _active_drawing, _dc_issues, _dc_move, _views and _result from the other mixins."""

    def plan_annotation_layout(self, apply: bool = False, passes: int = 2, snapshot_path: str = None,
                               first_row_mm: float = None, row_gap_mm: float = None) -> Dict:
        self._vi_cache = {}
        self._circ_cache = {}
        try:
            return self._plan_annotation_layout(apply, passes, snapshot_path,
                                                {"first_row_mm": first_row_mm, "row_gap_mm": row_gap_mm})
        finally:
            self._vi_cache = None

    def _plan_annotation_layout(self, apply, passes, snapshot_path, style) -> Dict:
        from ..constants import SwErrors
        from ..com_helpers import com_val as _v
        try:
            if snapshot_path is not None and not str(snapshot_path).lower().endswith(".json"):
                return self._result(False, "snapshot_path must be a .json file", int(SwErrors.swInvalidInput))
            try:
                plan_style(style)
            except LayoutError as e:
                return self._result(False, str(e), int(SwErrors.swInvalidInput))
            drw, err = self._active_drawing()
            if err:
                return err
            score, issues, items, size, tb_box, views, geo = self._dc_issues(drw)
            vobjs = {v.Name: v for v in self._views(drw)}
            vlist = []
            for name, outline in views:
                try:
                    sc = float(_v(vobjs[name], "ScaleDecimal") or 1) if name in vobjs else 1.0
                except Exception:
                    sc = 1.0
                vlist.append((name, outline, sc))
            try:
                sheet = str(_v(drw.GetCurrentSheet, "GetName") or "sheet")
            except Exception:
                sheet = "sheet"
            snap = snapshot_from_sheet(items, size, vlist, geo, id_=sheet,
                                       description="read from the active sheet by plan_annotation_layout")
            plan = plan_layout(snap, style, passes)
            if snapshot_path:
                with open(snapshot_path, "w", encoding="utf-8", newline="\n") as f:
                    json.dump(snap, f, indent=1, ensure_ascii=False)
                    f.write("\n")
            data = {"plan": plan, "applied": False, "snapshot_path": snapshot_path}
            b, a = plan["before"]["penalty"], plan["after"]["penalty"]
            msg = (f"Plan: rule-check penalty {b:g} -> {a:g} on the snapshot, {len(plan['moves'])} move(s)"
                   + ("; some annotations fit nowhere on this sheet (see new_sheet)" if plan["new_sheet"] else ""))
            if not apply or not plan["moves"]:
                return self._result(True, msg + ("" if apply else " (not applied; apply=true sends it)"), data=data)
            by = {it["name"]: it for it in items}
            original = {}
            try:
                for mv in plan["moves"]:
                    it = by[mv["name"]]
                    p = tuple(it["ann"].GetPosition)
                    original[mv["name"]] = p
                    self._dc_move(it, (mv["to_mm"][0] / 1000.0, mv["to_mm"][1] / 1000.0, p[2] if len(p) > 2 else 0.0))
            except Exception as e:
                for n, p in original.items():
                    try:
                        self._dc_move(by[n], p)
                    except Exception:
                        pass
                return self._result(False, f"Could not apply the plan ({e}); the moves made were undone",
                                    int(SwErrors.swUnknownError), data=data)
            score2, issues2 = self._dc_issues(drw)[:2]
            real = {"before": {"score": score, "penalty": rule_penalty(issues), "accept_penalty": pen(issues)},
                    "after": {"score": score2, "penalty": rule_penalty(issues2), "accept_penalty": pen(issues2)}}
            data["measured"] = real
            if pen(issues2) > pen(issues) + 1e-9:
                for n, p in original.items():
                    self._dc_move(by[n], p)
                data["undone"] = True
                return self._result(True, f"Measured in SolidWorks the plan made the drawing worse "
                                    f"({real['before']['penalty']:g} -> {real['after']['penalty']:g}); "
                                    "every move was undone", data=data)
            data["applied"] = True
            try:
                drw.GraphicsRedraw2()
            except Exception:
                pass
            return self._result(True, f"Applied {len(plan['moves'])} move(s): rule-check penalty "
                                f"{real['before']['penalty']:g} -> {real['after']['penalty']:g}", data=data)
        except Exception as e:
            import traceback
            return self._result(False, f"plan_annotation_layout error: {e}\n{traceback.format_exc()}"[:2000],
                                int(SwErrors.swUnknownError))
