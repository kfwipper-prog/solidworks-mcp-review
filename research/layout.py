"""
Layout research: move annotations one at a time, or choose positions for a whole cluster together?
------------------------------------------------------------------------------------------------

An offline comparison on saved drawing snapshots (schema ``solidworks-mcp/layout@1``). Nothing here
talks to SolidWorks and nothing here replaces the live ``fix_drawing`` loop; it only measures how
different search strategies would do on the same drawing, scored by the live rule check.

Strategies
  live        the real ``DrawingCheckOperations.fix_drawing`` code, run against the snapshot
              through stand-in COM objects. Each flagged annotation is moved on its own, scored by
              its own problems only, and the move is kept if the whole drawing did not get worse.
  single      one annotation at a time, scored on every problem the move changes (also the lines
              of this annotation that cross other text, and dimension lines it crosses). Same
              candidates as live. Separates "better cost" from "joint search".
  cluster     annotations that share a problem (overlap, a line through text, crossing dimension
              lines) form a cluster; positions for the whole cluster are chosen together from each
              member's best few candidates (exhaustive when small, beam search otherwise).
  cluster+    cluster, and clean annotations near the cluster may move too to make room.

Every strategy keeps a move only if the whole drawing's penalty (the live loop's ``pen``: issue
weights, text over the part counted double) did not get worse, and keeps the best layout seen.

How text moves in a snapshot (an approximation of SolidWorks, the same for every strategy):
  * text boxes move with the annotation;
  * a dimension line ("dim") moves across its measured direction only (axis x: up / down);
  * an extension line ("ext") keeps its first point on the part; its second point follows the
    dimension line;
  * a leader ("leader") keeps its second point on the feature; its first point follows the text;
  * any other line moves with the text.

Snapshot format (lengths in mm, sheet origin bottom-left)::

    {"schema": "solidworks-mcp/layout@1", "id": "...", "synthetic": true, "description": "...",
     "sheet": {"size_mm": [297, 210]},
     "views": [{"name": "Drawing View1", "outline_mm": [x0, y0, x1, y1], "scale": 1}],
     "geometry": {"segments_mm": [[x1, y1, x2, y2], ...], "circles_mm": [[cx, cy, r], ...]},
     "items": [{"name": "D1@Drawing View1", "view": "Drawing View1",
                "kind": "dimension" | "note" | "title_block", "type": 2, "value_mm": 100,
                "axis": "x" | "y" | null, "text": "100", "height_mm": 3.5,
                "position_mm": [x, y], "boxes_mm": [[x0, y0, x1, y1]],
                "lines_mm": [{"role": "dim" | "ext" | "leader" | "rigid", "points": [x1, y1, x2, y2]}]}]}

``python -m research.layout [SNAPSHOT.json ...] [--random N] [-o report.md]`` runs every strategy
and writes a markdown table. With no files it runs the committed synthetic snapshots in
research/layouts/ plus N seeded random drawings.
"""

import argparse
import glob
import itertools
import json
import math
import os
import sys
import time
from unittest import mock


def _stub_windows_modules():
    """The drawing check lives in the solidworks_mcp package, whose __init__ imports pywin32. Off
    Windows, put inert stand-ins in sys.modules first (as tests/offline/conftest.py does) so the
    pure-Python check can be imported. Nothing here calls them."""
    for name in ("pythoncom", "pywintypes", "win32api", "win32con", "win32gui", "winreg",
                 "win32com", "win32com.client"):
        try:
            __import__(name)
        except ImportError:
            sys.modules[name] = mock.MagicMock(name=name)
    if isinstance(sys.modules.get("win32com"), mock.MagicMock):
        sys.modules["win32com"].client = sys.modules["win32com.client"]


_stub_windows_modules()
from solidworks_mcp.automation import drawcheck as dc  # noqa: E402
from solidworks_mcp.automation.drawcheck import _PENALTY, DrawingCheckOperations, _Hs  # noqa: E402

SCHEMA = "solidworks-mcp/layout@1"
LAYOUT_DIR = os.path.join(os.path.dirname(__file__), "layouts")
STRATEGIES = ("live", "single", "cluster", "cluster+")

