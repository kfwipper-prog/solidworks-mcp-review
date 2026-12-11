"""
Fasteners into holes (SolidWorks 2026)
--------------------------------------
insert_fasteners: puts screws (and optionally washers + nuts) into the Hole Wizard holes of a
component in the active assembly, sized from each hole (M5 tapped -> M5 screw), with a sensible
standard length, and mates them (concentric + head on the face / counterbore floor).

Sources
  generated (default)  simple but correctly sized models built here and cached in <repo>/fasteners:
                       socket head cap screw (ISO 4762 / ANSI B18.3), hex nut (ISO 4032 / finished hex),
                       flat washer (ISO 7089 / SAE). Custom properties Description / PartNumber / Material.
  mcmaster             give mcmaster_pn: if <repo>/fasteners/mcmaster/<pn>.SLDPRT (or .STEP) exists it is
                       used, otherwise a generated stand-in carries the McMaster part number so the BOM says
                       what to buy.
  toolbox              needs the SOLIDWORKS Toolbox add-in; while it is off, generated parts are used.
"""

import os
import re
import math
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "fasteners")
_DIR = os.path.join(_ROOT, "library")
_IN = 25.4

# nominal: (thread dia, head dia, head height, socket across flats, nut AF, nut height, washer ID, OD, thk), mm
METRIC = {
    "M2": (2, 3.8, 2, 1.5, 4, 1.6, 2.2, 5, 0.3), "M2.5": (2.5, 4.5, 2.5, 2, 5, 2, 2.7, 6, 0.5),
    "M3": (3, 5.5, 3, 2.5, 5.5, 2.4, 3.2, 7, 0.5), "M4": (4, 7, 4, 3, 7, 3.2, 4.3, 9, 0.8),
    "M5": (5, 8.5, 5, 4, 8, 4.7, 5.3, 10, 1), "M6": (6, 10, 6, 5, 10, 5.2, 6.4, 12, 1.6),
    "M8": (8, 13, 8, 6, 13, 6.8, 8.4, 16, 1.6), "M10": (10, 16, 10, 8, 16, 8.4, 10.5, 20, 2),
    "M12": (12, 18, 12, 10, 18, 10.8, 13, 24, 2.5), "M16": (16, 24, 16, 14, 24, 14.8, 17, 30, 3),
}
INCH = {  # inches
    "#4": (0.112, 0.183, 0.112, 0.094, 0.25, 0.094, 0.125, 0.312, 0.032),
    "#6": (0.138, 0.226, 0.138, 0.109, 0.3125, 0.109, 0.156, 0.375, 0.049),
    "#8": (0.164, 0.270, 0.164, 0.141, 0.344, 0.125, 0.188, 0.375, 0.049),
    "#10": (0.190, 0.312, 0.190, 0.156, 0.375, 0.125, 0.219, 0.500, 0.049),
    "1/4": (0.250, 0.375, 0.250, 0.188, 0.4375, 0.219, 0.281, 0.625, 0.065),
    "5/16": (0.3125, 0.469, 0.3125, 0.250, 0.500, 0.266, 0.344, 0.688, 0.065),
    "3/8": (0.375, 0.5625, 0.375, 0.3125, 0.5625, 0.328, 0.406, 0.812, 0.065),
    "1/2": (0.500, 0.750, 0.500, 0.375, 0.750, 0.4375, 0.531, 1.062, 0.095),
}
METRIC_LEN = [4, 5, 6, 8, 10, 12, 16, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 80, 90, 100]
INCH_LEN = [0.25, 0.375, 0.5, 0.625, 0.75, 0.875, 1, 1.25, 1.5, 1.75, 2, 2.25, 2.5, 3, 3.5, 4]


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _byref_int():
    return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _unit(v):
    n = math.sqrt(_dot(v, v)) or 1.0
    return [x / n for x in v]


def _xf_apply(a, p):
    R, T, s = a[:9], a[9:12], a[12]
    return [s * (p[0] * R[c] + p[1] * R[3 + c] + p[2] * R[6 + c]) + T[c] for c in range(3)]


def _xf_dir(a, d):
    R = a[:9]
    return [d[0] * R[c] + d[1] * R[3 + c] + d[2] * R[6 + c] for c in range(3)]


