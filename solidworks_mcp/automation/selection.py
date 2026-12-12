"""
Selection reader (SolidWorks 2026)
----------------------------------
Lets the user point at things in SolidWorks instead of typing coordinates: reads whatever is
currently selected in the active document (faces, edges, vertices, features, components,
dimensions, sketch points, planes) and reports geometry in mm.

In an assembly, entity geometry comes back in the PART's own coordinates (what part tools such
as hole_wizard need) and the click point in ASSEMBLY coordinates; both are reported.
"""

import math
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

_TYPES = {1: "edge", 2: "face", 3: "vertex", 4: "plane", 5: "axis", 6: "point", 9: "sketch", 10: "sketch_segment",
          11: "sketch_point", 14: "dimension", 20: "component", 21: "mate", 22: "feature", 24: "sketch_segment",
          25: "sketch_point"}


def _mm(v):
    return round(v * 1000.0, 4)


def _mmv(seq):
    return [_mm(v) for v in seq]


def _r(seq, n=6):
    return [round(v, n) for v in seq]


def _xf_inverse_apply(a, p):
    R, T, s = a[:9], a[9:12], a[12]
    q = [(p[c] - T[c]) / s for c in range(3)]
    return [q[0] * R[r * 3] + q[1] * R[r * 3 + 1] + q[2] * R[r * 3 + 2] for r in range(3)]