# the live loop's movable kinds and its acceptance penalty
MOVABLE = {"text_overlap", "text_crosses_line", "off_sheet", "over_title_block", "text_over_part",
           "line_over_part", "far_from_view", "too_close"}
LAYOUT_KINDS = MOVABLE | {"lines_cross"}
_PAIR_KINDS = {"text_overlap", "text_crosses_line"}
_ROLES = {"dim", "ext", "leader", "rigid"}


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
    return doc


def load_snapshot(src):
    """A snapshot from a path or a dict, validated."""
    if isinstance(src, str):
        with open(src, encoding="utf-8") as f:
            src = json.load(f)
    return validate_snapshot(src)


def committed_snapshots():
    return [load_snapshot(p) for p in sorted(glob.glob(os.path.join(LAYOUT_DIR, "*.json")))]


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


def _at(it, xy):
    """A copy of item `it` with its text at xy (metres), for scoring only."""
    b, ln = geometry_at(it, *xy)
    return dict(it, boxes=b, lines=ln)


# ----------------------------------------------------------------------------- the strategies
def _metrics(sd, start, t0, history, moved):
    score, issues, _ = sd.check()
    sd.counter["checks"] -= 1           # the measuring check is not part of the strategy's work
    end = sd.positions()
    dist = sum(math.dist(start[n], end[n]) for n in start) * 1000
    return {"start_penalty": history[0], "end_penalty": layout_pen(issues), "score": score,
            "layout_issues_left": sum(1 for i in issues if i["kind"] in LAYOUT_KINDS),
            "items_moved": sum(1 for n in start if math.dist(start[n], end[n]) > 1e-6),
            "movement_mm": round(dist, 1), "set_position_calls": sd.counter["set_position"],
            "positions_measured": sd.counter["set_position"] if sd.counter["candidates"] == 0
            else sd.counter["candidates"] + sd.counter["set_position"],
            "problem_evals": sd.counter["problems"], "rule_checks": sd.counter["checks"],
            "seconds": round(time.perf_counter() - t0, 3), "penalties": history, "moves": moved}


def run_live(snap, passes=3):
    """The real fix loop on the snapshot."""
    sd = SnapshotDrawing(snap)
    start = sd.positions()
    _, issues, _ = sd.check()
    sd.counter.update(set_position=0, problems=0, checks=0, candidates=0)
    first = layout_pen(issues)
    t0 = time.perf_counter()
    r = sd.fix_drawing(passes=passes, budget_s=None)
    if not r["success"]:
        raise RuntimeError(r["message"])
    m = _metrics(sd, start, t0, [first], len(r["data"]["moved"]))
    m["penalties"] = [first, m["end_penalty"]]
    return m


def _clusters(issues, names, join_lines_cross=True):
    """Union of the items that share a movable (or crossing-lines) problem."""
    parent = {n: n for n in names}

    def find(n):
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n
    flagged = set()
    for i in issues:
        if i["kind"] not in MOVABLE and not (join_lines_cross and i["kind"] == "lines_cross"):
            continue
        its = [n for n in i["items"] if n in parent]
        flagged.update(its)
        for a, b in zip(its, its[1:]):
            parent[find(a)] = find(b)
    groups = {}
    for n in sorted(flagged):
        groups.setdefault(find(n), []).append(n)
    return list(groups.values())


def _box_gap(a, b):
    return math.hypot(max(a[0] - b[2], 0, b[0] - a[2]), max(a[1] - b[3], 0, b[1] - a[3]))


