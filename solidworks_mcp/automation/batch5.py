"""
Batch 5 tools (SolidWorks 2026)
-------------------------------
Drawings: set_view_scale, add_ordinate_dimensions, list_tables, set_table_cell
(edit BOM / hole / revision / general tables cell by cell).
Feature tree and assemblies: reorder_feature, list_mates, move_component.
Modeling: draw_ellipse, cut_offset_pocket, set_appearance.

Every call was checked against the SolidWorks 2026 interop signatures; enum values come from the
installed swconst interop.

Credits (MIT, re-implemented): hjbaard/SolidWorks-MCP (c) 2026 Henk Jan Baard (feature reorder, mate
listing, component transforms, offset pocket, appearance); HarrierPigeon/Solidworks-MCP-Server
(c) 2026 Joseph Robertson (ellipse, mate listing); zachdean/Solidworks-MCP (c) 2026 Samsaam Ali Baig
(view scale, table cell edits, ordinate dimensions).
Not included: inserting the model's own dimensions (InsertModelAnnotations3 added nothing on SW 2026,
with any selection or annotation flags); full-round fillets (FeatureFillet3 type 3 needs three marked face sets whose marks
could not be confirmed without trial calls).
"""

import math
import logging
import traceback
from typing import Dict, List

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _v(obj, name, *args):
    val = getattr(obj, name)
    return val(*args) if callable(val) and not hasattr(val, "_oleobj_") else val