class SelectionOperations:
    """Mixin: read the user's current selection."""

    def _face_info(self, face, pick_part=None) -> Dict:
        info = {}
        s = face.GetSurface
        box = list(face.GetBox)
        info["area_mm2"] = round(face.GetArea * 1e6, 3)
        info["box_mm"] = _mmv(box)
        try:
            info["feature"] = face.GetFeature.Name
        except Exception:
            pass
        if s.IsPlane:
            n = list(face.Normal)
            info["surface"] = "plane"
            info["normal"] = _r(n, 5)
            # a representative point ON the face: pick point if given, else box centre snapped to the face
            c = pick_part or [(box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2]
            cp = list(face.GetClosestPointOn(*c))[:3]
            info["point_on_face_mm"] = _mmv(cp)
            info["box_center_on_face"] = pick_part is None and math.dist(c, cp) < 1e-6
            axis = max(range(3), key=lambda k: abs(n[k]))
            sign = "+" if n[axis] > 0 else "-"
            info["facing"] = f"{sign}{'XYZ'[axis]}" if abs(n[axis]) > 0.999 else "angled"
            info["plane_position_mm"] = _mm(sum(cp[k] * n[k] for k in range(3)))
        elif s.IsCylinder:
            p = list(s.CylinderParams)
            info["surface"] = "cylinder"
            info["axis_point_mm"] = _mmv(p[:3])
            info["axis_dir"] = _r(p[3:6], 5)
            info["diameter_mm"] = _mm(2 * p[6])
            # hole (concave) or boss/shaft (convex): outward normal points toward the axis for a hole
            try:
                pt = list(face.GetClosestPointOn(*[(box[0] + box[3]) / 2, (box[1] + box[4]) / 2,
                                                   (box[2] + box[5]) / 2]))[:3]
                ev = list(s.EvaluateAtPoint(*pt))
                # SW2026: material-outward normal = -surface normal when FaceInSurfaceSense is True
                nrm = [-v for v in ev[:3]] if face.FaceInSurfaceSense else ev[:3]
                radial = [pt[k] - p[k] for k in range(3)]
                ax = p[3:6]
                d = sum(radial[k] * ax[k] for k in range(3))
                radial = [radial[k] - d * ax[k] for k in range(3)]
                info["kind"] = "hole/bore" if sum(radial[k] * nrm[k] for k in range(3)) < 0 else "boss/shaft"
            except Exception:
                pass
        elif s.IsCone:
            info["surface"] = "cone"
        elif s.IsSphere:
            info["surface"] = "sphere"
        elif s.IsTorus:
            info["surface"] = "torus (fillet-like)"
        else:
            info["surface"] = "freeform"
        return info

    def _edge_info(self, edge) -> Dict:
        info = {}
        c = edge.GetCurve
        cp = list(edge.GetCurveParams2)
        try:
            info["length_mm"] = _mm(c.GetLength3(cp[6], cp[7]))
        except Exception:
            pass
        if c.IsLine:
            info["curve"] = "line"
            info["start_mm"], info["end_mm"] = _mmv(cp[0:3]), _mmv(cp[3:6])
            lp = list(c.LineParams)
            info["direction"] = _r(lp[3:6], 5)
        elif c.IsCircle:
            p = list(c.CircleParams)
            info["curve"] = "circle/arc"
            info["center_mm"] = _mmv(p[0:3])
            info["axis"] = _r(p[3:6], 5)
            info["diameter_mm"] = _mm(2 * p[6])
            info["full_circle"] = abs((cp[7] - cp[6]) - 2 * math.pi) < 1e-6
        else:
            info["curve"] = "spline/other"
            info["start_mm"], info["end_mm"] = _mmv(cp[0:3]), _mmv(cp[3:6])
        try:
            fs = edge.GetTwoAdjacentFaces2
            info["between_features"] = sorted({f.GetFeature.Name for f in fs if f is not None})
        except Exception:
            pass
        return info

    def get_selection(self, max_items: int = 50) -> Dict:
        """Describe everything currently selected in the active SolidWorks document."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            sm = doc.SelectionManager
            n = sm.GetSelectedObjectCount2(-1)
            title = doc.GetTitle
            is_asm = doc.GetType == 2
            if n == 0:
                return self._result(True, f"Nothing is selected in {title}. Click a face, edge, feature or component "
                                    "in SolidWorks (Ctrl+click for several), then ask again.", SwErrors.swSuccess,
                                    {"document": title, "count": 0, "items": []})
            items = []
            for i in range(1, min(n, max_items) + 1):
                tp = sm.GetSelectedObjectType3(i, -1)
                o = sm.GetSelectedObject6(i, -1)
                item = {"index": i, "type": _TYPES.get(tp, f"type {tp}")}
                try:
                    pick = sm.GetSelectionPoint2(i, -1)
                    pick = list(pick) if pick else None
                    if pick and all(abs(v) < 1e-12 for v in pick):
                        pick = None
                except Exception:
                    pick = None
                comp = None
                xf = None
                if is_asm:
                    try:
                        comp = sm.GetSelectedObjectsComponent4(i, -1)
                    except Exception:
                        comp = None
                    if comp is not None:
                        item["component"] = comp.Name2
                        try:
                            xf = list(comp.Transform2.ArrayData)
                        except Exception:
                            xf = None
                pick_part = None
                if pick:
                    item["click_point_mm"] = _mmv(pick)
                    if xf:
                        pick_part = _xf_inverse_apply(xf, pick)
                        item["click_point_in_part_mm"] = _mmv(pick_part)
                    else:
                        pick_part = pick
                try:
                    if tp == 2:
                        item.update(self._face_info(o, pick_part))
                    elif tp == 1:
                        item.update(self._edge_info(o))
                    elif tp == 3:
                        item["point_mm"] = _mmv(o.GetPoint)
                    elif tp in (22, 4, 5, 6, 9):
                        item["name"] = o.Name
                        try:
                            item["feature_type"] = o.GetTypeName2
                        except Exception:
                            pass
                    elif tp == 20:
                        item["name"] = o.Name2
                        try:
                            item["file"] = o.GetPathName
                        except Exception:
                            pass
                    elif tp == 14:
                        d = o.GetDimension2(0)
                        full = d.FullName
                        item["name"] = "@".join(full.split("@")[:2])
                        try:
                            t2 = o.Type2
                        except Exception:
                            t2 = None
                        v = d.SystemValue
                        if t2 == 3:
                            item["value"], item["unit"] = round(math.degrees(v), 6), "deg"
                        elif t2 == 13:
                            item["value"], item["unit"] = v, ""
                        else:
                            item["value"], item["unit"] = _mm(v), "mm"
                    elif tp in (11, 25):
                        sk = o.GetSketch
                        a = list(sk.ModelToSketchTransform.ArrayData)
                        local = [o.X, o.Y, o.Z]
                        # sketch -> model is the inverse of model -> sketch
                        item["point_mm"] = _mmv(_xf_inverse_apply(a, local))
                        item["sketch_xy_mm"] = _mmv(local[:2])
                    elif tp in (10, 24):
                        item["segment_type"] = {0: "line", 1: "arc", 2: "ellipse", 3: "spline", 4: "text",
                                                5: "parabola"}.get(o.GetType, o.GetType)
                        try:
                            item["length_mm"] = _mm(o.GetLength)
                        except Exception:
                            pass
                    elif tp == 21:
                        item["name"] = o.Name
                except Exception as e:
                    item["error"] = f"could not read details: {e}"
                if xf and is_asm and tp in (1, 2, 3):
                    item["coordinates"] = "geometry in the component's own part coordinates"
                items.append(item)
            summary = ", ".join(f"{it['type']}" + (f" ({it['name']})" if "name" in it else "") for it in items)
            msg = f"{n} item(s) selected in {title}: {summary}"
            if n > max_items:
                msg += f" (showing first {max_items})"
            return self._result(True, msg, SwErrors.swSuccess,
                                {"document": title, "count": n, "items": items, "assembly": is_asm})
        except Exception as e:
            logger.error(f"get_selection error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
