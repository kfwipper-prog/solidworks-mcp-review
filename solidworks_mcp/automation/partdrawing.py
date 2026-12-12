"""
Detailed part drawings (v2)
---------------------------
Machinist-style drawings of single parts:

* feature recognition from the B-rep: real holes (full cylinders, coaxial stacks for
  counterbores) vs. fillets / slot ends / outer rounds (partial cylinders), pockets
  (floors walled in on all sides), chamfers (Chamfer features and cones), turned parts.
* Hole Wizard holes get SolidWorks' own hole callouts (thread class, cbore/csk symbols,
  counts); other holes get a written callout.
* locations by ordinate dimensions from the lower-left datum (one compact row above and
  one column left of the main view; side views get depth ordinates).
* turned parts: profile view with each diameter and ordinate lengths from one end, end
  view with callouts when the ends carry holes.
* radius callouts grouped by size ("4X R.236"), pocket depths, chamfers.
* automatic scale/layout: views left, callout column right (rows next to their targets), notes lower left.

Sheet coordinates are metres from the lower-left corner (SolidWorks API).
"""

import math
import os
import logging
import textwrap
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors
from .fastcom import fast_call
from .drawing import _nothing, _val, _byref_int

logger = logging.getLogger(__name__)

TWO_PI = 2 * math.pi
_ORD_REACH = bool(os.environ.get("SWMCP_ORD_REACH"))   # experiment: reserve ordinate text room
_SCALES = [10, 5, 4, 3, 2, 1.5, 1, 0.75, 0.5, 1 / 3, 0.25, 0.2, 0.125, 0.1, 0.0625, 0.05, 0.04, 0.025, 0.02, 0.01]


_DATUM_SIDES = {"+x", "-x", "+y", "-y", "+z", "-z"}


def _parse_datums(val):
    """The drawing tool's datum choice -> (overrides for dimplan.plan_dimensions or None, error or None).

    Accepts a dict {"A": "-z", "B": "+x", "C": "-y"} (a side of the part's bounding box in model
    axes), {"B": {"axis": "x", "level_mm": 12}} (a face at a model level), the same as a JSON
    string, or "A=-z, B=+x". Empty -> (None, None): the planner picks the datums itself."""
    import json
    import re as _re
    if val is None or val == "" or val == {}:
        return None, None
    if isinstance(val, str):
        t = val.strip()
        if t.startswith("{"):
            try:
                val = json.loads(t)
            except ValueError as ex:
                return None, f"datums is not valid JSON ({ex})"
        else:
            val = {}
            for part in filter(None, (x.strip() for x in _re.split(r"[,;]", t))):
                m = _re.fullmatch(r"([ABCabc])\s*[=:]\s*(\S+)", part)
                if not m:
                    return None, f"datums: can't read {part!r}; use e.g. 'A=-z, B=+x' or {{\"B\": \"+x\"}}"
                val[m.group(1).upper()] = m.group(2)
    if not isinstance(val, dict):
        return None, "datums must be an object like {\"A\": \"-z\", \"B\": \"+x\"}"
    out = {}
    for k, v in val.items():
        key = str(k).strip().upper()
        if key not in ("A", "B", "C"):
            return None, f"datums: unknown datum {k!r} (use A, B or C)"
        if isinstance(v, str):
            side = v.strip().lower()
            if side not in _DATUM_SIDES:
                return None, f"datums: {key}={v!r}; use one of +x, -x, +y, -y, +z, -z"
            out[key] = side
        elif isinstance(v, dict):
            ax = str(v.get("axis", "")).lower()
            lv = v.get("level_mm")
            if ax not in ("x", "y", "z") or not isinstance(lv, (int, float)) or isinstance(lv, bool):
                return None, f"datums: {key} needs {{\"axis\": \"x|y|z\", \"level_mm\": number}}"
            d = {"axis": ax, "level_mm": float(lv)}
            if "sign" in v:
                if v["sign"] not in (1, -1):
                    return None, f"datums: {key} sign must be 1 or -1"
                d["sign"] = int(v["sign"])
            out[key] = d
        else:
            return None, f"datums: {key} must be a side like '-x' or a level"
    axes = [(o if isinstance(o, str) else o["axis"])[-1] for o in out.values()]
    if len(set(axes)) != len(axes):
        return None, "datums: A, B and C must lie on different axes"
    return out, None


def _plan_summary(dim_plan):
    """What the planner decided about datums, and the questions it could not settle on its own
    (e.g. two equally good mounting faces), for the drawing tool's result."""
    if not dim_plan:
        return {"datums": {}, "datum_questions": []}
    dat = {}
    for k, d in (dim_plan.get("datums") or {}).items():
        if isinstance(d, dict):
            dat[k] = {x: d[x] for x in ("side", "axis", "level_mm", "center_mm", "source", "kind") if x in d}
    qs = [{"id": q.get("id"), "question": q.get("question"), "options": list(q.get("options") or []),
           "chosen": q.get("chosen")} for q in dim_plan.get("questions") or []]
    return {"datums": dat, "datum_questions": qs}


def _norm(v):
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / n for c in v)


def _dot(a, b):
    return sum(a[i] * b[i] for i in range(3))


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _par(a, b, tol=1e-6):
    return abs(abs(_dot(a, b)) - 1) < tol


def _foot(o, axis):
    t = _dot(o, axis)
    return tuple(o[i] - t * axis[i] for i in range(3))


def _P(x, y):
    return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [x, y])


