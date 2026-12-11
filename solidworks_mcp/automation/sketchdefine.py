"""
Fully defined sketches (SolidWorks 2026)
----------------------------------------
Makes sketches fully defined the way an engineer would:
  * locations by design intent first (sketchintent.py): centred on the face, symmetric pairs,
    rows with spacing, otherwise measured from the nearest outer model edge instead of the origin
  * rectangles: width + height dimensions; centred on the origin -> construction diagonal with a
    midpoint relation to the origin (what SolidWorks' own centre rectangle does)
  * circles: one diameter per size, other circles of the same size tied with Equal relations
  * arcs: radius
  * everything left over: SolidWorks' Fully Define Sketch (relations + baseline dimensions)
Geometry must not move; the result is checked (status 'fully defined', points unchanged).

Runs automatically on sketches made by the tools when they are turned into features
(extrude/cut/revolve), and on Hole Wizard position sketches. Can also be run on any existing
sketch (fully_define_sketch) and reported for a whole part (check_fully_defined).
"""

import math
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors
from .. import sketchintent

logger = logging.getLogger(__name__)

_STATUS = {1: "unknown", 2: "under defined", 3: "fully defined", 4: "over defined", 5: "no solution",
           6: "invalid solution", 7: "autosolve off"}
_INPUT_DIM_ON_CREATE = 10            # swInputDimValOnCreate: the "Modify" popup when adding a dimension
# swSketchFullyDefineRelationType_e: horizontal|vertical|tangent|concentric|midpoint|coincident
# (Equal, parallel, perpendicular and collinear are left out: between unrelated entities they add false intent)
_FDS_RELATIONS = 2 | 4 | 8 | 64 | 256 | 512
_BASELINE = 1
_TOL = 1e-7


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


