"""
Hole Wizard (SolidWorks 2026)
-----------------------------
Standard holes from the SolidWorks Hole Wizard tables: tapped (with cosmetic thread),
clearance, counterbore, countersink and drill-size holes, at one or many locations.
Locations are model coordinates (mm) of hole centers on one planar face.

SW2026 notes learned the hard way:
- HoleWizard5 Value1..12 = -1 means "use the standard table"; anything else is position-dependent.
- A plain/clearance hole fails to create with through-all; create blind, then change the end condition.
- IWizardHoleFeatureData2.ModifyDefinition corrupts angle values (drill-point became ~0.5 deg and cut
  through the part), so every modify re-sets all angles explicitly.
- The feature's first sketch holds the hole positions; its points are moved/added in sketch space.
"""

import math
import re
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

_GEN = {"counterbore": 0, "countersink": 1, "clearance": 2, "drill": 2, "tapped": 4}
_END_BLIND, _END_THRU = 0, 1
_TAP_BLIND_COSMETIC, _TAP_THRU_COSMETIC = 46, 48
_ANGLES = ("DrillAngle", "CounterSinkAngle", "NearCounterSinkAngle", "MidCounterSinkAngle",
           "FarCounterSinkAngle", "UnderHeadCounterSinkAngle", "CounterDrillAngle")
_METRIC_COARSE = {"1.6": "0.35", "2": "0.4", "2.5": "0.45", "3": "0.5", "4": "0.7", "5": "0.8", "6": "1.0",
                  "8": "1.25", "10": "1.5", "12": "1.75", "14": "2.0", "16": "2.0", "20": "2.5", "24": "3.0",
                  "30": "3.5"}
_ENUMS = None


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _enums():
    """swWzdHoleStandards_e and swWzdHoleStandardFastenerTypes_e, read from SolidWorks' own type library."""
    global _ENUMS
    if _ENUMS is None:
        from .. import paths
        tl = pythoncom.LoadTypeLib(paths.swconst_tlb())
        out = {}
        for i in range(tl.GetTypeInfoCount()):
            name = tl.GetDocumentation(i)[0]
            if name in ("swWzdHoleStandards_e", "swWzdHoleStandardFastenerTypes_e"):
                ti = tl.GetTypeInfo(i)
                vals = {}
                for j in range(ti.GetTypeAttr().cVars):
                    vd = ti.GetVarDesc(j)
                    vals[ti.GetNames(vd.memid)[0]] = vd.value
                out[name] = vals
        _ENUMS = out
    return _ENUMS


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