class PartDrawingOperations:
    """Mixin: automatic detailed drawings of parts (overrides create_detailed_drawing)."""

    # ==================================================================
    # Model analysis
    # ==================================================================

    def _pd_faces(self, model):
        out = []
        for body in (model.GetBodies2(0, True) or []):
            out += list(_val(body, "GetFaces") or [])
        return out

    def _pd_feat(self, face):
        try:
            ft = face.GetFeature
            return (ft.Name, ft.GetTypeName2) if ft is not None else (None, None)
        except Exception:
            return (None, None)

    def _pd_cylinders(self, faces) -> List[Dict]:
        """Cylindrical surfaces merged per (axis line, radius, side); coverage in radians."""
        groups = []
        for f in faces:
            s = f.GetSurface
            if not _val(s, "IsCylinder"):
                continue
            p = s.CylinderParams
            axis, r = _norm(p[3:6]), p[6]
            box = _val(f, "GetBox")
            proj = [_dot((x, y, z), axis) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])]
            # the face box is axis-aligned, so use the edge vertices / circle centres for the axial extent
            lo, hi = None, None
            for e in (_val(f, "GetEdges") or []):
                try:
                    c = e.GetCurve
                    pts = []
                    if _val(c, "IsCircle"):
                        pts = [tuple(c.CircleParams[0:3])]
                    else:
                        sv, ev = e.GetStartVertex, e.GetEndVertex
                        pts = [tuple(v.GetPoint) for v in (sv, ev) if v is not None]
                    for q in pts:
                        t = _dot(q, axis)
                        lo = t if lo is None else min(lo, t)
                        hi = t if hi is None else max(hi, t)
                except Exception:
                    continue
            if lo is None or hi - lo < 1e-7:
                lo, hi = min(proj), max(proj)
            length = hi - lo
            cov = f.GetArea / (r * length) if length > 1e-9 else 0.0
            concave = bool(f.FaceInSurfaceSense)
            foot = _foot(tuple(p[0:3]), axis)
            for g in groups:
                if (g["concave"] == concave and abs(g["r"] - r) < 1e-9 and _par(g["axis"], axis)
                        and math.dist(g["foot"], foot) < 1e-6 and lo < g["hi"] + 1e-6 and hi > g["lo"] - 1e-6):
                    g["cov"] += cov * (length / max(g["hi"] - g["lo"], length))
                    g["faces"].append(f)
                    g["lo"], g["hi"] = min(g["lo"], lo), max(g["hi"], hi)
                    break
            else:
                groups.append({"r": r, "axis": axis, "foot": foot, "lo": lo, "hi": hi, "cov": cov,
                               "concave": concave, "faces": [f], "feat": self._pd_feat(f)})
        for g in groups:
            # a face bounded only by closed edges goes all the way round (e.g. a cross hole whose
            # end follows another curved face), otherwise use the angular coverage
            closed = len(g["faces"]) == 1 and all(e.GetStartVertex is None for e in (_val(g["faces"][0], "GetEdges") or []))
            g["full"] = g["cov"] >= TWO_PI * 0.97 or (closed and g["cov"] > TWO_PI * 0.75)
        return groups

    def _pd_blind(self, g):
        """A hole cylinder is blind if an end is closed by a cone (drill point) or a disc."""
        for f in g["faces"]:
            for e in (_val(f, "GetEdges") or []):
                try:
                    for af in (_val(e, "GetTwoAdjacentFaces2") or []):
                        if af is None or any(af.IsSame(x) for x in g["faces"]):
                            continue
                        s = af.GetSurface
                        if _val(s, "IsCone"):
                            return True
                        if _val(s, "IsPlane") and abs(af.GetArea - math.pi * g["r"] ** 2) < 0.02 * math.pi * g["r"] ** 2:
                            return True
                except Exception:
                    continue
        return False

    def _pd_holes(self, cyls) -> List[Dict]:
        """Coaxial stacks of full concave cylinders -> holes (main dia, thru, cbore, owner feature)."""
        stacks = []
        for c in sorted([c for c in cyls if c["concave"] and c["full"]], key=lambda c: c["r"]):
            for s in stacks:
                if _par(s["axis"], c["axis"]) and math.dist(s["foot"], c["foot"]) < 1e-6:
                    s["cyls"].append(c)
                    break
            else:
                stacks.append({"axis": c["axis"], "foot": c["foot"], "cyls": [c]})
        holes = []
        for s in stacks:
            cs = s["cyls"]
            main = cs[0]
            cb = cs[-1] if len(cs) > 1 else None
            lo, hi = min(c["lo"] for c in cs), max(c["hi"] for c in cs)
            feat = next((c["feat"] for c in cs if c["feat"][1] == "HoleWzd"), main["feat"])
            holes.append({
                "dia": 2 * main["r"], "thru": not self._pd_blind(main), "depth": hi - lo,
                "cbore_dia": 2 * cb["r"] if cb else None, "cbore_depth": (cb["hi"] - cb["lo"]) if cb else None,
                "axis": s["axis"], "foot": s["foot"],
                "center": tuple(s["foot"][i] + hi * s["axis"][i] for i in range(3)),
                "end_lo": tuple(s["foot"][i] + lo * s["axis"][i] for i in range(3)),
                "face": main["faces"][0], "feat": feat, "hw": feat[1] == "HoleWzd", "r_max": cs[-1]["r"],
            })
        return holes

    def _pd_hole_groups(self, holes) -> List[Dict]:
        """Hole Wizard holes grouped by feature; others by size signature (+ bolt circles)."""
        hw, other = {}, []
        for h in holes:
            if h["hw"]:
                hw.setdefault((h["feat"][0], round(abs(h["axis"][0]), 4), round(abs(h["axis"][1]), 4),
                               round(abs(h["axis"][2]), 4)), []).append(h)
            else:
                other.append(h)
        out = [{"holes": ms, "count": len(ms), "dia": ms[0]["dia"], "axis": ms[0]["axis"], "hw": True,
                "feat": ms[0]["feat"][0], "bolt_circle": None, "thru": ms[0]["thru"], "depth": ms[0]["depth"],
                "cbore_dia": ms[0]["cbore_dia"], "cbore_depth": ms[0]["cbore_depth"]} for ms in hw.values()]
        for g in self._group_holes(other):
            g["hw"] = False
            if g.get("bolt_circle") and g["count"] == 4:
                ax = g["axis"]
                perp = [d for d in ((1, 0, 0), (0, 1, 0), (0, 0, 1)) if abs(_dot(d, ax)) < 1e-6]
                if len(perp) == 2:
                    grid = all(len({round(_dot(h["foot"], d), 6) for h in g["holes"]}) == 2 for d in perp)
                    if grid:
                        g["bolt_circle"] = None
            out.append(g)
        return out

    def _pd_hole_edge(self, view, h):
        """A visible circular edge of a hole in a view (for leaders/callouts)."""
        e, d = self._circle_edge_at(view, h)
        if e is not None and d < 1e-3:
            return e
        vd = self._view_dir(view)
        if not _par(h["axis"], vd, 1e-3):
            return None
        tgt = self._to_sheet(view)(h["foot"])
        best = None
        for it in self._visible_edges(view):
            try:
                c = it.GetCurve
                if not _val(c, "IsCircle"):
                    continue
                cp = c.CircleParams
                if math.dist(self._to_sheet(view)(tuple(cp[0:3])), tgt) < 1e-5:
                    if best is None or cp[6] < best[0]:
                        best = (cp[6], it)
            except Exception:
                continue
        if best:
            return best[1]
        # holes entering a curved face (cross holes) have no circular edge on that side:
        # any visible edge of the hole's own face will do for a leader
        for it in self._visible_edges(view):
            try:
                for af in (_val(it, "GetTwoAdjacentFaces2") or []):
                    if af is not None and af.IsSame(h["face"]):
                        return it
            except Exception:
                continue
        return None

    def _pd_turned(self, faces, cyls, holes):
        """Outer cylinder if the part is a turned part (faces of revolution about one axis)."""
        od = self._outer_cylinder_from(cyls)
        if not od:
            return None
        ax, ft = od["axis"], od["foot"]
        # the outer diameter must bound the part radially
        pts = []
        for f in faces:
            b = _val(f, "GetBox")
            pts += [(x, y, z) for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])]
        u = _norm(_cross(ax, (1, 0, 0) if abs(ax[0]) < 0.9 else (0, 1, 0)))
        w = _cross(ax, u)
        span_u = max(_dot(q, u) for q in pts) - min(_dot(q, u) for q in pts)
        span_w = max(_dot(q, w) for q in pts) - min(_dot(q, w) for q in pts)
        if max(span_u, span_w) > od["dia"] + 1e-5:
            return None
        hole_faces = set()
        for h in holes:
            if not _par(h["axis"], ax) or math.dist(h["foot"], ft) > 1e-6:
                hole_faces.add(id(h["face"]))
        ok = bad = 0
        for f in faces:
            s = f.GetSurface
            try:
                if _val(s, "IsPlane"):
                    n = s.PlaneParams[0:3]
                    good = _par(_norm(n), ax, 1e-5)
                elif _val(s, "IsCylinder"):
                    p = s.CylinderParams
                    good = _par(_norm(p[3:6]), ax) and math.dist(_foot(tuple(p[0:3]), ax), ft) < 1e-6
                elif _val(s, "IsCone"):
                    p = s.ConeParams
                    good = _par(_norm(p[3:6]), ax) and math.dist(_foot(tuple(p[0:3]), ax), ft) < 1e-6
                elif _val(s, "IsTorus"):
                    p = s.TorusParams
                    good = _par(_norm(p[3:6]), ax) and math.dist(_foot(tuple(p[0:3]), ax), ft) < 1e-6
                else:
                    good = False
            except Exception:
                good = False
            if good:
                ok += f.GetArea
            else:
                bad += f.GetArea
        # side holes, flats etc. are allowed as long as most of the surface is turned
        # flats, keyways and cross holes are allowed as long as most of the surface is turned
        return od if ok >= 0.6 * (ok + bad) else None

    def _outer_cylinder_from(self, cyls):
        conv = [c for c in cyls if not c["concave"] and c["cov"] >= 0.6 * TWO_PI]   # flats allowed
        if not conv:
            return None
        best = max(conv, key=lambda c: c["r"])
        return {"r": best["r"], "dia": 2 * best["r"], "axis": best["axis"], "foot": best["foot"],
                "origin": best["foot"], "lo": best["lo"], "hi": best["hi"]}

    def _pd_pockets(self, faces, up, holes) -> List[Dict]:
        """Planar floors facing `up` that are walled in on every side (not hole/cbore floors)."""
        hole_ids = set()
        for h in holes:
            hole_ids.add(id(h["face"]))
        top = None
        for f in faces:
            s = f.GetSurface
            if _val(s, "IsPlane"):
                n = _norm(_val(f, "Normal"))
                if _dot(n, up) > 0.9999:
                    lvl = _dot(s.PlaneParams[3:6], up)
                    top = lvl if top is None else max(top, lvl)
        out = []
        for f in faces:
            s = f.GetSurface
            if not _val(s, "IsPlane"):
                continue
            n = _norm(_val(f, "Normal"))
            if _dot(n, up) < 0.9999:
                continue
            lvl = _dot(s.PlaneParams[3:6], up)
            if top is None or lvl > top - 1e-6:
                continue
            loops = list(_val(f, "GetLoops") or [])
            outer = next((lp for lp in loops if _val(lp, "IsOuter")), None)
            if outer is None:
                continue
            walls_top, walled, edges = [], True, list(_val(outer, "GetEdges") or [])
            for e in edges:
                other = None
                for af in (_val(e, "GetTwoAdjacentFaces2") or []):
                    if af is not None and not af.IsSame(f):
                        other = af
                if other is None:
                    walled = False
                    break
                os_ = other.GetSurface
                if _val(os_, "IsCylinder") and other.FaceInSurfaceSense:
                    p = os_.CylinderParams
                    # a full hole/counterbore wall -> this is a cbore floor, not a pocket
                    if any(math.dist(_foot(tuple(p[0:3]), _norm(p[3:6])), h["foot"]) < 1e-6
                           and _par(_norm(p[3:6]), h["axis"]) for h in holes):
                        walled = False
                        break
                b = _val(other, "GetBox")
                hi = max(_dot((x, y, z), up) for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5]))
                if hi < lvl + 1e-6:
                    walled = False
                    break
                walls_top.append(hi)
            if walled and walls_top:
                out.append({"face": f, "level": lvl, "depth": min(walls_top) - lvl, "edges": edges})
        return out

    def _pd_chamfers(self, faces, turned) -> List[Dict]:
        """Chamfer features (distance x angle) and, on turned parts, short cones."""
        out, seen = [], set()
        for f in faces:
            name, typ = self._pd_feat(f)
            if typ == "Chamfer" and name not in seen:
                seen.add(name)
                try:
                    ft = f.GetFeature
                    vals = []
                    dd = ft.GetFirstDisplayDimension
                    while dd is not None:
                        d = dd.GetDimension2(0)
                        vals.append((d.GetType if hasattr(d, "GetType") else 0, d.SystemValue))
                        dd = ft.GetNextDisplayDimension(dd)
                    n_faces = sum(1 for g in faces if self._pd_feat(g)[0] == name)
                    dist = next((v for _, v in vals if v < 1), None)
                    ang = next((v for _, v in vals if 0.05 < v < 1.6 and abs(v - dist) > 1e-9), math.pi / 4) \
                        if dist is not None else None
                    if dist:
                        out.append({"faces": [g for g in faces if self._pd_feat(g)[0] == name],
                                    "count": n_faces, "dist": dist, "angle": math.degrees(ang)})
                except Exception:
                    continue
            elif turned and _val(f.GetSurface, "IsCone") and typ != "HoleWzd":
                p = f.GetSurface.ConeParams
                half = p[7] if len(p) > 7 else None
                box = _val(f, "GetBox")
                ax = turned["axis"]
                proj = [_dot((x, y, z), ax) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])]
                L = max(proj) - min(proj)
                if half is None or L > 0.25 * turned["dia"]:
                    continue
                out.append({"faces": [f], "count": 1, "dist": L, "angle": math.degrees(half)})
        # merge identical cone chamfers
        merged = []
        for c in out:
            for m in merged:
                if abs(m["dist"] - c["dist"]) < 1e-7 and abs(m["angle"] - c["angle"]) < 1e-3:
                    m["count"] += c["count"]
                    m["faces"] += c["faces"]
                    break
            else:
                merged.append(c)
        return merged

    # ==================================================================
    # View geometry
    # ==================================================================

    def _pd_view_items(self, view):
        """Classify a view's visible edges: levels (for ordinates), arcs, circles. While the fix loop
        runs (it only moves annotations) the result is cached per view, since the edges don't change."""
        cache = getattr(self, "_vi_cache", None)
        if cache is not None:
            try:
                key = (view.Name, tuple(round(x, 6) for x in view.GetOutline))
            except Exception:
                key = None
            if key is not None:
                if key not in cache:
                    cache[key] = self._pd_view_items_raw(view)
                return cache[key]
        return self._pd_view_items_raw(view)

    def _pd_view_items_raw(self, view):
        f = self._to_sheet(view)
        g = self._to_view_sketch(view)
        vd = self._view_dir(view)
        items = []
        for e in self._visible_edges(view):
            try:
                c = e.GetCurve
                if _val(c, "IsLine"):
                    sv, ev = e.GetStartVertex, e.GetEndVertex
                    if sv is None or ev is None:
                        continue
                    a3, b3 = tuple(sv.GetPoint), tuple(ev.GetPoint)
                    items.append({"kind": "line", "e": e, "s": (f(a3), f(b3)), "m": (g(a3), g(b3)), "p3": (a3, b3)})
                elif _val(c, "IsCircle"):
                    cp = c.CircleParams
                    ctr, n, r = tuple(cp[0:3]), _norm(cp[3:6]), cp[6]
                    nd = abs(_dot(n, vd))
                    if nd > 0.999:
                        full = e.GetStartVertex is None
                        sweep = TWO_PI
                        if not full:
                            pp = e.GetCurveParams2
                            sweep = abs(pp[7] - pp[6])
                        concave = None
                        for af in (_val(e, "GetTwoAdjacentFaces2") or []):
                            if af is None:
                                continue
                            s = af.GetSurface
                            if _val(s, "IsCylinder") and abs(s.CylinderParams[6] - r) < 1e-9:
                                concave = bool(af.FaceInSurfaceSense)
                        ends = []
                        if not full:
                            ends = [g(tuple(v.GetPoint)) for v in (e.GetStartVertex, e.GetEndVertex) if v is not None]
                        items.append({"kind": "circle" if full else "arc", "e": e, "r": r, "sweep": sweep,
                                      "concave": concave, "c3": ctr, "cs": f(ctr), "cm": g(ctr), "ends": ends,
                                      "slot": (not full) and bool(concave) and abs(sweep - math.pi) < 0.05})
                    elif nd < 1e-3:
                        u = _norm(_cross(n, vd))
                        a3 = tuple(ctr[i] + r * u[i] for i in range(3))
                        b3 = tuple(ctr[i] - r * u[i] for i in range(3))
                        items.append({"kind": "edgecircle", "e": e, "r": r, "c3": ctr, "n": n,
                                      "full": e.GetStartVertex is None,
                                      "s": (f(a3), f(b3)), "m": (g(a3), g(b3)), "p3": (a3, b3)})
            except Exception:
                continue
        # straight sides of slots (tangent to a slot end) are located by the slot centres instead
        ends = [q for it in items if it["kind"] == "arc" and it.get("slot") for q in it["ends"]]
        for it in items:
            if it["kind"] == "line":
                am, bm = it["m"]
                it["slot_side"] = sum(1 for q in ends if math.dist(q, am) < 1e-6 or math.dist(q, bm) < 1e-6) >= 2
        return items

    def _pd_levels(self, items, k, include_centers=True, partial_circles=False):
        """Distinct levels along sheet axis k (0=x, 1=y): [(model_level, sheet_level, item, other_sheet)].
        partial_circles: also use arcs seen edge-on (turned parts: shoulders cut by a flat or keyway)."""
        lv = []
        for it in items:
            if (it["kind"] == "line" and not it.get("slot_side")) or \
                    (it["kind"] == "edgecircle" and (it["full"] or partial_circles)):
                (a, b), (am, bm) = it["s"], it["m"]
                if abs(am[k] - bm[k]) > 1e-7:
                    continue
                lv.append((am[k], a[k], it, max(a[1 - k], b[1 - k]), min(a[1 - k], b[1 - k])))
            elif include_centers and it["kind"] == "circle":
                lv.append((it["cm"][k], it["cs"][k], it, it["cs"][1 - k], it["cs"][1 - k]))
            elif include_centers and it["kind"] == "arc" and (it.get("slot") or it["sweep"] > math.pi + 0.1):
                lv.append((it["cm"][k], it["cs"][k], it, it["cs"][1 - k], it["cs"][1 - k]))
        out = []
        for m, s, it, hi, lo in sorted(lv, key=lambda t: t[0]):
            for o in out:
                if abs(o["m"] - m) < 1e-5:
                    o["cands"].append((it, hi, lo))
                    break
            else:
                out.append({"m": m, "s": s, "cands": [(it, hi, lo)]})
        return out

    def _pd_sketch_xy(self, view, model_pt):
        """View-sketch coordinates of a model point (via the sheet position)."""
        sx, sy = self._to_sheet(view)(model_pt)
        T = view.GetSketch.ModelToSketchTransform.ArrayData
        R, t, k = T[0:9], T[9:12], T[12]
        return (k * (sx * R[0] + sy * R[3]) + t[0], k * (sx * R[1] + sy * R[4]) + t[1])

    def _pd_select(self, drw, view, it, append):
        if it.get("sk") is not None:
            return bool(it["sk"].Select4(append, _nothing()))
        return bool(view.SelectEntity(it["e"], append))

    def _pd_dims_of(self, view):
        out, dd = [], view.GetFirstDisplayDimension5
        while dd is not None:
            out.append(dd)
            dd = dd.GetNext5
        return out

    def _pd_ordinate(self, drw, view, levels, k, place, unit, side):
        """Ordinate dimensions for `levels` along sheet axis k. place = text line (y for k=0, x for k=1).
        side: 'hi' picks the instance nearest the top/right, 'lo' nearest bottom/left."""
        if len(levels) < 2:
            return []
        before = {d.GetNameForSelection for d in self._pd_dims_of(view)}
        drw.ClearSelection2(True)
        n_sel = 0
        for i, L in enumerate(levels):
            # prefer straight edges, then the instance nearest the dimension side
            def pref(c):
                is_line = 1 if c[0]["kind"] == "line" else 0
                return (is_line, c[1] if side == "hi" else -c[2])
            it, hi, lo = max(L["cands"], key=pref)
            if self._pd_select(drw, view, it, n_sel > 0):
                n_sel += 1
            elif i == 0:
                return []
        if n_sel < 2:
            drw.ClearSelection2(True)
            return []
        try:
            if k == 0:
                drw.AddOrdinateDimension2(3, levels[0]["s"], place, 0)
            else:
                drw.AddOrdinateDimension2(2, place, levels[0]["s"], 0)
        except Exception as ex:
            logger.warning(f"Ordinate dimension failed in {view.Name}: {ex}")
        drw.ClearSelection2(True)
        made = []
        for d in self._pd_dims_of(view):
            nm = d.GetNameForSelection
            if nm not in before:
                v = abs(d.GetDimension2(0).SystemValue)
                if v > 1e-9:
                    d.SetPrecision3(*([self._auto_decimals(v, unit, 2 if unit == "inch" else 0)] * 4))
                made.append(nm)
        return made

    def _pd_baseline(self, drw, view, levels, k, place, unit):
        """Linear dimensions from the first level to each other level, stacked outward
        (k=1: vertical dims left of the view; k=0: horizontal dims above it)."""
        made = []
        if len(levels) < 2:
            return made

        def pick(L):
            return max(L["cands"], key=lambda c: 1 if c[0]["kind"] == "line" else 0)[0]
        base = pick(levels[0])
        for i, L in enumerate(levels[1:]):
            drw.ClearSelection2(True)
            if not (self._pd_select(drw, view, base, False) and self._pd_select(drw, view, pick(L), True)):
                continue
            try:
                if k == 1:
                    dd = drw.AddVerticalDimension2(place - i * 0.009, (levels[0]["s"] + L["s"]) / 2, 0)
                else:
                    dd = drw.AddHorizontalDimension2((levels[0]["s"] + L["s"]) / 2, place + i * 0.008, 0)
            except Exception:
                dd = None
            drw.ClearSelection2(True)
            if dd:
                self._style_dim(dd, unit)
                gap = abs(L["s"] - levels[0]["s"])
                if gap < 0.007:
                    # too short for the text between the arrows (thin plates): put it past the far
                    # extension line, clear of the view and the sheet border
                    try:
                        far = max(L["s"], levels[0]["s"])
                        ann = dd.GetAnnotation
                        if k == 1:
                            ann.SetPosition2(place - i * 0.009 + 0.004, far + 0.006, 0)
                        else:
                            ann.SetPosition2(far + 0.006, place + i * 0.008 + 0.002, 0)
                    except Exception:
                        pass
                made.append(dd.GetNameForSelection)
        return made

    def _pd_rows(self, drw, view, levels, k, side, unit, chain=False):
        """Conventional linear dimensions for `levels` along sheet axis k, on `side` of the view
        (T/B for k=0, L/R for k=1), with arrows and dimension lines in rows outside the part: the
        first row 10 mm out, later rows 7 mm apart, shortest nearest the part (ASME practice).
        Baseline (default): every level from the datum (the first level). Chain: level to level in
        one row, plus the overall size as a reference dimension in the next row, so no closed loop
        of toleranced dimensions (Y14.5)."""
        made = []
        if len(levels) < 2:
            return made
        o = view.GetOutline
        out = 1 if side in ("T", "R") else -1
        edge = {"T": o[3], "B": o[1], "L": o[0], "R": o[2]}[side]

        # vertical dimensions carry horizontal (unidirectional) text that breaks the dimension line, so
        # their rows must be at least a text width apart
        step = 0.007
        if k == 1:
            chars = max(len(self._fmt(abs(L["s"] - levels[0]["s"]) / max(float(_val(view, "ScaleDecimal") or 1), 1e-9),
                                      unit)) for L in levels[1:])
            step = max(step, chars * 0.0021 + 0.003)

        def row(i):
            return edge + out * (0.010 + step * i)

        def pick(L):
            return max(L["cands"], key=lambda c: 1 if c[0]["kind"] == "line" else 0)[0]

        if chain:
            pairs = [(levels[i], levels[i + 1], 0) for i in range(len(levels) - 1)]
            if len(levels) > 2:
                pairs.append((levels[0], levels[-1], 1))
        else:
            pairs = [(levels[0], L, i) for i, L in enumerate(levels[1:])]
        for a, b, i in pairs:
            drw.ClearSelection2(True)
            if not (self._pd_select(drw, view, pick(a), False) and self._pd_select(drw, view, pick(b), True)):
                continue
            mid = (a["s"] + b["s"]) / 2
            try:
                if k == 1:
                    dd = drw.AddVerticalDimension2(row(i), mid, 0)
                else:
                    dd = drw.AddHorizontalDimension2(mid, row(i), 0)
            except Exception:
                dd = None
            drw.ClearSelection2(True)
            if not dd:
                continue
            self._style_dim(dd, unit)
            if chain and i == 1:
                try:
                    dd.ShowParenthesis = True          # reference (overall of a chain)
                except Exception:
                    pass
            gap = abs(b["s"] - a["s"])
            if gap < 0.007 and k == 0:
                # too short for the text between the arrows: put the text just past the far extension line
                try:
                    ann = dd.GetAnnotation
                    ann.SetPosition2(max(a["s"], b["s"]) + 0.002 + 0.0011 * len(self._fmt(
                        gap / max(float(_val(view, "ScaleDecimal") or 1), 1e-9), unit)), row(i) + 0.002, 0)
                except Exception:
                    pass
            made.append(dd.GetNameForSelection)
        return made

    def _pd_callout_thru(self, view, hc):
        """SolidWorks writes a through Hole Wizard hole's depth (= plate thickness) into its callout;
        replace the main hole's depth with THRU."""
        import re
        dds = [hc] if hasattr(hc, "GetText") else []
        if not dds:
            d = view.GetFirstDisplayDimension5
            while d is not None:
                if d.GetType == 5:
                    dds.append(d)
                d = d.GetNext5
        for dd in dds:
            try:
                for part, defn in ((3, 7), (1, 5)):
                    txt = dd.GetText(defn)
                    if txt and "<hw-depth>" in txt:
                        dd.SetText(part, re.sub(r"<HOLE-DEPTH>\s*<hw-depth>", "THRU", txt))
            except Exception:
                continue

    def _pd_remove_auto_notes(self, drw, view):
        """Delete annotations SolidWorks inserted automatically into a new view (thread notes)."""
        n = view.GetFirstNote
        sel = 0
        drw.ClearSelection2(True)
        while n is not None:
            try:
                if n.GetAnnotation.Select3(True, _nothing()):
                    sel += 1
            except Exception:
                pass
            n = n.GetNext
        if sel:
            drw.Extension.DeleteSelection2(0)
        drw.ClearSelection2(True)

    def _pd_delete_view(self, drw, view):
        drw.ClearSelection2(True)
        if drw.Extension.SelectByID2(view.Name, "DRAWINGVIEW", 0, 0, 0, False, 0, _nothing(), 0):
            drw.Extension.DeleteSelection2(0)
        drw.ClearSelection2(True)

    def _pd_depth_levels(self, view, depth_dir):
        """Model levels along depth_dir of edges seen edge-on in a side view (sorted)."""
        out = []
        for it in self._pd_view_items(view):
            if it["kind"] == "line":
                a, b = it["e"].GetStartVertex.GetPoint, it["e"].GetEndVertex.GetPoint
                la, lb = _dot(a, depth_dir), _dot(b, depth_dir)
                if abs(la - lb) < 1e-7 and not any(abs(la - x) < 1e-6 for x in out):
                    out.append(la)
            elif it["kind"] == "edgecircle":
                if _par(it["n"], depth_dir, 1e-4):
                    la = _dot(it["c3"], depth_dir)
                    if not any(abs(la - x) < 1e-6 for x in out):
                        out.append(la)
        return sorted(out)

    # ==================================================================
    # Main entry
    # ==================================================================

    # ==================================================================
    # Main entry
    # ==================================================================

    _SIDES = {"below": (0, -1), "above": (0, 1), "right": (1, 0), "left": (-1, 0)}

    # ------------------------------------------------------------------
    # Dimension planner (dimplan.py) wiring: the plan decides, these place
    # ------------------------------------------------------------------
    def _pd_plan_observe(self, model, model_path):
        """Read-only observations the planner needs, taken while the model is active."""
        obs = {}
        try:
            obs["analyze_part"] = self.analyze_part(model_path, unit="mm")
        except Exception as ex:
            logger.warning("planner: analyze_part failed: %s", ex)
        try:
            self._sw_app.ActivateDoc3(model.GetTitle, False, 0, _byref_int())
            obs["list_faces"] = self.list_faces(limit=2000)
        except Exception as ex:
            logger.warning("planner: list_faces failed: %s", ex)
        try:
            obs["recognize_holes"] = self.recognize_holes()
        except Exception as ex:
            logger.warning("planner: recognize_holes failed: %s", ex)
        return obs

    @staticmethod
    def _pd_axis_of(vec):
        i = max(range(3), key=lambda j: abs(vec[j]))
        return "xyz"[i]

    _ORIENTS = {"*Front": (0, 0, 1), "*Back": (0, 0, -1), "*Top": (0, 1, 0), "*Bottom": (0, -1, 0),
                "*Right": (1, 0, 0), "*Left": (-1, 0, 0)}

    def _pd_orient_name(self, view):
        """The standard view name looking the way this view does (None for other directions)."""
        d = self._view_dir(view)
        return next((nm for nm, e in self._ORIENTS.items() if _dot(d, e) > 0.999), None)

    @staticmethod
    def _pd_requirement(d):
        # Plan IDs are assigned afresh on each sheet. Use the model-space endpoints and labels.
        return (d["kind"], d["axis"], d.get("feature"), d.get("purpose"), d.get("from"), d.get("to"),
                d["from_mm"], d["to_mm"], d.get("reference", False), tuple(d.get("levels") or ()))

    def _pd_plan_assign(self, plan, views, view_items=None, placed=None):
        """Give each planned linear / ordinate dimension a real view, a sheet axis k and a side."""
        roles = {pv["role"]: pv for pv in plan.get("views", [])}
        vinfo = []
        for v in views:
            f = self._to_sheet(v)
            o = f((0.0, 0.0, 0.0))
            ks = {}
            for i, a in enumerate("xyz"):
                e = [0.0, 0.0, 0.0]
                e[i] = 1.0
                q = f(tuple(e))
                dx, dy = q[0] - o[0], q[1] - o[1]
                ks[a] = None if max(abs(dx), abs(dy)) < 1e-6 else (0 if abs(dx) >= abs(dy) else 1)
            vinfo.append((v, self._pd_axis_of(self._view_dir(v)), ks))
        out = {}
        for d in plan.get("dimensions", []):
            if d.get("kind") not in ("linear", "ordinate") or d.get("axis") not in ("x", "y", "z"):
                continue
            if placed and self._pd_requirement(d) in placed and not d.get("ordinate_base"):
                continue                   # shown on another sheet
            want = (roles.get(d.get("view")) or {}).get("looks_along", "")[-1:]
            cand = [t for t in vinfo if t[2][d["axis"]] is not None]
            if not cand:
                continue
            v, _, ks = next((t for t in cand if t[1] == want), cand[0])
            k = ks[d["axis"]]
            side = {"top": "T", "bottom": "B", "left": "L", "right": "R"}.get(d.get("side"), "")
            if k == 0 and side not in ("T", "B"):
                side = "B"
            if k == 1 and side not in ("L", "R"):
                side = "R"
            ax_i = "xyz".index(d["axis"])
            if view_items and d.get("purpose") in ("location", "pitch") and d["kind"] == "linear":
                # extension lines leave the part by the side nearest the feature (Y14.5 / Y14.2)
                lv = self._pd_levels([it for it in view_items.get(v.Name, []) if not it.get("bc")], k)
                L = self._pd_plan_level(lv, ax_i, float(d["to_mm"]))
                o = v.GetOutline
                if L is not None:
                    c = [it for it, _, _ in L["cands"] if it["kind"] in ("circle", "arc")]
                    if c:
                        pos = c[0]["cs"][1 - k]
                        lo_, hi_ = (o[1], o[3]) if k == 0 else (o[0], o[2])
                        near_hi = pos > (lo_ + hi_) / 2
                        side = ("T" if near_hi else "B") if k == 0 else ("R" if near_hi else "L")
            out.setdefault(v.Name, []).append(dict(d, _side=side, _k=k, _ax=ax_i))
        # a dimension with no edges at one of its ends can't be drawn: it must not reserve a row
        if view_items:
            for v_name in list(out):
                its = [it for it in view_items.get(v_name, []) if not it.get("bc")]
                lv_ = {}
                keep = []
                for d in out[v_name]:
                    if d["kind"] == "linear":
                        k = d["_k"]
                        if k not in lv_:
                            lv_[k] = self._pd_levels(its, k, include_centers=True)
                        a_ = self._pd_plan_level(lv_[k], d["_ax"], float(d["from_mm"]))
                        b_ = self._pd_plan_level(lv_[k], d["_ax"], float(d["to_mm"]))
                        if a_ is None or b_ is None or a_ is b_:
                            continue
                    keep.append(d)
                out[v_name] = keep
        # vertical dimensions carry horizontal text: rows at least a text width apart
        for v_name, ds_ in out.items():
            for sd in "TBLR":
                grp = [d for d in ds_ if d["_side"] == sd and d["kind"] == "linear"]
                if not grp:
                    continue
                # rows per side: shortest nearest the part, overall outermost
                spans = sorted({round(abs(float(d["to_mm"]) - float(d["from_mm"])), 4) for d in grp})
                chars = max(len(str(d.get("text") or "")) for d in grp)
                gap = 9.0
                for d in grp:
                    d["offset_mm"] = 10.0 + spans.index(round(abs(float(d["to_mm"]) - float(d["from_mm"])), 4)) * gap
            # ordinate text runs out from its row (about 2.5 mm a character): the side's linear rows
            # start beyond it, and the band reserves it
            for d in ds_:
                if d["kind"] == "ordinate":
                    d["offset_mm"] = 7.0
            for sd in ("TBLR" if _ORD_REACH else ""):
                ords_ = [d for d in ds_ if d["_side"] == sd and d["kind"] == "ordinate"]
                if not ords_:
                    continue
                n_ch = max(len(f"{abs(float(d['to_mm'])) / 25.4:.3f}") for d in ords_)
                reach = 7.0 + 2.5 * n_ch + 2.0
                for d in ords_:
                    d["offset_mm"] = 7.0
                    d["_extent_mm"] = reach
                lin = [d for d in ds_ if d["_side"] == sd and d["kind"] == "linear"]
                if lin:
                    shift = reach + 3.0 - min(d["offset_mm"] for d in lin)
                    if shift > 0:
                        for d in lin:
                            d["offset_mm"] += shift
            # ordinate numbers run out from their row into any linear rows on the same side: when
            # the opposite side has no dimensions, the ordinates go there instead
            opp = {"T": "B", "B": "T", "L": "R", "R": "L"}
            for sd in "TBLR":
                ords_ = [d for d in ds_ if d["_side"] == sd and d["kind"] == "ordinate"]
                if ords_ and any(d["_side"] == sd and d["kind"] == "linear" for d in ds_) and \
                        not any(d["_side"] == opp[sd] for d in ds_):
                    for d in ords_:
                        d["_side"] = opp[sd]
        return out

    @staticmethod
    def _pd_top_rows(rows, main, limit=3):
        """Main-view callouts that go above the view (holes first); the rest keep the side column."""
        mine = [r for r in rows if r["view"] is main]
        mine.sort(key=lambda r: 0 if r["kind"] in ("hw", "hole") else 1)
        return mine[:limit]

    def _pd_hole_tables(self, drw, view, org, x0, top, right, tbx, tb_top, m, warnings, model_centers=None,
                        two_line=False):
        """One hole table for the plan's tabled holes at (x0, top), narrowed to its text, then split
        (TableAnnotation.Split) into parts side by side so none runs into the title block or notes.
        Returns the parts' sheet boxes (x0, y0, x1, y1), m."""
        f = self._to_sheet(view)
        want = [f(c) for c in model_centers or []]
        pts = []
        for e in self._visible_edges(view):
            try:
                cv = e.GetCurve
                if not _val(cv, "IsCircle"):
                    continue
                c = f(tuple(cv.CircleParams[0:3]))
                if want and not any(abs(c[0] - q[0]) < 2e-5 and abs(c[1] - q[1]) < 2e-5 for q in want):
                    continue                                 # only the holes the plan tabled
                pts.append(c)
            except Exception:
                continue
        if not pts:
            warnings.append("hole table: no hole edges in the view")
            return []
        rt = self.add_hole_table(org[0], org[1], org[2], x0 * 1000, top * 1000, view=view.Name, unit="mm",
                                 centers=pts)
        if not rt.get("success"):
            warnings.append(f"hole table failed: {rt.get('message')}")
            return []
        if (rt.get("data") or {}).get("selection_failed"):
            warnings.append(rt["message"])
        trows = (rt.get("data") or {}).get("rows") or []
        n_rows = max(len(trows) - 1, 0)
        try:
            tabs = [tt for tt in (drw.GetFirstView.GetTableAnnotations or []) if int(tt.Type) == 1]
            cur = tabs[-1]
        except Exception:
            warnings.append("hole table: inserted but could not be read back")
            return []
        try:                                    # read back from the table itself
            nr, nc = int(cur.RowCount), int(cur.ColumnCount)
            trows = [[str(cur.Text(r_, c_)) for c_ in range(nc)] for r_ in range(nr)]
            n_rows = max(nr - 1, 0)
        except Exception:
            logger.debug(traceback.format_exc())
        try:                                    # 3.5 mm lettering (Y14.2 minimum is 3 mm)
            tf = cur.GetTextFormat
            if tf.CharHeight > 0.0036:
                tf.CharHeight = 0.0035
                cur.SetTextFormat(False, tf)
        except Exception:
            pass
        import re as _re
        try:                                    # columns only as wide as their text (template: 145 mm)
            for c_ in range(int(cur.ColumnCount)):
                n_ = max([max(len(_re.sub(r"<[^>]*>", "X", ln)) for ln in str(rw[c_]).splitlines() or [""])
                          for rw in trows if c_ < len(rw)] + [3])
                cur.SetColumnWidth(c_, min(0.0025 * n_ + 0.006, cur.GetColumnWidth(c_)), 0)
        except Exception:
            pass
        try:
            w = sum(cur.GetColumnWidth(c) for c in range(int(cur.ColumnCount)))
        except Exception:
            w = 0.11
        # SolidWorks reports one-line rows until it redraws: size rows by their line count
        lines = max([str(c_).count("\n") + 1 for rw in trows[1:] for c_ in rw] + [2 if two_line else 1])
        hdr, rh = 0.0068, 0.0068 + 0.0045 * (lines - 1)
        boxes, x, first = [], x0, 1                      # first: global row index of this part's first row
        while True:
            floor_ = tb_top if x + w > tbx else m
            cap = max(int((top - floor_ - hdr) / rh), 1)
            left = n_rows - (first - 1)
            k = min(cap, -(-left // -(-left // cap)))       # spread evenly over the parts needed
            boxes.append((x, top - hdr - rh * k, x + w, top))
            if x + w > right + 0.002:
                warnings.append("hole table: a part runs past the sheet border")
            if left <= cap:
                break
            nxt = x + w + 0.006
            if nxt + w > right + 0.002:
                warnings.append(f"hole table: {left - cap} row(s) run into the title block; there is "
                                "no room for another column")
                break
            try:
                part = cur.Split(1, first + k)           # swTableSplit_Horizontal at a global row
                if part is None:
                    raise RuntimeError("Split returned nothing")
                part.GetAnnotation.SetPosition2(nxt, top, 0)
            except Exception as ex:
                warnings.append(f"hole table: could not split it ({ex})")
                break
            cur, x, first = part, nxt, first + k
        return boxes

    def _pd_table_on_sheet2(self, drw, model_path, orient, main, tv, org, mc, two, W, H, m, g_, top_free,
                            tbx, tby, warnings, fmt_path=None):
        """A hole table too big for sheet 1 goes on a new sheet, beside a copy of the view its holes
        are seen in (same orientation, scale and rotation), whose holes it tags. Returns the sheet
        name, or None (and sheet 1 stays active either way)."""
        sheet1 = drw.GetCurrentSheet.GetName
        try:
            name = self._d2_new_sheet_like_current(drw, "Sheet2", fmt_path=fmt_path)
        except Exception as ex:
            warnings.append(f"hole table: could not add a sheet ({ex})")
            name = None
        if not name:
            drw.ActivateSheet(sheet1)
            return None
        try:
            v2 = drw.CreateDrawViewFromModelView3(model_path, orient if tv is main else tv.GetOrientationName,
                                                  W * 0.3, H * 0.55, 0)
            if v2 is None:
                raise RuntimeError("the view copy was not made")
            self._pd_remove_auto_notes(drw, v2)
            v2.UseSheetScale = 0
            sc0 = tv.ScaleDecimal
            v2.ScaleDecimal = sc0
            try:
                v2.Angle = tv.Angle
            except Exception:
                pass
            drw.ForceRebuild3(False)
            # tables down the left (full-height columns clear of the title block), then the view
            # as big as fits the space to their right, above the title block
            boxes = self._pd_hole_tables(drw, v2, org, m + 0.01, top_free, W - m, tbx, tby + g_, m, warnings,
                                         model_centers=[tuple(c) for c in mc], two_line=two)
            if boxes:
                rx = max(b[2] for b in boxes) + 0.02
                box = (rx, tby + g_, W - m - 0.01, top_free)
                o = v2.GetOutline
                fit = min((box[2] - box[0]) / max(o[2] - o[0], 1e-6), (box[3] - box[1]) / max(o[3] - o[1], 1e-6))
                sc = max([s_ for s_ in _SCALES if s_ <= sc0 * fit * 0.9] + [min(_SCALES)])
                v2.ScaleDecimal = sc
                drw.ForceRebuild3(False)
                v2.Position = _P((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
                drw.ForceRebuild3(False)
            if not boxes:
                raise RuntimeError("no hole table")
            return name
        except Exception as ex:
            warnings.append(f"hole table on {name} failed: {ex}")
            return None
        finally:
            drw.ActivateSheet(sheet1)

    def _pd_table_rows_out(self, plan, rows):
        """Take the hole groups that the plan puts in a hole table out of the callout rows; return
        [(view, origin_mm)] for each table to insert (the view the holes are seen in)."""
        out = []
        for t in plan.get("hole_tables") or []:
            org = t.get("origin_mm") or [0, 0, 0]
            ai = "xyz".index(t["face_axis"])
            plane = [j for j in range(3) if j != ai]
            pts = [(org[plane[0]] + r["xyz"[plane[0]]], org[plane[1]] + r["xyz"[plane[1]]])
                   for r in t.get("rows", []) if "xyz"[plane[0]] in r and "xyz"[plane[1]] in r]
            if not pts:
                continue
            view, mc = None, []
            two = any("\n" in str(r.get("size", "")) or "SINK" in str(r.get("size", "")).upper()
                      or "BORE" in str(r.get("size", "")).upper() for r in t.get("rows", []))
            for r in list(rows):
                if r["kind"] not in ("hw", "hole"):
                    continue
                cs = [tuple(h["center"][j] * 1000 for j in plane) for h in r["g"]["holes"]]
                if cs and all(any(abs(c[0] - p[0]) < 0.05 and abs(c[1] - p[1]) < 0.05 for p in pts) for c in cs):
                    view = view or r["view"]
                    mc += [tuple(h["center"]) for h in r["g"]["holes"]]
                    rows.remove(r)
            if view is not None:
                out.append((view, org, mc, two))
        return out

    def _pd_plan_level(self, levels, ax, mm):
        """The view level whose model coordinate along axis index ax is mm."""
        for L in levels:
            for it, _, _ in L["cands"]:
                if it["kind"] in ("circle", "arc", "edgecircle"):
                    val = it["c3"][ax]
                elif "p3" in it:
                    val = it["p3"][0][ax]
                else:
                    continue
                if abs(val * 1000.0 - mm) < 0.01:
                    return L
        return None

    def _pd_plan_place(self, drw, view, items, dims, unit, placed=None):
        """Place the planned dimensions of one view. Returns (names made, warnings)."""
        import re
        made, miss = [], []
        o = view.GetOutline
        edge = {"T": o[3], "B": o[1], "L": o[0], "R": o[2]}
        sc = max(float(_val(view, "ScaleDecimal") or 1), 1e-9)
        lv_cache = {}

        def levels(k):
            if k not in lv_cache:
                lv_cache[k] = self._pd_levels([it for it in items if not it.get("bc")], k, include_centers=True)
            return lv_cache[k]

        def pick(L):
            return max(L["cands"], key=lambda c: 1 if c[0]["kind"] == "line" else 0)[0]

        # ordinates: one row per (axis, side)
        ords = {}
        for d in dims:
            if d["kind"] == "ordinate":
                ords.setdefault((d["_k"], d["_side"], d["_ax"]), []).append(d)
        for (k, sd, ax), grp in ords.items():
            # The planner's ordinate_base is a flag. The first selected edge must be
            # the actual datum, including when it is above some or all target levels.
            base = float(grp[0]["from_mm"])
            targets = sorted({float(d["to_mm"]) for d in grp} - {base})
            want = [base, *targets]
            lv = [self._pd_plan_level(levels(k), ax, w) for w in want]
            if not targets:
                continue
            if lv[0] is None:
                miss.append(f"plan: ordinate datum {base} mm missing on {view.Name}")
                continue
            available = [level for level in lv if level is not None]
            if len(available) != len(want):
                miss.append(f"plan: ordinate row on {view.Name} found {len(available)} of {len(want)} levels")
            if len(available) < 2:
                continue
            place = edge[sd] + (0.007 if sd in ("T", "R") else -0.007)
            names = self._pd_ordinate(drw, view, available, k, place, unit, "hi" if sd in ("T", "R") else "lo")
            made += names
            if placed is not None and len(names) == len(want) == len(available):
                placed.update(self._pd_requirement(d) for d in grp)

        for d in sorted((d for d in dims if d["kind"] == "linear"), key=lambda d: d["offset_mm"]):
            k, ax, sd = d["_k"], d["_ax"], d["_side"]
            a = self._pd_plan_level(levels(k), ax, float(d["from_mm"]))
            b = self._pd_plan_level(levels(k), ax, float(d["to_mm"]))
            if a is None or b is None or a is b:
                miss.append(f"plan: {d.get('id')} {d.get('text')} ({d.get('from')} to {d.get('to')}) "
                            f"has no edges in {view.Name}")
                continue
            drw.ClearSelection2(True)
            if not (self._pd_select(drw, view, pick(a), False) and self._pd_select(drw, view, pick(b), True)):
                drw.ClearSelection2(True)
                miss.append(f"plan: could not select the ends of {d.get('id')}")
                continue
            row = edge[sd] + (1 if sd in ("T", "R") else -1) * d["offset_mm"] / 1000.0
            mid = (a["s"] + b["s"]) / 2
            try:
                dd = drw.AddVerticalDimension2(row, mid, 0) if k == 1 else drw.AddHorizontalDimension2(mid, row, 0)
            except Exception:
                dd = None
            drw.ClearSelection2(True)
            if not dd:
                miss.append(f"plan: SolidWorks refused {d.get('id')}")
                continue
            txt = str(d.get("text") or "")
            num = re.findall(r"\d*\.\d+|\d+", txt.replace("(", " ").replace(")", " "))
            prec = len(num[-1].split(".")[1]) if num and "." in num[-1] else None
            m = re.match(r"^(\d+X)\s", txt)
            self._style_dim(dd, unit, precision=prec, prefix=(m.group(1) + " ") if m else None)
            if d.get("reference"):
                try:
                    dd.ShowParenthesis = True
                except Exception:
                    pass
            gap = abs(b["s"] - a["s"])
            try:
                if gap < 0.007 and k == 0:      # no room between the arrows: text past the far extension line
                    dd.GetAnnotation.SetPosition2(max(a["s"], b["s"]) + 0.002 + 0.0011 * len(txt), row + 0.002, 0)
                elif gap < 0.006 and k == 1:    # thin wall: text above the upper extension line
                    dd.GetAnnotation.SetPosition2(row, max(a["s"], b["s"]) + 0.0045, 0)
            except Exception:
                pass
            ext = self._pd_plan_extent.setdefault((view.Name, sd), (1e9, -1e9))
            self._pd_plan_extent[(view.Name, sd)] = (min(ext[0], a["s"], b["s"]), max(ext[1], a["s"], b["s"]))
            made.append(dd.GetNameForSelection)
            if placed is not None:
                placed.add(self._pd_requirement(d))
        return made, miss

    @fast_call
    def create_detailed_drawing(self, model_path: str = None, **kw) -> Dict:
        """Create a dimensioned part drawing (see _create_detailed_drawing for the options). With the
        default template, a part that doesn't fit the A sheet cleanly is redrawn on the B sheet of the
        same template family, when one exists."""
        created = []
        r = self._create_detailed_drawing(model_path, _created=created, **kw)
        if not r.get("success"):
            self._pd_discard_scratch(created, r)
            return r
        data = r["data"]
        model_path = data["model_path"]  # retries must draw the original part even if focus changes
        if not kw.get("template"):
            warns = data.get("warnings", [])
            cramped = (data.get("main_fill", 1) < 0.12 or self._pd_wants_split(data)
                       or any("hole table" in str(w) and "no room for another column" in str(w) for w in warns)
                       or any(str(w).startswith("Layout did not fit cleanly") for w in warns))
            if cramped:
                a_tmpl = data["template"]
                b_tmpl = a_tmpl.replace(" A SHEET ", " B SHEET ")
                if b_tmpl != a_tmpl and os.path.exists(b_tmpl):
                    replacement = []
                    r2 = self._create_detailed_drawing(model_path, _created=replacement,
                                                       **dict(kw, template=b_tmpl))
                    if not r2.get("success"):
                        return self._pd_retry_failed(r, r2, replacement)
                    self._pd_discard_scratch(created, r2)
                    r2["data"].setdefault("warnings", []).insert(0, "too big for the A sheet; drawn on the B sheet")
                    r, created = r2, replacement
        return self._pd_maybe_split(model_path, r, kw, created)

    def _pd_discard_scratch(self, created, result):
        """Only handles returned by this build's NewDocument calls are eligible for cleanup."""
        for doc in created:
            try:
                error = self._close_doc(doc, quit=True)
                if error is None:
                    continue
                detail = error["message"]
            except Exception as ex:
                detail = str(ex)
            result.setdefault("data", {}).setdefault("warnings", []).append(f"Scratch drawing cleanup: {detail}")
        # closing a window brings some other one forward, often the part: the drawing that stays is the result
        data = result.get("data") or {}
        keep = data.get("drawing") or data.get("retained_drawing")
        if created and keep:
            try:
                active = self._sw_app.ActivateDoc3(keep, False, 0, _byref_int())
            except Exception as ex:
                logger.debug(f"could not activate {keep}: {ex}")
                active = None
            if active is None:
                data.setdefault("warnings", []).append(f"Drawing {keep} could not be made the active window")

    def _pd_retry_failed(self, original, failure, created):
        result = self._result(False, f"{failure['message']}. Kept drawing {original['data']['drawing']}.",
                              SwErrors.swFeatureError, {"retained_drawing": original["data"]["drawing"]})
        self._pd_discard_scratch(created, result)
        return result

    # a main view under this share of the sheet width, with its side views beside it, is unreadable:
    # the side views go on sheets of their own and every sheet gets a readable scale
    SPLIT_MAIN_FILL = 0.15
    # a reduced-scale drawing (smaller than 1:2) whose main view takes under this share is split too:
    # the main view alone gets a bigger scale on its own sheet
    SPLIT_MAIN_FILL_REDUCED = 0.3

    def _pd_title_block_box(self, drw, W, H):
        """(left x, top y) of the sheet format's title block, measured from its text; the old fixed
        guess (0.545 W, 0.36 H) when the format has no text there."""
        try:
            items = self._dc_items(drw) if hasattr(self, "_dc_items") else []
            bx = [b for it in items if it["kind"] == "title_block" for b in it["boxes"]
                  if b[1] < H * 0.4 and b[0] > W * 0.4
                  and not (b[2] - b[0] < 0.005 and (b[1] < 0.012 or b[0] > W - 0.012))]   # not zone labels
            if bx:
                x0 = min(b[0] for b in bx) - 0.003
                y1 = max(b[3] for b in bx) + 0.003
                if 0.4 * W < x0 < 0.9 * W and 0.05 * H < y1 < 0.45 * H:
                    return x0, y1
        except Exception:
            logger.debug(traceback.format_exc())
        return 0.545 * W, 0.36 * H

    def _pd_wants_split(self, d):
        fill = d.get("main_fill", 1)
        return fill < self.SPLIT_MAIN_FILL or \
            (fill < self.SPLIT_MAIN_FILL_REDUCED and d.get("scale_decimal", 1) < 0.5 - 1e-9)

    def _pd_maybe_split(self, model_path, r, kw, original):
        d = r.get("data") or {}
        orients = d.get("side_orients") or []
        if d.get("part_type") != "prismatic" or not orients or None in orients or \
                not self._pd_wants_split(d) or kw.get("scale") or \
                str(kw.get("include_side_view", "auto")).lower() in ("false", "true"):
            return r
        tmpl, main_o = d["template"], d["main_orient"]
        staged = []
        placed = set()
        kw1 = dict(kw, template=tmpl, include_side_view="false", _placed=placed)
        r1 = self._create_detailed_drawing(model_path, _created=staged, **kw1)
        if not r1.get("success"):
            return self._pd_retry_failed(r, r1, staged)
        d1 = r1["data"]
        drw, = staged
        first = d1["view_sheet"]

        def sheet_summary(data, orient):
            return {"sheet": data["view_sheet"], "views": [orient.strip("*")], "scale": data["scale"],
                    "dimensions": data["dimensions"], "callouts": data["callouts"], "check": data.get("check")}

        sheets = [sheet_summary(d1, main_o)]
        pass_kw = {k: kw[k] for k in ("check", "dimension_style", "stock_size", "datums") if k in kw}
        callouts = set(d1.get("callout_texts", []))
        for o in orients:
            ri = self._create_detailed_drawing(model_path, template=tmpl, include_side_view="false",
                                               include_isometric=False, _into=drw, _main_orient=o,
                                               _placed=placed, _skip_texts=callouts,
                                               **pass_kw)
            if ri.get("success"):
                di = ri.get("data") or {}
                sheets.append(sheet_summary(di, o))
                callouts.update(di.get("callout_texts", []))
                d1.setdefault("warnings", []).extend(f"{o.strip('*')} view sheet: {w}" for w in
                                                     (di.get("warnings") or [])[:4])
            else:
                return self._pd_retry_failed(r, ri, staged)
        try:
            # the later sheets' calls may leave the part active: the drawing is the result
            from ..docguard import same_instance
            active = self._sw_app.ActivateDoc3(drw.GetTitle, False, 0, _byref_int())
            if not same_instance(active, drw):
                raise ValueError("could not activate the rebuilt drawing")
            if not drw.ActivateSheet(first) or drw.GetCurrentSheet.GetName != first:
                raise ValueError("could not activate the main view sheet")
            actual = self._d2_sheets(drw)
            named = {sheet["sheet"] for sheet in sheets}
            if len(named) != len(sheets) or not named.issubset(actual):
                raise ValueError("required views did not land on distinct sheets")
        except Exception as ex:
            return self._pd_retry_failed(r, {"message": f"Could not verify split drawing: {ex}"}, staged)
        self._pd_discard_scratch(original, r1)
        d1["sheet_names"] = actual  # includes separate hole-table sheets
        d1["sheets"] = sheets
        d1["dimensions"] = sum(sheet["dimensions"] for sheet in sheets)
        d1["callouts"] = sum(sheet["callouts"] for sheet in sheets)
        if "check" in d1:
            d1["check"] = dict(d1["check"], sheet=first)
        d1["unchecked_sheets"] = [name for name in actual
                                  if not any(row["sheet"] == name and row["check"] for row in sheets)]
        d1.setdefault("warnings", []).insert(0, "views too small on one sheet: side views moved to their own sheets")
        r1["message"] = (f"Drawing {d1['drawing']}: {d1['dimensions']} dimensions, {d1['callouts']} callouts/notes. Sheets: "
                         + "; ".join(f"{s_['sheet']} {'/'.join(s_['views'])} at {s_['scale']}" for s_ in sheets))
        return r1

    def _create_detailed_drawing(self, model_path: str = None, scale: float = None,
                                include_isometric=None, include_side_view: str = "auto",
                                notes: str = None, drawn_by: str = None, drawn_date: str = None,
                                description: str = None, material: str = None, stock_size: str = None,
                                sponsor: str = None, project: str = None, part_number: str = None,
                                revision: str = None, revision_description: str = None,
                                tolerance_x: str = None, template: str = None, check: bool = True,
                                standard_note: bool = True, dimension_style: str = "plan", datums=None,
                                _into=None, _main_orient=None, _placed=None, _skip_texts=None, _created=None) -> Dict:
        """Create a dimensioned part drawing: views and scale chosen automatically; ordinate
        dimensions from the lower-left datum for every hole, slot, pocket wall and step;
        Hole Wizard callouts (threads, counterbores, counts); radius and slot callouts; pocket
        depths; chamfers; turned parts get a profile view with diameters and lengths; notes
        ('|' separated, written in capitals; standard_note adds INTERPRET ... PER ASME Y14.5-2018 as
        note 1), title block, revision. dimension_style: baseline (default: linear dimensions with
        arrows from a datum edge, stacked in rows), chain (level to level plus an overall reference
        dimension) or ordinate (compact ordinate rows). check (default on): run fix_drawing at the end (centre
        marks, overlapping or misplaced text) and report the drawing's rule-check score.
        datums (plan style): which faces are datums A, B, C, e.g. {"A": "-z", "B": "+x"} (B on the
        part's +x side: the right-hand stop) or {"B": {"axis": "x", "level_mm": 12}}; see _parse_datums.
        The planner's open datum questions come back in data.datum_questions."""
        datums, derr = _parse_datums(datums)
        if derr:
            return self._result(False, derr, SwErrors.swInvalidInput)
        try:
            if not self.is_connected:
                r = self.connect()
                if not r["success"]:
                    return r
            dimension_style = (dimension_style or "plan").lower()
            if dimension_style not in ("plan", "baseline", "chain", "ordinate"):
                return self._result(False, "dimension_style must be plan, baseline, chain or ordinate",
                                    SwErrors.swInvalidInput)
            try:
                minimized = int(self._sw_app.FrameState) == 2          # swWindowMinimized
            except Exception:
                minimized = False
            if minimized:
                return self._result(False, "SolidWorks is minimized: drawing views get no visible edges "
                                    "until its window is restored, so the drawing would have no dimensions. "
                                    "Ask the user to restore the SolidWorks window, then try again.",
                                    SwErrors.swInvalidInput)
            self._circ_cache = {}          # edge caches belong to one drawing
            # opened_here is True only when this call opened a file that was not open before; a
            # borrowed model (no model_path: the active part or a drawing's reference) stays open.
            model, opened_here, err = self._acquire_model(model_path)
            if err is not None:
                return err
            model_path = model.GetPathName
            if not model_path:
                return self._result(False, "Save the model first", SwErrors.swFileSaveError)
            if model.GetType != 1:
                return self._result(False, "Detailed drawings support parts. For assemblies use "
                                    "create_assembly_drawing.", SwErrors.swFeatureError)
            warnings = []
            faces = self._pd_faces(model)
            cyls = self._pd_cylinders(faces)
            holes = self._pd_holes(cyls)
            turned = self._pd_turned(faces, cyls, holes)
            chamfers = self._pd_chamfers(faces, turned)
            groups = self._pd_hole_groups(holes)
            boxes = [b.GetBodyBox() for b in model.GetBodies2(0, True)]
            lo = [min(b[i] for b in boxes) for i in range(3)]
            hi = [max(b[i + 3] for b in boxes) for i in range(3)]
            size = [hi[i] - lo[i] for i in range(3)]
            VDIR = {"*Front": (0, 0, 1), "*Top": (0, 1, 0), "*Right": (1, 0, 0)}

            # ---- main view: shows the most hole groups / arc features, then the largest area
            if turned:
                ax = turned["axis"]
                ALL = dict(VDIR, **{"*Back": (0, 0, -1), "*Bottom": (0, -1, 0), "*Left": (-1, 0, 0)})
                across = [nm for nm, d in ALL.items() if abs(_dot(d, ax)) < 1e-3]

                def opens_toward(h, d):
                    # cross holes open where they are farther from the turning axis
                    c0 = _foot(turned["foot"], ax)
                    r_hi = math.dist(_foot(h["center"], ax), c0)
                    r_lo = math.dist(_foot(h["end_lo"], ax), c0)
                    if abs(r_hi - r_lo) < 1e-6:
                        return True
                    far, near = (h["center"], h["end_lo"]) if r_hi > r_lo else (h["end_lo"], h["center"])
                    return _dot(tuple(far[k] - near[k] for k in range(3)), d) > 0

                flat_normals = []
                for f in faces:
                    sf = f.GetSurface
                    if _val(sf, "IsPlane") and abs(_dot(_norm(sf.PlaneParams[0:3]), ax)) < 1e-3:
                        flat_normals.append(_norm(sf.PlaneParams[0:3]))

                def t_score(nm):
                    d = ALL[nm]
                    n_cross = sum(1 for g in groups if _par(g["axis"], d, 1e-3)
                                  and any(opens_toward(h, d) for h in g["holes"]))
                    # flats (D-flats, keyway floors) seen edge-on show their length and step
                    n_flat = sum(1 for n in flat_normals if abs(_dot(n, d)) < 1e-3)
                    horiz = (nm in ("*Front", "*Top", "*Back", "*Bottom") and abs(ax[0]) > 0.99) or \
                            (nm in ("*Right", "*Left") and abs(ax[2]) > 0.99)
                    return (n_cross, n_flat, horiz, nm in VDIR, nm == "*Front")
                main_name = max(across, key=t_score) if across else "*Front"
                VDIR = ALL
            else:
                def area(nm):
                    i = [j for j in range(3) if abs(VDIR[nm][j]) > 0.5][0]
                    return size[(i + 1) % 3] * size[(i + 2) % 3]
                big = max(area(nm) for nm in VDIR)

                def score(nm):
                    d = VDIR[nm]
                    n_groups = sum(1 for g in groups if _par(g["axis"], d, 1e-3))
                    arc_keys = {(round(c["r"], 7), c["concave"]) for c in cyls
                                if not c["full"] and _par(c["axis"], d, 1e-3)}
                    # a view looking along the part's longest side makes a tall stack of views that
                    # won't fit the sheet: only views showing a large face compete on features
                    return (area(nm) >= 0.35 * big, n_groups + len(arc_keys), area(nm))
                main_name = max(VDIR, key=score)
            if _main_orient:
                # a later sheet of a multi-sheet drawing: this sheet's view is given
                VDIR = dict(VDIR, **{"*Back": (0, 0, -1), "*Bottom": (0, -1, 0), "*Left": (-1, 0, 0)})
                main_name = _main_orient
            up = VDIR[main_name]

            dim_obs = None
            if dimension_style == "plan":
                if turned:
                    dimension_style = "baseline"          # turned parts keep the profile layout
                else:
                    dim_obs = self._pd_plan_observe(model, model_path)

            tmpl = template or self._drawing_template(False)
            if _into is not None:
                # another sheet of a drawing this call's caller made: same size and format
                drw = _into
                n_sh = len(self._d2_sheets(drw))
                if not self._d2_new_sheet_like_current(drw, f"Sheet{n_sh + 1}",
                                                       fmt_path=os.path.splitext(tmpl)[0] + ".SLDDRT"):
                    return self._result(False, "Could not add a sheet", SwErrors.swFeatureError)
                notes, standard_note = None, False
            else:
                drw = self._new_document(tmpl, 0, 0, 0)
                if _created is not None and drw is not None:
                    _created.append(drw)
            if drw is None:
                return self._result(False, f"Could not create drawing from {tmpl}", SwErrors.swFileLoadError)
            view_sheet = drw.GetCurrentSheet.GetName
            unit = self._lin_unit(drw)
            dim_plan = None
            props = drw.GetCurrentSheet.GetProperties2
            W, H = props[5], props[6]
            main = drw.CreateDrawViewFromModelView3(model_path, main_name, W * 0.3, H * 0.55, 0)
            if main is None:
                return self._result(False, "Could not create main view", SwErrors.swFeatureError)
            self._pd_remove_auto_notes(drw, main)
            if not turned:
                # house practice: the main view's longer side runs across the sheet
                o = main.GetOutline
                if (o[3] - o[1]) > 1.3 * (o[2] - o[0]):
                    main.Angle = math.pi / 2
                    drw.ForceRebuild3(False)
            if turned:
                # long turned parts are drawn with the axis horizontal: no standard view does that for
                # an axis along Y, so turn the main view a quarter turn (projected views follow it)
                R0 = main.ModelToViewTransform.ArrayData[0:9]
                ax = turned["axis"]
                if abs(ax[0] * R0[0] + ax[1] * R0[3] + ax[2] * R0[6]) < 0.9:
                    main.Angle = math.pi / 2
                    drw.ForceRebuild3(False)

            def unfold(pos):
                x, y = {"below": (W * 0.3, H * 0.12), "above": (W * 0.3, H * 0.98),
                        "right": (W * 0.6, H * 0.55), "left": (W * 0.02, H * 0.55)}[pos]
                drw.ClearSelection2(True)
                drw.Extension.SelectByID2(main.Name, "DRAWINGVIEW", 0, 0, 0, False, 0, _nothing(), 0)
                v = drw.CreateUnfoldedViewAt3(x, y, 0, False)
                drw.ClearSelection2(True)
                if v is not None:
                    self._pd_remove_auto_notes(drw, v)
                return v

            def visible_feats(v):
                vd = self._view_dir(v)
                n = 0
                for g in groups:
                    if _par(g["axis"], vd, 1e-3) and any(self._pd_hole_edge(v, h) is not None for h in g["holes"][:2]):
                        n += 1
                items = self._pd_view_items(v)
                n += len({(round(it["r"], 7), it["concave"]) for it in items if it["kind"] == "arc"})
                return n

            side_views = {}                       # pos -> view
            if turned:
                ax = turned["axis"]
                end_holes = [h for h in holes if _par(h["axis"], ax, 1e-3)]
                bore = any(c["concave"] and _par(c["axis"], ax) and math.dist(c["foot"], turned["foot"]) < 1e-6
                           for c in cyls)
                flats = []
                for f in faces:
                    sf = f.GetSurface
                    if _val(sf, "IsPlane") and abs(_dot(_norm(sf.PlaneParams[0:3]), ax)) < 1e-3:
                        b_ = _val(f, "GetBox")
                        flats.append(_dot(((b_[0] + b_[3]) / 2, (b_[1] + b_[4]) / 2, (b_[2] + b_[5]) / 2), ax))
                if end_holes or bore or flats or include_side_view is True or str(include_side_view).lower() == "true":
                    R0 = main.ModelToViewTransform.ArrayData[0:9]
                    across = abs(ax[0] * R0[0] + ax[1] * R0[3] + ax[2] * R0[6]) > 0.9
                    pos = "right" if across else "below"
                    if across and flats:
                        # end view from the end the flats are on, so they show as visible lines
                        mid = (lo[0] + hi[0]) / 2 * ax[0] + (lo[1] + hi[1]) / 2 * ax[1] + (lo[2] + hi[2]) / 2 * ax[2]
                        toward = 1 if sum(flats) / len(flats) > mid else -1
                        xs = ax[0] * R0[0] + ax[1] * R0[3] + ax[2] * R0[6]     # +axis maps to +x on the sheet?
                        pos = "right" if toward * xs > 0 else "left"
                    v = unfold(pos)
                    if v is not None:
                        side_views[pos] = v
            elif str(include_side_view).lower() != "false":
                info = {}
                for pos in ("below", "above", "right", "left"):
                    v = unfold(pos)
                    if v is None:
                        continue
                    info[pos] = {"v": v, "feat": visible_feats(v), "lv": self._pd_depth_levels(v, up)}
                pick = {}
                for pair, default in ((("below", "above"), "below"), (("right", "left"), "right")):
                    cands = [p for p in pair if p in info]
                    if cands:
                        pick[pair[0]] = max(cands, key=lambda p: (info[p]["feat"], len(info[p]["lv"]), p == default))
                keep = set(pick.values())

                def extra(a, b):
                    return [x for x in info[a]["lv"] if not any(abs(x - y) < 1e-6 for y in info[b]["lv"])]
                vp, hp = pick.get("below"), pick.get("right")
                if vp and hp and str(include_side_view).lower() == "auto":
                    if info[hp]["feat"] == 0 and not extra(hp, vp):
                        keep.discard(hp)
                    elif info[vp]["feat"] == 0 and not extra(vp, hp):
                        keep.discard(vp)
                for pos, d in info.items():
                    if pos in keep:
                        side_views[pos] = d["v"]
                    else:
                        self._pd_delete_view(drw, d["v"])
            views = [main] + list(side_views.values())
            iso_auto = include_isometric is None or str(include_isometric).lower() == "auto"
            want_iso = iso_auto or str(include_isometric).lower() in ("true", "1", "yes")
            iso = drw.CreateDrawViewFromModelView3(model_path, "*Isometric", W * 0.8, H * 0.6, 0) if want_iso else None
            if iso is not None:
                self._pd_remove_auto_notes(drw, iso)

            # ---- callout rows
            pockets = [] if turned else self._pd_pockets(faces, up, holes)
            rows = []
            hole_tables = []      # (view, origin mm) for planner hole tables; their holes leave `rows`
            for g in groups:
                hv = None
                for v in views:
                    if _par(g["axis"], self._view_dir(v), 1e-3) and \
                            any(self._pd_hole_edge(v, h) is not None for h in g["holes"]):
                        hv = v
                        break
                if hv is None:
                    warnings.append(f"{g['count']}X hole Ø{self._fmt(g['dia'], unit)} is not seen end-on in any view")
                    continue
                if g["hw"]:
                    rows.append({"kind": "hw", "view": hv, "g": g, "chars": 24, "lines": 2})
                else:
                    txt = self._callout_text(g, unit)
                    rows.append({"kind": "hole", "view": hv, "g": g, "text": txt,
                                 "chars": len(txt.replace("<MOD-DIAM>", "X")), "lines": 1})
            dec2 = 2 if unit == "inch" else 0
            pockets = [p for p in pockets if p["depth"] > 2.5e-5]     # a zero-depth "pocket" is a face step
            for p in pockets:
                rows.append({"kind": "pocket", "view": main, "p": p,
                             "text": f"{self._fmt(p['depth'], unit, self._auto_decimals(p['depth'], unit, dec2))} DEEP",
                             "chars": 10, "lines": 1})
            for c in chamfers:
                n = f"{c['count']}X " if c["count"] > 1 else ""
                txt = f"{n}{self._fmt(c['dist'], unit, self._auto_decimals(c['dist'], unit, dec2))} X {c['angle']:.0f}<MOD-DEG>"
                if _skip_texts and txt in _skip_texts:
                    continue                      # already called out on sheet 1
                rows.append({"kind": "chamfer", "view": None, "c": c, "text": txt, "chars": len(txt) - 8, "lines": 1})
            view_items = {v.Name: self._pd_view_items(v) for v in views}
            seen_arcs = []
            for v in views:
                rg = {}
                vd = self._view_dir(v)
                for it in view_items[v.Name]:
                    if it["kind"] != "arc":
                        continue
                    foot = _foot(it["c3"], vd)
                    if any(abs(r - it["r"]) < 1e-9 and _par(d, vd, 1e-4) and math.dist(ft, foot) < 1e-6 and vn != v.Name
                           for r, d, ft, vn in seen_arcs):
                        continue
                    seen_arcs.append((it["r"], vd, foot, v.Name))
                    rg.setdefault((round(it["r"], 8), it["concave"], it.get("slot", False)), []).append(it)
                for (r, concave, slot), its in rg.items():
                    by_c = {}
                    for it in its:
                        by_c.setdefault((round(it["cs"][0], 6), round(it["cs"][1], 6)), []).append(it)
                    tot = [sum(x["sweep"] for x in grp) for grp in by_c.values()]
                    if len(by_c) < len(its):
                        its = [grp[0] for grp in by_c.values()]
                        for it, sw_ in zip(its, tot):
                            it["sweep"] = sw_
                    n = len(its)
                    if turned and not concave and all(
                            math.dist(_foot(it["c3"], turned["axis"]), turned["foot"]) < 1e-6 for it in its):
                        continue          # outer diameters of turned parts are dimensioned in the main view
                    if all(it["sweep"] > math.pi + 0.1 for it in its):
                        rows.append({"kind": "diaarc", "view": v, "items": its, "r": its[0]["r"],
                                     "prefix": f"{n}X " if n > 1 else None, "chars": 9, "lines": 1})
                        continue
                    below_txt = None
                    if slot and n >= 2:
                        ns = n // 2 if n % 2 == 0 else n
                        wtxt = self._fmt(2 * its[0]['r'], unit, self._auto_decimals(2 * its[0]['r'], unit, dec2))
                        below_txt = f"({ns}X SLOT {wtxt} WIDE)" if ns > 1 else f"(SLOT {wtxt} WIDE)"
                    rows.append({"kind": "radius", "view": v, "items": its, "r": its[0]["r"],
                                 "prefix": (f"{n}X " if n > 1 else "") + "R", "below": below_txt,
                                 "chars": 20 if below_txt else 9, "lines": 2 if below_txt else 1})
            # many small fillets/rounds: one general note instead of a callout each (Y14.5 general
            # note practice); kept as callouts when there are only a few
            auto_notes = []
            small_cut = 0.03 * max(size)
            small = [r for r in rows if r["kind"] == "radius" and not r.get("below") and r["r"] < small_cut]
            if len(small) >= 3:
                rs = sorted({round(r["r"], 6) for r in small})
                fr = lambda x: self._fmt(x, unit, self._auto_decimals(x, unit, dec2))
                auto_notes.append(f"FILLETS AND ROUNDS R{fr(rs[0])} UNLESS OTHERWISE SPECIFIED." if len(rs) == 1
                                  else f"UNDIMENSIONED FILLETS AND ROUNDS R{fr(rs[0])} TO R{fr(rs[-1])}.")
                rows[:] = [r for r in rows if r not in small]
            # chamfers: a view where an edge of the chamfer is visible
            for r in rows:
                if r["kind"] != "chamfer":
                    continue
                for v in views:
                    for fc in r["c"]["faces"]:
                        for e in (_val(fc, "GetEdges") or []):
                            drw.ClearSelection2(True)
                            if v.SelectEntity(e, False):
                                r["view"], r["edge"] = v, e
                                break
                        if r.get("edge"):
                            break
                    if r.get("edge"):
                        break
                drw.ClearSelection2(True)
            rows = [r for r in rows if r["view"] is not None]

            # ---- dimension plan: which sides of which view carry dimensions
            ORD = 0.019
            bands = {v.Name: {"L": 0.0, "R": 0.0, "T": 0.0, "B": 0.0} for v in views}

            def band(v, k, partial=False, include_centers=True):
                """Room for one side's location dimensions in the chosen style."""
                if dimension_style == "ordinate":
                    return ORD + 0.004
                n = len(self._pd_levels([it for it in view_items[v.Name] if not it.get("bc")], k,
                                        include_centers=include_centers, partial_circles=partial))
                rows_n = (2 if n > 2 else 1) if dimension_style == "chain" else max(1, n - 1)
                step = 0.007 if k == 0 else 0.014          # vertical dims: rows a text width apart
                return 0.010 + step * (rows_n - 1) + (0.006 if k == 0 else 0.012)
            if dim_obs is not None:
                try:
                    from .. import dimplan
                    feats = []
                    ax_i = max(range(3), key=lambda j: abs(up[j]))
                    for i, pk in enumerate(pockets):
                        b = _val(pk["face"], "GetBox")
                        others = [j for j in range(3) if j != ax_i]
                        feats.append({"id": f"P{main_name.strip('*')}-{i + 1}", "type": "pocket",
                                      "center": [(b[j] + b[j + 3]) / 2 * 1000 for j in range(3)],
                                      "axis": ("+" if up[ax_i] > 0 else "-") + "xyz"[ax_i],
                                      "size": {"xyz"[j]: (b[j + 3] - b[j]) * 1000 for j in others},
                                      "depth": pk["depth"] * 1000})
                    dim_plan = dimplan.plan_dimensions(dim_obs, features=feats or None, style="house",
                                                       stock=stock_size or None, datums=datums,
                                                       unit="inch" if unit == "inch" else "mm")
                    warnings += [f"plan: {w}" for w in dim_plan.get("warnings", [])][:6]
                    hole_tables = self._pd_table_rows_out(dim_plan, rows)
                except Exception as ex:
                    warnings.append(f"dimension planner failed ({ex}); using baseline rows"
                                    + ("; the datum choice was not applied" if datums else ""))
                    dim_plan = None
                if dim_plan is None:
                    dimension_style = "baseline"
            plan_dims = []        # (view, kind, k, side)
            if dimension_style != "plan":
                hole_tables = []
            rows_in = {v.Name: any(r["view"] is v for r in rows) for v in views}
            if turned:
                ax = turned["axis"]
                R0 = main.ModelToViewTransform.ArrayData[0:9]
                k_ax = 0 if abs(ax[0] * R0[0] + ax[1] * R0[3] + ax[2] * R0[6]) > 0.9 else 1
                if k_ax == 0:
                    bands[main.Name]["T"] = band(main, 0, partial=True)
                    bands[main.Name]["B"] = 0.012
                    plan_dims.append((main, "ord", 0, "T"))
                else:
                    bands[main.Name]["L"] = band(main, 1, partial=True)
                    bands[main.Name]["R"] = 0.012
                    plan_dims.append((main, "ord", 1, "L"))
                plan_dims.append((main, "dia", k_ax, None))
                for pos, v in side_views.items():
                    its = view_items[v.Name]
                    if any(it["kind"] == "line" for it in its) or any(
                            it["kind"] == "circle" and math.dist(_foot(it["c3"], ax), turned["foot"]) > 1e-6 for it in its):
                        s1_, s2_ = {"right": ("T", "R"), "below": ("B", "L"), "left": ("T", "L"), "above": ("T", "L")}[pos]
                        bands[v.Name][s1_] = max(bands[v.Name][s1_], band(v, 0))
                        bands[v.Name][s2_] = max(bands[v.Name][s2_], band(v, 1))
                        plan_dims += [(v, "ord", 0, s1_), (v, "ord", 1, s2_)]
            elif dim_plan is not None:
                assigned = self._pd_plan_assign(dim_plan, [main] + list(side_views.values()), view_items,
                                                placed=_placed)
                for v in [main] + list(side_views.values()):
                    ds_ = assigned.get(v.Name) or []
                    for sd in "TBLR":
                        offs = [d.get("_extent_mm", d["offset_mm"]) for d in ds_ if d["_side"] == sd]
                        if offs:
                            bands[v.Name][sd] = max(bands[v.Name][sd], max(offs) / 1000 + 0.007)
                    if ds_:
                        plan_dims.append((v, "plan", None, None))
                # house style keeps the top of the main view free: hole callouts go there, on short
                # inclined leaders, instead of a column beyond the right-hand dimension rows
                top_rows = self._pd_top_rows(rows, main)
                for r in top_rows:
                    r["_top"] = True
                if top_rows:
                    # callouts sit right of any top-row dimensions, so they share the band with them
                    bands[main.Name]["T"] = max(bands[main.Name]["T"], 0.010 + sum(
                        r["lines"] * 0.0045 + 0.0045 for r in top_rows))
                self._pd_plan_assigned = assigned
                self._pd_plan_extent = {}
            else:
                xs = "B" if "above" in side_views else "T"
                ys = "R" if "left" in side_views else "L"
                bands[main.Name][xs] = band(main, 0)
                bands[main.Name][ys] = band(main, 1)
                plan_dims += [(main, "ord", 0, xs), (main, "ord", 1, ys)]
                for pos, v in side_views.items():
                    vertical = pos in ("below", "above")
                    k_depth = 1 if vertical else 0
                    n_lv = len(self._pd_levels(view_items[v.Name], k_depth, include_centers=rows_in[v.Name]))
                    if n_lv >= 2:
                        if vertical:
                            bands[v.Name]["L"] = 0.006 + (n_lv - 1) * 0.009
                            plan_dims.append((v, "base", 1, "L"))
                        else:
                            bands[v.Name]["T"] = 0.006 + (n_lv - 1) * 0.008
                            plan_dims.append((v, "base", 0, "T"))
                    if rows_in[v.Name]:
                        sd = {"below": "B", "above": "T", "right": "R", "left": "L"}[pos]
                        bands[v.Name][sd] = max(bands[v.Name][sd], band(v, 0 if vertical else 1))
                        plan_dims.append((v, "ord", 0 if vertical else 1, sd))

            # ---- layout & scale
            m, g_ = 0.012, 0.012
            top_free = H - 0.042
            tbx, tby = self._pd_title_block_box(drw, W, H)
            char_w = 0.002
            for r in rows:
                r["h"] = r["lines"] * 0.0045 + 0.0045
                r["w"] = r["chars"] * char_w + 0.014
            col_w = max([r["w"] for r in rows] + [0.03])
            note_lines = [n.strip().upper() for n in (notes or "").split("|") if n.strip()]
            if standard_note and not any("Y14.5" in n for n in note_lines):
                note_lines.insert(0, "INTERPRET DIMENSIONS AND TOLERANCES PER ASME Y14.5-2018.")
            if _into is None:
                note_lines += [n for n in auto_notes if n not in note_lines]
            wrapped = []
            for i, l in enumerate(note_lines):
                ls = textwrap.wrap(l, 48) or [""]
                wrapped.append(f"{i + 1}.  {ls[0]}")
                wrapped += [f"     {x}" for x in ls[1:]]
            notes_h = (len(wrapped) + 1) * 0.0057 if note_lines else 0
            notes_w = (max([len(x) for x in wrapped] + [6]) * char_w + 0.004) if note_lines else 0

            def sz(v):
                o = v.GetOutline
                return o[2] - o[0], o[3] - o[1]

            def set_scale(sc):
                for v in views:
                    v.UseSheetScale = 0
                    v.ScaleDecimal = sc
                drw.ForceRebuild3(False)

            set_scale(1.0)
            s1 = {v.Name: sz(v) for v in views}
            set_scale(0.5)
            s2 = {v.Name: sz(v) for v in views}

            def est(v, sc):
                (w1, h1), (w2, h2) = s1[v.Name], s2[v.Name]
                aw, ah = (w1 - w2) / 0.5, (h1 - h2) / 0.5
                return aw * sc + (w1 - aw), ah * sc + (h1 - ah)

            A_, Bv, Rv, Lv = (side_views.get(p) for p in ("above", "below", "right", "left"))
            bM = bands[main.Name]

            notes_at = [None]          # set when the notes go above the title block

            def geometry(sc):
                Mw, Mh = est(main, sc)
                # a side view only has to clear the main view's own band on its side; the bands of the
                # views above / below the main view reach out under or over it, where nothing else is
                colL, colR, rowT, rowB = bM["L"], bM["R"], bM["T"], bM["B"]
                colL_ab = max([colL] + [bands[v.Name]["L"] for v in (A_, Bv) if v])
                colR_ab = max([colR] + [bands[v.Name]["R"] for v in (A_, Bv) if v])
                rowT_lr = max([rowT] + [bands[v.Name]["T"] for v in (Rv, Lv) if v])
                rowB_lr = max([rowB] + [bands[v.Name]["B"] for v in (Rv, Lv) if v])
                left_blk = (bands[Lv.Name]["L"] + est(Lv, sc)[0] + g_) if Lv else 0
                right_blk = (g_ + est(Rv, sc)[0] + bands[Rv.Name]["R"]) if Rv else 0
                above_blk = (bands[A_.Name]["T"] + est(A_, sc)[1] + g_) if A_ else 0
                below_blk = (g_ + est(Bv, sc)[1] + bands[Bv.Name]["B"]) if Bv else 0
                x_ml = m + max(left_blk + colL, colL_ab)
                y_mt = top_free - max(above_blk + rowT, rowT_lr)
                return {"Mw": Mw, "Mh": Mh, "x_ml": x_ml, "y_mt": y_mt, "colL": colL, "colR": colR,
                        "rowT": rowT, "rowB": rowB,
                        "right": x_ml + Mw + max(colR + right_blk, colR_ab),
                        "bottom": y_mt - Mh - max(rowB + below_blk, rowB_lr)}

            def plan(sc, why=None):
                notes_at[0] = None
                G = geometry(sc)
                views_right, views_bottom = G["right"], G["bottom"]
                notes_top = m + notes_h + (g_ if note_lines else 0)
                fail = None
                if views_bottom < m:
                    fail = "views too tall"
                elif views_right > tbx - g_ and views_bottom < tby + g_:
                    fail = "views run into the title block"
                elif views_right > W - m:
                    fail = "views too wide"
                elif note_lines and views_bottom < notes_top and notes_w + m > m + 0.004:
                    # notes can sit just above the title block when the views stay left of it
                    if views_right < tbx - g_ and tby + g_ + notes_h < top_free - 0.06:
                        notes_at[0] = (tbx + 0.004, tby + g_ + notes_h)
                    else:
                        fail = "no room for notes under the views"
                if not fail and rows:
                    zones = []
                    cx = views_right + 0.016
                    if cx + col_w <= W - m:
                        floor = m if cx + col_w <= tbx - g_ else \
                            tby + g_ + (notes_h + g_ if notes_at[0] else 0)   # notes above the title block
                        zones.append([cx, top_free + 0.004, floor])
                    zx = m + (notes_w + g_ if note_lines else 0)
                    if zx + col_w <= tbx - g_ and views_bottom - g_ - 0.004 > m:
                        zones.append([zx, views_bottom - g_ - 0.004, m])
                    if zones and zones[0][0] + 2 * col_w <= W - m:
                        z = zones[0]
                        zones.append([z[0] + col_w, z[1], z[2]])
                    placed, zi = [], 0
                    side_rows = [r for r in rows if not r.get("_top")]
                    for r in side_rows:
                        while zi < len(zones) and zones[zi][1] - r["h"] < zones[zi][2]:
                            zi += 1
                        if zi >= len(zones):
                            fail = "callouts don't fit"
                            break
                        placed.append((zones[zi][0], zones[zi][1], zones[zi][2]))
                        zones[zi][1] -= r["h"]
                    if not fail:
                        for r in rows:
                            if r.get("_top"):
                                r["pos"] = r.get("xy", (0.0, 0.0))     # set above the view later
                        for r, p in zip(side_rows, placed):
                            r["pos"] = p[:2]
                            r["zfloor"] = p[2]
                if why is not None and fail:
                    why.append(f"{sc:g}: {fail}" + (f" (right {views_right:.3f}, bottom {views_bottom:.3f}, tb {tbx:.3f},{tby:.3f}, colR {G['colR']:.3f}, rowB {G['rowB']:.3f})" if os.environ.get("SWMCP_DEBUG_LAYOUT") else ""))
                return None if fail else G

            # rows ordered by target height (initial placement keeps views in the same order)
            def target_xy(r):
                v = r["view"]
                f = self._to_sheet(v)
                if r["kind"] in ("hw", "hole"):
                    return max((f(h["foot"]) for h in r["g"]["holes"]), key=lambda p: (p[1], p[0]))
                if r["kind"] in ("radius", "diaarc"):
                    return max((it["cs"] for it in r["items"]), key=lambda p: (p[1], p[0]))
                if r["kind"] == "pocket":
                    b = _val(r["p"]["face"], "GetBox")
                    return f(((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2))
                try:
                    cp = r["edge"].GetClosestPointOn(0, 0, 0)
                    return f(tuple(cp[:3]))
                except Exception:
                    o = v.GetOutline
                    return (o[2], o[3])
            for r in rows:
                r["xy"] = target_xy(r)
            rows.sort(key=lambda r: -r["xy"][1])

            chosen, G, reasons = (float(scale) if scale else None), None, []
            if chosen:
                G = plan(chosen, reasons)
            else:
                for sc in _SCALES:
                    G = plan(sc, reasons)
                    if G:
                        chosen = sc
                        break
            if os.environ.get("SWMCP_DEBUG_LAYOUT"):
                warnings.append(f"DEBUG layout reasons={reasons} s1={s1} s2={s2} bands={bands} W,H={W},{H}")
            if G is None:
                chosen = chosen or _SCALES[-1]
                warnings.append("Layout did not fit cleanly (" + "; ".join(reasons[:4]) + f"; bands {bands[main.Name]}); check the sheet")
                G = geometry(chosen)
                yy = top_free
                for r in rows:
                    r["pos"] = (G["right"] + 0.016, yy)
                    yy -= r["h"]
            set_scale(chosen)

            # place views (projected views follow their parent's alignment)
            Mw, Mh = sz(main)
            mx, my = G["x_ml"] + Mw / 2, G["y_mt"] - Mh / 2
            main.Position = _P(mx, my)
            if A_:
                w, h = sz(A_)
                A_.Position = _P(mx, G["y_mt"] + G["rowT"] + g_ + h / 2)
            if Bv:
                w, h = sz(Bv)
                Bv.Position = _P(mx, G["y_mt"] - Mh - G["rowB"] - g_ - h / 2)
            if Rv:
                w, h = sz(Rv)
                Rv.Position = _P(G["x_ml"] + Mw + G["colR"] + g_ + w / 2, my)
            if Lv:
                w, h = sz(Lv)
                Lv.Position = _P(G["x_ml"] - G["colL"] - g_ - w / 2, my)
            drw.ForceRebuild3(False)

            # isometric in leftover space
            if iso is not None:
                iso.UseSheetScale = 0
                used_right = max([r["pos"][0] + col_w for r in rows if r["pos"][1] > tby] + [0])
                vo = [v.GetOutline for v in views]
                vr = max(o[2] for o in vo) + (bands[Rv.Name]["R"] if Rv else G["colR"])
                vb = min(o[1] for o in vo)
                boxes_ = [(max(used_right, vr + 0.016) + 0.004,
                           tby + g_ + (notes_h + g_ if notes_at[0] else 0), W - m, top_free),
                          (m + (notes_w + g_ if note_lines else 0), m, tbx - g_, vb - 0.02)]
                iso.ScaleDecimal = 1.0
                drw.ForceRebuild3(False)
                i1 = sz(iso)
                iso.ScaleDecimal = 0.5
                drw.ForceRebuild3(False)
                i2 = sz(iso)
                aw, ah = (i1[0] - i2[0]) / 0.5, (i1[1] - i2[1]) / 0.5
                best = None
                for box in boxes_:
                    if box[2] - box[0] < 0.025 or box[3] - box[1] < 0.025:
                        continue
                    for sc in _SCALES:
                        iw, ih = aw * sc + i1[0] - aw, ah * sc + i1[1] - ah
                        if sc <= chosen and iw <= box[2] - box[0] and ih <= box[3] - box[1]:
                            if best is None or sc > best[0]:
                                best = (sc, box, max(iw, ih))
                            break
                if best and (not iso_auto or best[2] >= 0.045):
                    iso.ScaleDecimal = best[0]
                    drw.ForceRebuild3(False)
                    b = best[1]
                    iso.Position = _P((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
                else:
                    self._pd_delete_view(drw, iso)
                    iso = None
            drw.ForceRebuild3(False)
            view_items = {v.Name: self._pd_view_items(v) for v in views}

            # ---- move callout rows down toward their targets (shorter leaders), zone by zone
            for r in rows:
                r["xy"] = target_xy(r)
            zones_used = {}
            for r in rows:
                if r.get("_top") or "pos" not in r:
                    continue
                zones_used.setdefault(r["pos"][0], []).append(r)
            for zx, zr in zones_used.items():
                top = zr[0]["pos"][1]
                floor = min(r.get("zfloor", r["pos"][1] - r["h"]) for r in zr)
                cur, new = top, []
                for i, r in enumerate(zr):
                    rest = sum(q["h"] for q in zr[i:])
                    want = min(cur, r["xy"][1] + r["h"] / 2)
                    want = max(want, floor + rest)          # leave room for the rows below
                    new.append(want)
                    cur = want - r["h"]
                for r, yv in zip(zr, new):
                    r["pos"] = (zx, yv)

            bc_feet = [h["foot"] for g in groups if g.get("bolt_circle") and g["bolt_circle"].get("equal")
                       and g["count"] >= 3 for h in g["holes"]]
            for v in views:
                f = self._to_sheet(v)
                vd = self._view_dir(v)
                pts = [f(ft) for ft in bc_feet]
                for it in view_items[v.Name]:
                    if it["kind"] == "circle" and any(math.dist(it["cs"], q) < 1e-5 for q in pts):
                        it["bc"] = True

            # cross holes have no circular edge to dimension to: put a sketch point at the centre
            for r in rows:
                if r["kind"] not in ("hw", "hole"):
                    continue
                v = r["view"]
                f = self._to_sheet(v)
                for h in r["g"]["holes"]:
                    c_s = f(h["foot"])
                    if any(it["kind"] == "circle" and math.dist(it["cs"], c_s) < 1e-5 for it in view_items[v.Name]):
                        continue
                    if r["g"].get("bolt_circle") and r["g"]["bolt_circle"].get("equal") and r["g"]["count"] >= 3:
                        continue
                    try:
                        drw.ActivateView(v.Name)
                        q = self._pd_sketch_xy(v, h["foot"])
                        pt = drw.SketchManager.CreatePoint(q[0], q[1], 0)
                        if pt:
                            view_items[v.Name].append({"kind": "circle", "sk": pt, "e": None, "r": h["dia"] / 2,
                                                       "c3": h["foot"], "cs": c_s,
                                                       "cm": self._to_view_sketch(v)(h["foot"])})
                    except Exception as ex:
                        warnings.append(f"hole centre point failed: {ex}")
            drw.ClearSelection2(True)

            # bolt circles: centreline circle, its centre is what gets located
            n_bc = 0
            for r in rows:
                g = r.get("g")
                if r["kind"] != "hole" or not g or not g.get("bolt_circle") or not g["bolt_circle"].get("equal") \
                        or g["count"] < 3:
                    continue
                v = r["view"]
                bc = g["bolt_circle"]
                try:
                    drw.ActivateView(v.Name)
                    cx_, cy_ = self._pd_sketch_xy(v, bc["center"])
                    seg = drw.SketchManager.CreateCircleByRadius(cx_, cy_, 0, bc["dia"] / 2)
                    if seg:
                        drw.ClearSelection2(True)
                        seg.Select4(False, _nothing())
                        drw.SetLineStyle("CENTER")
                        drw.ClearSelection2(True)
                        n_bc += 1
                        view_items[v.Name].append({"kind": "circle", "sk": seg, "e": None, "r": bc["dia"] / 2,
                                                   "c3": bc["center"], "cs": self._to_sheet(v)(bc["center"]),
                                                   "cm": self._to_view_sketch(v)(bc["center"])})
                except Exception as ex:
                    warnings.append(f"bolt circle centreline failed: {ex}")
            drw.ClearSelection2(True)

            placed_chamfers = set()
            # ---- dimensions
            made = {"dimensions": [], "notes": []}
            for v, kind, k, side in plan_dims:
                o = v.GetOutline
                its = view_items[v.Name]
                try:
                    if kind == "ord":
                        lv = self._pd_levels([it for it in its if not it.get("bc")], k, include_centers=True,
                                             partial_circles=bool(turned) and v is main)
                        if dimension_style == "ordinate":
                            place = {"T": o[3] + 0.007, "B": o[1] - 0.007, "L": o[0] - 0.007,
                                     "R": o[2] + 0.007}[side]
                            made["dimensions"] += self._pd_ordinate(drw, v, lv, k, place, unit,
                                                                    "hi" if side in ("T", "R") else "lo")
                        else:
                            made["dimensions"] += self._pd_rows(drw, v, lv, k, side, unit,
                                                                chain=dimension_style == "chain")
                    elif kind == "base":
                        lv = self._pd_levels(its, k, include_centers=rows_in[v.Name])
                        place = o[0] - 0.010 if k == 1 else o[3] + 0.009
                        made["dimensions"] += self._pd_baseline(drw, v, lv, k, place, unit)
                    elif kind == "dia":
                        made["dimensions"] += self._pd_diameters(drw, v, its, cyls, turned, k, unit)
                    elif kind == "plan":
                        got, miss = self._pd_plan_place(drw, v, its, self._pd_plan_assigned.get(v.Name, []), unit, _placed)
                        made["dimensions"] += got
                        warnings += miss
                except Exception as ex:
                    warnings.append(f"{kind} dimensions in {v.Name} failed: {ex}")

            if dim_plan is not None:
                o = main.GetOutline
                tdims = [d for d in self._pd_plan_assigned.get(main.Name, []) if d["_side"] == "T"]
                y0 = o[3] + 0.008
                x_free = max([e for (vn, sd), (_, e) in getattr(self, "_pd_plan_extent", {}).items()
                              if vn == main.Name and sd == "T"] + [-1.0])
                # every main-view callout goes above the view, stacked so that leaders don't cross:
                # the leftmost target gets the highest line, each text starts right of its target
                tops = sorted((r for r in rows if r.get("_top")), key=lambda r: r["xy"][0])
                t_lo = min([e[0] for (vn, sd), e in getattr(self, "_pd_plan_extent", {}).items()
                            if vn == main.Name and sd == "T"] + [1e9])
                t_top = o[3] + (max(d.get("_extent_mm", d["offset_mm"]) for d in tdims) / 1000 + 0.006 if tdims else 0.0)
                # each text starts just right of its own target; the leftmost target gets the highest
                # line, so the leaders run side by side; text over the top-row dimensions goes above them
                yy = y0 + sum(r["h"] for r in tops)
                for r in tops:
                    hx = r["xy"][0]
                    if r["kind"] in ("hw", "hole"):
                        hx = self._to_sheet(main)(max(r["g"]["holes"], key=lambda h: self._to_sheet(main)(h["foot"])[1])["foot"])[0]
                    x0 = hx + 0.006
                    y_ = yy
                    if tdims and x0 < x_free + 0.004 and x0 + r.get("w", 0.03) > t_lo:
                        y_ = max(yy, t_top + r["h"])
                    r["pos"] = (x0 + r.get("w", 0.03) / 2, y_)
                    yy -= r["h"]

            # ---- callouts
            for r in rows:
                cx, y = r["pos"]
                v = r["view"]
                drw.ClearSelection2(True)
                try:
                    if r["kind"] in ("hw", "hole"):
                        f = self._to_sheet(v)
                        cands = sorted(r["g"]["holes"], key=lambda hh: math.dist(f(hh["foot"]), (cx, y)))
                        e = next((x for x in (self._pd_hole_edge(v, hh) for hh in cands) if x is not None), None)
                        if e is None or not v.SelectEntity(e, False):
                            warnings.append("Could not attach a hole callout")
                            continue
                        if r["kind"] == "hole":
                            hc = None
                            try:
                                hc = drw.AddHoleCallout2(cx, y - 0.0045, 0)
                            except Exception:
                                hc = None
                            if hc:
                                # the count and THRU are not filled in for cut holes: add them to the
                                # callout's prefix / suffix; the diameter stays tied to the model
                                n_ = r["g"].get("count") or len(r["g"].get("holes", []))
                                try:
                                    if n_ > 1:
                                        hc.SetText(1, f"{n_}X <MOD-DIAM>")
                                    if r["g"].get("thru") and "THRU" not in (hc.GetText(2) or ""):
                                        hc.SetText(2, " THRU")
                                except Exception:
                                    pass
                                made["notes"].append("hole callout")
                                continue
                            warnings.append("typed hole callout: SolidWorks made no callout for a plain hole")
                            drw.ClearSelection2(True)
                            v.SelectEntity(e, False)
                        if r["kind"] == "hw":
                            hc = None
                            try:
                                hc = drw.AddHoleCallout2(cx, y - 0.0045, 0)
                            except Exception:
                                hc = None
                            if hc:
                                made["notes"].append("hole callout")
                                if r["g"].get("thru"):
                                    self._pd_callout_thru(v, hc)
                            else:
                                # SolidWorks only makes callouts from circular edges; write one instead
                                import re
                                nm = re.sub(r"\d+$", "", r["g"].get("feat") or "").strip().upper()
                                txt = self._callout_text(r["g"], unit) + (f"\n{nm}" if nm else "")
                                drw.ClearSelection2(True)
                                v.SelectEntity(e, False)
                                n = drw.InsertNote(txt)
                                if n:
                                    n.GetAnnotation.SetPosition2(cx, y, 0)
                                    made["notes"].append(n.GetName)
                        else:
                            n = drw.InsertNote(r["text"])
                            if n:
                                n.GetAnnotation.SetPosition2(cx, y, 0)
                                made["notes"].append(n.GetName)
                    elif r["kind"] == "radius":
                        it = min(r["items"], key=lambda it: math.dist(it["cs"], (cx, y)))
                        if not v.SelectEntity(it["e"], False):
                            continue
                        dd = drw.AddRadialDimension2(cx + 0.008, y - 0.0022, 0)
                        if dd:
                            self._style_dim(dd, unit, prefix=r["prefix"], below=r.get("below"),
                                            precision=self._auto_decimals(r["r"], unit, dec2))
                            made["dimensions"].append(dd.GetNameForSelection)
                    elif r["kind"] == "diaarc":
                        it = min(r["items"], key=lambda it: math.dist(it["cs"], (cx, y)))
                        if not v.SelectEntity(it["e"], False):
                            continue
                        dd = drw.AddDiameterDimension2(cx + 0.008, y - 0.0022, 0)
                        if dd:
                            self._style_dim(dd, unit, prefix=r["prefix"])
                            made["dimensions"].append(dd.GetNameForSelection)
                    elif r["kind"] == "pocket":
                        # the leader starts at the pocket edge nearest its note, so it stays short and
                        # doesn't cross the part to reach the far side of the pocket
                        f_ = self._to_sheet(v)

                        def e_dist(e):
                            try:
                                cp = list(_val(e, "GetCurveParams2"))[:6]
                                q = f_(tuple((cp[i] + cp[i + 3]) / 2 for i in range(3)))
                                return math.dist(q, (cx, y))
                            except Exception:
                                return 1e9
                        if any(v.SelectEntity(e, False) for e in sorted(r["p"]["edges"], key=e_dist)):
                            n = drw.InsertNote(r["text"])
                            if n:
                                n.GetAnnotation.SetPosition2(cx, y, 0)
                                made["notes"].append(n.GetName)
                    elif r["kind"] == "chamfer":
                        if v.SelectEntity(r["edge"], False):
                            n = drw.InsertNote(r["text"])
                            if n:
                                n.GetAnnotation.SetPosition2(cx, y, 0)
                                made["notes"].append(n.GetName)
                                placed_chamfers.add(r["text"])
                except Exception as ex:
                    warnings.append(f"{r['kind']} callout failed: {ex}")
            drw.ClearSelection2(True)

            # ---- hole tables (planner): top-left just right of everything placed so far, above the
            # title block; the checker counts tabled holes as sized and located
            for tv, org, mc, two in hole_tables:
                try:
                    xs = [o[2] for o in (v.GetOutline for v in views)]
                    xs += [r["pos"][0] + r.get("w", 0.03) / 2 for r in rows if "pos" in r]
                    tx = max(xs) + 0.015
                    tb_top = tby + g_ + (notes_h + g_ if note_lines and notes_at[0] else 0)
                    # will it fit here? one-line rows, ~90 mm wide parts (two-line rows only make it worse)
                    cols = max(int((W - m - tx + 0.006) / 0.096), 0)
                    per = (top_free - (tb_top if tx + 0.09 > tbx else m) - 0.0068) / 0.0068
                    n_h = len({(round(c[0], 4), round(c[1], 4), round(c[2], 4)) for c in mc})
                    if cols * per < n_h * (1.6 if two else 1.0):
                        sh2 = self._pd_table_on_sheet2(drw, model_path, main_name, main, tv, org, mc, two,
                                                       W, H, m, g_, top_free, tbx, tby, warnings,
                                                       fmt_path=os.path.splitext(tmpl)[0] + ".SLDDRT")
                        if sh2:
                            note_lines.append(f"FOR HOLE SIZES AND LOCATIONS SEE HOLE TABLE, {sh2.upper()}.")
                            wrapped.append(f"{len(note_lines)}.  {note_lines[-1]}")
                            continue
                    boxes = self._pd_hole_tables(drw, tv, org, tx, top_free, W - m, tbx, tb_top, m, warnings,
                                                 model_centers=mc, two_line=two)
                    if iso is not None and boxes:
                        io = iso.GetOutline
                        if any(io[0] < b[2] and b[0] < io[2] and io[1] < b[3] and b[1] < io[3] for b in boxes):
                            if iso_auto:
                                self._pd_delete_view(drw, iso)
                                iso = None
                            else:
                                warnings.append("the isometric view overlaps the hole table")
                except Exception as ex:
                    warnings.append(f"hole table failed: {ex}")

            # ---- notes, lower left
            if note_lines:
                txt = "NOTES:\n" + "\n".join(wrapped)
                n = drw.InsertNote(txt.replace("Ø", "<MOD-DIAM>"))
                if n:
                    n.GetAnnotation.SetPosition2(*(notes_at[0] or (m + 0.004, m + notes_h)), 0)
                    made["notes"].append(n.GetName)

            # ---- title block & revision (sheet 1 only: later sheets share the properties)
            if _into is None:
                self._fill_title(drw, model, drawn_by=drawn_by, drawn_date=drawn_date, description=description,
                                 material=material, stock_size=stock_size, sponsor=sponsor, project=project,
                                 part_number=part_number, revision=revision, tolerance_x=tolerance_x)
            if revision and _into is None:
                self._add_rev_row(drw, revision, revision_description or "")
            drw.ForceRebuild3(False)

            from fractions import Fraction
            fr = Fraction(chosen).limit_denominator(100)
            sc_txt = f"{fr.numerator}:{fr.denominator}"
            vnames = [v.Name for v in views] + ([iso.Name] if iso is not None else [])
            summary = {
                "model_path": model_path, "view_sheet": view_sheet,
                "drawing": drw.GetTitle, "views": vnames, "scale": sc_txt, "main_view": main_name.strip("*"),
                "side_views": list(side_views.keys()),
                "part_type": "turned" if turned else "prismatic",
                "holes": [{"count": g["count"], "diameter": self._fmt(g["dia"], unit),
                           "hole_wizard": g["hw"], "feature": g.get("feat")} for g in groups],
                "pockets": [self._fmt(p["depth"], unit) + " deep" for p in pockets],
                "radius_groups": [r["prefix"] + self._fmt(r["r"], unit) + (" " + r["below"] if r.get("below") else "")
                                  for r in rows if r["kind"] == "radius"],
                "chamfers": [r["text"].replace("<MOD-DEG>", "°") for r in rows if r["kind"] == "chamfer"],
                "dimensions": len(made["dimensions"]), "callouts": len(made["notes"]),
                "warnings": warnings,
                # share of the sheet width the main view takes (small: the sheet is too small for the part)
                "main_fill": round((main.GetOutline[2] - main.GetOutline[0]) / W, 3),
                "template": tmpl, "main_orient": main_name, "scale_decimal": chosen,
                "callout_texts": sorted(placed_chamfers),
                "side_orients": [self._pd_orient_name(v) for v in side_views.values()],
            }
            summary.update(_plan_summary(dim_plan))
            if datums and dim_plan is None and not any("datum choice was not applied" in w for w in warnings):
                warnings.append("datums apply to the planned dimensions (dimension_style plan) only; "
                                "the datum choice was not applied")
            if opened_here:
                # we opened the part only to draw it: close its window (the drawing keeps it loaded)
                try:
                    self._close_doc(model)          # the guard refuses anything not opened here
                    self._sw_app.ActivateDoc3(drw.GetTitle, False, 0, _byref_int())
                except Exception:
                    pass
            if check and hasattr(self, "fix_drawing"):
                fx = self.fix_drawing(passes=2)
                if fx.get("success"):
                    d = fx["data"]
                    summary["check"] = {"score": d["score"], "scores": d["scores"], "moved": len(d["moved"]),
                                        "center_marks_added": d["center_marks_added"],
                                        "issues": [i["message"] for i in d["issues"]],
                                        "empty_title_fields": len(d["reminders"])}
                    if d["issues"]:
                        warnings.append(f"rule check {d['score']}/100: " + "; ".join(i["message"] for i in d["issues"][:4]))
            return self._result(True,
                f"Drawing {drw.GetTitle}: {summary['part_type']} part, main view {summary['main_view']}"
                + (f" + {', '.join(summary['side_views'])} view(s)" if side_views else "")
                + f" at {sc_txt}, {len(made['dimensions'])} dimensions, {len(made['notes'])} callouts/notes"
                + (f". Warnings: {'; '.join(warnings)}" if warnings else "")
                + "".join(f". Datum question: {q['question']} Options: {', '.join(q['options'])} "
                          f"(used: {q['options'][q['chosen'] or 0] if q['options'] else '?'}); "
                          f"redraw with datums to choose" for q in summary["datum_questions"])
                + ". Export a PDF with export_file and check it.",
                SwErrors.swSuccess, summary)
        except Exception as e:
            logger.error(f"Detailed drawing error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def _pd_diameters(self, drw, view, items, cyls, turned, k_ax, unit):
        """Turned parts: one linear Ø dimension per outer diameter, at the middle of its step."""
        ax = turned["axis"]
        f = self._to_sheet(view)
        made, done = [], []
        steps = sorted([c for c in cyls if not c["concave"] and c["cov"] >= 0.6 * TWO_PI and _par(c["axis"], ax)
                        and math.dist(c["foot"], turned["foot"]) < 1e-6], key=lambda c: c["lo"])
        for c in steps:
            if any(abs(c["r"] - r) < 1e-9 for r in done):
                continue
            ecs = [it for it in items if it["kind"] == "edgecircle" and abs(it["r"] - c["r"]) < 1e-9
                   and math.dist(_foot(it["c3"], ax), turned["foot"]) < 1e-6]
            if not ecs:
                continue
            mid = f(tuple(c["foot"][i] + (c["lo"] + c["hi"]) / 2 * ax[i] for i in range(3)))
            drw.ClearSelection2(True)
            if not view.SelectEntity(ecs[0]["e"], False):
                continue
            dd = drw.AddVerticalDimension2(mid[0], mid[1], 0) if k_ax == 0 else drw.AddHorizontalDimension2(mid[0], mid[1], 0)
            drw.ClearSelection2(True)
            if dd:
                self._style_dim(dd, unit, prefix="<MOD-DIAM>")
                made.append(dd.GetNameForSelection)
                done.append(c["r"])
        return made