class SketchDefineOperations:
    """Mixin: fully define sketches."""

    auto_define_sketches = True

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _seg_geom(sk):
        """Snapshot of every sketch point position (to prove nothing moved)."""
        pts = []
        try:
            for p in (sk.GetSketchPoints2 or []):
                pts.append((p.X, p.Y))
        except Exception:
            pass
        return sorted(pts)

    @staticmethod
    def _real_segments(sk):
        out = []
        for g in (sk.GetSketchSegments or []):
            try:
                if g.ConstructionGeometry:
                    continue
            except Exception:
                pass
            out.append(g)
        return out

    @staticmethod
    def _sketch_dim_count(feat):
        n = 0
        try:
            dd = feat.GetFirstDisplayDimension
            while dd is not None:
                n += 1
                dd = feat.GetNextDisplayDimension(dd)
        except Exception:
            pass
        return n

    def _find_rectangles(self, lines):
        """Axis-aligned rectangles (in sketch coordinates) made of 4 lines."""
        hs, vs = [], []
        for g in lines:
            a, b = g.GetStartPoint2, g.GetEndPoint2
            if abs(a.Y - b.Y) < _TOL and abs(a.X - b.X) > _TOL:
                hs.append((g, min(a.X, b.X), max(a.X, b.X), a.Y))
            elif abs(a.X - b.X) < _TOL and abs(a.Y - b.Y) > _TOL:
                vs.append((g, min(a.Y, b.Y), max(a.Y, b.Y), a.X))
        rects, used = [], set()
        for i, h1 in enumerate(hs):
            for h2 in hs[i + 1:]:
                if id(h1[0]) in used or id(h2[0]) in used:
                    continue
                if abs(h1[1] - h2[1]) > _TOL or abs(h1[2] - h2[2]) > _TOL or abs(h1[3] - h2[3]) < _TOL:
                    continue
                y0, y1 = sorted((h1[3], h2[3]))
                x0, x1 = h1[1], h1[2]
                left = [v for v in vs if abs(v[3] - x0) < _TOL and abs(v[1] - y0) < _TOL and abs(v[2] - y1) < _TOL]
                right = [v for v in vs if abs(v[3] - x1) < _TOL and abs(v[1] - y0) < _TOL and abs(v[2] - y1) < _TOL]
                if left and right:
                    bottom = h1 if h1[3] < h2[3] else h2
                    top = h2 if bottom is h1 else h1
                    rects.append({"x0": x0, "x1": x1, "y0": y0, "y1": y1, "bottom": bottom[0], "left": left[0][0],
                                  "top": top[0], "right": right[0][0]})
                    used.update({id(h1[0]), id(h2[0]), id(left[0][0]), id(right[0][0])})
        return rects

    def _add_rel_safe(self, doc, sk, ents, cmd):
        """Add a relation; if it over-defines the sketch, delete what was just added."""
        rm = sk.RelationManager
        n0 = rm.GetRelationsCount(0)
        doc.ClearSelection2(True)
        for i, e in enumerate(ents):
            if not e.Select4(i > 0, _nothing()):
                doc.ClearSelection2(True)
                return False
        doc.SketchAddConstraints(cmd)
        doc.ClearSelection2(True)
        if sk.GetConstrainedStatus in (4, 5, 6):
            rels = list(rm.GetRelations(0) or [])
            for r in rels[n0:]:
                try:
                    rm.DeleteRelation(r)
                except Exception:
                    pass
            return False
        return rm.GetRelationsCount(0) > n0

    def _same_point(self, doc, p, q) -> bool:
        """True when two sketch points are one shared point: selecting both selects one thing."""
        doc.ClearSelection2(True)
        try:
            return bool(p.Select4(False, _nothing())) and bool(q.Select4(True, _nothing())) \
                and doc.SelectionManager.GetSelectedObjectCount2(-1) == 1
        except Exception:
            return False
        finally:
            doc.ClearSelection2(True)

    def _clean_drawn_geometry(self, doc, sk, added):
        """Tool-drawn line/arc profiles come with inferred 'horizontal/vertical points' relations and
        unmerged endpoints. Replace those with what a person drawing it would have: merged corners,
        horizontal/vertical lines, tangent arc joins."""
        rm = sk.RelationManager
        for r in list(rm.GetRelations(0) or []):
            try:
                if r.GetRelationType in (25, 26):   # HORIZPOINTS / VERTPOINTS inference artifacts
                    rm.DeleteRelation(r)
            except Exception:
                pass
        # merge endpoints of different segments that sit on top of each other (re-read after every
        # merge: merging deletes one of the point objects)
        merged = 0
        for _ in range(200):
            segs = self._real_segments(sk)
            ends = []
            for g in segs:
                try:
                    if g.GetType in (0, 1):
                        ends.append((g, g.GetStartPoint2))
                        ends.append((g, g.GetEndPoint2))
                except Exception:
                    pass
            pair = None
            for i in range(len(ends)):
                for j in range(i + 1, len(ends)):
                    (g1, p1), (g2, p2) = ends[i], ends[j]
                    if self._sw_app.IsSame(g1, g2) == 1:
                        continue
                    if abs(p1.X - p2.X) < 1e-9 and abs(p1.Y - p2.Y) < 1e-9 and self._sw_app.IsSame(p1, p2) != 1:
                        pair = (p1, p2)
                        break
                if pair:
                    break
            if pair is None:
                break
            n_pts = len(sk.GetSketchPoints2 or [])
            n_rel = sk.RelationManager.GetRelationsCount(0)
            ok = self._add_rel_safe(doc, sk, list(pair), "sgMERGEPOINTS")
            if not ok and len(sk.GetSketchPoints2 or []) >= n_pts and sk.RelationManager.GetRelationsCount(0) <= n_rel:
                break   # nothing happened: stop rather than loop
            merged += 1
        added["merged_corners"] = merged
        segs = self._real_segments(sk)
        # horizontal / vertical lines
        hv = 0
        for g in segs:
            if g.GetType != 0:
                continue
            a, b = g.GetStartPoint2, g.GetEndPoint2
            if abs(a.Y - b.Y) < _TOL and abs(a.X - b.X) > _TOL:
                hv += self._add_rel_safe(doc, sk, [g], "sgHORIZONTAL2D")
            elif abs(a.X - b.X) < _TOL and abs(a.Y - b.Y) > _TOL:
                hv += self._add_rel_safe(doc, sk, [g], "sgVERTICAL2D")
        added["horizontal_vertical"] = hv
        # tangent arc/line joins
        tan = 0
        lines = [g for g in segs if g.GetType == 0]
        for arc in [g for g in segs if g.GetType == 1]:
            c = arc.GetCenterPoint2
            for ap in (arc.GetStartPoint2, arc.GetEndPoint2):
                for ln in lines:
                    a, b = ln.GetStartPoint2, ln.GetEndPoint2
                    for lp in (a, b):
                        if abs(lp.X - ap.X) < 1e-9 and abs(lp.Y - ap.Y) < 1e-9:
                            dx, dy = b.X - a.X, b.Y - a.Y
                            rx, ry = ap.X - c.X, ap.Y - c.Y
                            L = math.hypot(dx, dy) * math.hypot(rx, ry)
                            if L > 0 and abs(dx * rx + dy * ry) / L < 1e-6:
                                tan += self._add_rel_safe(doc, sk, [arc, ln], "sgTANGENT")
        added["tangent"] = tan

    def _has_dim(self, sk, ent):
        """True if a dimension (distance/angle/radius/diameter) already references this entity."""
        try:
            for r in (sk.RelationManager.GetRelations(0) or []):
                if r.GetRelationType in (1, 2, 3, 15):
                    for e in (r.GetEntities or []):
                        if e is not None and self._sw_app.IsSame(e, ent) == 1:
                            return True
        except Exception:
            pass
        return False

    def _add_dim(self, doc, ent, x, y, sk=None):
        if sk is not None and self._has_dim(sk, ent):
            return None
        doc.ClearSelection2(True)
        if not ent.Select4(False, _nothing()):
            return None
        d = doc.AddDimension2(x, y, 0)
        doc.ClearSelection2(True)
        return d

    def _define_active_sketch(self, doc, smart: bool = True) -> Dict:
        """Fully define the sketch currently being edited. Returns a report dict."""
        smgr = doc.SketchManager
        sk = smgr.ActiveSketch
        if sk is None:
            return {"ok": False, "why": "no active sketch"}
        before_status = sk.GetConstrainedStatus
        if before_status == 3:
            return {"ok": True, "status": "fully defined", "added": "nothing needed"}
        before_pts = self._seg_geom(sk)
        old_pref = None
        added = {"size_dimensions": 0, "equal_relations": 0, "centered_on_origin": 0}
        try:
            old_pref = self._sw_app.GetUserPreferenceToggle(_INPUT_DIM_ON_CREATE)
            self._sw_app.SetUserPreferenceToggle(_INPUT_DIM_ON_CREATE, False)
        except Exception:
            pass
        try:
            segs = self._real_segments(sk)
            origin_rects = []
            if smart:
                self._clean_drawn_geometry(doc, sk, added)
                segs = self._real_segments(sk)
                lines = [g for g in segs if g.GetType == 0]
                arcs = [g for g in segs if g.GetType == 1]
                # ---- rectangles: width, height, centring
                for r in self._find_rectangles(lines):
                    w, h = r["x1"] - r["x0"], r["y1"] - r["y0"]
                    pad = 0.08 * max(w, h) + 0.003
                    if self._add_dim(doc, r["bottom"], (r["x0"] + r["x1"]) / 2, r["y0"] - pad, sk):
                        added["size_dimensions"] += 1
                    if self._add_dim(doc, r["left"], r["x0"] - pad, (r["y0"] + r["y1"]) / 2, sk):
                        added["size_dimensions"] += 1
                    cx, cy = (r["x0"] + r["x1"]) / 2, (r["y0"] + r["y1"]) / 2
                    if abs(cx) < _TOL and abs(cy) < _TOL:
                        origin_rects.append((cx, cy))
                        smgr.AddToDB = True
                        try:
                            diag = smgr.CreateLine(r["x0"], r["y0"], 0, r["x1"], r["y1"], 0)
                        finally:
                            smgr.AddToDB = False
                        if diag is not None:
                            diag.ConstructionGeometry = True
                            doc.ClearSelection2(True)
                            diag.Select4(False, _nothing())
                            if doc.Extension.SelectByID2("Point1@Origin", "EXTSKETCHPOINT", 0, 0, 0, True, 0,
                                                         _nothing(), 0):
                                doc.SketchAddConstraints("sgATMIDDLE")
                                added["centered_on_origin"] += 1
                            doc.ClearSelection2(True)
                # ---- circles and arcs
                full, partial = [], []
                for g in arcs:
                    try:
                        rad = g.GetRadius
                        full_circle = abs(g.GetLength - 2 * math.pi * rad) < 1e-7
                    except Exception:
                        continue
                    (full if full_circle else partial).append((g, rad))
                by_size = {}
                for g, rad in full:
                    by_size.setdefault(round(rad, 9), []).append(g)
                for rad, group in by_size.items():
                    first = group[0]
                    c = first.GetCenterPoint2
                    if self._add_dim(doc, first, c.X + rad * 1.6, c.Y + rad * 1.6, sk):
                        added["size_dimensions"] += 1
                    for other in group[1:]:
                        if self._has_dim(sk, other):
                            continue
                        if self._add_rel_safe(doc, sk, [first, other], "sgSAMELENGTH"):
                            added["equal_relations"] += 1
                    doc.ClearSelection2(True)
                for g, rad in partial:
                    c = g.GetCenterPoint2
                    if self._add_dim(doc, g, c.X + rad * 1.4, c.Y + rad * 1.4, sk):
                        added["size_dimensions"] += 1
                if sk.GetConstrainedStatus == 4:
                    # shouldn't happen on a fresh sketch; let SolidWorks report it rather than guess a fix
                    logger.warning("sketch over-defined after size dimensions")
            # ---- locations by design intent (centred, symmetric, rows, from model edges)
            if getattr(self, "sketch_intent", False) and sk.GetConstrainedStatus == 2:
                try:
                    added["intent"] = self._apply_intent(doc, sk, origin_rects)
                except Exception as e:
                    logger.warning(f"design intent step failed: {e}")
                    added["intent"] = {"error": str(e)}
            # ---- whatever is still free: SolidWorks' Fully Define Sketch
            status = sk.GetConstrainedStatus
            if status == 2:
                smgr.FullyDefineSketch(True, True, _FDS_RELATIONS, True, _BASELINE, _nothing(), _BASELINE,
                                       _nothing(), -1, -1)
                status = sk.GetConstrainedStatus
            after_pts = self._seg_geom(sk)
            # merged corners remove duplicate points and diagonals add none new; every original position
            # must still be occupied
            moved = any(not any(abs(q[0] - p[0]) < 1e-8 and abs(q[1] - p[1]) < 1e-8 for q in after_pts)
                        for p in before_pts)
            return {"ok": status == 3 and not moved, "status": _STATUS.get(status, str(status)),
                    "geometry_moved": moved, "added": added}
        except Exception as e:
            logger.error(f"define sketch error: {e}\n{traceback.format_exc()}")
            return {"ok": False, "why": str(e), "added": added}
        finally:
            if old_pref is not None:
                try:
                    self._sw_app.SetUserPreferenceToggle(_INPUT_DIM_ON_CREATE, old_pref)
                except Exception:
                    pass
            doc.ClearSelection2(True)

    def _take_sketch_definition(self):
        """(message suffix, data) about the sketch a feature tool just consumed; clears it.
        The suffix is a WARNING when the sketch is not fully defined or its geometry moved."""
        rep = getattr(self, "_last_sketch_definition", None)
        self._last_sketch_definition = None
        if not rep:
            return "", None
        status = rep.get("status") or rep.get("why") or "unknown"
        info = {"status": status, "fully_defined": status == "fully defined",
                "geometry_moved": bool(rep.get("geometry_moved")), "added": rep.get("added")}
        if info["fully_defined"] and not info["geometry_moved"]:
            return "", info
        if info["geometry_moved"]:
            warn = " WARNING: sketch geometry moved while it was being defined; check the feature."
        else:
            warn = (f" WARNING: the sketch is {status}, so the feature may move or change when other "
                    "geometry changes (check_fully_defined lists it; fully_define_sketch or "
                    "add_sketch_dimension / add_sketch_relation fix it).")
        return warn, info

    # ------------------------------------------------------------ design intent (sketchintent.py)
    # Locations by intent: centred on the face, symmetric pairs, rows, distances from model edges.
    # Every step is checked: a relation that over-defines the sketch is deleted (_add_rel_safe), a
    # dimension that over-defines it or measures something other than planned is deleted. Whatever
    # is not located here is left to Fully Define Sketch, as before.
    sketch_intent = True

    def _intent_refs(self, doc, sk):
        """Straight model edges lying in the sketch plane, in sketch coordinates."""
        try:
            T = list(sk.ModelToSketchTransform.ArrayData)
        except Exception as e:
            logger.debug(f"intent: no sketch transform: {e}")
            return [], {}
        refs, objs = [], {}
        try:
            bodies = list(doc.GetBodies2(0, True) or [])
        except Exception:
            bodies = []
        for body in bodies:
            for e in list(body.GetEdges() or []):
                try:
                    c = e.GetCurve
                    if not c.IsLine:
                        continue
                    sv, ev = e.GetStartVertex, e.GetEndVertex
                    if sv is None or ev is None:
                        continue
                    a = sketchintent.model_to_sketch(T, tuple(sv.GetPoint))
                    b = sketchintent.model_to_sketch(T, tuple(ev.GetPoint))
                    if abs(a[2]) > 1e-6 or abs(b[2]) > 1e-6:
                        continue
                    rid = f"E{len(refs)}"
                    refs.append({"id": rid, "p1": (a[0], a[1]), "p2": (b[0], b[1])})
                    objs[rid] = e
                except Exception:
                    continue
        return refs, objs

    def _intent_items(self, sk, skip_rects=()):
        """Circles, rectangles and lone points of the active sketch as sketchintent items."""
        items, objs, used = [], {}, []
        segs = list(sk.GetSketchSegments or [])
        lines = []
        for g in segs:
            try:
                t = g.GetType
                if t in (0, 1):
                    for q in (g.GetStartPoint2, g.GetEndPoint2):
                        if q is not None:
                            used.append((q.X, q.Y))
                if t == 1:
                    c = g.GetCenterPoint2
                    used.append((c.X, c.Y))
                    if g.ConstructionGeometry:
                        continue
                    rad = g.GetRadius
                    if abs(g.GetLength - 2 * math.pi * rad) < 1e-7:
                        iid = f"C{len(items)}"
                        items.append({"id": iid, "kind": "circle", "x": c.X, "y": c.Y, "size": rad})
                        objs[iid] = {"point": c}
                elif t == 0 and not g.ConstructionGeometry:
                    lines.append(g)
            except Exception:
                continue
        for r in self._find_rectangles(lines):
            cx, cy = (r["x0"] + r["x1"]) / 2, (r["y0"] + r["y1"]) / 2
            if any(abs(cx - a) < _TOL and abs(cy - b) < _TOL for a, b in skip_rects):
                continue
            iid = f"R{len(items)}"
            items.append({"id": iid, "kind": "rect", "x": cx, "y": cy, "bbox": (r["x0"], r["y0"], r["x1"], r["y1"]),
                          "size": (r["x1"] - r["x0"], r["y1"] - r["y0"])})
            objs[iid] = {"x_lo": r["left"], "x_hi": r["right"], "y_lo": r["bottom"], "y_hi": r["top"]}
        try:
            pts = list(sk.GetSketchPoints2 or [])
            xy = [(p.X, p.Y) for p in pts]
            for i in sketchintent.standalone_points(xy, used):
                iid = f"P{len(items)}"
                items.append({"id": iid, "kind": "point", "x": xy[i][0], "y": xy[i][1]})
                objs[iid] = {"point": pts[i]}
        except Exception:
            pass
        return items, objs

    def _add_dim_safe(self, doc, sk, ents, axis, place, expect):
        """Horizontal (axis x) / vertical (axis y) dimension between two entities. Deleted again if
        it over-defines the sketch or does not measure `expect` (metres)."""
        doc.ClearSelection2(True)
        for i, e in enumerate(ents):
            if not e.Select4(i > 0, _nothing()):
                doc.ClearSelection2(True)
                return False
        try:
            fn = doc.AddHorizontalDimension2 if axis == "x" else doc.AddVerticalDimension2
            dd = fn(place[0], place[1], 0)
        except Exception as e:
            logger.debug(f"intent dim failed: {e}")
            dd = None
        doc.ClearSelection2(True)
        if dd is None:
            return False
        ok = sk.GetConstrainedStatus not in (4, 5, 6)
        try:
            ok = ok and abs(abs(dd.GetDimension2(0).SystemValue) - expect) < 1e-7
        except Exception:
            ok = False
        if not ok:
            try:
                dd.GetAnnotation.Select3(False, _nothing())
                doc.EditDelete()
            except Exception as e:
                logger.warning(f"intent: could not delete a rejected dimension: {e}")
            doc.ClearSelection2(True)
        return ok

    def _delete_segment(self, doc, seg):
        try:
            doc.ClearSelection2(True)
            seg.Select4(False, _nothing())
            doc.EditDelete()
        except Exception:
            pass
        doc.ClearSelection2(True)

    def _apply_intent(self, doc, sk, skip_rects=()) -> Dict:
        """Plan (sketchintent.plan_intent) and apply location intent to the active sketch."""
        items, iobj = self._intent_items(sk, skip_rects)
        if not items:
            return {"planned": 0}
        refs, robj = self._intent_refs(doc, sk)
        plan = sketchintent.plan_intent(items, refs)
        smgr = doc.SketchManager
        lines = {}
        done, failed = {}, []

        def pt(iid):
            return iobj[iid].get("point")

        for a in plan["actions"]:
            op = a["op"]
            ok = False
            try:
                if op == "centerline":
                    (x1, y1), (x2, y2) = a["p1"], a["p2"]
                    smgr.AddToDB = True
                    try:
                        seg = smgr.CreateCenterLine(x1, y1, 0, x2, y2, 0)
                    finally:
                        smgr.AddToDB = False
                    if seg is not None:
                        ends = (seg.GetStartPoint2, seg.GetEndPoint2)
                        ok = all(self._add_rel_safe(doc, sk, [p, robj[r]], "sgATMIDDLE")
                                 for p, r in zip(ends, a["anchors"]))
                        if ok:
                            lines[a["id"]] = seg
                        else:
                            self._delete_segment(doc, seg)
                elif op in ("on_line", "symmetric"):
                    line = lines.get(a["line"])
                    if line is None:            # its centreline could not be made
                        failed.append(op)
                        continue
                    if op == "symmetric":
                        ok = self._add_rel_safe(doc, sk, [pt(a["items"][0]), pt(a["items"][1]), line], "sgSYMMETRIC")
                    elif "point" in iobj[a["item"]]:
                        ok = self._add_rel_safe(doc, sk, [pt(a["item"]), line], "sgCOINCIDENT")
                    else:
                        ax = "x" if a["line"] == "CLx" else "y"
                        o = iobj[a["item"]]
                        ok = self._add_rel_safe(doc, sk, [o[f"{ax}_lo"], o[f"{ax}_hi"], line], "sgSYMMETRIC")
                elif op == "origin_mid":
                    p1, p2 = pt(a["items"][0]), pt(a["items"][1])
                    smgr.AddToDB = True
                    try:
                        seg = smgr.CreateLine(p1.X, p1.Y, 0, p2.X, p2.Y, 0)
                    finally:
                        smgr.AddToDB = False
                    if seg is not None:
                        seg.ConstructionGeometry = True
                        # SolidWorks normally draws the line onto the circles' own centre points, so there
                        # is nothing to relate; only a separate end point needs a coincident relation
                        ok = all(self._same_point(doc, p, q) or self._add_rel_safe(doc, sk, [p, q], "sgCOINCIDENT")
                                 for p, q in ((seg.GetStartPoint2, p1), (seg.GetEndPoint2, p2)))
                        if ok:
                            doc.ClearSelection2(True)
                            seg.Select4(False, _nothing())
                            ok = bool(doc.Extension.SelectByID2("Point1@Origin", "EXTSKETCHPOINT", 0, 0, 0, True, 0,
                                                                _nothing(), 0))
                            if ok:
                                n0 = sk.RelationManager.GetRelationsCount(0)
                                doc.SketchAddConstraints("sgATMIDDLE")
                                ok = sk.RelationManager.GetRelationsCount(0) > n0 and \
                                    sk.GetConstrainedStatus not in (4, 5, 6)
                            doc.ClearSelection2(True)
                        if not ok:
                            self._delete_segment(doc, seg)
                elif op == "in_line":
                    cmd = "sgHORIZONTALPOINTS2D" if a["axis"] == "y" else "sgVERTICALPOINTS2D"
                    ok = self._add_rel_safe(doc, sk, [pt(a["items"][0]), pt(a["items"][1])], cmd)
                elif op == "spacing":
                    p1, p2 = pt(a["items"][0]), pt(a["items"][1])
                    off = 0.006 + 0.1 * a["value"]
                    place = ((p1.X + p2.X) / 2, max(p1.Y, p2.Y) + off) if a["axis"] == "x" else \
                        (max(p1.X, p2.X) + off, (p1.Y + p2.Y) / 2)
                    ok = self._add_dim_safe(doc, sk, [p1, p2], a["axis"], place, a["value"])
                elif op in ("edge_dist", "on_edge"):
                    o = iobj[a["item"]]
                    ent = o.get("point") or o[f"{a['axis']}_{a['side']}"]
                    edge = robj[a["ref"]]
                    if op == "on_edge":
                        cmd = "sgCOINCIDENT" if "point" in o else "sgCOLINEAR"
                        ok = self._add_rel_safe(doc, sk, [ent, edge], cmd)
                    else:
                        it = next(i for i in items if i["id"] == a["item"])
                        r = next(r for r in refs if r["id"] == a["ref"])
                        ex = r["p1"][0] if a["axis"] == "x" else r["p1"][1]
                        pos = it["x"] if a["axis"] == "x" else it["y"]
                        off = 0.006 + 0.1 * a["value"]
                        place = ((pos + ex) / 2, it["y"] + off) if a["axis"] == "x" else (it["x"] + off, (pos + ex) / 2)
                        ok = self._add_dim_safe(doc, sk, [ent, edge], a["axis"], place, a["value"])
            except Exception as e:
                logger.debug(f"intent {op} failed: {e}")
                ok = False
            if ok:
                done[op] = done.get(op, 0) + 1
            else:
                failed.append(op)
        doc.ClearSelection2(True)
        rep = {"planned": len(plan["actions"]), "applied": done, "model_edges": len(refs)}
        if failed:
            rep["not_applied"] = failed     # left to Fully Define Sketch
        return rep

    def _sketch_features(self, doc):
        out = []
        f = doc.FirstFeature
        while f is not None:
            try:
                t = f.GetTypeName2
                if t in ("ProfileFeature", "3DProfileFeature"):
                    out.append(f)
                s = f.GetFirstSubFeature
                while s is not None:
                    if s.GetTypeName2 in ("ProfileFeature", "3DProfileFeature") and \
                            all(s.Name != o.Name for o in out):
                        out.append(s)
                    s = s.GetNextSubFeature
            except Exception:
                pass
            f = f.GetNextFeature
        return out

    # ------------------------------------------------------------ tools
    def fully_define_sketch(self, sketch: str = None, document: str = None, smart: bool = None) -> Dict:
        """Fully define a sketch: the one being edited, or a named sketch of the active/named part.

        smart: add engineer-style size dimensions (rectangle width/height, one diameter per circle size +
               Equal relations, arc radii) before SolidWorks' Fully Define. Default: only if the sketch has
               no dimensions yet (so existing sketches don't get duplicate or conflicting dimensions).
        """
        try:
            if document:
                doc, opened, err = self._ins_doc(document)
                if err:
                    return err
            else:
                doc, err = self.get_active_doc()
                if err:
                    return err
            if doc.GetType != 1:
                return self._result(False, "Open the part (sketches in assemblies aren't supported)",
                                    SwErrors.swInvalidInput)
            prev = None
            try:
                a = self._sw_app.ActiveDoc
                prev = a.GetTitle if a is not None else None
                if prev != doc.GetTitle:
                    self._sw_app.ActivateDoc3(doc.GetTitle, False, 0,
                                              win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0))
                else:
                    prev = None
            except Exception:
                prev = None
            try:
                active = doc.SketchManager.ActiveSketch
                edited_here = False
                if sketch:
                    feat = doc.FeatureByName(sketch)
                    if feat is None or feat.GetTypeName2 not in ("ProfileFeature",):
                        return self._result(False, f"No 2D sketch named '{sketch}'", SwErrors.swInvalidInput)
                    if active is not None:
                        doc.SketchManager.InsertSketch(True)
                    doc.ClearSelection2(True)
                    feat.Select2(False, 0)
                    doc.EditSketch()
                    edited_here = True
                    name = sketch
                else:
                    if active is None:
                        return self._result(False, "No sketch is being edited; give sketch='Sketch3' "
                                            "(check_fully_defined lists them)", SwErrors.swInvalidInput)
                    feat = None
                    name = "active sketch"
                if doc.SketchManager.ActiveSketch is None:
                    return self._result(False, f"Could not edit {name}", SwErrors.swFeatureError)
                if smart is None:
                    smart = feat is None or self._sketch_dim_count(feat) == 0
                rep = self._define_active_sketch(doc, smart=bool(smart))
                if edited_here:
                    doc.SketchManager.InsertSketch(True)
                    doc.EditRebuild3
            finally:
                if prev:
                    try:
                        self._sw_app.ActivateDoc3(prev, False, 0,
                                                  win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0))
                    except Exception:
                        pass
            msg = f"{name}: {rep.get('status', rep.get('why'))}"
            if rep.get("added"):
                msg += f" (added: {rep['added']})"
            if rep.get("geometry_moved"):
                msg += ". WARNING: geometry moved while defining - check it (Ctrl+Z in SolidWorks undoes)"
            return self._result(bool(rep.get("ok")), msg + ". Not saved.",
                                SwErrors.swSuccess if rep.get("ok") else SwErrors.swFeatureError, rep)
        except Exception as e:
            logger.error(f"fully_define_sketch error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def check_fully_defined(self, document: str = None) -> Dict:
        """List every sketch in a part with its definition status (fully / under / over defined)."""
        try:
            if document:
                doc, opened, err = self._ins_doc(document)
            else:
                doc, err = self.get_active_doc()
            if err:
                return err
            rows = []
            for f in self._sketch_features(doc):
                try:
                    sk = f.GetSpecificFeature2
                    st = sk.GetConstrainedStatus
                except Exception:
                    st = 1
                used = []
                try:
                    used = [c.Name for c in (f.GetChildren or []) if c.GetTypeName2 not in ("ProfileFeature",)]
                except Exception:
                    pass
                rows.append({"sketch": f.Name, "status": _STATUS.get(st, str(st)), "used_by": used,
                             "dimensions": self._sketch_dim_count(f)})
            bad = [r for r in rows if r["status"] != "fully defined"]
            msg = (f"{len(rows) - len(bad)} of {len(rows)} sketch(es) fully defined in {doc.GetTitle}"
                   + ("; not fully defined: " + ", ".join(f"{r['sketch']} ({r['status']})" for r in bad) if bad else ""))
            return self._result(True, msg, SwErrors.swSuccess, {"document": doc.GetTitle, "sketches": rows})
        except Exception as e:
            logger.error(f"check_fully_defined error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