def _search(scorer, members, others, k, max_joint, beam):
    """Best joint positions for `members` with `others` fixed: (positions, cost). Each member keeps
    its k best candidates scored alone (staying put always among them); the joint choice is
    exhaustive when the combinations number max_joint or fewer, a beam search of width `beam`
    otherwise."""
    cands = []
    for it in members:
        p0 = tuple(it["ann"].pos[:2])
        offs = [(0.0, 0.0)] + candidate_offsets(p0, scorer.outlines.get(it["view"]))
        scored = []
        seen = set()
        for dx, dy in offs:
            xy = (p0[0] + dx, p0[1] + dy)
            key = (round(xy[0], 7), round(xy[1], 7))
            if key in seen:
                continue
            seen.add(key)
            scorer.sd.counter["candidates"] += 1
            a = _at(it, xy)
            c = scorer.own(a) + sum(scorer.pair(a, o) for o in others)
            scored.append((c + math.dist(p0, xy), xy, a, c))
        scored.sort(key=lambda s: s[0])
        keep = scored[:k]
        if not any(s[1] == p0 for s in keep):          # staying put is always an option
            keep[-1] = next(s for s in scored if s[1] == p0)
        cands.append((p0, keep))
    pair_cache = {}

    def pair(i, ci, j, cj):
        key = (i, ci, j, cj)
        if key not in pair_cache:
            pair_cache[key] = scorer.pair(cands[i][1][ci][2], cands[j][1][cj][2])
        return pair_cache[key]

    n = len(members)
    unary = [[s[0] for s in keep] for _, keep in cands]
    sizes = [len(keep) for _, keep in cands]
    best = None
    if math.prod(sizes) <= max_joint:
        for combo in itertools.product(*[range(s) for s in sizes]):
            c = sum(unary[i][combo[i]] for i in range(n)) + \
                sum(pair(i, combo[i], j, combo[j]) for i in range(n) for j in range(i + 1, n))
            if best is None or c < best[0] - 1e-12:
                best = (c, combo)
    else:
        states = [(0.0, ())]
        for i in range(n):
            nxt = []
            for c, combo in states:
                for ci in range(sizes[i]):
                    nxt.append((c + unary[i][ci] + sum(pair(j, combo[j], i, ci) for j in range(i)),
                                combo + (ci,)))
            nxt.sort(key=lambda s: s[0])
            states = nxt[:beam]
        best = states[0]
    combo = best[1]
    return [cands[i][1][combo[i]][1] for i in range(n)], best[0]


def run_search(snap, mode="cluster", passes=3, k=20, max_joint=20000, beam=200, reach_mm=8.0):
    """single / cluster / cluster+ (see the module doc)."""
    if mode not in ("single", "cluster", "cluster+"):
        raise ValueError(f"unknown mode {mode!r}")
    sd = SnapshotDrawing(snap)
    start = sd.positions()
    _, issues, tb_box = sd.check()
    sd.counter.update(set_position=0, problems=0, checks=0, candidates=0)
    t0 = time.perf_counter()
    scorer = _Scorer(sd, tb_box)
    by_name = {it["name"]: it for it in sd.anns()}
    cur = pen(issues)
    history = [layout_pen(issues)]
    best = (cur, sd.positions())
    moved = 0
    for _ in range(max(0, int(passes))):
        if mode == "single":
            groups = [[n] for g in _clusters(issues, by_name, join_lines_cross=False) for n in g]
        else:
            groups = _clusters(issues, by_name)
        if not groups:
            break
        weight = {n: sum(1 for i in issues if n in i["items"]) for n in by_name}
        groups.sort(key=lambda g: (-sum(weight[n] for n in g), g))
        changed = 0
        for g in groups:
            members = [by_name[n] for n in g]
            if mode == "cluster+":
                extra = [o for o in sd.anns() if o["name"] not in g and o["boxes"] and
                         any(_box_gap(o["boxes"][0], m["boxes"][0]) < reach_mm / 1000 for m in members if m["boxes"])]
                members += extra
            members = [m for m in members if m["boxes"]]
            if not members:
                continue
            others = [o for o in sd.anns() if o not in members]
            new, _ = _search(scorer, members, others, k, max_joint, beam)
            before = [tuple(m["ann"].pos[:2]) for m in members]
            if all(math.dist(a, b) < 1e-9 for a, b in zip(new, before)):
                continue
            for m, xy in zip(members, new):
                if math.dist(xy, m["ann"].pos[:2]) > 1e-9:
                    sd.place(m, xy)
            _, iss2, _ = sd.check()
            if pen(iss2) > cur:              # the live loop's rule: never accept a worse drawing
                for m, xy in zip(members, before):
                    if math.dist(xy, m["ann"].pos[:2]) > 1e-9:
                        sd.place(m, xy)
                continue
            cur, issues = pen(iss2), iss2
            changed += 1
            moved += sum(1 for a, b in zip(new, before) if math.dist(a, b) > 1e-9)
        _, issues, _ = sd.check()
        cur = pen(issues)
        history.append(layout_pen(issues))
        if cur < best[0]:
            best = (cur, sd.positions())
        if not changed:
            break
    if cur > best[0]:
        for n, xy in best[1].items():
            if math.dist(xy, by_name[n]["ann"].pos[:2]) > 1e-9:
                sd.place(by_name[n], xy)
    return _metrics(sd, start, t0, history, moved)


