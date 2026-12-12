"""
Advanced part features (SolidWorks 2026)
----------------------------------------
- draw_spline: a spline through points in the active sketch (sweep paths, free-form outlines).
- sweep: a profile sketch (or an automatic round profile) swept along a path sketch.
- loft: a solid blended through two or more closed sketches.
- configurations: list / add / activate configurations, suppress a feature in one configuration.
- sheet metal: base flange from a sketch, edge flange off a sheet edge, flatten / fold.

Every tool returns the measured result afterwards (volume, bounding box), so a caller can
check the geometry against a hand calculation without another call.

Credits (all MIT licensed; ideas and verified SolidWorks API call sequences re-implemented here):
- hjbaard/SolidWorks-MCP (c) 2026 Henk Jan Baard: sweep (InsertProtrusionSwept4 argument list,
  circular profile), loft (InsertProtrusionBlend), "measured result after each call".

Not ported: hjbaard's modeled Thread feature (CreateDefinition 87). Through late-bound COM on
SW 2026 CreateFeature returned nothing, and a retry with ReverseDirection made SolidWorks throw a
server fault that left the scratch part unclosable. Too risky next to open user documents;
threads stay as Hole Wizard tapped holes with cosmetic threads.
- HarrierPigeon/Solidworks-MCP-Server (c) 2026 Joseph Robertson: configurations
  (AddConfiguration3 / ShowConfiguration2).
- andrewbartels1/SolidworksMCP-python (c) 2025 ESPO Corporation: sheet metal (InsertSheetMetal-
  BaseFlange2 with DirToUse=1 and a K-factor bend allowance, the edge-flange profile sequence
  InsertSketchForEdgeFlange -> SketchUseEdge -> InsertSheetMetalEdgeFlange2, flatten by
  unsuppressing the Flat-Pattern feature because SetBendState does nothing on SW 2026).
"""

import math
import re
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors
from ..com_helpers import nothing as _nothing, com_val as _v

logger = logging.getLogger(__name__)

_K_FACTOR = 2                # swBendAllowanceTypes_e
_EDGE_DEFAULT_RADIUS = 1     # swInsertEdgeFlangeOptions_e: use the sheet's radius
_EDGE_FLIP = 4               # flip the flange
_MATERIAL_INSIDE = 1         # swFlangePositionTypes_e
_RELIEF_RECTANGULAR = 1
_OUTER_VIRTUAL_SHARP = 1


def _dispatch_array(items):
    return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, list(items))


