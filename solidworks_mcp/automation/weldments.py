"""
Weldments / tube frames (SolidWorks 2026)
-----------------------------------------
create_tube_frame: centre-line segments (a frame layout) -> 3D sketch -> structural members made
from round / square / rectangular tube (or a library profile), corner treatment where two members
meet end to end, other members trimmed against them, then the cut list.
get_cut_list: the cut list of any weldment part (lengths, end angles, quantities).

Custom tube profiles are generated on demand as .sldlfp files in <repo>/weldment_profiles
(the SolidWorks library only ships a few heavy sizes, e.g. 2 x 2 x 0.25 square tube).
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

_PROFILE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                            "weldment_profiles")
_IN = 0.0254
_MITER, _BUTT1, _BUTT2 = 1, 2, 3


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _byref_int():
    return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


def _darr(objs):
    return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, list(objs))


def _fmt(v):
    return f"{v:g}"


def _norm_unit(unit) -> str:
    """'in' or 'mm' for the unit names this module accepts; anything else is an error.

    Before this, unit='inch' (the spelling set_units uses) silently fell through to millimetres,
    which made every member 25.4x too small."""
    u = (unit or "in").strip().lower()
    if u in ("in", "inch", "inches", '"'):
        return "in"
    if u in ("mm", "millimeter", "millimeters", "millimetre", "millimetres"):
        return "mm"
    raise ValueError(f"Unknown unit '{unit}'; use 'in' or 'mm'")


class WeldmentOperations:
    """Mixin: tube frames and cut lists."""

    # ------------------------------------------------------------ profiles
    def _parse_size(self, size: str, unit: str):
        """'1.5 x 0.065' -> metres list. A trailing 'mm' or 'in' in the string overrides unit."""
        s = size.lower().replace("×", "x").strip()
        u = _norm_unit(unit)
        if s.endswith("mm"):
            u, s = "mm", s[:-2]
        elif s.endswith("in") or s.endswith('"'):
            u, s = "in", s.rstrip('"').removesuffix("in")
        nums = [float(x) for x in re.findall(r"\d*\.?\d+", s)]
        k = _IN if u == "in" else 0.001
        return [n * k for n in nums], u

    def _make_profile(self, shape: str, dims_m: List[float], label: str) -> str:
        """Build (once) a .sldlfp tube profile and return its path."""
        os.makedirs(_PROFILE_DIR, exist_ok=True)
        path = os.path.join(_PROFILE_DIR, f"{label}.sldlfp")
        if os.path.exists(path):
            return path
        prev = None
        try:
            a = self._sw_app.ActiveDoc
            prev = a.GetTitle if a is not None else None
        except Exception:
            pass
        tmpl = self._sw_app.GetUserPreferenceStringValue(8)   # default part template
        doc = self._new_document(tmpl, 0, 0, 0)
        if doc is None:
            raise RuntimeError("could not create a profile part")
        try:
            ex = doc.Extension
            ex.SelectByID2("Front Plane", "PLANE", 0, 0, 0, False, 0, _nothing(), 0)
            doc.SketchManager.InsertSketch(True)
            sm = doc.SketchManager
            sm.AddToDB = True
            try:
                if shape == "round":
                    od, wall = dims_m
                    if wall * 2 >= od:
                        raise ValueError("wall too thick for that OD")
                    sm.CreateCircleByRadius(0, 0, 0, od / 2)
                    sm.CreateCircleByRadius(0, 0, 0, od / 2 - wall)
                else:
                    w, h, wall = dims_m
                    if wall * 2 >= min(w, h):
                        raise ValueError("wall too thick for that tube")
                    sm.CreateCenterRectangle(0, 0, 0, w / 2, h / 2, 0)
                    sm.CreateCenterRectangle(0, 0, 0, w / 2 - wall, h / 2 - wall, 0)
            finally:
                sm.AddToDB = False
            if hasattr(self, "_define_active_sketch"):
                try:
                    self._define_active_sketch(doc, smart=True)
                except Exception:
                    pass
            sm.InsertSketch(True)
            # description goes into the cut list
            desc = label.replace("_", " ")
            try:
                doc.Extension.CustomPropertyManager("").Add3("Description", 30, desc, 2)
            except Exception:
                pass
            sk = None
            f = doc.FirstFeature
            while f is not None:
                if f.GetTypeName2 == "ProfileFeature":
                    sk = f
                f = f.GetNextFeature
            doc.ClearSelection2(True)
            sk.Select2(False, 0)
            ok, code, refusal = self._save_as(doc, path)
            if refusal is not None or not ok or not os.path.exists(path):
                raise RuntimeError(f"saving the profile failed ({refusal['message'] if refusal else code})")
            return path
        finally:
            try:
                self._close_doc(doc, quit=True)     # this call's scratch profile only
            except Exception:
                pass
            if prev:
                try:
                    self._sw_app.ActivateDoc3(prev, False, 0, _byref_int())
                except Exception:
                    pass

    def _resolve_profile(self, profile: str, size: str, unit: str):
        p = (profile or "round").lower().strip()
        if p in ("round", "round tube", "tube", "circular"):
            dims, u = self._parse_size(size, unit)
            if len(dims) != 2:
                raise ValueError("round tube size is 'OD x wall', e.g. '1.5 x 0.065' (in) or '38 x 2 mm'")
            nums = [d / (_IN if u == "in" else 0.001) for d in dims]
            label = f"Round tube {_fmt(nums[0])} x {_fmt(nums[1])}{'' if u == 'in' else ' mm'}"
            return self._make_profile("round", dims, label), label
        if p in ("square", "square tube"):
            dims, u = self._parse_size(size, unit)
            if len(dims) != 2:
                raise ValueError("square tube size is 'side x wall', e.g. '1 x 0.065'")
            nums = [d / (_IN if u == "in" else 0.001) for d in dims]
            label = f"Square tube {_fmt(nums[0])} x {_fmt(nums[0])} x {_fmt(nums[1])}{'' if u == 'in' else ' mm'}"
            return self._make_profile("rect", [dims[0], dims[0], dims[1]], label), label
        if p in ("rect", "rectangular", "rectangular tube", "rect tube"):
            dims, u = self._parse_size(size, unit)
            if len(dims) != 3:
                raise ValueError("rectangular tube size is 'width x height x wall', e.g. '2 x 1 x 0.083'")
            nums = [d / (_IN if u == "in" else 0.001) for d in dims]
            label = (f"Rect tube {_fmt(nums[0])} x {_fmt(nums[1])} x {_fmt(nums[2])}"
                     f"{'' if u == 'in' else ' mm'}")
            return self._make_profile("rect", dims, label), label
        # library profile: "ansi inch/pipe" with size = configuration name
        from .. import paths
        cand = os.path.join(paths.weldment_profiles_dir(), p.replace("/", os.sep))
        if not cand.endswith(".sldlfp"):
            cand += ".sldlfp"
        lib = os.path.abspath(_LIB_DIR)
        if os.path.commonpath([lib, os.path.abspath(cand)]) != lib:
            raise ValueError("library profile must be inside the weldment profiles folder")
        if os.path.exists(cand):
            cfgs = list(self._sw_app.GetConfigurationNames(cand) or [])
            if size not in cfgs:
                raise ValueError(f"{profile} sizes: {cfgs}")
            return cand, f"{os.path.splitext(os.path.basename(cand))[0]} {size}"
        raise ValueError("profile must be round, square, rect, or a library profile like 'ansi inch/pipe'")

    # ------------------------------------------------------------ cut list
    def _cut_list(self, doc) -> List[Dict]:
        rows = []
        f = doc.FirstFeature
        while f is not None:
            if f.GetTypeName2 == "SolidBodyFolder":
                try:
                    f.GetSpecificFeature2.UpdateCutList
                except Exception:
                    pass
                s = f.GetFirstSubFeature
                while s is not None:
                    if s.GetTypeName2 == "CutListFolder":
                        cpm = s.CustomPropertyManager
                        vals = {}
                        for n in (cpm.GetNames or []):
                            vo = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, "")
                            ro = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, "")
                            wr = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
                            lk = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
                            try:
                                cpm.Get6(n, False, vo, ro, wr, lk)
                                vals[n] = ro.value
                            except Exception:
                                pass
                        row = {"item": s.Name, "quantity": vals.get("QUANTITY"), "description": vals.get("Description"),
                               "angle1": vals.get("ANGLE1"), "angle2": vals.get("ANGLE2"),
                               "material": vals.get("Material")}
                        try:
                            ln = float(re.findall(r"[-\d.]+", vals.get("LENGTH", ""))[0])
                            # LENGTH is in the document's length unit
                            unit = {0: "mm", 1: "cm", 2: "m", 3: "in", 4: "ft"}.get(doc.LengthUnit, "in")
                            mm = ln * {"mm": 1, "cm": 10, "m": 1000, "in": 25.4, "ft": 304.8}[unit]
                            row["length_mm"] = round(mm, 3)
                            row["length_in"] = round(mm / 25.4, 4)
                        except Exception:
                            row["length"] = vals.get("LENGTH")
                        rows.append(row)
                    s = s.GetNextSubFeature
            f = f.GetNextFeature
        return rows

    def get_cut_list(self, document: str = None) -> Dict:
        """Weldment cut list: every distinct member length with quantity and end angles."""
        try:
            if document:
                doc, opened, err = self._ins_doc(document)
            else:
                doc, err = self.get_active_doc()
            if err:
                return err
            rows = self._cut_list(doc)
            if not rows:
                return self._result(False, f"{doc.GetTitle} has no weldment cut list", SwErrors.swInvalidInput)
            total = sum(float(r.get("length_mm", 0)) * int(r.get("quantity") or 1) for r in rows)
            return self._result(True, f"{len(rows)} cut list item(s), total tube {total / 25.4:.3f} in "
                                f"({total:.1f} mm)", SwErrors.swSuccess,
                                {"document": doc.GetTitle, "items": rows, "total_length_mm": round(total, 2),
                                 "total_length_in": round(total / 25.4, 3)})
        except Exception as e:
            logger.error(f"get_cut_list error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ------------------------------------------------------------ frame
    @staticmethod
    def _chains(segs_pts, tol=1e-6):
        """Default member groups.
        1. Closed planar loops (a rectangle of rails, even with posts or braces attached at its corners)
           become one group each -> mitred corners all the way round.
        2. Remaining segments joined end to end where exactly two meet become chains.
        3. Everything else is its own group (trimmed against the others)."""
        def key(p):
            return tuple(round(v / tol) for v in p)
        n = len(segs_pts)
        ends = [(key(a), key(b)) for a, b in segs_pts]
        at = {}
        for i, (ka, kb) in enumerate(ends):
            at.setdefault(ka, []).append(i)
            at.setdefault(kb, []).append(i)

        def coplanar(idxs):
            P = [segs_pts[i][0] for i in idxs] + [segs_pts[i][1] for i in idxs]
            p0 = P[0]
            vs = [[q[k] - p0[k] for k in range(3)] for q in P[1:]]
            vs = [v for v in vs if math.sqrt(sum(c * c for c in v)) > 1e-9]
            if len(vs) < 2:
                return True
            a = vs[0]
            nrm = None
            for b in vs[1:]:
                c = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
                if math.sqrt(sum(x * x for x in c)) > 1e-9:
                    nrm = c
                    break
            if nrm is None:
                return True
            L = math.sqrt(sum(x * x for x in nrm))
            return all(abs(sum(v[k] * nrm[k] for k in range(3))) / L < 1e-6 for v in vs)

        used = set()
        groups = []
        best_found = True
        while best_found:
            best_found = False
            best = None
            for s0 in range(n):
                if s0 in used:
                    continue
                start, cur = ends[s0]
                stack = [(cur, [s0])]
                while stack:
                    pt, path = stack.pop()
                    if len(path) > 12:
                        continue
                    for j in at.get(pt, []):
                        if j in path or j in used:
                            continue
                        nxt = ends[j][1] if ends[j][0] == pt else ends[j][0]
                        np_ = path + [j]
                        if not coplanar(np_):
                            continue
                        if nxt == start and len(np_) >= 3:
                            # longest loop; ties -> the loop made of the earliest-listed segments
                            if best is None or len(np_) > len(best) or \
                                    (len(np_) == len(best) and sorted(np_) < sorted(best)):
                                best = np_
                        else:
                            stack.append((nxt, np_))
            if best:
                groups.append(sorted(best))
                used.update(best)
                best_found = True
        # chains through 2-way joints among the rest
        adj = {i: set() for i in range(n) if i not in used}
        for k, ids in at.items():
            free = [i for i in ids if i not in used]
            if len(ids) == 2 and len(free) == 2:
                adj[free[0]].add(free[1])
                adj[free[1]].add(free[0])
        seen = set()
        for i in sorted(adj):
            if i in seen:
                continue
            stack, chain = [i], []
            while stack:
                j = stack.pop()
                if j in seen:
                    continue
                seen.add(j)
                chain.append(j)
                stack.extend(adj[j] - seen)
            groups.append(sorted(chain))
        return groups

    def create_tube_frame(self, segments: List[List[List[float]]], profile: str = "round",
                          size: str = "1.5 x 0.065", unit: str = "in", groups: List[List[int]] = None,
                          corner: str = "miter", material: str = None, new_part: bool = True,
                          save_path: str = None) -> Dict:
        """Tube frame from centre-line segments.

        segments: [[[x1,y1,z1],[x2,y2,z2]], ...] in `unit` (in or mm), model coordinates.
        profile/size: round 'OD x wall', square 'side x wall', rect 'w x h x wall' (inch unless 'mm'
                      is written), or a library profile 'ansi inch/pipe' with size '1.0 sch 40'.
        groups: optional list of segment-index lists; default = chains of segments meeting end to end
                (those get the corner treatment), everything else trimmed where it meets them.
        corner: miter | butt1 | butt2.
        """
        doc = None
        try:
            if not self.is_connected:
                r = self.connect()
                if not r["success"]:
                    return r
            if not segments:
                return self._result(False, "Give at least one segment [[x1,y1,z1],[x2,y2,z2]]", SwErrors.swInvalidInput)
            try:
                unit = _norm_unit(unit)
            except ValueError as ve:
                return self._result(False, str(ve), SwErrors.swInvalidInput)
            if save_path:
                from ..docguard import write_target_problem
                problem = write_target_problem(save_path, None, self._open_paths_or_none())
                if problem:
                    return self._result(False, problem, SwErrors.swFileSaveError)
                if not new_part:
                    refusal = self._guard_refusal(self._sw_app.ActiveDoc, "save_as") \
                        if self._sw_app.ActiveDoc is not None else None
                    if refusal is not None:
                        return refusal
            k = _IN if unit == "in" else 0.001
            pts = []
            for s in segments:
                if len(s) != 2 or any(len(p) != 3 for p in s):
                    return self._result(False, f"Bad segment {s}; use [[x1,y1,z1],[x2,y2,z2]]", SwErrors.swInvalidInput)
                a, b = [v * k for v in s[0]], [v * k for v in s[1]]
                if math.dist(a, b) < 1e-6:
                    return self._result(False, f"Zero-length segment {s}", SwErrors.swInvalidInput)
                pts.append((a, b))
            try:
                ppath, plabel = self._resolve_profile(profile, size, unit)
            except ValueError as ve:
                return self._result(False, str(ve), SwErrors.swInvalidInput)
            from .. import paths
            lib = paths.weldment_profiles_dir()
            cfg = size if os.path.dirname(ppath).lower().startswith(lib.lower()) else None
            if new_part:
                tmpl = self._sw_app.GetUserPreferenceStringValue(8)
                doc = self._new_document(tmpl, 0, 0, 0)
            else:
                doc, err = self.get_active_doc()
                if err:
                    return err
                if doc.GetType != 1:
                    return self._result(False, "Open a part, or use new_part=true", SwErrors.swInvalidInput)
            sm = doc.SketchManager
            sm.Insert3DSketch(True)
            sm.AddToDB = True
            try:
                for a, b in pts:
                    if sm.CreateLine(a[0], a[1], a[2], b[0], b[1], b[2]) is None:
                        raise RuntimeError(f"could not draw segment {a}->{b}")
            finally:
                sm.AddToDB = False
            sm.Insert3DSketch(True)
            sk_feat = None
            f = doc.FirstFeature
            while f is not None:
                if f.GetTypeName2 == "3DProfileFeature":
                    sk_feat = f
                f = f.GetNextFeature
            segs = list(sk_feat.GetSpecificFeature2.GetSketchSegments)
            # map our segments to sketch segments by endpoints (order can differ)

            def match(a, b):
                for g in segs:
                    sp, ep = g.GetStartPoint2, g.GetEndPoint2
                    s_, e_ = (sp.X, sp.Y, sp.Z), (ep.X, ep.Y, ep.Z)
                    if (math.dist(s_, a) < 1e-7 and math.dist(e_, b) < 1e-7) or \
                            (math.dist(s_, b) < 1e-7 and math.dist(e_, a) < 1e-7):
                        return g
                return None
            seg_objs = [match(a, b) for a, b in pts]
            if any(g is None for g in seg_objs):
                raise RuntimeError("could not match sketch segments")
            grouping = groups or self._chains(pts)
            fm = doc.FeatureManager
            try:
                has_weld = False
                f = doc.FirstFeature
                while f is not None:
                    if f.GetTypeName2 == "WeldMemberFeat" or f.Name == "Weldment":
                        has_weld = True
                    f = f.GetNextFeature
                if not has_weld:
                    fm.InsertWeldmentFeature
            except Exception:
                pass
            ct = {"miter": _MITER, "butt1": _BUTT1, "butt2": _BUTT2}.get((corner or "miter").lower(), _MITER)
            gobjs = []
            for idxs in grouping:
                g = fm.CreateStructuralMemberGroup
                g.Segments = _darr([seg_objs[i] for i in idxs])
                if len(idxs) > 1:
                    try:
                        g.ApplyCornerTreatment = True
                        g.CornerTreatmentType = ct
                    except Exception:
                        pass
                gobjs.append(g)
            if cfg:
                feat = fm.InsertStructuralWeldment5(ppath, 1, False, _darr(gobjs), cfg)
            else:
                feat = fm.InsertStructuralWeldment4(ppath, 1, False, _darr(gobjs))
            if feat is None:
                raise RuntimeError("SolidWorks could not build the members. Segments in one group must form a "
                                   "simple chain (no branches); try groups=[[0],[1],...] or check for overlapping "
                                   "or crossing segments.")
            try:
                feat.Name = plabel
            except Exception:
                pass
            mat_msg = None
            if material:
                try:
                    if self._sw_app.ActiveDoc is None or self._sw_app.ActiveDoc.GetTitle != doc.GetTitle:
                        self._sw_app.ActivateDoc3(doc.GetTitle, False, 0, _byref_int())
                    mr = self.set_material(material)
                    mat_msg = mr.get("message")
                except Exception as e:
                    mat_msg = f"material not set: {e}"
            doc.EditRebuild3
            bodies = doc.GetBodies2(0, False) or []
            cl = self._cut_list(doc)
            # descriptions for the cut list
            try:
                f = doc.FirstFeature
                while f is not None:
                    if f.GetTypeName2 == "SolidBodyFolder":
                        s = f.GetFirstSubFeature
                        while s is not None:
                            if s.GetTypeName2 == "CutListFolder":
                                s.CustomPropertyManager.Add3("Description", 30, plabel, 2)
                            s = s.GetNextSubFeature
                    f = f.GetNextFeature
                cl = self._cut_list(doc)
            except Exception:
                pass
            if save_path:
                ok_s, code_s, refusal = self._save_as(doc, save_path)
                if refusal is not None:
                    return refusal
            mp = {}
            try:
                m_ = doc.Extension.CreateMassProperty
                mp = {"volume_in3": round(m_.Volume / _IN ** 3, 4), "mass_kg": round(m_.Mass, 4)}
            except Exception:
                pass
            total = sum(float(r.get("length_mm", 0)) * int(r.get("quantity") or 1) for r in cl)
            msg = (f"{len(bodies)} member(s) of {plabel} on {len(pts)} segment(s) in {doc.GetTitle}; "
                   f"cut list {len(cl)} item(s), total {total / 25.4:.3f} in ({total:.1f} mm)"
                   + (f"; {mat_msg.rstrip('.')}" if mat_msg else "") + ("" if save_path else ". Not saved."))
            return self._result(True, msg, SwErrors.swSuccess,
                                {"document": doc.GetTitle, "feature": feat.Name, "profile_file": ppath,
                                 "groups": grouping, "cut_list": cl, "total_length_in": round(total / 25.4, 3),
                                 **mp})
        except Exception as e:
            logger.error(f"create_tube_frame error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Tube frame failed: {e}", SwErrors.swFeatureError)