def _xf_inv_apply(a, p):
    R, T, s = a[:9], a[9:12], a[12]
    q = [(p[c] - T[c]) / s for c in range(3)]
    return [q[0] * R[r * 3] + q[1] * R[r * 3 + 1] + q[2] * R[r * 3 + 2] for r in range(3)]


class FastenerOperations:
    """Mixin: screws, washers and nuts into holes."""

    # ------------------------------------------------------------ sizes
    @staticmethod
    def _nominal(size: str):
        s = (size or "").strip()
        m = re.match(r"^[Mm](\d+(?:\.\d+)?)", s)
        if m:
            key = f"M{m.group(1).rstrip('0').rstrip('.') if '.' in m.group(1) else m.group(1)}"
            return ("metric", key) if key in METRIC else (None, key)
        m = re.match(r"^(#\d+|\d+/\d+)", s)
        if m:
            key = m.group(1)
            return ("inch", key) if key in INCH else (None, key)
        return None, s

    def _std_len(self, system, want_mm, mode):
        """mode 'down' (largest <= want) or 'up' (smallest >= want)."""
        if system == "metric":
            L = METRIC_LEN
            w = want_mm
        else:
            L = INCH_LEN
            w = want_mm / _IN
        if mode == "down":
            c = [x for x in L if x <= w + 1e-6]
            v = c[-1] if c else L[0]
        else:
            c = [x for x in L if x >= w - 1e-6]
            v = c[0] if c else L[-1]
        return v if system == "metric" else v * _IN

    # ------------------------------------------------------------ part generation
    def _gen_part(self, kind, system, key, length_mm=None, part_number=None):
        """Build (or reuse) a fastener part; returns its path."""
        os.makedirs(_DIR, exist_ok=True)
        d = METRIC[key] if system == "metric" else tuple(v * _IN for v in INCH[key])
        dia, hd, hh, sock, naf, nh, wid, wod, wt = d
        if length_mm is None:
            ltxt = ""
            std = {"shcs": "ISO 4762", "nut": "ISO 4032", "washer": "ISO 7089"}[kind] if system == "metric" \
                else {"shcs": "ANSI B18.3", "nut": "finished hex", "washer": "SAE flat"}[kind]
        elif system == "metric":
            ltxt = f"{length_mm:g}"
            std = {"shcs": "ISO 4762", "nut": "ISO 4032", "washer": "ISO 7089"}[kind]
        else:
            ltxt = f"{length_mm / _IN:g}"
            std = {"shcs": "ANSI B18.3", "nut": "finished hex", "washer": "SAE flat"}[kind]
        if kind == "shcs" and length_mm is None:
            raise ValueError("screw length needed")
        name = {"shcs": f"SHCS {key}x{ltxt}", "nut": f"Hex nut {key}", "washer": f"Washer {key}"}[kind]
        if part_number:
            name += f" [{part_number}]"
        fname = re.sub(r"[\\/:*?\"<>|]", "-", name) + ".SLDPRT"
        path = os.path.join(_DIR, fname)
        if os.path.exists(path):
            return path, name
        prev = None
        try:
            a = self._sw_app.ActiveDoc
            prev = a.GetTitle if a is not None else None
        except Exception:
            pass
        r = self.create_new_part()
        doc = self._sw_app.ActiveDoc if r.get("success") else None
        # Never let `doc` be the document that was active before: the finally below closes `doc`
        # without saving, so a failed create_new_part used to close the user's own work.
        if doc is None or (prev is not None and doc.GetTitle == prev):
            raise RuntimeError("could not create a fastener part")
        try:
            if not r.get("success") or doc is None:
                raise RuntimeError("could not create a fastener part")
            if kind == "shcs":
                L = length_mm
                self.create_sketch("Front")
                cham = min(0.08 * dia, 0.5)
                pts = [(0, -L), (dia / 2 - cham, -L), (dia / 2, -L + cham), (dia / 2, 0), (hd / 2, 0),
                       (hd / 2, hh), (0, hh)]
                for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
                    self.draw_line(x1, y1, x2, y2, "mm")
                self.draw_centerline(0, -L - 1, 0, hh + 1, "mm")
                rr = self.revolve_sketch(360)
                if not rr.get("success"):
                    raise RuntimeError(f"screw revolve failed: {rr.get('message')}")
                # socket: sketch on the head's top face (picked by a ray straight down onto it)
                doc.ClearSelection2(True)
                if not doc.Extension.SelectByRay(0, (hh + 1) / 1000, 0, 0, -1, 0, 1e-4, 2, False, 0, 0):
                    raise RuntimeError("could not pick the screw head face")
                doc.SketchManager.InsertSketch(True)
                sm = doc.SketchManager
                sm.AddToDB = True
                try:
                    sm.CreatePolygon(0, 0, 0, sock / math.sqrt(3) / 1000, 0, 0, 6, True)
                finally:
                    sm.AddToDB = False
                self.cut_extrude(0.6 * hh, False, False, "mm")
            elif kind == "nut":
                # AddToDB: no snapping (a drawn circle otherwise snaps to the hexagon's geometry)
                self.create_sketch("Top")
                sm = doc.SketchManager
                sm.AddToDB = True
                try:
                    sm.CreatePolygon(0, 0, 0, naf / math.sqrt(3) / 1000, 0, 0, 6, True)
                    sm.CreateCircleByRadius(0, 0, 0, dia / 2000)
                finally:
                    sm.AddToDB = False
                self.extrude_sketch(nh, False, "mm")
            else:  # washer
                self.create_sketch("Top")
                sm = doc.SketchManager
                sm.AddToDB = True
                try:
                    sm.CreateCircleByRadius(0, 0, 0, wod / 2000)
                    sm.CreateCircleByRadius(0, 0, 0, wid / 2000)
                finally:
                    sm.AddToDB = False
                self.extrude_sketch(wt, False, "mm")
            if not (doc.GetBodies2(0, True) or []):
                raise RuntimeError(f"building the {kind} failed")
            radii = sorted({round(f.GetSurface.CylinderParams[6] * 2000, 3) for b in doc.GetBodies2(0, True)
                            for f in b.GetFaces() if f.GetSurface.IsCylinder})
            want = {"shcs": [round(dia, 3), round(hd, 3)], "nut": [round(dia, 3)],
                    "washer": [round(wid, 3), round(wod, 3)]}[kind]
            if any(all(abs(w_ - r_) > 0.01 for r_ in radii) for w_ in want):
                raise RuntimeError(f"generated {kind} has diameters {radii} mm, expected {want}")
            cpm = doc.Extension.CustomPropertyManager("")
            desc = {"shcs": f"Socket head cap screw {key} x {ltxt}{' mm' if system == 'metric' else ' in'} ({std})",
                    "nut": f"Hex nut {key} ({std})", "washer": f"Flat washer {key} ({std})"}[kind]
            cpm.Add3("Description", 30, desc, 2)
            cpm.Add3("PartNumber", 30, part_number or name, 2)
            cpm.Add3("Material", 30, "Alloy steel" if kind == "shcs" else "Steel, zinc plated", 2)
            try:
                doc.SetMaterialPropertyName2("", "SOLIDWORKS Materials.sldmat", "Alloy Steel")
            except Exception:
                pass
            ok, code, refusal = self._save_as(doc, path)
            if refusal is not None or not ok:
                raise RuntimeError(f"saving {fname} failed ({refusal['message'] if refusal else code})")
            return path, name
        finally:
            try:
                self._close_doc(doc, quit=True)     # refused unless doc is this call's scratch part
            except Exception:
                pass
            if prev:
                try:
                    self._sw_app.ActivateDoc3(prev, False, 0, _byref_int())
                except Exception:
                    pass

    @staticmethod
    def _select_last_sketch(doc):
        sk = None
        f = doc.FirstFeature
        while f is not None:
            if f.GetTypeName2 == "ProfileFeature":
                sk = f
            f = f.GetNextFeature
        doc.ClearSelection2(True)
        if sk is not None:
            sk.Select2(False, 0)
        return sk

    @staticmethod
    def _sketch_on_plane_at(doc, plane, offset_m):
        doc.ClearSelection2(True)
        doc.Extension.SelectByID2(plane, "PLANE", 0, 0, 0, False, 0, _nothing(), 0)
        rp = doc.FeatureManager.InsertRefPlane(8, offset_m, 0, 0, 0, 0)   # 8 = distance
        doc.ClearSelection2(True)
        rp.Select2(False, 0)
        doc.SketchManager.InsertSketch(True)
        return rp

    # ------------------------------------------------------------ geometry of a fastener model
    @staticmethod
    def _fastener_faces(comp, system_dia_m):
        """Shank (convex cylinder ~ thread dia) and head underside (plane facing the shank tip)."""
        shank, best_len = None, -1
        faces = []
        for b in (comp.GetBodies2(0) or []):
            faces += list(b.GetFaces() or [])
        for f in faces:
            s = f.GetSurface
            if s.IsCylinder:
                p = list(s.CylinderParams)
                if abs(2 * p[6] - system_dia_m) < 0.15 * system_dia_m:
                    bx = f.GetBox
                    ln = max(bx[3] - bx[0], bx[4] - bx[1], bx[5] - bx[2])
                    if ln > best_len:
                        shank, best_len = f, ln
        return shank, faces

    # ------------------------------------------------------------ holes of a component
    def _component_holes(self, comp):
        """Hole Wizard holes of a component: list of dicts in ASSEMBLY coordinates."""
        md = comp.GetModelDoc2
        xf = list(comp.Transform2.ArrayData)
        holes = []
        f = md.FirstFeature
        while f is not None:
            if f.GetTypeName2 in ("HoleWzd", "AdvHoleWzd"):
                try:
                    d = f.GetDefinition
                    size = d.FastenerSize
                    gtype = d.Type
                    cbore_d = getattr(d, "CounterBoreDiameter", 0) or 0
                    csk_d = getattr(d, "CounterSinkDiameter", 0) or 0
                    fname = f.Name
                    faces = list(f.GetFaces or [])
                    cyls = []
                    for fc in faces:
                        s = fc.GetSurface
                        if s.IsCylinder:
                            p = list(s.CylinderParams)
                            cyls.append((p[6], p[:3], _unit(p[3:6]), fc))
                    floors = [fc for fc in faces if fc.GetSurface.IsPlane]
                    # Hole Wizard placement points (model coords) = where each hole starts
                    place_pts = []
                    try:
                        sub = f.GetFirstSubFeature
                        while sub is not None:
                            if sub.GetTypeName2 == "ProfileFeature":
                                sk = sub.GetSpecificFeature2
                                if not (sk.GetSketchSegments or []):
                                    a = list(sk.ModelToSketchTransform.ArrayData)
                                    for sp in (sk.GetSketchPoints2 or []):
                                        place_pts.append(_xf_inv_apply(a, [sp.X, sp.Y, sp.Z]))
                                    break
                            sub = sub.GetNextSubFeature
                    except Exception as e:
                        logger.debug(f"placement points: {e}")
                    # group by axis line (one entry per hole)
                    seen = []
                    for r, ap, ax, fc in sorted(cyls, key=lambda c: c[0]):
                        key = None
                        for h in seen:
                            dvec = [ap[k] - h["ap"][k] for k in range(3)]
                            t = _dot(dvec, h["ax"])
                            off = math.sqrt(max(0, _dot(dvec, dvec) - t * t))
                            if off < 1e-6 and abs(abs(_dot(ax, h["ax"])) - 1) < 1e-6:
                                key = h
                                break
                        if key is None:
                            key = {"ap": ap, "ax": ax, "cyls": []}
                            seen.append(key)
                        key["cyls"].append((r, fc))
                    for h in seen:
                        h["feature"] = fname
                        h["size"] = size
                        h["type"] = gtype
                        h["cbore_d"] = cbore_d
                        h["csk_d"] = csk_d
                        # extent along axis from the faces' edges
                        proj = []
                        for r, fc in h["cyls"]:
                            for e in (fc.GetEdges or []):
                                cp = list(e.GetCurveParams2)
                                for q in (cp[0:3], cp[3:6]):
                                    proj.append(_dot([q[k] - h["ap"][k] for k in range(3)], h["ax"]))
                        lo, hi = min(proj), max(proj)
                        # entry side = the end where the largest cylinder (cbore/clearance) sits, or where
                        # the part's outside is (closest planar outer face). Use the larger-radius end.
                        rmax_face = max(h["cyls"], key=lambda c: c[0])[1]
                        pr = []
                        for e in (rmax_face.GetEdges or []):
                            cp = list(e.GetCurveParams2)
                            for q in (cp[0:3], cp[3:6]):
                                pr.append(_dot([q[k] - h["ap"][k] for k in range(3)], h["ax"]))
                        mid_big = (min(pr) + max(pr)) / 2
                        entry_t = hi if abs(hi - mid_big) < abs(lo - mid_big) else lo
                        if len(h["cyls"]) == 1:
                            # single diameter: entry = end that is on the part's outside -> test via the
                            # Hole Wizard placement: drill tip (cone) is at the far end
                            cones = [fc for fc in faces if fc.GetSurface.IsCone]
                            if cones:
                                cb = cones[0].GetBox
                                cc = [(cb[0] + cb[3]) / 2, (cb[1] + cb[4]) / 2, (cb[2] + cb[5]) / 2]
                                tc = _dot([cc[k] - h["ap"][k] for k in range(3)], h["ax"])
                                entry_t = lo if abs(tc - hi) < abs(tc - lo) else hi
                        # the placement point on this axis decides the entry end (most reliable)
                        for pp in place_pts:
                            dv = [pp[k] - h["ap"][k] for k in range(3)]
                            tt = _dot(dv, h["ax"])
                            if math.sqrt(max(0, _dot(dv, dv) - tt * tt)) < 1e-5:
                                entry_t = lo if abs(tt - lo) < abs(tt - hi) else hi
                                break
                        inward = h["ax"] if entry_t == lo else [-v for v in h["ax"]]
                        entry = [h["ap"][k] + entry_t * h["ax"][k] for k in range(3)]
                        depth = hi - lo
                        # seat: counterbore floor if any, else the entry face
                        seat_t = entry_t
                        if len(h["cyls"]) > 1:
                            for fl in floors:
                                n = _unit(list(fl.Normal))
                                if abs(abs(_dot(n, h["ax"])) - 1) < 1e-6:
                                    cp = list(fl.GetClosestPointOn(*entry))[:3]
                                    tt = _dot([cp[k] - h["ap"][k] for k in range(3)], h["ax"])
                                    if abs(tt - entry_t) > 1e-6:
                                        seat_t = tt
                        seat = [h["ap"][k] + seat_t * h["ax"][k] for k in range(3)]
                        holes.append({
                            "feature": fname, "size": size, "type": gtype,
                            "entry_part": entry, "seat_part": seat, "inward_part": inward,
                            "entry": _xf_apply(xf, entry), "seat": _xf_apply(xf, seat),
                            "inward": _unit(_xf_dir(xf, inward)), "depth_m": depth,
                            "hole_r": min(c[0] for c in h["cyls"]),
                            "hole_face": min(h["cyls"], key=lambda c: c[0])[1],
                            "cbore": len(h["cyls"]) > 1 and cbore_d > 0,
                            "seat_depth_m": abs(seat_t - entry_t)})
                except Exception as e:
                    logger.debug(f"hole read error on {f.Name}: {e}")
            f = f.GetNextFeature
        return holes

    @staticmethod
    def _is_tapped(gtype):
        return 31 <= gtype <= 56

    # ------------------------------------------------------------ assembly ops
    def _comp_face_match(self, comp, part_face):
        """The assembly-context face of `comp` that is the same part face."""
        best = None
        pb = list(part_face.GetBox)
        for b in (comp.GetBodies2(0) or []):
            for f in (b.GetFaces() or []):
                if list(f.GetBox) == pb or all(abs(x - y) < 1e-9 for x, y in zip(f.GetBox, pb)):
                    if abs(f.GetArea - part_face.GetArea) < 1e-12:
                        return f
        return best

    @staticmethod
    def _plane_at(comp, pt_part, axis, tol=1e-6):
        """Planar face of comp (part coords) in the plane through pt with normal along axis, nearest to pt.
        (The point itself is usually inside the hole, i.e. not ON the face.)"""
        best = None
        for b in (comp.GetBodies2(0) or []):
            for f in (b.GetFaces() or []):
                try:
                    if not f.GetSurface.IsPlane:
                        continue
                    n = _unit(list(f.Normal))
                    if abs(abs(_dot(n, axis)) - 1) > 1e-6:
                        continue
                    cp = list(f.GetClosestPointOn(*pt_part))[:3]
                    if abs(_dot([pt_part[k] - cp[k] for k in range(3)], n)) > tol:
                        continue    # different plane
                    d = math.dist(cp, pt_part)
                    if best is None or d < best[0]:
                        best = (d, f)
                except Exception:
                    continue
        return best[1] if best else None

    @staticmethod
    def _cyl_on_axis(comp, ap, ax, r, tol=1e-6):
        for b in (comp.GetBodies2(0) or []):
            for f in (b.GetFaces() or []):
                try:
                    s = f.GetSurface
                    if not s.IsCylinder:
                        continue
                    p = list(s.CylinderParams)
                    if abs(p[6] - r) > tol or abs(abs(_dot(_unit(p[3:6]), ax)) - 1) > 1e-6:
                        continue
                    dvec = [p[k] - ap[k] for k in range(3)]
                    t = _dot(dvec, ax)
                    if math.sqrt(max(0, _dot(dvec, dvec) - t * t)) < tol:
                        return f
                except Exception:
                    continue
        return None

    @staticmethod
    def _end_face(comp, y_level_m, facing):
        """Planar face of a generated fastener at height y (part coords) whose normal is +/-Y."""
        for b in (comp.GetBodies2(0) or []):
            for f in (b.GetFaces() or []):
                try:
                    if not f.GetSurface.IsPlane:
                        continue
                    n = list(f.Normal)
                    if abs(n[1] - facing) > 1e-6:
                        continue
                    bx = f.GetBox
                    if abs(bx[1] - y_level_m) < 1e-6 and abs(bx[4] - y_level_m) < 1e-6:
                        return f
                except Exception:
                    continue
        return None

    def _mate(self, doc, f1, f2, mtype, align):
        """mtype: 0 coincident, 1 concentric; align: 0 aligned, 1 anti, 2 closest."""
        doc.ClearSelection2(True)
        f1.Select4(False, _nothing())
        f2.Select4(True, _nothing())
        e = _byref_int()
        m = doc.AddMate5(mtype, align, False, 0, 0, 0, 1, 1, 0, 0, 0, False, False, 0, e)
        doc.ClearSelection2(True)
        return m is not None and e.value == 1

    def _place(self, doc, path, origin_asm, up_asm):
        """Insert a part so its +Y axis points along up_asm and its origin sits at origin_asm."""
        e, w = _byref_int(), _byref_int()
        try:   # a component must be open/loaded before AddComponent5 accepts it
            ext = os.path.splitext(path)[1].lower()
            self._open_existing(path, 2 if ext == ".sldasm" else 1, 1)
            self._sw_app.ActivateDoc3(doc.GetTitle, False, 0, _byref_int())
        except Exception:
            pass
        comp = doc.AddComponent5(path, 0, "", False, "", origin_asm[0], origin_asm[1], origin_asm[2])
        if comp is None:
            raise RuntimeError(f"could not insert {os.path.basename(path)}")
        y = _unit(up_asm)
        tmp = [1, 0, 0] if abs(y[0]) < 0.9 else [0, 0, 1]
        x = _unit([tmp[1] * y[2] - tmp[2] * y[1], tmp[2] * y[0] - tmp[0] * y[2], tmp[0] * y[1] - tmp[1] * y[0]])
        z = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
        arr = x + y + z + list(origin_asm) + [1.0, 0, 0, 0]
        mu = self._sw_app.GetMathUtility
        o = mu._oleobj_    # pywin32 late binding can't call IMathUtility methods directly
        raw = o.Invoke(o.GetIDsOfNames("CreateTransform"), 0, pythoncom.DISPATCH_METHOD, True,
                       win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, arr))
        comp.Transform2 = win32com.client.Dispatch(raw)
        return comp

    def _faces_of(self, comp):
        out = []
        for b in (comp.GetBodies2(0) or []):
            out += list(b.GetFaces() or [])
        return out

    def insert_fasteners(self, component: str, hole_feature: str = None, length: float = None,
                         washer: bool = False, nut: bool = None, source: str = "generated",
                         mcmaster_pn: str = None, max_holes: int = 50) -> Dict:
        """Screws into the Hole Wizard holes of `component` in the active assembly.

        length: screw length in mm (default: tapped -> longest standard <= thread depth; clearance /
                counterbore -> shortest standard that passes through + washer + nut + 2 threads).
        nut: add nuts on the far side (default: yes for clearance/counterbore through holes).
        """
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if doc.GetType != 2:
                return self._result(False, "Open the assembly first", SwErrors.swInvalidInput)
            comps = doc.GetComponents(False) or []
            hits = self._match_components(comps, component) if hasattr(self, "_match_components") else \
                [c for c in comps if c.Name2.lower() == component.lower()]
            if not hits:
                return self._result(False, f"No component '{component}'", SwErrors.swInvalidInput)
            if len(hits) > 1:
                return self._result(False, f"'{component}' matches {[h.Name2 for h in hits][:6]}; be specific",
                                    SwErrors.swInvalidInput)
            comp = hits[0]
            holes = self._component_holes(comp)
            if hole_feature:
                holes = [h for h in holes if h["feature"].lower() == hole_feature.lower()]
            if not holes:
                return self._result(False, f"No Hole Wizard holes in {comp.Name2}"
                                    + (f" feature '{hole_feature}'" if hole_feature else ""), SwErrors.swInvalidInput)
            notes = []
            if source == "toolbox":
                notes.append("SOLIDWORKS Toolbox add-in is off (Tools > Add-ins > SOLIDWORKS Toolbox Library); "
                             "used generated fasteners instead")
            src_path = None
            if mcmaster_pn and (os.path.basename(str(mcmaster_pn)) != str(mcmaster_pn) or ".." in str(mcmaster_pn)):
                return self._result(False, f"McMaster part number '{mcmaster_pn}' must be a plain part number",
                                    SwErrors.swInvalidInput)
            if mcmaster_pn:
                for ext in (".SLDPRT", ".sldprt", ".STEP", ".step", ".stp"):
                    cand = os.path.join(_ROOT, "mcmaster", mcmaster_pn + ext)
                    if os.path.exists(cand):
                        src_path = cand
                        break
                if src_path is None:
                    notes.append(f"No downloaded model for McMaster {mcmaster_pn} in fasteners\\mcmaster; generated "
                                 "stand-ins carry that part number")
            placed, skipped = [], []
            for h in holes[:max_holes]:
                system, key = self._nominal(h["size"])
                if system is None:
                    skipped.append(f"{h['feature']}: size {h['size']} not in the fastener table")
                    continue
                dia_m = (METRIC[key][0] if system == "metric" else INCH[key][0] * _IN) / 1000
                tapped = self._is_tapped(h["type"])
                through = not tapped and h["depth_m"] > 0
                use_nut = (not tapped) if nut is None else bool(nut)
                wt = (METRIC[key][8] if system == "metric" else INCH[key][8] * _IN)
                nh = (METRIC[key][5] if system == "metric" else INCH[key][5] * _IN)
                pitch = {"M2": .4, "M2.5": .45, "M3": .5, "M4": .7, "M5": .8, "M6": 1, "M8": 1.25, "M10": 1.5,
                         "M12": 1.75, "M16": 2}.get(key, 1.0) if system == "metric" else 25.4 / 20
                if length:
                    L = float(length)
                elif tapped:
                    L = self._std_len(system, h["depth_m"] * 1000 * 0.75 + 0.001, "down")
                else:
                    grip = (h["depth_m"] - h["seat_depth_m"]) * 1000
                    n_wash = (1 if (washer and not h["cbore"]) else 0) + (1 if (washer and use_nut) else 0)
                    L = self._std_len(system, grip + wt * n_wash + (nh if use_nut else 0) + 2 * pitch, "up")
                spath, sname = (src_path, mcmaster_pn) if src_path else \
                    self._gen_part("shcs", system, key, L, mcmaster_pn)
                # screw +Y points out of the hole; its head underside (y=0) sits on the seat
                up = [-v for v in h["inward"]]
                ax_p = h["inward_part"]
                seat_face = self._plane_at(comp, h["seat_part"], ax_p)
                hole_face = self._cyl_on_axis(comp, h["entry_part"], ax_p, h["hole_r"])
                parts_here, mates = [], 0
                seat_pt = list(h["seat"])
                below = seat_face          # the face the next part sits on
                if washer and not h["cbore"]:
                    wpath, _ = self._gen_part("washer", system, key)
                    wc = self._place(doc, wpath, seat_pt, up)
                    parts_here.append(wc)
                    wbot = self._end_face(wc, 0.0, -1)
                    wcyl = self._cyl_on_axis(wc, [0, 0, 0], [0, 1, 0], (METRIC[key][6] if system == "metric"
                                                                        else INCH[key][6] * _IN) / 2000)
                    if below is not None and wbot is not None:
                        mates += self._mate(doc, wbot, below, 0, 1)
                    if hole_face is not None and wcyl is not None:
                        mates += self._mate(doc, wcyl, hole_face, 1, 2)
                    below = self._end_face(wc, wt / 1000, 1)
                    seat_pt = [seat_pt[k] + up[k] * wt / 1000 for k in range(3)]
                sc = self._place(doc, spath, seat_pt, up)
                parts_here.append(sc)
                shank, _ = self._fastener_faces(sc, dia_m)
                under = self._end_face(sc, 0.0, -1)
                if hole_face is not None and shank is not None:
                    mates += self._mate(doc, shank, hole_face, 1, 2)
                if below is not None and under is not None:
                    mates += self._mate(doc, under, below, 0, 1)
                if use_nut and through:
                    far_part = [h["entry_part"][k] + h["inward_part"][k] * h["depth_m"] for k in range(3)]
                    exit_face = self._plane_at(comp, far_part, ax_p)
                    far = [h["entry"][k] + h["inward"][k] * h["depth_m"] for k in range(3)]
                    below2, pos = exit_face, far
                    if washer:
                        wpath, _ = self._gen_part("washer", system, key)
                        wc2 = self._place(doc, wpath, far, h["inward"])
                        parts_here.append(wc2)
                        wb = self._end_face(wc2, 0.0, -1)
                        wcy = self._cyl_on_axis(wc2, [0, 0, 0], [0, 1, 0], (METRIC[key][6] if system == "metric"
                                                                           else INCH[key][6] * _IN) / 2000)
                        if below2 is not None and wb is not None:
                            mates += self._mate(doc, wb, below2, 0, 1)
                        if hole_face is not None and wcy is not None:
                            mates += self._mate(doc, wcy, hole_face, 1, 2)
                        below2 = self._end_face(wc2, wt / 1000, 1)
                        pos = [far[k] + h["inward"][k] * wt / 1000 for k in range(3)]
                    npath, _ = self._gen_part("nut", system, key)
                    nc = self._place(doc, npath, pos, h["inward"])
                    parts_here.append(nc)
                    nb = self._end_face(nc, 0.0, -1)
                    ncy = self._cyl_on_axis(nc, [0, 0, 0], [0, 1, 0], dia_m / 2)
                    if below2 is not None and nb is not None:
                        mates += self._mate(doc, nb, below2, 0, 1)
                    if hole_face is not None and ncy is not None:
                        mates += self._mate(doc, ncy, hole_face, 1, 2)
                placed.append({"hole": h["feature"], "size": h["size"], "screw": f"{key} x "
                               f"{L:g} mm" if system == "metric" else f"{key} x {L / _IN:g} in",
                               "at_mm": [round(v * 1000, 3) for v in h["entry"]],
                               "components": [p.Name2 for p in parts_here], "mates": int(mates)})
            doc.ForceRebuild3(False)
            msg = f"Inserted fasteners in {len(placed)} hole(s) of {comp.Name2}"
            if skipped:
                msg += f"; skipped {len(skipped)}"
            if notes:
                msg += ". " + ". ".join(notes)
            return self._result(bool(placed), msg + ". Not saved.", SwErrors.swSuccess if placed else
                                SwErrors.swFeatureError, {"placed": placed, "skipped": skipped, "notes": notes,
                                                         "library": _ROOT})
        except Exception as e:
            logger.error(f"insert_fasteners error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Fasteners failed: {e}", SwErrors.swFeatureError)