class AdvancedFeatureOperations:
    """Mixin: spline, sweep, loft, configurations, sheet metal."""

    # ------------------------------------------------------------------ helpers
    def _adv_measure(self, doc) -> Dict:
        out = {}
        try:
            mp = doc.Extension.CreateMassProperty
            out["volume_mm3"] = round(mp.Volume * 1e9, 3)
        except Exception:
            pass
        try:
            boxes = [b.GetBodyBox() for b in (doc.GetBodies2(0, True) or [])]
            if boxes:
                lo = [min(b[i] for b in boxes) for i in range(3)]
                hi = [max(b[i + 3] for b in boxes) for i in range(3)]
                out["bounding_box_mm"] = {"min": [round(v * 1000, 4) for v in lo],
                                          "max": [round(v * 1000, 4) for v in hi],
                                          "size": [round((h - l) * 1000, 4) for l, h in zip(lo, hi)]}
        except Exception:
            pass
        return out

    def _adv_part(self):
        doc, err = self.get_active_doc()
        if err:
            return None, err
        if doc.GetType != 1:
            return None, self._result(False, "Open or create a part first", SwErrors.swInvalidInput)
        return doc, None

    def _adv_sketch_names(self, doc) -> List[str]:
        out, f = [], doc.FirstFeature
        while f is not None:
            if f.GetTypeName2 in ("ProfileFeature", "3DProfileFeature"):
                out.append(f.Name)
            f = f.GetNextFeature
        return out

    def _adv_close_sketch(self, doc):
        try:
            if doc.SketchManager.ActiveSketch is not None:
                doc.SketchManager.InsertSketch(True)
        except Exception:
            pass
        doc.ClearSelection2(True)

    def _adv_feature(self, doc, name):
        """Feature by name, including sub-features such as mates inside the Mates folder."""
        f = doc.FirstFeature
        while f is not None:
            if f.Name == name:
                return f
            try:
                sub = f.GetFirstSubFeature
                while sub is not None:
                    if sub.Name == name:
                        return sub
                    sub = sub.GetNextSubFeature
            except Exception:
                pass
            f = f.GetNextFeature
        return None

    def _adv_select_sketch(self, doc, name, append, mark) -> bool:
        return bool(doc.Extension.SelectByID2(name, "SKETCH", 0, 0, 0, append, mark, _nothing(), 0))

    def _adv_done(self, doc, feat, what, extra=None, before=None):
        data = {"feature": feat.Name}
        try:
            code = feat.GetErrorCode2(win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False))
            if code:
                data["rebuild_error_code"] = code
        except Exception:
            pass
        data.update(self._adv_measure(doc))
        if before is not None and "volume_mm3" in data:
            data["volume_change_mm3"] = round(data["volume_mm3"] - before, 3)
        if extra:
            data.update(extra)
        msg = f"{feat.Name}: {what}"
        if "volume_mm3" in data:
            msg += f"; volume now {data['volume_mm3']} mm^3"
        return self._result(True, msg, SwErrors.swSuccess, data)

    # ------------------------------------------------------------------ spline
    def draw_spline(self, points: List[List[float]], unit: str = None) -> Dict:
        """Spline through [[x, y], ...] (or [x, y, z]) points in the active sketch."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if doc.SketchManager.ActiveSketch is None:
                return self._result(False, "No active sketch: call create_sketch first", SwErrors.swSketchError)
            pts = [[float(c) for c in p] + [0.0] * (3 - len(p)) for p in (points or [])]
            if len(pts) < 2 or len({tuple(p) for p in pts}) != len(pts):
                return self._result(False, "A spline needs 2 or more distinct points", SwErrors.swInvalidInput)
            coords = [self._units.to_meters(c, unit) for p in pts for c in p[:3]]
            sm = doc.SketchManager
            sm.AddToDB = True
            try:
                seg = sm.CreateSpline2(win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, coords), False)
            finally:
                sm.AddToDB = False
            if seg is None:
                return self._result(False, "SolidWorks made no spline", SwErrors.swSketchError)
            length = None
            try:
                length = round(_v(seg, "GetLength") * 1000, 4)
            except Exception:
                pass
            return self._result(True, f"Spline through {len(pts)} points" + (f", {length} mm long" if length else ""),
                                SwErrors.swSuccess, {"points": len(pts), "length_mm": length})
        except Exception as e:
            logger.error(f"draw_spline error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    # ------------------------------------------------------------------ sweep
    def sweep(self, path_sketch: str = None, profile_sketch: str = None, diameter: float = None,
              unit: str = None) -> Dict:
        """Sweep a closed profile sketch along a path sketch (an open chain of lines/arcs/splines).

        Give diameter instead of profile_sketch for a round bar/pipe: SolidWorks builds the circle
        perpendicular to the path. Defaults: path = the last sketch; profile = the one before it.
        """
        try:
            doc, err = self._adv_part()
            if err:
                return err
            self._adv_close_sketch(doc)
            names = self._adv_sketch_names(doc)
            path = path_sketch or (names[-1] if names else None)
            if not path or path not in names:
                return self._result(False, f"Path sketch '{path}' not found. Sketches: {names}", SwErrors.swInvalidInput)
            circular = diameter is not None and diameter > 0
            prof = None
            if not circular:
                prof = profile_sketch
                if not prof:
                    earlier = [n for n in names if n != path]
                    prof = earlier[-1] if earlier else None
                if not prof or prof not in names:
                    return self._result(False, "Give profile_sketch (a closed sketch) or diameter for a round sweep",
                                        SwErrors.swInvalidInput)
            before = self._adv_measure(doc).get("volume_mm3")
            doc.ClearSelection2(True)
            if prof and not self._adv_select_sketch(doc, prof, False, 1):  # mark 1 = profile
                return self._result(False, f"Could not select profile '{prof}'", SwErrors.swSelectionError)
            if not self._adv_select_sketch(doc, path, bool(prof), 4):      # mark 4 = path
                return self._result(False, f"Could not select path '{path}'", SwErrors.swSelectionError)
            d_m = self._units.to_meters(diameter, unit) if circular else 0.0
            feat = doc.FeatureManager.InsertProtrusionSwept4(
                False, False, 0, False, False, 0, 0,   # propagate, alignment, twist, tangency, smoothing, start/end match
                False, 0.0, 0.0, 0, 0,                 # thin body, thickness 1/2, thin type, path align
                True, True, True, 0.0, True,           # merge, feat scope, auto select, twist angle, merge smooth faces
                circular, d_m, 0)                      # circular profile, its diameter, direction
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Sweep failed: the profile must be closed and must not "
                                    "self-intersect along the path (bends tighter than the profile?)",
                                    SwErrors.swFeatureError)
            what = (f"Ø{diameter} round sweep along {path}" if circular else f"swept {prof} along {path}")
            return self._adv_done(doc, feat, what, {"path": path, "profile": prof}, before)
        except Exception as e:
            logger.error(f"sweep error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ loft
    def loft(self, sketches: List[str] = None, count: int = None) -> Dict:
        """Loft a solid through closed sketches in order (on different, e.g. offset, planes).
        sketches: names in order; or count = use the last N sketches."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            self._adv_close_sketch(doc)
            names = self._adv_sketch_names(doc)
            if isinstance(sketches, str):
                sketches = [s.strip() for s in sketches.split(",") if s.strip()]
            if not sketches:
                n = int(count or 2)
                sketches = names[-n:]
            if len(sketches) < 2:
                return self._result(False, "A loft needs 2 or more sketches", SwErrors.swInvalidInput)
            missing = [s for s in sketches if s not in names]
            if missing:
                return self._result(False, f"Sketch(es) not found: {missing}. Sketches: {names}", SwErrors.swInvalidInput)
            before = self._adv_measure(doc).get("volume_mm3")
            doc.ClearSelection2(True)
            for i, s in enumerate(sketches):
                if not self._adv_select_sketch(doc, s, i > 0, 1):
                    return self._result(False, f"Could not select '{s}'", SwErrors.swSelectionError)
            feat = doc.FeatureManager.InsertProtrusionBlend(
                False, False, False, 1.0, 0, 0, 0.0, 0.0, False, False,   # closed, tangency, non-rational, tess, matching, tangents
                False, 0.0, 0.0, 0, True, True, True)                     # thin, thicknesses, thin type, merge, scope, auto
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Loft failed: each sketch must be one closed outline on its own plane",
                                    SwErrors.swFeatureError)
            return self._adv_done(doc, feat, f"loft through {', '.join(sketches)}", {"sketches": sketches}, before)
        except Exception as e:
            logger.error(f"loft error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ configurations
    def list_configurations(self) -> Dict:
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            names = list(_v(doc, "GetConfigurationNames") or [])
            active = doc.ConfigurationManager.ActiveConfiguration.Name
            return self._result(True, f"{len(names)} configuration(s); active: {active}", SwErrors.swSuccess,
                                {"configurations": names, "active": active})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def add_configuration(self, name: str, activate: bool = True) -> Dict:
        """Add a configuration (a copy of the active one) and optionally make it active."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            name = (name or "").strip()
            if not name:
                return self._result(False, "Give a configuration name", SwErrors.swInvalidInput)
            if name in list(_v(doc, "GetConfigurationNames") or []):
                return self._result(False, f"Configuration '{name}' already exists", SwErrors.swInvalidInput)
            cfg = doc.AddConfiguration3(name, "", "", 0)
            if cfg is None:
                return self._result(False, f"Could not add configuration '{name}'", SwErrors.swFeatureError)
            if activate:
                doc.ShowConfiguration2(name)
                doc.ForceRebuild3(True)
            return self.list_configurations()
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def activate_configuration(self, name: str) -> Dict:
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            active = _v(_v(doc, "GetActiveConfiguration"), "Name")
            if name != active and not doc.ShowConfiguration2(name):     # ShowConfiguration2 is False if already active
                return self._result(False, f"No configuration '{name}'. Available: "
                                    f"{list(_v(doc, 'GetConfigurationNames') or [])}", SwErrors.swInvalidInput)
            doc.ForceRebuild3(True)
            data = {"active": name}
            data.update(self._adv_measure(doc))
            return self._result(True, f"Configuration '{name}' active", SwErrors.swSuccess, data)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def suppress_feature(self, name: str, suppress: bool = True, configuration: str = None) -> Dict:
        """Suppress / unsuppress a feature in one configuration (default: the active one) or 'all'."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            feat = self._adv_feature(doc, name)
            if feat is None:
                return self._result(False, f"No feature '{name}'", SwErrors.swInvalidInput)
            state = 0 if suppress else 2        # swSuppressFeature / swUnSuppressFeature
            if configuration and configuration.lower() == "all":
                ok = feat.SetSuppression2(state, 2, _nothing())   # swAllConfiguration
            elif configuration:
                cfgs = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [configuration])
                ok = feat.SetSuppression2(state, 3, cfgs)        # swSpecifyConfiguration
            else:
                ok = feat.SetSuppression2(state, 1, _nothing())   # swThisConfiguration
            doc.ForceRebuild3(True)
            if not ok:
                return self._result(False, f"Could not {'suppress' if suppress else 'unsuppress'} '{name}'",
                                    SwErrors.swFeatureError)
            data = {"feature": name, "suppressed": suppress, "configuration": configuration or "active"}
            data.update(self._adv_measure(doc))
            return self._result(True, f"{'Suppressed' if suppress else 'Unsuppressed'} {name}", SwErrors.swSuccess, data)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ------------------------------------------------------------------ sheet metal
    def create_base_flange(self, thickness: float, bend_radius: float, k_factor: float = 0.5,
                           depth: float = None, sketch: str = None, reverse: bool = False,
                           unit: str = None) -> Dict:
        """Sheet-metal base flange from a sketch: a closed sketch makes a flat plate; an open
        profile (an L, U, Z...) is extruded by depth. Makes the part a sheet-metal part."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            self._adv_close_sketch(doc)
            names = self._adv_sketch_names(doc)
            sk = sketch or (names[-1] if names else None)
            if not sk or sk not in names:
                return self._result(False, f"Sketch '{sk}' not found. Sketches: {names}", SwErrors.swInvalidInput)
            before = self._adv_measure(doc).get("volume_mm3")
            to_m = lambda v: self._units.to_meters(v, unit)
            if not self._adv_select_sketch(doc, sk, False, 0):
                return self._result(False, f"Could not select '{sk}'", SwErrors.swSelectionError)
            fm = doc.FeatureManager
            cba = fm.CreateCustomBendAllowance  # a property in SW 2026 dynamic dispatch
            cba.Type = _K_FACTOR
            cba.KFactor = float(k_factor)
            feat = fm.InsertSheetMetalBaseFlange2(
                to_m(thickness), bool(reverse), to_m(bend_radius),
                to_m(depth) if depth else 0.0, 0.0, False,  # extrude dist 1/2, flip
                0, 0, 1,                                    # end conditions blind, DirToUse=1 (0 builds nothing)
                cba, False, 0, 0.0, 0.0, 0.5, True,         # bend allowance, relief settings
                False, True, True)                          # merge, scope, auto select
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, f"No base flange from '{sk}': one profile on a plane; an open profile "
                                    "needs depth", SwErrors.swFeatureError)
            return self._adv_done(doc, feat, f"base flange from {sk}, t={thickness}, R={bend_radius}, K={k_factor}",
                                  {"sketch": sk, "thickness": thickness, "bend_radius": bend_radius,
                                   "k_factor": k_factor}, before)
        except Exception as e:
            logger.error(f"base flange error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def add_edge_flange(self, x: float, y: float, z: float, length: float, angle: float = 90.0,
                        bend_radius: float = None, flip: bool = False, unit: str = None) -> Dict:
        """Edge flange off the sheet edge nearest (x, y, z): full edge width, flange length measured
        from the edge, bend radius = the sheet's unless given."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            to_m = lambda v: self._units.to_meters(v, unit)
            p = [to_m(v) for v in (x, y, z)]
            best, bd = None, 1e9
            for body in (doc.GetBodies2(0, True) or []):
                for e in (body.GetEdges() or []):
                    try:
                        cp = e.GetClosestPointOn(*p)
                        d = math.dist(p, tuple(cp[:3]))
                    except Exception:
                        continue
                    if d < bd:
                        best, bd = e, d
            if best is None or bd > 1e-3:
                return self._result(False, f"No sheet edge at ({x}, {y}, {z})", SwErrors.swInvalidInput)
            before = self._adv_measure(doc).get("volume_mm3")
            doc.ClearSelection2(True)
            best.Select4(False, _nothing())
            edge = doc.SelectionManager.GetSelectedObject6(1, -1)
            # profile sketch for the flange (SolidWorks' own example sequence)
            pf = doc.InsertSketchForEdgeFlange(edge, math.radians(angle), bool(flip))
            if pf is None:
                doc.ClearSelection2(True)
                return self._result(False, "SolidWorks made no flange profile sketch (is this a sheet-metal part?)",
                                    SwErrors.swFeatureError)
            pf.Select2(False, 0)
            doc.EditSketch()
            sketch = _v(doc, "GetActiveSketch2")
            best.Select4(False, _nothing())
            sm = doc.SketchManager
            sm.SketchUseEdge(False)
            segs = list(_v(sketch, "GetSketchSegments") or [])
            if not segs:
                sm.InsertSketch(True)
                return self._result(False, "Could not convert the edge into the flange sketch", SwErrors.swFeatureError)
            line = win32com.client.Dispatch(segs[0])
            s, t = _v(line, "GetStartPoint2"), _v(line, "GetEndPoint2")
            rise = to_m(length)
            sm.AddToDB = True
            try:
                sm.CreateLine(s.X, s.Y, 0.0, s.X, s.Y + rise, 0.0)
                sm.CreateLine(s.X, s.Y + rise, 0.0, t.X, t.Y + rise, 0.0)
                sm.CreateLine(t.X, t.Y + rise, 0.0, t.X, t.Y, 0.0)
            finally:
                sm.AddToDB = False
            sm.InsertSketch(True)
            opts = (_EDGE_DEFAULT_RADIUS if bend_radius is None else 0) | (_EDGE_FLIP if flip else 0)
            feat = doc.FeatureManager.InsertSheetMetalEdgeFlange2(
                _dispatch_array([edge]), _dispatch_array([sketch]), opts, math.radians(angle),
                to_m(bend_radius or 0.0), _MATERIAL_INSIDE, rise, _RELIEF_RECTANGULAR, 0.5, 0.0, 0.0,
                _OUTER_VIRTUAL_SHARP, _nothing())
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "SolidWorks made no edge flange on that edge", SwErrors.swFeatureError)
            return self._adv_done(doc, feat, f"edge flange {length} long at {angle} deg",
                                  {"length": length, "angle_deg": angle}, before)
        except Exception as e:
            logger.error(f"edge flange error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def set_flat_pattern(self, flat: bool = True) -> Dict:
        """Flatten a sheet-metal part (or fold it back) and report the flat blank size."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            name = None
            f = doc.FirstFeature
            while f is not None:
                if f.GetTypeName2 == "FlatPattern":
                    name = f.Name
                    break
                f = f.GetNextFeature
            if not name:
                return self._result(False, "No flat pattern: start with create_base_flange", SwErrors.swInvalidInput)
            r = self.suppress_feature(name, suppress=not flat)
            if not r.get("success"):
                return r
            data = {"flat": flat, "feature": name}
            data.update(self._adv_measure(doc))
            msg = f"{'Flattened' if flat else 'Folded'}"
            if flat and "bounding_box_mm" in data:
                msg += f"; blank {data['bounding_box_mm']['size']} mm"
            return self._result(True, msg, SwErrors.swSuccess, data)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
