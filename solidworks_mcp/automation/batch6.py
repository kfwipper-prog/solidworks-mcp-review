"""
Batch 6 tools (SolidWorks 2026)
-------------------------------
Reference geometry: create_ref_point, create_coordinate_system, create_helix.
Sketch editing: sketch_point, mirror_sketch, linear_pattern_sketch (old name sketch_linear_pattern), toggle_construction, trim_sketch,
convert_face_edges.
Bodies: delete_body, move_copy_body.
Feature tree: create_feature_folder, set_rollback.
Drawings: set_view_display_mode, list_sheets, rename_sheet, delete_view.

Signatures and enum values were checked against the SolidWorks 2026 interop assemblies.

Credits (MIT, re-implemented): andrewbartels1/SolidworksMCP-python (c) 2025 ESPO Corporation
(reference point, coordinate system, helix, sketch mirror/pattern/trim/convert, construction toggle,
body move/copy/delete, feature folders, rollback bar, sheets); HarrierPigeon/Solidworks-MCP-Server
(c) 2026 Joseph Robertson (sketch point, coordinate system, feature folders); zachdean/Solidworks-MCP
(c) 2026 Samsaam Ali Baig (view display mode, sheets, delete view).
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


_DISPLAY = {"wireframe": (0, False), "hidden_greyed": (1, False), "hidden_removed": (2, False),
            "shaded": (3, False), "shaded_edges": (3, True)}     # shaded-with-edges = shaded + Edges flag


class Batch6Operations:
    """Mixin. Uses _adv_part / _adv_done / _adv_feature / _adv_measure, _nearest_entity, _bodies,
    _sketch_doc, _feature_names, _active_drawing and _view from the other mixins."""

    def _b6_m(self, unit):
        return lambda v: self._units.to_meters(v, unit)

    def _b6_new_feature(self, doc, before_names):
        names = self._feature_names(doc)
        new = [n for n in names if n not in before_names]
        return self._adv_feature(doc, new[-1]) if new else None

    # ------------------------------------------------------------------ reference geometry
    def create_ref_point(self, x: float, y: float, z: float, at: str = "face_center", unit: str = None) -> Dict:
        """Reference point at the centre of the face (at=face_center), the midpoint of the edge
        (at=edge_midpoint) or the centre of the arc edge (at=arc_center) nearest the MODEL point x, y, z.
        Returns its coordinates."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            m = self._b6_m(unit)
            # (type, along-curve type, value): 4 face centre, 2 along curve at 50 percent, 3 arc centre
            spec = {"face_center": ("face", 4, 0, 0.0), "edge_midpoint": ("edge", 2, 1, 50.0),   # percentage is 0-100
                    "arc_center": ("edge", 3, 0, 0.0)}.get(at)
            if spec is None:
                return self._result(False, "at: face_center | edge_midpoint | arc_center", SwErrors.swInvalidInput)
            kind, rtype, along, val = spec
            ent, d = self._nearest_entity(doc.GetBodies2(0, True), kind, m(x), m(y), m(z))
            if ent is None or d > 0.001:
                return self._result(False, f"No {kind} within 1 mm of ({x}, {y}, {z})", SwErrors.swSelectionError)
            doc.ClearSelection2(True)
            ent.Select4(False, _nothing())
            before = self._feature_names(doc)
            made = doc.FeatureManager.InsertReferencePoint(rtype, along, val, 1)
            doc.ClearSelection2(True)
            made = [f for f in (made or []) if f is not None]
            feat = made[0] if made else self._b6_new_feature(doc, before)
            if feat is None:
                return self._result(False, "Reference point not created", SwErrors.swFeatureError)
            data = {"feature": feat.Name}
            try:
                p = list(_v(_v(feat, "GetSpecificFeature2"), "GetRefPoint").ArrayData)
                data["point_mm"] = [round(c * 1000, 4) for c in p[:3]]
            except Exception:
                pass
            return self._result(True, f"{feat.Name} created", SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"ref point error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def _b6_nearest_vertex(self, doc, xm, ym, zm):
        best, bd = None, float("inf")
        for b in (doc.GetBodies2(0, True) or []):
            for vx in (b.GetVertices() or []):
                p = vx.GetPoint
                d = math.dist((xm, ym, zm), tuple(p[:3]))
                if d < bd:
                    best, bd = vx, d
        return best, bd

    def create_coordinate_system(self, x: float = None, y: float = None, z: float = None, point: str = None,
                                 unit: str = None) -> Dict:
        """Coordinate system with its origin at a body vertex (nearest MODEL point x, y, z) or at a
        reference point / sketch point named `point`. Axes follow the part's axes."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            doc.ClearSelection2(True)
            if point:
                ok = any(doc.Extension.SelectByID2(point, t, 0, 0, 0, False, 1, _nothing(), 0)
                         for t in ("DATUMPOINT", "EXTSKETCHPOINT", "SKETCHPOINT"))
                if not ok:
                    return self._result(False, f"No point '{point}'", SwErrors.swSelectionError)
            else:
                if x is None or y is None or z is None:
                    return self._result(False, "Give x, y, z of a vertex, or point", SwErrors.swInvalidInput)
                m = self._b6_m(unit)
                vx, d = self._b6_nearest_vertex(doc, m(x), m(y), m(z))
                if vx is None or d > 0.001:
                    return self._result(False, f"No vertex within 1 mm of ({x}, {y}, {z})", SwErrors.swSelectionError)
                sd = doc.SelectionManager.CreateSelectData
                sd.Mark = 1
                vx.Select4(False, sd)
            before = self._feature_names(doc)
            doc.FeatureManager.InsertCoordinateSystem(False, False, False)
            doc.ClearSelection2(True)
            feat = self._b6_new_feature(doc, before)
            if feat is None:
                return self._result(False, "Coordinate system not created", SwErrors.swFeatureError)
            data = {"feature": feat.Name}
            try:
                xf = list(doc.Extension.GetCoordinateSystemTransformByName(feat.Name).ArrayData)
                data["origin_mm"] = [round(c * 1000, 4) for c in xf[9:12]]
            except Exception:
                pass
            return self._result(True, f"{feat.Name} created", SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"coord sys error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def create_helix(self, pitch: float, revolutions: float, sketch: str = None, clockwise: bool = False,
                     reverse: bool = False, start_angle: float = 0, unit: str = None) -> Dict:
        """Helix on a sketch that holds one circle (the latest sketch by default): pitch and
        revolutions; height = pitch * revolutions. Use it as a sweep path for springs and threads."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            if doc.SketchManager.ActiveSketch is not None:
                doc.SketchManager.InsertSketch(True)
            names = self._adv_sketch_names(doc)
            sk = sketch or (names[-1] if names else None)
            if sk is None or sk not in names:
                return self._result(False, f"No sketch '{sketch}'" if sketch else "No sketch", SwErrors.swInvalidInput)
            doc.ClearSelection2(True)
            if not doc.Extension.SelectByID2(sk, "SKETCH", 0, 0, 0, False, 0, _nothing(), 0):
                return self._result(False, f"Could not select {sk}", SwErrors.swSelectionError)
            before = self._feature_names(doc)
            m = self._b6_m(unit)
            # Helixdef 0 = pitch and revolution
            doc.InsertHelix(bool(reverse), bool(clockwise), False, False, 0, m(pitch) * revolutions, m(pitch),
                            float(revolutions), 0.0, math.radians(start_angle))
            doc.ClearSelection2(True)
            feat = self._b6_new_feature(doc, before)
            if feat is None:
                return self._result(False, "Helix not created (the sketch must hold one circle)", SwErrors.swFeatureError)
            data = {"feature": feat.Name, "height": pitch * revolutions}
            try:
                code = feat.GetErrorCode2(win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False))
                if code:
                    data["rebuild_error_code"] = code
            except Exception:
                pass
            return self._result(True, f"{feat.Name}: {revolutions} turns at pitch {pitch}", SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"helix error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ sketch editing
    def _b6_select_segments(self, doc, points, m, mark=0, append=False):
        for i, p in enumerate(points):
            if not doc.Extension.SelectByID2("", "SKETCHSEGMENT", m(p[0]), m(p[1]), 0.0, append or i > 0, mark,
                                             _nothing(), 0):
                return f"No sketch segment at ({p[0]}, {p[1]})"
        return None

    def _b6_seg_count(self, doc):
        return len(list(_v(doc.SketchManager.ActiveSketch, "GetSketchSegments") or []))

    def sketch_point(self, x: float, y: float, unit: str = None) -> Dict:
        """Point in the active sketch (for hole positions, references, coordinate systems)."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            m = self._b6_m(unit)
            p = doc.SketchManager.CreatePoint(m(x), m(y), 0.0)
            if p is None:
                return self._result(False, "Point not created", SwErrors.swSketchError)
            return self._result(True, f"Point at ({x}, {y})", SwErrors.swSuccess)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    def mirror_sketch(self, entities: List[List[float]], line: List[float], unit: str = None) -> Dict:
        """Mirror sketch entities (each picked by a point on it) about the line or centreline through
        the point `line`, in the active sketch."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            m = self._b6_m(unit)
            doc.ClearSelection2(True)
            n0 = self._b6_seg_count(doc)
            msg = self._b6_select_segments(doc, entities, m)
            if msg:
                doc.ClearSelection2(True)
                return self._result(False, msg, SwErrors.swSelectionError)
            if not doc.Extension.SelectByID2("", "SKETCHSEGMENT", m(line[0]), m(line[1]), 0.0, True, 2, _nothing(), 0):
                doc.ClearSelection2(True)
                return self._result(False, "No mirror line at that point", SwErrors.swSelectionError)
            doc.SketchMirror()
            doc.ClearSelection2(True)
            added = self._b6_seg_count(doc) - n0
            ok = added > 0
            return self._result(ok, f"Mirrored: {added} new segment(s)" if ok else "Nothing mirrored",
                                SwErrors.swSuccess if ok else SwErrors.swSketchError, {"added": added})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    def linear_pattern_sketch(self, entities: List[List[float]], count_x: int, spacing_x: float,
                              count_y: int = 1, spacing_y: float = 0, unit: str = None) -> Dict:
        """Linear pattern of sketch entities (each picked by a point on it) along sketch X and Y."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            m = self._b6_m(unit)
            doc.ClearSelection2(True)
            n0 = self._b6_seg_count(doc)
            msg = self._b6_select_segments(doc, entities, m)
            if msg:
                doc.ClearSelection2(True)
                return self._result(False, msg, SwErrors.swSelectionError)
            ok = doc.SketchManager.CreateLinearSketchStepAndRepeat(int(count_x), int(count_y), m(spacing_x),
                                                                   m(spacing_y) if count_y > 1 else m(spacing_x),
                                                                   0.0, math.pi / 2, "", False, False, False,
                                                                   False, False)
            doc.ClearSelection2(True)
            added = self._b6_seg_count(doc) - n0
            ok = bool(ok) and added > 0
            return self._result(ok, f"Pattern: {added} new segment(s)" if ok else "Pattern failed",
                                SwErrors.swSuccess if ok else SwErrors.swSketchError, {"added": added})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    sketch_linear_pattern = linear_pattern_sketch   # old tool name, still accepted (tool_aliases.py); tests/live call it

    def toggle_construction(self, x: float, y: float, construction: bool = True, unit: str = None) -> Dict:
        """Make the sketch segment at (x, y) construction geometry (or normal again)."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            m = self._b6_m(unit)
            doc.ClearSelection2(True)
            if not doc.Extension.SelectByID2("", "SKETCHSEGMENT", m(x), m(y), 0.0, False, 0, _nothing(), 0):
                return self._result(False, f"No sketch segment at ({x}, {y})", SwErrors.swSelectionError)
            seg = doc.SelectionManager.GetSelectedObject6(1, -1)
            seg.ConstructionGeometry = bool(construction)
            doc.ClearSelection2(True)
            ok = bool(seg.ConstructionGeometry) == bool(construction)
            return self._result(ok, "Construction" if construction else "Normal geometry",
                                SwErrors.swSuccess if ok else SwErrors.swSketchError)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    def trim_sketch(self, x: float, y: float, unit: str = None) -> Dict:
        """Trim away the piece of a sketch segment at (x, y) up to the nearest intersections (or delete
        it if nothing crosses it), in the active sketch."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            m = self._b6_m(unit)
            doc.ClearSelection2(True)
            if not doc.Extension.SelectByID2("", "SKETCHSEGMENT", m(x), m(y), 0.0, False, 0, _nothing(), 0):
                return self._result(False, f"No sketch segment at ({x}, {y})", SwErrors.swSelectionError)
            ok = doc.SketchManager.SketchTrim(4, m(x), m(y), 0.0)     # swSketchTrimEntities, picked piece removed
            doc.ClearSelection2(True)
            return self._result(bool(ok), "Trimmed" if ok else "Trim failed",
                                SwErrors.swSuccess if ok else SwErrors.swSketchError)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    def convert_face_edges(self, x: float, y: float, z: float, inner_loops: bool = True, unit: str = None) -> Dict:
        """Copy the edges of the face at MODEL point x, y, z into the active sketch (Convert Entities);
        inner_loops also copies hole outlines."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            m = self._b6_m(unit)
            face, d = self._nearest_entity(doc.GetBodies2(0, True), "face", m(x), m(y), m(z))
            if face is None or d > 0.001:
                return self._result(False, f"No face within 1 mm of ({x}, {y}, {z})", SwErrors.swSelectionError)
            n0 = self._b6_seg_count(doc)
            doc.ClearSelection2(True)
            face.Select4(False, _nothing())
            ok = doc.SketchManager.SketchUseEdge3(False, False)          # outer loop
            doc.ClearSelection2(True)
            if inner_loops:                                              # True converts the inner loops only
                face.Select4(False, _nothing())
                ok = doc.SketchManager.SketchUseEdge3(False, True) or ok
                doc.ClearSelection2(True)
            added = self._b6_seg_count(doc) - n0
            ok = bool(ok) and added > 0
            return self._result(ok, f"Converted {added} edge(s)" if ok else "Nothing converted",
                                SwErrors.swSuccess if ok else SwErrors.swSketchError, {"added": added})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    # ------------------------------------------------------------------ bodies
    def _b6_select_body(self, doc, body):
        bodies = self._bodies(doc)
        b = None
        if isinstance(body, int) or (isinstance(body, str) and body.isdigit()):
            i = int(body)
            b = bodies[i] if 0 <= i < len(bodies) else None
        else:
            b = next((x for x in bodies if x.Name == body), None)
        if b is not None:
            doc.ClearSelection2(True)
            b.Select(False, 1)          # mark 1: bodies for move/copy and delete
        return b

    def delete_body(self, body, keep: bool = False) -> Dict:
        """Delete a solid body (name or index from list_bodies); keep=True deletes all the others."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            n = len(self._bodies(doc))
            if self._b6_select_body(doc, body) is None:
                return self._result(False, f"No body '{body}'", SwErrors.swInvalidInput)
            before = self._adv_measure(doc).get("volume_mm3")
            feat = doc.FeatureManager.InsertDeleteBody2(bool(keep))
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Delete body failed", SwErrors.swFeatureError)
            return self._adv_done(doc, feat, "delete body", {"bodies_before": n,
                                                             "bodies_after": len(self._bodies(doc))}, before)
        except Exception as e:
            logger.error(f"delete body error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def move_copy_body(self, body, dx: float = 0, dy: float = 0, dz: float = 0, rx: float = 0, ry: float = 0,
                       rz: float = 0, copy: bool = False, copies: int = 1, unit: str = None) -> Dict:
        """Move (or copy) a solid body: translate dx, dy, dz and rotate rx, ry, rz degrees about the
        part origin. copy=True keeps the original and makes `copies` copies."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            if self._b6_select_body(doc, body) is None:
                return self._result(False, f"No body '{body}'", SwErrors.swInvalidInput)
            m = self._b6_m(unit)
            before = self._adv_measure(doc).get("volume_mm3")
            feat = doc.FeatureManager.InsertMoveCopyBody2(m(dx), m(dy), m(dz), 0.0, 0.0, 0.0, 0.0,
                                                          math.radians(rx), math.radians(ry), math.radians(rz),
                                                          bool(copy), int(copies) if copy else 1)
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Move/copy body failed", SwErrors.swFeatureError)
            return self._adv_done(doc, feat, "move/copy body", {"bodies_after": len(self._bodies(doc))}, before)
        except Exception as e:
            logger.error(f"move body error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ feature tree
    def create_feature_folder(self, features: List[str], name: str = None) -> Dict:
        """Put consecutive features into a new feature-tree folder, optionally named."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            names = self._feature_names(doc)
            missing = [f for f in features if f not in names]
            if missing:
                return self._result(False, f"No feature(s): {missing}", SwErrors.swInvalidInput)
            doc.ClearSelection2(True)
            for i, f in enumerate(features):
                doc.Extension.SelectByID2(f, "BODYFEATURE", 0, 0, 0, i > 0, 0, _nothing(), 0) or \
                    self._select_by_name(doc, f, ("SKETCH", "PLANE", "AXIS", "DATUMPOINT", "COORDSYS"), i > 0)
            folder = doc.FeatureManager.InsertFeatureTreeFolder2(2)     # containing the selection
            doc.ClearSelection2(True)
            if folder is None:
                return self._result(False, "Folder not made (features must be next to each other)",
                                    SwErrors.swFeatureError)
            if name:
                folder.Name = name
            inside = []
            try:
                for f in list(_v(_v(folder, "GetSpecificFeature2"), "GetFeatures") or []):
                    inside.append(f.Name)
            except Exception:
                pass
            return self._result(True, f"Folder {folder.Name}", SwErrors.swSuccess,
                                {"folder": folder.Name, "features": inside})
        except Exception as e:
            logger.error(f"folder error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def set_rollback(self, feature: str = None, position: str = "before") -> Dict:
        """Move the rollback bar before or after a feature (features below it are rolled back), or
        to the end when feature is not given. Returns the volume at that state."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            if feature is None:
                ok = doc.FeatureManager.EditRollback(1, "")
            else:
                if feature not in self._feature_names(doc):
                    return self._result(False, f"No feature '{feature}'", SwErrors.swInvalidInput)
                loc = {"before": 3, "after": 4}.get((position or "").lower())
                if loc is None:
                    return self._result(False, "position: before | after", SwErrors.swInvalidInput)
                ok = doc.FeatureManager.EditRollback(loc, feature)
            data = self._adv_measure(doc)
            return self._result(bool(ok), "Rolled back" if feature else "Rollback bar at the end",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError, data)
        except Exception as e:
            logger.error(f"rollback error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ drawings
    def set_view_display_mode(self, mode: str, view: str = None) -> Dict:
        """Drawing view display: wireframe | hidden_greyed | hidden_removed | shaded | shaded_edges."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            v = self._view(drw, view)
            if v is None:
                return self._result(False, f"View '{view}' not found", SwErrors.swInvalidInput)
            spec = _DISPLAY.get((mode or "").lower())
            if spec is None:
                return self._result(False, f"mode: {' | '.join(_DISPLAY)}", SwErrors.swInvalidInput)
            code, edges = spec
            v.SetDisplayMode4(False, code, False, edges, False)
            drw.GraphicsRedraw2()
            got = _v(v, "GetDisplayMode2")
            ok = got == code
            return self._result(ok, f"{v.Name}: {mode}" if ok else f"Display mode is {got}",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError, {"view": v.Name})
        except Exception as e:
            logger.error(f"display mode error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def list_sheets(self) -> Dict:
        """Sheets of the active drawing and which one is active."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            names = list(drw.GetSheetNames or [])
            cur = _v(_v(drw, "GetCurrentSheet"), "GetName")
            return self._result(True, f"{len(names)} sheet(s)", SwErrors.swSuccess, {"sheets": names, "active": cur})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def rename_sheet(self, name: str, sheet: str = None) -> Dict:
        """Rename a sheet (the active one by default)."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            sh = _v(drw, "GetCurrentSheet") if sheet is None else _v(drw, "Sheet", sheet)
            if sh is None:
                return self._result(False, f"No sheet '{sheet}'", SwErrors.swInvalidInput)
            sh.SetName(name)
            ok = name in list(drw.GetSheetNames or [])
            return self._result(ok, f"Sheet renamed to {name}" if ok else "Rename refused (name in use?)",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def delete_view(self, view: str) -> Dict:
        """Delete a drawing view by name (its dimensions and notes go with it)."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            v = self._view(drw, view)
            if v is None or v.Name != view:
                return self._result(False, f"View '{view}' not found", SwErrors.swInvalidInput)
            drw.ClearSelection2(True)
            if not drw.Extension.SelectByID2(view, "DRAWINGVIEW", 0, 0, 0, False, 0, _nothing(), 0):
                return self._result(False, f"Could not select {view}", SwErrors.swSelectionError)
            drw.Extension.DeleteSelection2(0)
            drw.ClearSelection2(True)
            left = [x.Name for x in self._views(drw)]
            ok = view not in left
            return self._result(ok, f"Deleted {view}" if ok else "View still there",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError, {"views": left})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)