def run_all(snap, passes=3):
    out = {"live": run_live(snap, passes)}
    for mode in ("single", "cluster", "cluster+"):
        out[mode] = run_search(snap, mode, passes)
    return out


# ---------------------------------------------------------------------------------------- report
def render(results):
    """Markdown report. results: [(snapshot, {strategy: metrics})]."""
    synthetic = sum(1 for s, _ in results if s.get("synthetic"))
    lines = ["# Layout research: one at a time vs whole clusters", ""]
    if synthetic:
        lines += [f"**{synthetic} of {len(results)} drawings are SYNTHETIC** (made up for this study, not read "
                  "from a real SolidWorks drawing). Text movement follows the snapshot model in "
                  "research/layout.py, not SolidWorks itself.", ""]
    lines += ["Penalty: the live fix loop's acceptance penalty over the issues text placement can change "
              "(issue weights, text over the part counted double). Lower is better.", "",
              "| Drawing | Start | " + " | ".join(STRATEGIES) + " |",
              "|---|---:|" + "---:|" * len(STRATEGIES)]
    for s, r in results:
        lines.append(f"| {s['id']} | {r['live']['start_penalty']:g} | " +
                     " | ".join(f"{r[k]['end_penalty']:g}" for k in STRATEGIES) + " |")
    lines += ["", "## Totals", "",
              "| Strategy | Penalty left | Issues left | Better than live | Worse than live | Items moved | "
              "Movement mm | Positions set | Positions measured | Item checks | Rule checks | Seconds |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for k in STRATEGIES:
        rows = [r[k] for _, r in results]
        better = sum(1 for _, r in results if r[k]["end_penalty"] < r["live"]["end_penalty"] - 1e-9)
        worse = sum(1 for _, r in results if r[k]["end_penalty"] > r["live"]["end_penalty"] + 1e-9)
        lines.append(f"| {k} | {sum(x['end_penalty'] for x in rows):g} | "
                     f"{sum(x['layout_issues_left'] for x in rows)} | {better if k != 'live' else '-'} | "
                     f"{worse if k != 'live' else '-'} | {sum(x['items_moved'] for x in rows)} | "
                     f"{sum(x['movement_mm'] for x in rows):.0f} | {sum(x['set_position_calls'] for x in rows)} | "
                     f"{sum(x['positions_measured'] for x in rows)} | {sum(x['problem_evals'] for x in rows)} | "
                     f"{sum(x['rule_checks'] for x in rows)} | {sum(x['seconds'] for x in rows):.2f} |")
    lines += ["", "Positions set: text moves made through SolidWorks (live: every trial position; the others: "
              "only the moves they keep or undo). Positions measured: what a live run would have to measure "
              "unless it trusts the snapshot model's prediction of where the boxes and lines go. Item checks: "
              "pure-Python rule checks of one annotation. Rule checks: whole-drawing checks.", ""]
    return "\n".join(lines)


def main(argv=None):
    from .layout_fixtures import random_snapshot
    ap = argparse.ArgumentParser(prog="python -m research.layout")
    ap.add_argument("snapshots", nargs="*", help="layout@1 JSON files (default: research/layouts/*.json)")
    ap.add_argument("--random", type=int, default=20, help="also run N seeded random drawings (default 20)")
    ap.add_argument("--passes", type=int, default=3)
    ap.add_argument("-o", "--output")
    a = ap.parse_args(argv)
    try:
        snaps = [load_snapshot(p) for p in a.snapshots] if a.snapshots else committed_snapshots()
    except (OSError, ValueError) as e:
        print(f"cannot read snapshot: {e}", file=sys.stderr)
        return 1
    snaps += [random_snapshot(seed) for seed in range(1, a.random + 1)]
    md = render([(s, run_all(s, a.passes)) for s in snaps])
    if a.output:
        with open(a.output, "w", encoding="utf-8") as f:
            f.write(md + "\n")
    else:
        print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