class Batch5Operations:
    """Mixin. Uses drawing helpers (_active_drawing, _view, _views, _nearest_view_edge, _mm) and
    _find_component / _adv_feature / _adv_measure from the other mixins."""

    # ------------------------------------------------------------------ drawings
    def set_view_scale(self, scale: float, view: str = None) -> Dict:
        """Set a drawing view's scale (2 = 2:1, 0.5 = 1:2). Projected child views follow."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            v = self._view(drw, view)
            if v is None:
                return self._result(False, f"View '{view}' not found", SwErrors.swInvalidInput)
            if scale <= 0:
                return self._result(False, "scale must be > 0", SwErrors.swInvalidInput)
            if scale >= 1:
                num, den = float(scale), 1.0
            else:
                num, den = 1.0, round(1.0 / scale, 6)
            try:
                v.UseSheetScale = False
            except Exception:
                pass
            v.ScaleRatio = (num, den)
            drw.ForceRebuild3(True)
            got = _v(v, "ScaleDecimal")
            ok = abs(got - scale) < 1e-6
            return self._result(ok, f"{v.Name} at {num:g}:{den:g}" if ok else f"Scale is {got}, not {scale}",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError,
                                {"view": v.Name, "scale": got})
        except Exception as e:
            logger.error(f"view scale error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def add_ordinate_dimensions(self, points: List[List[float]], x: float, y: float, direction: str = "horizontal",
                                view: str = None, unit: str = None) -> Dict:
        """Ordinate dimensions in a view: points = MODEL points on edges, the first one is zero; the
        dimension set is placed at sheet x, y mm. direction: horizontal or vertical."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            v = self._view(drw, view)
            if v is None:
                return self._result(False, f"View '{view}' not found", SwErrors.swInvalidInput)
            if not points or len(points) < 2:
                return self._result(False, "Give 2+ points: the zero edge first", SwErrors.swInvalidInput)
            drw.ActivateView(v.Name)
            drw.ClearSelection2(True)
            for i, p in enumerate(points):
                e, d = self._nearest_view_edge(v, tuple(self._units.to_meters(c, unit) for c in p))
                if e is None or d > 0.001:
                    drw.ClearSelection2(True)
                    return self._result(False, f"No visible edge within 1 mm of {p}", SwErrors.swSelectionError)
                v.SelectEntity(e, i > 0)
            kind = 3 if (direction or "h").lower().startswith("h") else 2
            before = _v(v, "GetDisplayDimensionCount")
            rc = drw.AddOrdinateDimension2(kind, self._mm(x), self._mm(y), 0)
            drw.ClearSelection2(True)
            added = _v(v, "GetDisplayDimensionCount") - before
            ok = rc == 0 and added > 0          # swCreateOrdDimErr_Success = 0
            return self._result(ok, f"{added} ordinate dimension(s)" if ok else f"Failed (code {rc})",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError, {"code": rc, "added": added})
        except Exception as e:
            logger.error(f"ordinate error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def _b5_tables(self, drw):
        out = []
        views = [_v(drw, "GetFirstView")] + list(self._views(drw))   # sheet view holds sheet tables
        for v in views:
            if v is None:
                continue
            for t in list(_v(v, "GetTableAnnotations") or []):
                out.append(t)
        return out

    def _b5_rows(self, t, max_rows=200):
        rows = []
        nr, nc = _v(t, "RowCount"), _v(t, "ColumnCount")
        for r in range(min(nr, max_rows)):
            row = []
            for c in range(nc):
                try:
                    row.append(str(t.Text(r, c)))
                except Exception:
                    row.append("")
            rows.append(row)
        return rows

    def list_tables(self) -> Dict:
        """Tables on the active drawing sheet (BOM, hole, revision, general...) with their cells."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            kinds = {0: "general", 1: "hole", 2: "bom", 3: "revision", 4: "cut_list", 5: "title", 6: "weld"}
            out = []
            for i, t in enumerate(self._b5_tables(drw)):
                out.append({"index": i, "type": kinds.get(_v(t, "Type"), str(_v(t, "Type"))),
                            "rows": self._b5_rows(t)})
            return self._result(True, f"{len(out)} table(s)", SwErrors.swSuccess, {"tables": out})
        except Exception as e:
            logger.error(f"list tables error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def set_table_cell(self, table: int, row: int, column: int, text: str) -> Dict:
        """Set one cell of a drawing table (index from list_tables; row 0 = header). Read back."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            tables = self._b5_tables(drw)
            if not 0 <= table < len(tables):
                return self._result(False, f"No table {table} ({len(tables)} tables)", SwErrors.swInvalidInput)
            t = tables[table]
            if not (0 <= row < _v(t, "RowCount") and 0 <= column < _v(t, "ColumnCount")):
                return self._result(False, "Row or column out of range", SwErrors.swInvalidInput)
            # Text(row, col) is a parameterized property: write it with a PROPERTYPUT
            ole = t._oleobj_
            dispid = ole.GetIDsOfNames("Text")
            ole.Invoke(dispid, 0, pythoncom.DISPATCH_PROPERTYPUT, False, row, column, str(text))
            got = str(t.Text(row, column))
            ok = got == str(text)
            drw.GraphicsRedraw2()
            return self._result(ok, f"Cell ({row}, {column}) = {got}", SwErrors.swSuccess if ok else
                                SwErrors.swFeatureError, {"text": got})
        except Exception as e:
            logger.error(f"table cell error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ feature tree / assemblies
    def reorder_feature(self, name: str, target: str, position: str = "after") -> Dict:
        """Move a feature before or after another one in the tree. Returns the new order around it."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            loc = {"before": 2, "after": 3}.get((position or "").lower())
            if loc is None:
                return self._result(False, "position: before | after", SwErrors.swInvalidInput)
            names = self._feature_names(doc)
            for n in (name, target):
                if n not in names:
                    return self._result(False, f"No feature '{n}'", SwErrors.swInvalidInput)
            ok = doc.Extension.ReorderFeature(name, target, loc)
            doc.ForceRebuild3(True)
            after = self._feature_names(doc)
            i, j = after.index(name), after.index(target)
            placed = (i == j - 1) if loc == 2 else (i == j + 1)
            ok = bool(ok) and placed
            return self._result(ok, f"{name} {position} {target}" if ok else "SolidWorks refused the move "
                                "(a feature cannot move above what it depends on)",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError,
                                {"order": after[max(0, min(i, j) - 1):max(i, j) + 2]})
        except Exception as e:
            logger.error(f"reorder error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def list_mates(self) -> Dict:
        """Mates of the active assembly: name, type, value (distance/angle), suppressed, error."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if doc.GetType != 2:
                return self._result(False, "Active document is not an assembly", SwErrors.swInvalidInput)
            types = {0: "coincident", 1: "concentric", 2: "perpendicular", 3: "parallel", 4: "tangent",
                     5: "distance", 6: "angle", 7: "unknown", 8: "symmetric", 9: "cam", 10: "gear",
                     11: "width", 12: "lock_to_sketch", 13: "rack_pinion", 15: "path", 16: "lock",
                     17: "screw", 18: "linear_coupler", 19: "universal_joint", 20: "coord_system",
                     21: "slot", 22: "hinge", 24: "profile_center", 25: "magnetic"}   # swMateType_e
            out = []
            f = doc.FirstFeature
            while f is not None:
                if _v(f, "GetTypeName2") == "MateGroup":
                    sub = _v(f, "GetFirstSubFeature")
                    while sub is not None:
                        m = _v(sub, "GetSpecificFeature2")
                        row = {"name": sub.Name, "suppressed": bool(_v(sub, "IsSuppressed"))}
                        try:
                            row["type"] = types.get(_v(m, "Type"), str(_v(m, "Type")))
                            dd = _v(m, "DisplayDimension2", 0)
                            if dd is not None:
                                dim = _v(dd, "GetDimension2", 0)
                                val = dim.SystemValue
                                row["value"] = round(math.degrees(val), 4) if row["type"] == "angle" \
                                    else round(val * 1000, 4)
                        except Exception:
                            pass
                        try:
                            code = sub.GetErrorCode2(win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False))
                            if code:
                                row["error_code"] = code
                        except Exception:
                            pass
                        out.append(row)
                        sub = _v(sub, "GetNextSubFeature")
                f = _v(f, "GetNextFeature")
            return self._result(True, f"{len(out)} mate(s)", SwErrors.swSuccess, {"mates": out})
        except Exception as e:
            logger.error(f"list mates error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def move_component(self, name: str, x: float, y: float, z: float, rx: float = 0, ry: float = 0,
                       rz: float = 0, unit: str = None) -> Dict:
        """Place a component's origin at x, y, z with rotations rx, ry, rz (degrees, applied X then Y then
        Z). Mates still win: a mated or fixed component may not move (reported)."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            comp = self._find_component(doc, name)
            if comp is None:
                return self._result(False, f"No component '{name}'", SwErrors.swInvalidInput)
            ax, ay, az = (math.radians(a) for a in (rx, ry, rz))
            cx, sx, cy, sy, cz, sz = math.cos(ax), math.sin(ax), math.cos(ay), math.sin(ay), math.cos(az), math.sin(az)
            # R = Rz * Ry * Rx (column vectors); SolidWorks stores rows of the rotation then translation
            R = [[cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx],
                 [sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx],
                 [-sy, cy * sx, cy * cx]]
            m = self._units.to_meters
            data = [R[0][0], R[1][0], R[2][0], R[0][1], R[1][1], R[2][1], R[0][2], R[1][2], R[2][2],
                    m(x, unit), m(y, unit), m(z, unit), 1.0, 0.0, 0.0, 0.0]
            mu = self._sw_app.GetMathUtility
            o = mu._oleobj_          # late binding cannot call IMathUtility methods directly (as in fasteners.py)
            raw = o.Invoke(o.GetIDsOfNames("CreateTransform"), 0, pythoncom.DISPATCH_METHOD, True,
                           win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, data))
            fixed = bool(_v(comp, "IsFixed"))
            comp.Transform2 = win32com.client.Dispatch(raw)
            _v(doc, "EditRebuild3")
            got = list(comp.Transform2.ArrayData)
            pos = [round(c * 1000, 4) for c in got[9:12]]
            want = [round(m(c, unit) * 1000, 4) for c in (x, y, z)]
            ok = all(abs(a - b) < 1e-3 for a, b in zip(pos, want))
            msg = f"{name} at {pos} mm" if ok else (f"{name} did not move to {want} mm (now {pos}); "
                                                    + ("it is fixed" if fixed else "mates hold it"))
            return self._result(ok, msg, SwErrors.swSuccess if ok else SwErrors.swFeatureError,
                                {"position_mm": pos, "fixed": fixed})
        except Exception as e:
            logger.error(f"move component error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ modeling
    def draw_ellipse(self, cx: float, cy: float, major: float, minor: float, angle: float = 0,
                     unit: str = None) -> Dict:
        """Ellipse in the active sketch: centre, major and minor RADII (half-axes), major axis turned
        `angle` degrees from the sketch X axis."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if doc.SketchManager.ActiveSketch is None:
                return self._result(False, "No active sketch: call create_sketch first", SwErrors.swSketchError)
            if minor > major:
                major, minor = minor, major
                angle += 90
            m = lambda v: self._units.to_meters(v, unit)
            a = math.radians(angle)
            X, Y = m(cx), m(cy)
            seg = doc.SketchManager.CreateEllipse(X, Y, 0.0,
                                                  X + m(major) * math.cos(a), Y + m(major) * math.sin(a), 0.0,
                                                  X - m(minor) * math.sin(a), Y + m(minor) * math.cos(a), 0.0)
            if seg is None:
                return self._result(False, "Ellipse not drawn", SwErrors.swSketchError)
            return self._result(True, f"Ellipse {2 * major} x {2 * minor}", SwErrors.swSuccess)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    def cut_offset_pocket(self, x: float, y: float, z: float, inset: float, depth: float,
                          through: bool = False, unit: str = None) -> Dict:
        """Pocket that follows a planar face's outline, inset from its edges (walls of thickness
        `inset`), depth deep (or through). The face is the one at the MODEL point x, y, z."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            r = self.create_sketch_on_face(x, y, z, unit=unit)
            if not r.get("success"):
                return r
            before = self._adv_measure(doc).get("volume_mm3")
            sm = doc.SketchManager
            doc.ClearSelection2(True)
            if not self.select_face(x, y, z, unit=unit).get("success"):
                return self._result(False, "Face not found", SwErrors.swSelectionError)
            if not sm.SketchUseEdge3(False, False):           # outer loop of the face
                return self._result(False, "Could not convert the face edges", SwErrors.swSketchError)
            doc.ClearSelection2(True)
            segs = list(_v(sm.ActiveSketch, "GetSketchSegments") or [])
            if not segs:
                return self._result(False, "Nothing converted", SwErrors.swSketchError)
            for k, sgm in enumerate(segs):
                sgm.Select4(k > 0, _nothing())
            # inward = negative for a closed outer loop; originals become construction (1)
            d = self._units.to_meters(inset, unit)
            ok = sm.SketchOffset2(-d, False, True, 0, 1, False)
            doc.ClearSelection2(True)
            if not ok:
                return self._result(False, "Offset failed (inset too large?)", SwErrors.swSketchError)
            r = self.cut_extrude(depth, through_all=bool(through), unit=unit)
            if not r.get("success"):
                return r
            after = self._adv_measure(doc)
            data = dict(after)
            if before is not None and "volume_mm3" in after:
                data["volume_removed_mm3"] = round(before - after["volume_mm3"], 3)
            return self._result(True, f"Offset pocket, {inset} walls, {'through' if through else depth}",
                                SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"offset pocket error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def set_appearance(self, color: List[float], component: str = None, transparency: float = 0.0) -> Dict:
        """Colour the active part, or a component of the active assembly. color: [r, g, b] 0-255 (or
        0-1), transparency 0-1. Read back."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            c = [float(x) for x in color][:3]
            if len(c) != 3:
                return self._result(False, "color: [r, g, b]", SwErrors.swInvalidInput)
            if max(c) > 1:
                c = [x / 255.0 for x in c]
            vals = c + [1.0, 1.0, 0.5, 0.4, float(transparency), 0.0]   # ambient, diffuse, specular, shine, transp, emission
            arr = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, vals)
            if component:
                comp = self._find_component(doc, component)
                if comp is None:
                    return self._result(False, f"No component '{component}'", SwErrors.swInvalidInput)
                comp.SetMaterialPropertyValues2(arr, 2, _nothing())   # 2 = all configurations
                got = list(_v(comp, "MaterialPropertyValues") or [])
            else:
                doc.MaterialPropertyValues = arr
                got = list(_v(doc, "MaterialPropertyValues") or [])
            doc.GraphicsRedraw2()
            ok = len(got) >= 3 and all(abs(got[i] - c[i]) < 0.01 for i in range(3))
            return self._result(ok, "Colour set" if ok else f"Colour reads back as {got[:3]}",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError,
                                {"rgb": [round(v * 255) for v in got[:3]]})
        except Exception as e:
            logger.error(f"appearance error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
