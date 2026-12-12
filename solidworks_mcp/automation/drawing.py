"""
Drawing Operations (SolidWorks 2026)
------------------------------------
Hole/feature analysis, automatic detailing (views, dimensions, hole callouts,
centerlines, notes, title block, revision), plus editing primitives to refine
a drawing: add/edit/move/delete dimensions and notes, section views,
centerline circles, title block and revision table.

Sheet positions are in millimetres from the sheet's lower-left corner.
Model points are in the tool unit (default mm) in the PART's coordinates.
Every API call here was verified on SolidWorks 2026 (v34) before being added.
"""

import os
import math
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

IN = 0.0254


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _byref_int():
    return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


def _val(obj, name, *args):
    """Read a COM member that may be a property or a method (non-COM return values only)."""
    a = getattr(obj, name)
    return a(*args) if callable(a) and not hasattr(a, "_oleobj_") else a


_DRW_UNIT_M = {"mm": 0.001, "cm": 0.01, "m": 1.0, "inch": 0.0254, "ft": 0.3048}


class DrawingOperations:
    """Mixin: drawing detailing and editing."""

    # ==================================================================
    # Generic helpers
    # ==================================================================

    def _active_drawing(self):
        doc, err = self.get_active_doc()
        if err:
            return None, err
        if doc.GetType != 3:
            return None, self._result(False, "Active document is not a drawing", SwErrors.swFeatureError)
        return doc, None

    def _views(self, drw) -> List:
        out, v = [], drw.GetFirstView.GetNextView
        while v is not None:
            out.append(v)
            v = v.GetNextView
        return out

    def _view(self, drw, name: Optional[str]):
        views = self._views(drw)
        if not views:
            return None
        if not name:
            return views[0]
        for v in views:
            if v.Name.lower() == name.lower():
                return v
        return None

    def _to_sheet(self, view):
        """Return f(model_point_m) -> (sheet_x_m, sheet_y_m)."""
        T = view.ModelToViewTransform.ArrayData
        R, s = T[0:9], T[12]

        def f(p):
            return ((p[0] * R[0] + p[1] * R[3] + p[2] * R[6]) * s + T[9],
                    (p[0] * R[1] + p[1] * R[4] + p[2] * R[7]) * s + T[10])
        return f

    def _to_view_sketch(self, view):
        """Return f(model_point_m) -> view-sketch coords (model units, view axes)."""
        T = view.ModelToViewTransform.ArrayData
        R = T[0:9]

        def f(p):
            return (p[0] * R[0] + p[1] * R[3] + p[2] * R[6],
                    p[0] * R[1] + p[1] * R[4] + p[2] * R[7])
        return f

    def _view_dir(self, view):
        """Model-space direction pointing out of the sheet toward the viewer."""
        R = view.ModelToViewTransform.ArrayData[0:9]
        return (R[2], R[5], R[8])

    def _visible_edges(self, view):
        return list(view.GetVisibleEntities2(_nothing(), 1) or [])

    def _nearest_view_edge(self, view, p_m, kind: str = None):
        """Nearest visible edge of a view to a model point. kind: None|'circle'|'line'."""
        best, bd = None, float("inf")
        for e in self._visible_edges(view):
            try:
                c = e.GetCurve
                if kind == "circle" and not _val(c, "IsCircle"):
                    continue
                if kind == "line" and not _val(c, "IsLine"):
                    continue
                cp = e.GetClosestPointOn(*p_m)
                d = math.dist(p_m, tuple(cp[:3]))
            except Exception:
                continue
            if d < bd:
                best, bd = e, d
        return best, bd

    def _lin_unit(self, drw) -> str:
        try:
            return {0: "mm", 1: "cm", 2: "m", 3: "inch", 4: "ft"}.get(drw.LengthUnit, "mm")
        except Exception:
            return "mm"

    def _fmt(self, meters: float, unit: str, decimals: int = None) -> str:
        """Format a length for drawing text in the drawing's unit (inch: no leading zero)."""
        if unit == "inch":
            v = meters / IN
            d = 3 if decimals is None else decimals
            s = f"{v:.{d}f}"
            return s[1:] if s.startswith("0.") else s
        v = meters / _DRW_UNIT_M.get(unit, 0.001)
        if unit == "ft":
            d = 3 if decimals is None else decimals
        else:
            d = (1 if abs(v - round(v)) > 1e-6 else 0) if decimals is None else decimals
        return f"{v:.{d}f}"

    def _auto_decimals(self, meters: float, unit: str, minimum: int = 0) -> int:
        v = meters / _DRW_UNIT_M.get(unit, 0.001)
        lo = max(1 if unit == "inch" else 0, minimum)
        hi = {"inch": 3, "ft": 4, "m": 4, "cm": 3}.get(unit, 2)
        for d in range(lo, hi + 1):
            if abs(round(v, d) - v) < 1e-6:
                return d
        return hi

    def _style_dim(self, dd, unit, precision=None, tol_plus=None, tol_minus=None,
                   prefix=None, suffix=None, above=None, below=None, tool_unit=None):
        """Apply precision / tolerance / text to a DisplayDimension."""
        dim = dd.GetDimension2(0)
        val = abs(dim.SystemValue)
        has_tol = tol_plus is not None or tol_minus is not None
        if has_tol:
            tol = dim.Tolerance
            tol.Type = 2  # bilateral
            plus = self._units.to_meters(tol_plus or 0, tool_unit)
            minus = self._units.to_meters(tol_minus or 0, tool_unit)
            tol.SetValues(-abs(minus), abs(plus))
        if precision is None:
            precision = self._auto_decimals(val, unit, 3 if (has_tol and unit == "inch") else 0)
        dd.SetPrecision3(int(precision), int(precision), int(precision), int(precision))
        if prefix is not None:
            dd.SetText(1, prefix)
        if suffix is not None:
            dd.SetText(2, suffix)
        if above is not None:
            dd.SetText(3, above)
        if below is not None:
            dd.SetText(4, below)

    def _mm(self, v):
        return v / 1000.0

    def _sheet_tbx(self, drw):
        return 0.545 * drw.GetCurrentSheet.GetProperties2[5]

    # ==================================================================
    # Part analysis
    # ==================================================================

    def _hole_features(self, model) -> List[Dict]:
        """Coaxial cylindrical-hole stacks (plain or counterbored), with depth and thru flag."""
        cyls = []
        for body in (model.GetBodies2(0, True) or []):
            for f in body.GetFaces():
                s = f.GetSurface
                if not _val(s, "IsCylinder") or not f.FaceInSurfaceSense:  # True = hole
                    continue
                p = s.CylinderParams
                axis = tuple(p[3:6])
                n = math.sqrt(sum(a * a for a in axis)) or 1
                axis = tuple(a / n for a in axis)
                # extent along axis from face box corners
                box = _val(f, "GetBox")
                corners = [(x, y, z) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])]
                proj = [sum(c[i] * axis[i] for i in range(3)) for c in corners]
                lo, hi = min(proj), max(proj)
                # blind if an end is closed by a disc (area ~ pi r^2) or a cone
                blind = False
                for e in (_val(f, "GetEdges") or []):
                    try:
                        for af in (_val(e, "GetTwoAdjacentFaces2") or []):
                            if af is None or af.IsSame(f):
                                continue
                            asurf = af.GetSurface
                            if _val(asurf, "IsCone"):
                                blind = True
                            elif _val(asurf, "IsPlane") and abs(af.GetArea - math.pi * p[6] ** 2) < 0.02 * math.pi * p[6] ** 2:
                                blind = True
                    except Exception:
                        pass
                # axis point (projected to plane through origin perpendicular to axis)
                o = p[0:3]
                t = sum(o[i] * axis[i] for i in range(3))
                foot = tuple(o[i] - t * axis[i] for i in range(3))
                cyls.append({"r": p[6], "axis": axis, "foot": foot, "lo": lo, "hi": hi,
                             "depth": hi - lo, "blind": blind, "face": f})
        # merge coaxial cylinders (same axis line) into one hole feature
        feats = []
        for c in sorted(cyls, key=lambda c: c["r"]):
            for h in feats:
                if (abs(abs(sum(h["axis"][i] * c["axis"][i] for i in range(3))) - 1) < 1e-6
                        and math.dist(h["foot"], c["foot"]) < 1e-6):
                    h["cyls"].append(c)
                    break
            else:
                feats.append({"axis": c["axis"], "foot": c["foot"], "cyls": [c]})
        out = []
        for h in feats:
            cs = sorted(h["cyls"], key=lambda c: c["r"])
            main = cs[0]
            lo = min(c["lo"] for c in cs)
            hi = max(c["hi"] for c in cs)
            cb = cs[-1] if len(cs) > 1 else None
            # center point: on the axis at the hole's top end
            ax = h["axis"]
            center = tuple(h["foot"][i] + hi * ax[i] for i in range(3))
            out.append({
                "dia": 2 * main["r"], "thru": not main["blind"], "depth": hi - lo,
                "cbore_dia": 2 * cb["r"] if cb else None, "cbore_depth": cb["depth"] if cb else None,
                "axis": ax, "center": center, "foot": h["foot"], "face": main["face"],
            })
        return out

    def _group_holes(self, holes: List[Dict]) -> List[Dict]:
        """Group identical holes; detect equally spaced bolt circles."""
        def sig(h):
            return (round(h["dia"], 7), h["thru"], round(h["depth"], 7) if not h["thru"] else 0,
                    round(h["cbore_dia"] or 0, 7), round(h["cbore_depth"] or 0, 7),
                    tuple(round(abs(a), 6) for a in h["axis"]))
        groups: Dict = {}
        for h in holes:
            groups.setdefault(sig(h), []).append(h)
        out = []
        for members in groups.values():
            sub = [members]
            # split one size into separate bolt circles by radius from the common centroid
            if len(members) >= 3:
                ax = members[0]["axis"]
                # centroid of feet
                cx = tuple(sum(m["foot"][i] for m in members) / len(members) for i in range(3))
                by_r: Dict = {}
                for m in members:
                    by_r.setdefault(round(math.dist(m["foot"], cx), 6), []).append(m)
                # if radii split into rings that each share the centroid, treat each ring separately
                if len(by_r) > 1 and all(len(v) >= 3 for v in by_r.values()):
                    sub = list(by_r.values())
            for ms in sub:
                g = {"holes": ms, "count": len(ms), "dia": ms[0]["dia"], "thru": ms[0]["thru"],
                     "depth": ms[0]["depth"], "cbore_dia": ms[0]["cbore_dia"],
                     "cbore_depth": ms[0]["cbore_depth"], "axis": ms[0]["axis"], "bolt_circle": None}
                if len(ms) >= 3:
                    c = tuple(sum(m["foot"][i] for m in ms) / len(ms) for i in range(3))
                    rs = [math.dist(m["foot"], c) for m in ms]
                    if max(rs) - min(rs) < 1e-5 and rs[0] > 1e-6:
                        # equal spacing?
                        ax = ms[0]["axis"]
                        ref = tuple(ms[0]["foot"][i] - c[i] for i in range(3))
                        crossv = (ax[1] * ref[2] - ax[2] * ref[1], ax[2] * ref[0] - ax[0] * ref[2], ax[0] * ref[1] - ax[1] * ref[0])
                        angs = []
                        for m in ms:
                            v = tuple(m["foot"][i] - c[i] for i in range(3))
                            angs.append(math.atan2(sum(v[i] * crossv[i] for i in range(3)),
                                                   sum(v[i] * ref[i] for i in range(3))) % (2 * math.pi))
                        angs.sort()
                        gaps = [(angs[(i + 1) % len(angs)] - angs[i]) % (2 * math.pi) for i in range(len(angs))]
                        eq = max(gaps) - min(gaps) < 1e-4
                        g["bolt_circle"] = {"center": c, "dia": 2 * rs[0], "equal": eq}
                elif len(ms) == 1:
                    g["bolt_circle"] = None
                out.append(g)
        out.sort(key=lambda g: -g["dia"])
        return out

    def _callout_text(self, g, unit) -> str:
        D = "<MOD-DIAM>"
        n = f"{g['count']}X " if g["count"] > 1 else ""
        t = f"{n}{D}{self._fmt(g['dia'], unit)} " + ("THRU" if g["thru"] else f"X {self._fmt(g['depth'], unit)} DP")
        if g["cbore_dia"]:
            t += f", CBORE {D}{self._fmt(g['cbore_dia'], unit)} X {self._fmt(g['cbore_depth'], unit)} DP"
        bc = g.get("bolt_circle")
        if bc and g["count"] > 1:
            t += (", EQ SP" if bc["equal"] else "") + f" ON {D}{self._fmt(bc['dia'], unit)} BC"
        return t

    def analyze_part(self, model_path: str = None, unit: str = None, each_hole: bool = False) -> Dict:
        """Summarize a part for drawing: size, outer diameter, and hole groups (sizes, counts,
        thru/blind, counterbores, bolt circles). Defaults to the active part.

        each_hole=True also lists every hole cylinder on its own (diameter, axis, centre line,
        depth, in mm whatever `unit` is) and a count per diameter, as `holes` and `hole_sizes`.
        That was the recognize_holes tool; it works on imported, featureless parts too."""
        try:
            model = self._open_model(model_path)
            if isinstance(model, dict):
                return model
            u = self._unit_str(unit)
            k = self._len(1.0, unit)
            bodies = model.GetBodies2(0, True) or []
            boxes = [b.GetBodyBox() for b in bodies]
            lo = [min(b[i] for b in boxes) for i in range(3)]
            hi = [max(b[i + 3] for b in boxes) for i in range(3)]
            holes = self._hole_features(model)
            groups = self._group_holes(holes)
            text_unit = "inch" if u == "inch" else "mm"
            data = {
                "unit": u,
                "size": [round((h - l) * k, 4) for l, h in zip(lo, hi)],
                "bbox_min": [round(v * k, 4) for v in lo], "bbox_max": [round(v * k, 4) for v in hi],
                "outer_diameter": None,
                "hole_groups": [{
                    "count": g["count"], "diameter": round(g["dia"] * k, 4), "thru": g["thru"],
                    "depth": round(g["depth"] * k, 4),
                    "cbore_diameter": round(g["cbore_dia"] * k, 4) if g["cbore_dia"] else None,
                    "cbore_depth": round(g["cbore_depth"] * k, 4) if g["cbore_depth"] else None,
                    "axis": [round(a, 4) for a in g["axis"]],
                    "bolt_circle_diameter": round(g["bolt_circle"]["dia"] * k, 4) if g["bolt_circle"] else None,
                    "equally_spaced": g["bolt_circle"]["equal"] if g["bolt_circle"] else None,
                    "centers": [[round(v * k, 4) for v in h["center"]] for h in g["holes"]],
                    "callout": self._callout_text(g, text_unit).replace("<MOD-DIAM>", "Ø"),
                } for g in groups],
            }
            od = self._outer_cylinder(model)
            if od:
                data["outer_diameter"] = round(od["dia"] * k, 4)
            if each_hole:
                data["holes"], data["hole_sizes"] = self._geo_holes(model)
            return self._result(True, f"{len(holes)} holes in {len(groups)} group(s)", SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"Analyze error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def _outer_cylinder(self, model):
        best = None
        for body in (model.GetBodies2(0, True) or []):
            for f in body.GetFaces():
                s = f.GetSurface
                if _val(s, "IsCylinder") and not f.FaceInSurfaceSense:
                    p = s.CylinderParams
                    if best is None or p[6] > best["r"]:
                        best = {"r": p[6], "dia": 2 * p[6], "axis": tuple(p[3:6]), "origin": tuple(p[0:3]), "face": f}
        if not best:
            return None
        # only an "outer diameter" if it bounds the part radially
        boxes = [b.GetBodyBox() for b in model.GetBodies2(0, True)]
        ax = best["axis"]
        span = []
        for i in range(3):
            if abs(ax[i]) < 0.5:
                span.append(max(b[i + 3] for b in boxes) - min(b[i] for b in boxes))
        if span and abs(max(span) - best["dia"]) < 1e-5:
            return best
        return None

    def _open_model(self, model_path: Optional[str]):
        """The model to draw or analyze, or an error result. See _acquire_model."""
        model, _opened_here, err = self._acquire_model(model_path)
        return err if err is not None else model

    def _acquire_model(self, model_path: Optional[str]):
        """(model, opened_here, error). opened_here is True only when this call opened a file that
        was verifiably not open before; a borrowed model (the active part, a drawing's referenced
        model, or a file the user already had open) is never closed by the caller."""
        if model_path:
            if not os.path.exists(model_path):
                return None, False, self._result(False, f"Model not found: {model_path}", SwErrors.swFileLoadError)
            t = 2 if model_path.lower().endswith(".sldasm") else 1
            m, opened_here, code = self._open_existing(model_path, t, 1)
            if m is None:
                return None, False, self._result(False, f"Could not open {model_path} (error {code})",
                                                 SwErrors.swFileLoadError)
            return m, opened_here, None
        doc, err = self.get_active_doc()
        if err:
            return None, False, err
        if doc.GetType == 3:
            v = self._view(doc, None)
            if v is None:
                return None, False, self._result(False, "Drawing has no views", SwErrors.swFeatureError)
            return v.ReferencedDocument, False, None
        return doc, False, None

    # ==================================================================
    # Automatic detailed drawing
    # ==================================================================

    def _view_circles(self, view):
        """(edge, CircleParams) for a view's visible circular edges, cached per view state: big parts
        have thousands of edges and every hole asks for them."""
        try:
            key = (view.Name, round(float(view.ScaleDecimal), 6), tuple(round(x, 6) for x in view.GetOutline))
        except Exception:
            key = None
        cache = self.__dict__.setdefault("_circ_cache", {})
        if key is not None and key in cache:
            return cache[key]
        out = []
        for e in self._visible_edges(view):
            try:
                c = e.GetCurve
                if _val(c, "IsCircle"):
                    out.append((e, tuple(c.CircleParams)))
            except Exception:
                continue
        if key is not None:
            if len(cache) > 64:
                cache.clear()
            cache[key] = out
        return out

    def _circle_edge_at(self, view, feat):
        """Visible circle edge in a view concentric with a hole/boss feature (seen face-on),
        preferring the radius closest to the feature's. Returns (edge, 0) or (None, inf)."""
        f = self._to_sheet(view)
        vd = self._view_dir(view)
        target = f(feat["center"])
        r = feat["dia"] / 2
        best, bd = None, float("inf")
        for e, cp in self._view_circles(view):
            try:
                if abs(abs(sum(cp[3 + i] * vd[i] for i in range(3))) - 1) > 1e-3:
                    continue
                if math.dist(f(tuple(cp[0:3])), target) > 1e-5:
                    continue
                dr = abs(cp[6] - r)
                if dr < bd:
                    best, bd = e, dr
            except Exception:
                continue
        return (best, 0.0) if best is not None else (None, float("inf"))

    def _boss_features(self, model, od) -> List[Dict]:
        """Convex cylinders other than the outer diameter (bosses/pins), one per axis line."""
        out = []
        for body in (model.GetBodies2(0, True) or []):
            for f in body.GetFaces():
                s = f.GetSurface
                if not _val(s, "IsCylinder") or f.FaceInSurfaceSense:
                    continue
                p = s.CylinderParams
                if od and abs(p[6] - od["r"]) < 1e-9:
                    continue
                axis = tuple(p[3:6])
                n = math.sqrt(sum(a * a for a in axis)) or 1
                axis = tuple(a / n for a in axis)
                box = _val(f, "GetBox")
                corners = [(x, y, z) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])]
                proj = [sum(c[i] * axis[i] for i in range(3)) for c in corners]
                o = p[0:3]
                t = sum(o[i] * axis[i] for i in range(3))
                foot = tuple(o[i] - t * axis[i] for i in range(3))
                if any(math.dist(b["foot"], foot) < 1e-6 and abs(b["dia"] - 2 * p[6]) < 1e-9 for b in out):
                    continue
                hi = max(proj)
                out.append({"dia": 2 * p[6], "axis": axis, "foot": foot, "thru": True, "depth": hi - min(proj),
                            "center": tuple(foot[i] + hi * axis[i] for i in range(3)),
                            "cbore_dia": None, "cbore_depth": None})
        return out

    def _levels(self, view, vertical: bool):
        """Distinct sheet levels (y if vertical else x) of edges seen edge-on in a view."""
        f = self._to_sheet(view)
        vd = self._view_dir(view)
        idx = 1 if vertical else 0
        found = []
        for e in self._visible_edges(view):
            try:
                c = e.GetCurve
                if _val(c, "IsLine"):
                    sp, ep = e.GetStartVertex, e.GetEndVertex
                    if not sp or not ep:
                        continue
                    a, b = f(tuple(sp.GetPoint)), f(tuple(ep.GetPoint))
                    if abs(a[idx] - b[idx]) > 1e-6:
                        continue
                    v = a[idx]
                elif _val(c, "IsCircle"):
                    cp = c.CircleParams
                    if abs(sum(cp[3 + i] * vd[i] for i in range(3))) > 0.5:
                        continue
                    v = f(tuple(cp[0:3]))[idx]
                else:
                    continue
            except Exception:
                continue
            if not any(abs(v - x) < 1e-6 for x, _ in found):
                found.append((v, e))
        return sorted(found, key=lambda t: t[0])

    def _point_on_cylinder(self, od):
        ax = od["axis"]
        # any perpendicular direction
        ref = (1, 0, 0) if abs(ax[0]) < 0.9 else (0, 1, 0)
        perp = (ax[1] * ref[2] - ax[2] * ref[1], ax[2] * ref[0] - ax[0] * ref[2], ax[0] * ref[1] - ax[1] * ref[0])
        n = math.sqrt(sum(c * c for c in perp))
        return tuple(od["origin"][i] + od["r"] * perp[i] / n for i in range(3))

    def _point_on_hole(self, h):
        ax = h["axis"]
        ref = (1, 0, 0) if abs(ax[0]) < 0.9 else (0, 1, 0)
        perp = (ax[1] * ref[2] - ax[2] * ref[1], ax[2] * ref[0] - ax[0] * ref[2], ax[0] * ref[1] - ax[1] * ref[0])
        n = math.sqrt(sum(c * c for c in perp))
        r = h["dia"] / 2
        return tuple(h["center"][i] + r * perp[i] / n for i in range(3))

    def _extreme_edges(self, view, horizontal: bool):
        """Two visible edges at the min and max of the view in sheet x (horizontal=True) or y."""
        f = self._to_sheet(view)
        vd = self._view_dir(view)
        idx = 0 if horizontal else 1
        best_lo, best_hi = (None, float("inf")), (None, -float("inf"))
        for e in self._visible_edges(view):
            try:
                c = e.GetCurve
                if _val(c, "IsLine"):
                    # need edge lying parallel to the other axis: check endpoints via closest points
                    sp, ep = e.GetStartVertex, e.GetEndVertex
                    pts = [tuple(sp.GetPoint), tuple(ep.GetPoint)] if sp and ep else []
                elif _val(c, "IsCircle"):
                    cp = c.CircleParams
                    # only edge-on circles (seen as straight lines) count as extents
                    if abs(sum(cp[3 + i] * vd[i] for i in range(3))) > 0.5:
                        continue
                    pts = [tuple(cp[0:3])]
                else:
                    continue
                if not pts:
                    continue
                s = [f(p) for p in pts]
                vals = [p[idx] for p in s]
                if len(s) > 1 and abs(vals[0] - vals[1]) > 1e-6:
                    continue  # not perpendicular to the measured direction
                v = vals[0]
                if v < best_lo[1] - 1e-9:
                    best_lo = (e, v)
                if v > best_hi[1] + 1e-9:
                    best_hi = (e, v)
            except Exception:
                continue
        return best_lo[0], best_hi[0]

    def _extent_dim(self, drw, view, unit, vertical: bool) -> List[str]:
        lo_e, hi_e = self._extreme_edges(view, horizontal=not vertical)
        if lo_e is None or hi_e is None or lo_e is hi_e:
            return []
        o = view.GetOutline
        drw.ClearSelection2(True)
        view.SelectEntity(lo_e, False)
        view.SelectEntity(hi_e, True)
        if vertical:
            dd = drw.AddVerticalDimension2(min(o[2] + 0.014, self._sheet_tbx(drw) - 0.014), o[1] - 0.008, 0)
        else:
            dd = drw.AddHorizontalDimension2((o[0] + o[2]) / 2, o[1] - 0.016, 0)
        drw.ClearSelection2(True)
        if dd:
            self._style_dim(dd, unit)
            return [dd.GetNameForSelection]
        return []

    def _overall_dims(self, drw, view, unit) -> List[str]:
        out = []
        o = view.GetOutline
        lo_e, hi_e = self._extreme_edges(view, horizontal=True)
        if lo_e is not None and hi_e is not None:
            drw.ClearSelection2(True)
            view.SelectEntity(lo_e, False)
            view.SelectEntity(hi_e, True)
            dd = drw.AddHorizontalDimension2((o[0] + o[2]) / 2, o[3] + 0.01, 0)
            if dd:
                self._style_dim(dd, unit)
                out.append(dd.GetNameForSelection)
        lo_e, hi_e = self._extreme_edges(view, horizontal=False)
        if lo_e is not None and hi_e is not None:
            drw.ClearSelection2(True)
            view.SelectEntity(lo_e, False)
            view.SelectEntity(hi_e, True)
            dd = drw.AddVerticalDimension2(o[0] - 0.012, (o[1] + o[3]) / 2, 0)
            if dd:
                self._style_dim(dd, unit)
                out.append(dd.GetNameForSelection)
        drw.ClearSelection2(True)
        return out

    # ==================================================================
    # Title block / revision
    # ==================================================================

    def _fill_title(self, drw, model, **f):
        dmap = {"drawn_by": "DrawnBy", "drawn_date": "DrawnDate", "revision": "Revision", "tolerance_x": "X.X"}
        mmap = {"description": "Description", "material": "Material", "stock_size": "StockSize",
                "sponsor": "Client", "project": "Project", "part_number": "Number"}
        dc = drw.Extension.CustomPropertyManager("")
        for k, p in dmap.items():
            if f.get(k):
                dc.Add3(p, 30, str(f[k]), 2)
        part_fields = {p: str(f[k]) for k, p in mmap.items() if f.get(k)}
        if not part_fields:
            return "none"
        # Part-level fields belong in the part, but only a part this server created or opened may be
        # changed: writing them into the user's own open part would leave it modified. In that case
        # they go on the drawing's own properties instead.
        if model is not None and self.doc_guard.record_for(model) is not None:
            target, where = model.Extension.CustomPropertyManager(""), "part"
        else:
            target, where = dc, "drawing"
        for p, val in part_fields.items():
            target.Add3(p, 30, val, 2)
        return where

    def _add_rev_row(self, drw, rev: str, desc: str) -> bool:
        rt = drw.GetCurrentSheet.RevisionTable
        if rt is None:
            return False
        rid = rt.AddRevision(rev)
        if rid is None or rid is False or rid <= 0:     # -1 means it failed, and -1 is truthy
            return False
        row = rt.RowCount - 1
        try:
            dispid = rt._oleobj_.GetIDsOfNames("Text")
            rt._oleobj_.Invoke(dispid, 0, pythoncom.DISPATCH_PROPERTYPUT, 0, row, 1, desc)
        except Exception as e:
            logger.debug(f"Rev description failed: {e}")
        return True

    def set_title_block(self, drawn_by: str = None, drawn_date: str = None, description: str = None,
                        material: str = None, stock_size: str = None, sponsor: str = None,
                        project: str = None, part_number: str = None, revision: str = None,
                        tolerance_x: str = None) -> Dict:
        """Fill title block fields on the active drawing (drawing + model custom properties)."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            v = self._view(drw, None)
            model = v.ReferencedDocument if v else None
            where = self._fill_title(drw, model, drawn_by=drawn_by, drawn_date=drawn_date,
                                     description=description, material=material, stock_size=stock_size,
                                     sponsor=sponsor, project=project, part_number=part_number,
                                     revision=revision, tolerance_x=tolerance_x)
            drw.ForceRebuild3(False)
            note = {"part": " Part-level fields (description, material, stock size, sponsor, project, part "
                            "number) are stored in the part; save the part to keep them.",
                    "drawing": " Part-level fields were stored on the drawing, not the part: the part is not "
                               "one this server created or opened, so it was left unchanged."}.get(where, "")
            return self._result(True, "Title block updated." + note, SwErrors.swSuccess)
        except Exception as e:
            logger.error(f"Title block error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def add_revision(self, revision: str, description: str = "") -> Dict:
        """Add a revision row (date filled automatically)."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            if not self._add_rev_row(drw, revision, description):
                return self._result(False, "Could not add revision (no revision table?)", SwErrors.swFeatureError)
            drw.Extension.CustomPropertyManager("").Add3("Revision", 30, revision, 2)
            drw.ForceRebuild3(False)
            return self._result(True, f"Revision {revision} added", SwErrors.swSuccess)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ==================================================================
    # Editing primitives
    # ==================================================================

    def list_drawing_items(self) -> Dict:
        """Views, dimensions and notes on the active drawing with names, text and sheet positions (mm)."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            unit = self._lin_unit(drw)
            out = {"views": [], "dimensions": [], "notes": []}
            sheet = drw.GetFirstView
            for v in [sheet] + self._views(drw):
                if v is not sheet:
                    o = v.GetOutline
                    out["views"].append({"name": v.Name, "scale": v.ScaleDecimal,
                                         "outline_mm": [round(x * 1000, 1) for x in o]})
                    dd = v.GetFirstDisplayDimension5
                    while dd is not None:
                        a = dd.GetAnnotation
                        val = dd.GetDimension2(0).SystemValue
                        out["dimensions"].append({
                            "name": dd.GetNameForSelection, "view": v.Name,
                            "value": self._fmt(abs(val), unit, 4) + ("in" if unit == "inch" else "mm"),
                            "prefix": dd.GetText(1), "suffix": dd.GetText(2), "below": dd.GetText(4),
                            "position_mm": [round(x * 1000, 1) for x in a.GetPosition[:2]]})
                        dd = dd.GetNext5
                n = v.GetFirstNote
                while n is not None:
                    try:
                        txt = n.GetText
                        if v is sheet and (n.PropertyLinkedText or "").count("$PRP"):
                            n = n.GetNext
                            continue
                        out["notes"].append({"name": n.GetName + "@" + v.Name, "view": v.Name,
                                             "text": txt.replace("<MOD-DIAM>", "Ø"),
                                             "position_mm": [round(x * 1000, 1) for x in n.GetAnnotation.GetPosition[:2]]})
                    except Exception:
                        pass
                    n = n.GetNext
            return self._result(True, f"{len(out['views'])} views, {len(out['dimensions'])} dimensions, "
                                f"{len(out['notes'])} notes", SwErrors.swSuccess, out)
        except Exception as e:
            logger.error(f"List drawing error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def add_drawing_dimension(self, kind: str, x1: float, y1: float, z1: float,
                              text_x: float, text_y: float, view: str = None,
                              x2: float = None, y2: float = None, z2: float = None,
                              precision: int = None, tol_plus: float = None, tol_minus: float = None,
                              prefix: str = None, suffix: str = None, below: str = None,
                              unit: str = None) -> Dict:
        """Add a dimension in a drawing view. kind: diameter | radius | horizontal | vertical | aligned.
        Entities are picked as the visible edge nearest each MODEL point (x1..z1, x2..z2, part
        coordinates). text_x/text_y: where the dimension text goes, in sheet mm."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            v = self._view(drw, view)
            if v is None:
                return self._result(False, f"View '{view}' not found", SwErrors.swFeatureError)
            p1 = tuple(self._units.to_meters(c, unit) for c in (x1, y1, z1))
            kind = kind.lower()
            want = "circle" if kind in ("diameter", "radius") else None
            e1, d1 = self._nearest_view_edge(v, p1, want)
            if e1 is None or d1 > 0.001:
                return self._result(False, "No visible edge within 1 mm of point 1 in that view", SwErrors.swFeatureError)
            drw.ClearSelection2(True)
            v.SelectEntity(e1, False)
            if kind not in ("diameter", "radius"):
                if x2 is None or y2 is None or z2 is None:
                    return self._result(False, f"{kind} dimension needs a second point", SwErrors.swFeatureError)
                p2 = tuple(self._units.to_meters(c, unit) for c in (x2, y2, z2))
                e2, d2 = self._nearest_view_edge(v, p2)
                if e2 is None or d2 > 0.001:
                    drw.ClearSelection2(True)
                    return self._result(False, "No visible edge within 1 mm of point 2 in that view",
                                        SwErrors.swFeatureError)
                v.SelectEntity(e2, True)
            tx, ty = self._mm(text_x), self._mm(text_y)
            fn = {"diameter": drw.AddDiameterDimension2, "radius": drw.AddRadialDimension2,
                  "horizontal": drw.AddHorizontalDimension2, "vertical": drw.AddVerticalDimension2,
                  "aligned": drw.AddDimension2}.get(kind)
            if fn is None:
                drw.ClearSelection2(True)
                return self._result(False, "kind must be diameter, radius, horizontal, vertical or aligned",
                                    SwErrors.swFeatureError)
            dd = fn(tx, ty, 0)
            drw.ClearSelection2(True)
            if dd is None:
                return self._result(False, "Dimension failed (check the entities suit this dimension type)",
                                    SwErrors.swFeatureError)
            self._style_dim(dd, self._lin_unit(drw), precision, tol_plus, tol_minus, prefix, suffix,
                            None, below, unit)
            return self._result(True, f"Added {dd.GetNameForSelection}", SwErrors.swSuccess,
                                {"name": dd.GetNameForSelection})
        except Exception as e:
            logger.error(f"Add dimension error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def _find_dim(self, drw, name: str):
        for v in self._views(drw):
            dd = v.GetFirstDisplayDimension5
            while dd is not None:
                if dd.GetNameForSelection.lower() == name.lower():
                    return dd
                dd = dd.GetNext5
        return None

    def _find_note(self, drw, name: str):
        base = name.split("@")[0].lower()
        vname = name.split("@")[1].lower() if "@" in name else None
        for v in [drw.GetFirstView] + self._views(drw):
            if vname and v.Name.lower() != vname:
                continue
            n = v.GetFirstNote
            while n is not None:
                if n.GetName.lower() == base:
                    return n
                n = n.GetNext
        return None

    def edit_drawing_dimension(self, name: str, precision: int = None, tol_plus: float = None,
                               tol_minus: float = None, prefix: str = None, suffix: str = None,
                               above: str = None, below: str = None, text_x: float = None,
                               text_y: float = None, unit: str = None) -> Dict:
        """Change a dimension's precision, tolerance (+/-), text (prefix/suffix/above/below) or move it."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            dd = self._find_dim(drw, name)
            if dd is None:
                return self._result(False, f"Dimension '{name}' not found (see list_drawing_items)",
                                    SwErrors.swFeatureError)
            self._style_dim(dd, self._lin_unit(drw), precision, tol_plus, tol_minus,
                            prefix, suffix, above, below, unit)
            if text_x is not None and text_y is not None:
                dd.GetAnnotation.SetPosition2(self._mm(text_x), self._mm(text_y), 0)
            drw.EditRebuild3
            return self._result(True, f"Updated {name}", SwErrors.swSuccess)
        except Exception as e:
            logger.error(f"Edit dimension error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def add_drawing_note(self, text: str, x: float, y: float, view: str = None,
                         leader_x: float = None, leader_y: float = None, leader_z: float = None,
                         unit: str = None) -> Dict:
        """Add a note at sheet position x, y (mm). Optional leader to the visible edge nearest a
        model point in a view. Use 'Ø' or <MOD-DIAM> for the diameter symbol; newlines with \\n."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            drw.ClearSelection2(True)
            if leader_x is not None and leader_y is not None and leader_z is not None:
                v = self._view(drw, view)
                if v is None:
                    return self._result(False, f"View '{view}' not found", SwErrors.swFeatureError)
                p = tuple(self._units.to_meters(c, unit) for c in (leader_x, leader_y, leader_z))
                e, d = self._nearest_view_edge(v, p)
                if e is None or d > 0.001:
                    return self._result(False, "No visible edge within 1 mm of the leader point", SwErrors.swFeatureError)
                v.SelectEntity(e, False)
            n = drw.InsertNote(text.replace("Ø", "<MOD-DIAM>").replace("\\n", "\n"))
            drw.ClearSelection2(True)
            if n is None:
                return self._result(False, "Note failed", SwErrors.swFeatureError)
            n.GetAnnotation.SetPosition2(self._mm(x), self._mm(y), 0)
            return self._result(True, f"Added note {n.GetName}", SwErrors.swSuccess, {"name": n.GetName})
        except Exception as e:
            logger.error(f"Add note error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def move_drawing_item(self, name: str, x: float, y: float) -> Dict:
        """Move a dimension (e.g. RD1@Drawing View1), note (name from list_drawing_items) or view
        (by view name; x, y = view center) to sheet position x, y in mm."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            v = self._view(drw, name) if "@" not in name else None
            if v is not None and v.Name.lower() == name.lower():
                v.Position = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [self._mm(x), self._mm(y)])
                drw.EditRebuild3
                return self._result(True, f"Moved view {name}", SwErrors.swSuccess)
            dd = self._find_dim(drw, name)
            ann = dd.GetAnnotation if dd is not None else None
            if ann is None:
                n = self._find_note(drw, name)
                ann = n.GetAnnotation if n is not None else None
            if ann is None:
                return self._result(False, f"'{name}' not found (see list_drawing_items)", SwErrors.swFeatureError)
            ann.SetPosition2(self._mm(x), self._mm(y), 0)
            drw.EditRebuild3
            return self._result(True, f"Moved {name}", SwErrors.swSuccess)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def delete_drawing_item(self, name: str) -> Dict:
        """Delete a dimension or note by name (see list_drawing_items)."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            drw.ClearSelection2(True)
            ok = False
            if self._find_dim(drw, name) is not None:
                ok = drw.Extension.SelectByID2(name, "DIMENSION", 0, 0, 0, False, 0, _nothing(), 0)
            else:
                n = self._find_note(drw, name)
                if n is not None:
                    ok = n.GetAnnotation.Select3(False, _nothing())
                    if not ok:
                        full = name if "@" in name else n.GetName
                        ok = drw.Extension.SelectByID2(full, "NOTE", 0, 0, 0, False, 0, _nothing(), 0)
            if not ok:
                return self._result(False, f"'{name}' not found or not selectable", SwErrors.swFeatureError)
            drw.Extension.DeleteSelection2(0)
            drw.ClearSelection2(True)
            gone = self._find_dim(drw, name) is None and self._find_note(drw, name) is None
            if not gone:
                return self._result(False, f"Could not delete {name}", SwErrors.swFeatureError)
            return self._result(True, f"Deleted {name}", SwErrors.swSuccess)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def add_centerline_circle(self, diameter: float, x: float = 0, y: float = 0, z: float = 0,
                              view: str = None, unit: str = None) -> Dict:
        """Draw a centerline-style circle (e.g. a bolt circle) in a view, centered on a model point."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            v = self._view(drw, view)
            if v is None:
                return self._result(False, f"View '{view}' not found", SwErrors.swFeatureError)
            f = self._to_view_sketch(v)
            cx, cy = f(tuple(self._units.to_meters(c, unit) for c in (x, y, z)))
            drw.ActivateView(v.Name)
            s = drw.SketchManager.CreateCircleByRadius(cx, cy, 0, self._units.to_meters(diameter, unit) / 2)
            if s is None:
                return self._result(False, "Circle failed", SwErrors.swFeatureError)
            drw.ClearSelection2(True)
            s.Select4(False, _nothing())
            drw.SetLineStyle("CENTER")
            drw.ClearSelection2(True)
            return self._result(True, f"Centerline circle {diameter} in {v.Name}", SwErrors.swSuccess)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def add_section_view(self, x1: float, y1: float, z1: float, x2: float, y2: float, z2: float,
                         x: float, y: float, view: str = None, label: str = "A", unit: str = None) -> Dict:
        """Section view cut along the line between two MODEL points (must cross the part in that
        view), placed at sheet position x, y (mm)."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            v = self._view(drw, view)
            if v is None:
                return self._result(False, f"View '{view}' not found", SwErrors.swFeatureError)
            f = self._to_view_sketch(v)
            a = f(tuple(self._units.to_meters(c, unit) for c in (x1, y1, z1)))
            b = f(tuple(self._units.to_meters(c, unit) for c in (x2, y2, z2)))
            drw.ClearSelection2(True)
            drw.ActivateView(v.Name)
            line = drw.SketchManager.CreateLine(a[0], a[1], 0, b[0], b[1], 0)
            if line is None:
                return self._result(False, "Section line failed", SwErrors.swFeatureError)
            drw.ClearSelection2(True)
            line.Select4(False, _nothing())
            sv = drw.CreateSectionViewAt5(self._mm(x), self._mm(y), 0, label, 0, _nothing(), 0)
            drw.ClearSelection2(True)
            if sv is None:
                return self._result(False, "Section view failed (does the line cross the part?)",
                                    SwErrors.swFeatureError)
            return self._result(True, f"Created {sv.Name}", SwErrors.swSuccess, {"view": sv.Name})
        except Exception as e:
            logger.error(f"Section view error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)