class HoleWizardOperations:
    """Mixin: Hole Wizard holes."""

    # ------------------------------------------------------------- lookups
    def _hw_standard(self, standard: Optional[str], size: str, hole_type: str = None):
        stds = _enums()["swWzdHoleStandards_e"]
        if not standard:
            sz = size.strip().lstrip("Øø").strip()
            metric = sz.upper().startswith("M")
            if hole_type == "drill" and re.fullmatch(r"\d+(\.\d+)?", sz) and float(sz) >= 1:
                metric = True  # plain number like 6.8 = mm drill
            standard = "ansi metric" if metric else "ansi inch"
        want = _norm(standard)
        for k, v in stds.items():
            if _norm(k.replace("swStandard", "")) == want:
                return k.replace("swStandard", ""), v
        names = ", ".join(k.replace("swStandard", "") for k in stds)
        raise ValueError(f"Unknown standard '{standard}'. Options: {names}")

    def _hw_fastener(self, std_name: str, hole_type: str, fastener: Optional[str]):
        ft = _enums()["swWzdHoleStandardFastenerTypes_e"]
        pre = "swStandard" + std_name
        # don't let 'AnsiInch' grab 'AnsiInchX' of another standard sharing a prefix (e.g. PEM)
        longer = ["swStandard" + k.replace("swStandard", "") for k in _enums()["swWzdHoleStandards_e"]
                  if k.startswith(pre) and k != pre]
        cands = {k[len(pre):]: v for k, v in ft.items()
                 if k.startswith(pre) and not any(k.startswith(L) for L in longer)}
        if hole_type == "tapped":
            order = ["TappedHole"]
        elif hole_type == "clearance":
            order = ["ScrewClearances"]
        elif hole_type == "drill":
            order = ["AllDrillSizes", "DrillSizes", "FractionalDrillSizes"]
        elif hole_type == "counterbore":
            order = ["SocketHeadCapScrew", "SocketHeadCap", "SocketCapScrew"]
        else:
            order = ["FlatHead82", "CTSKFlatHead", "FlatSocket82", "SocketCTSKFlatHead"]
        if fastener:
            f = _norm(fastener).replace("screw", "")
            hits = [k for k in cands if f in _norm(k)]
            if not hits:
                raise ValueError(f"No '{fastener}' fastener type in {std_name}. Options: {', '.join(cands)}")
            order = hits
        for k in order:
            if k in cands:
                return k, cands[k]
        raise ValueError(f"{std_name} has no {hole_type} table. Options: {', '.join(cands)}")

    @staticmethod
    def _hw_sizes(hole_type: str, size: str) -> List[str]:
        s = size.strip()
        out = [s]
        m = re.fullmatch(r"[Mm](\d+(?:\.\d+)?)", s)
        if hole_type == "tapped" and m and m.group(1) in _METRIC_COARSE:
            out.insert(0, f"M{m.group(1)}x{_METRIC_COARSE[m.group(1)]}")
        if hole_type != "tapped":
            m2 = re.fullmatch(r"([Mm]\d+(?:\.\d+)?)[xX].*", s)
            if m2:
                out.append(m2.group(1).upper())
        if s[:1] == "m":
            out.append("M" + s[1:])
        if hole_type == "drill" and not s.startswith(("Ø", "ø")):
            # Try the table name first: SolidWorks also accepts a bare "6" but then builds a
            # ~0.16 mm hole (found by tests/live/test_part_tools.py).
            out.insert(0, "Ø" + s)
        return list(dict.fromkeys(out))

    @staticmethod
    def _drill_mm(size: str) -> Optional[float]:
        """Diameter in mm a drill size names: 6.8 (mm), 1/4 or 0.25in (inch). Letter/number gauges -> None."""
        s = size.strip().lstrip("Øø").strip().lower()
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(mm)?", s)
        if m and float(m.group(1)) >= 1:
            return float(m.group(1))
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(in|\")", s)
        if m:
            return float(m.group(1)) * 25.4
        m = re.fullmatch(r"(?:(\d+)[ -])?(\d+)/(\d+)\s*(in|\")?", s)
        if m:
            return (float(m.group(1) or 0) + float(m.group(2)) / float(m.group(3))) * 25.4
        return None

    @staticmethod
    def _pitch_mm(size: str) -> Optional[float]:
        m = re.search(r"[xX](\d+(?:\.\d+)?)$", size)
        if m and size.upper().startswith("M"):
            return float(m.group(1))
        m = re.search(r"-(\d+)$", size)  # inch 1/4-20, #10-32
        if m:
            return 25.4 / float(m.group(1))
        return None

    # ------------------------------------------------------------- helpers
    def _hw_modify(self, doc, feat, **props):
        d = feat.GetDefinition
        angles = {}
        for a in _ANGLES:
            try:
                v = getattr(d, a)
                if isinstance(v, float) and v > 0.01:
                    angles[a] = v
            except Exception:
                pass
        d.AccessSelections(doc, _nothing())
        for k, v in props.items():
            setattr(d, k, v)
        for k, v in angles.items():
            if k not in props:
                try:
                    setattr(d, k, v)
                except Exception:
                    pass
        ok = feat.ModifyDefinition(d, doc, _nothing())
        if not ok:
            try:
                d.ReleaseSelectionAccess()
            except Exception:
                pass
        return bool(ok)

    @staticmethod
    def _hw_position_sketch(feat):
        s = feat.GetFirstSubFeature
        while s is not None:
            if s.GetTypeName2 == "ProfileFeature":
                sk = s.GetSpecificFeature2
                if sk is not None and not (sk.GetSketchSegments or []):
                    return s, sk
            s = s.GetNextSubFeature
        return None, None

    def _hw_place(self, doc, feat, pts_m):
        """Move the first hole to pts_m[0] exactly and add points for the rest."""
        sf, sk = self._hw_position_sketch(feat)
        if sk is None:
            return False, "hole position sketch not found"
        a = list(sk.ModelToSketchTransform.ArrayData)

        def to_sk(x, y, z):
            R, T, s = a[:9], a[9:12], a[12]
            return tuple(s * (x * R[c] + y * R[3 + c] + z * R[6 + c]) + T[c] for c in range(3))
        local = [to_sk(*p) for p in pts_m]
        off = [abs(p[2]) for p in local]
        if max(off) > 1e-4:
            i = off.index(max(off))
            return False, f"location {i + 1} is {max(off) * 1000:.3f} mm off the face's plane"
        doc.ClearSelection2(True)
        sf.Select2(False, 0)
        doc.EditSketch()
        smgr = doc.SketchManager
        if smgr.ActiveSketch is None:
            return False, "could not edit the position sketch"
        smgr.AddToDB = True
        try:
            first = smgr.ActiveSketch.GetSketchPoints2[0]
            first.SetCoords(local[0][0], local[0][1], 0)
            for p in local[1:]:
                if smgr.CreatePoint(p[0], p[1], 0) is None:
                    return False, "could not add a hole location"
            smgr.AddToDB = False
            if getattr(self, "auto_define_sketches", False) and hasattr(self, "_define_active_sketch"):
                try:
                    self._last_sketch_definition = self._define_active_sketch(doc, smart=False)
                except Exception as e:
                    logger.debug(f"hole position define failed: {e}")
        finally:
            smgr.AddToDB = False
            smgr.InsertSketch(True)
        doc.EditRebuild3
        return True, None

    def _hw_spec(self, d) -> Dict:
        def mm(v):
            return round(v * 1000.0, 3) if isinstance(v, float) else v
        spec = {}
        fields = ("FastenerSize", "TapDrillDiameter", "TapDrillDepth", "ThruTapDrillDiameter", "ThreadDiameter",
                  "ThreadDepth",
                  "ThruHoleDiameter", "ThruHoleDepth", "HoleDiameter", "HoleDepth", "CounterBoreDiameter",
                  "CounterBoreDepth", "CounterSinkDiameter")
        for f in fields:
            try:
                v = getattr(d, f)
            except Exception:
                continue
            if isinstance(v, float):
                if v > 0:
                    spec[re.sub(r"(?<!^)(?=[A-Z])", "_", f).lower() + "_mm"] = mm(v)
            elif v not in (None, ""):
                spec[re.sub(r"(?<!^)(?=[A-Z])", "_", f).lower()] = v
        try:
            if d.CounterSinkAngle > 0:
                spec["countersink_angle_deg"] = round(math.degrees(d.CounterSinkAngle), 2)
        except Exception:
            pass
        try:
            spec["fit"] = {0: "close", 1: "normal", 2: "loose"}.get(d.HoleFit)
            if spec["fit"] is None:
                del spec["fit"]
        except Exception:
            pass
        try:
            spec["end"] = "through" if d.EndCondition == _END_THRU else "blind"
        except Exception:
            pass
        return spec

    # ------------------------------------------------------------- tool
    def hole_wizard(self, hole_type: str, size: str, locations: List[List[float]], end: str = "through",
                    depth: float = None, standard: str = None, fastener: str = None, fit: str = "normal",
                    drill_depth: float = None, cosmetic_thread: bool = True) -> Dict:
        """Create Hole Wizard holes on one planar face of the active part.

        hole_type: tapped | clearance | counterbore | countersink | drill
        size: e.g. M6, M8x1.25, 1/4-20, #10-32 (tapped); M5, 1/4, #10 (clearance/cbore/csk); 6.8, 1/4 (drill)
        locations: [[x, y, z], ...] model coordinates (mm) of hole centers, all on the same face.
        end: through | blind. depth (mm) for blind; for tapped holes it is the THREAD depth and the
             drill goes deeper (drill_depth, default thread depth + 3 pitches).
        """
        doc = None
        feat = None
        self._last_sketch_definition = None
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if doc.GetType != 1:
                return self._result(False, "Hole Wizard works on parts; open the part first", SwErrors.swInvalidInput)
            ht = (hole_type or "").lower().strip().replace(" ", "")
            ht = {"tap": "tapped", "threaded": "tapped", "cbore": "counterbore", "csink": "countersink",
                  "csk": "countersink", "simple": "drill", "hole": "drill"}.get(ht, ht)
            if ht not in _GEN:
                return self._result(False, "hole_type must be tapped, clearance, counterbore, countersink or drill",
                                    SwErrors.swInvalidInput)
            if not locations:
                return self._result(False, "Give at least one location [x, y, z] in mm", SwErrors.swInvalidInput)
            pts = []
            for p in locations:
                if len(p) != 3:
                    return self._result(False, f"Location {p} must be [x, y, z] (mm, model coordinates)",
                                        SwErrors.swInvalidInput)
                pts.append(tuple(float(v) / 1000.0 for v in p))
            end_l = (end or "through").lower()
            thru = end_l.startswith("thr")
            if not thru and not depth:
                return self._result(False, "Blind holes need depth (mm)", SwErrors.swInvalidInput)
            fit_i = {"close": 0, "normal": 1, "loose": 2}.get((fit or "normal").lower())
            if fit_i is None:
                return self._result(False, "fit must be close, normal or loose", SwErrors.swInvalidInput)
            try:
                std_name, std_i = self._hw_standard(standard, size, ht)
                ft_name, ft_i = self._hw_fastener(std_name, ht, fastener)
            except ValueError as ve:
                return self._result(False, str(ve), SwErrors.swInvalidInput)

            # ---- find the flat face under the first location (nearest face, not the view direction)
            x, y, z = pts[0]
            face, best = None, 1e9
            for body in (doc.GetBodies2(0, True) or []):
                for fc in (body.GetFaces() or []):
                    try:
                        if not fc.GetSurface.IsPlane:
                            continue
                        cp = fc.GetClosestPointOn(x, y, z)
                        dd = math.dist((x, y, z), tuple(cp[:3]))
                        if dd < best:
                            face, best = fc, dd
                    except Exception:
                        continue
            if face is None or best > 1e-5:
                return self._result(False, f"No flat face at {locations[0]} mm"
                                    + (f" (nearest flat face is {best * 1000:.3f} mm away)" if face else ""),
                                    SwErrors.swInvalidInput)
            for i, p in enumerate(pts):
                cp = face.GetClosestPointOn(*p)
                dist = math.dist(p, tuple(cp[:3]))
                if dist > 1e-5:
                    return self._result(False, f"Location {i + 1} {locations[i]} is not on the same face as the "
                                        f"first ({dist * 1000:.3f} mm away). Holes in one call share one face.",
                                        SwErrors.swInvalidInput)
            nrm = list(face.Normal)  # outward normal of a planar face

            def pick_face():
                doc.ClearSelection2(True)
                return doc.Extension.SelectByRay(x + nrm[0] * 1e-3, y + nrm[1] * 1e-3, z + nrm[2] * 1e-3,
                                                 -nrm[0], -nrm[1], -nrm[2], 1e-4, 2, False, 0, 0)

            vol0 = None
            try:
                vol0 = doc.Extension.CreateMassProperty.Volume
            except Exception:
                pass
            before = set()
            f0 = doc.FirstFeature
            while f0 is not None:
                before.add(f0.Name)
                f0 = f0.GetNextFeature

            # ---- create (table values: every Value = -1); blind first, it always works
            thread_mm = None
            if ht == "tapped" and not thru:
                thread_mm = float(depth)
            create_depth = (float(drill_depth or depth or 10.0)) / 1000.0
            used_size = None
            vals = [-1] * 12
            if ht in ("clearance", "drill"):
                vals[0] = fit_i      # Value1 = screw fit for plain holes
            elif ht in ("counterbore", "countersink"):
                vals[3] = fit_i      # Value4 = screw fit (fit can't be changed afterwards)
            want_mm = self._drill_mm(size) if ht == "drill" else None
            first_ok = None
            for sz in self._hw_sizes(ht, size):
                if not pick_face():
                    return self._result(False, f"Could not select the face at {locations[0]} mm",
                                        SwErrors.swFeatureError)
                feat = doc.FeatureManager.HoleWizard5(_GEN[ht], std_i, ft_i, sz, _END_BLIND, -1, create_depth, -1,
                                                      *vals, "", False, True, True, True, True, False)
                if feat is not None and want_mm:
                    # SolidWorks accepts size names that aren't in its table and silently uses the
                    # table's first entry (a 0.16 mm drill). Check the diameter it really made.
                    got = (feat.GetDefinition.HoleDiameter or 0) * 1000.0
                    if abs(got - want_mm) > 0.005:
                        self.delete_feature(feat.Name)
                        first_ok = first_ok or sz
                        feat = None
                        continue
                if feat is not None:
                    used_size = sz
                    break
            if feat is None and want_mm and first_ok:
                # not a table size: make it with the first accepted name, then set the diameter
                pick_face()
                feat = doc.FeatureManager.HoleWizard5(_GEN[ht], std_i, ft_i, first_ok, _END_BLIND, -1, create_depth,
                                                      -1, *vals, "", False, True, True, True, True, False)
                if feat is not None:
                    if not self._hw_modify(doc, feat, HoleDiameter=want_mm / 1000.0):
                        self.delete_feature(feat.Name)
                        feat = None
                    else:
                        used_size = first_ok
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, f"SolidWorks did not accept size '{size}' for {std_name} {ft_name}. "
                                    "Metric tapped sizes look like M8x1.25, inch like 1/4-20 or #10-32; "
                                    "clearance/counterbore sizes like M6, 1/4, #10.", SwErrors.swFeatureError)

            # ---- set the spec
            props = {}
            if ht == "tapped":
                pitch = self._pitch_mm(used_size) or 1.0
                if thru:
                    props.update(Type=_TAP_THRU_COSMETIC, EndCondition=_END_THRU, ThreadEndCondition=1)
                else:
                    dd = float(drill_depth) if drill_depth else thread_mm + 3 * pitch
                    props.update(Type=_TAP_BLIND_COSMETIC, TapDrillDepth=dd / 1000.0)
                props["CosmeticThreadType"] = 1 if cosmetic_thread else 0
            elif thru:
                props["EndCondition"] = _END_THRU
            if props and not self._hw_modify(doc, feat, **props):
                raise RuntimeError("could not apply the hole settings")
            if ht == "tapped" and not thru and cosmetic_thread:
                # thread length only sticks once the cosmetic thread exists
                if not self._hw_modify(doc, feat, ThreadDepth=thread_mm / 1000.0):
                    raise RuntimeError("could not set thread depth")

            # ---- exact positions
            ok, why = self._hw_place(doc, feat, pts)
            if not ok:
                raise RuntimeError(why)

            d = feat.GetDefinition
            n = d.GetSketchPointCount
            w = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
            code = feat.GetErrorCode2(w)
            if n != len(pts) or code:
                raise RuntimeError(f"hole feature has {n} location(s), error code {code}")
            spec = self._hw_spec(d)
            data = {"feature": feat.Name, "standard": std_name, "fastener_type": ft_name, "count": n,
                    "locations_mm": [list(p) for p in locations], "spec": spec}
            try:
                vol1 = doc.Extension.CreateMassProperty.Volume
                if vol0 is not None:
                    data["volume_removed_mm3"] = round((vol0 - vol1) * 1e9, 3)
            except Exception:
                pass
            bits = [f"{n} x {spec.get('fastener_size', used_size)} {ht}"]
            if ht == "tapped":
                bits.append(f"tap drill {spec.get('tap_drill_diameter_mm') or spec.get('thru_tap_drill_diameter_mm')} mm")
                bits.append("threaded through" if thru else f"thread {spec.get('thread_depth_mm')} mm deep, drill "
                            f"{spec.get('tap_drill_depth_mm')} mm")
                if thru:
                    spec.pop("thread_depth_mm", None)
            else:
                dia = spec.get("thru_hole_diameter_mm") or spec.get("hole_diameter_mm")
                bits.append(f"hole {dia} mm " + ("through" if thru else f"x {depth} mm deep"))
                if "counter_bore_diameter_mm" in spec:
                    bits.append(f"cbore {spec['counter_bore_diameter_mm']} x {spec.get('counter_bore_depth_mm')} mm")
                if "counter_sink_diameter_mm" in spec:
                    bits.append(f"csk {spec['counter_sink_diameter_mm']} mm x {spec.get('countersink_angle_deg')} deg")
            warn, sk_def = self._take_sketch_definition() if hasattr(self, "_take_sketch_definition") else ("", None)
            if sk_def is not None:
                data["position_sketch_definition"] = sk_def
            return self._result(True, f"{feat.Name}: " + ", ".join(bits) + "." + warn + " Not saved.",
                                SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"hole_wizard error: {e}\n{traceback.format_exc()}")
            msg = f"Hole Wizard failed: {e}"
            if feat is not None and doc is not None:
                try:
                    if doc.SketchManager.ActiveSketch is not None:
                        doc.SketchManager.InsertSketch(True)
                    doc.ClearSelection2(True)
                    feat.Select2(False, 0)
                    doc.EditDelete()
                    doc.ClearSelection2(True)
                    msg += " (partial hole removed)"
                except Exception:
                    msg += f" (a partial feature '{feat.Name}' may remain; delete it)"
            return self._result(False, msg, SwErrors.swFeatureError)
