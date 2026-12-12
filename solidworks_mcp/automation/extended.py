"""
Extended Operations (added for SolidWorks 2026)
-----------------------------------------------
Mass properties, materials, export, face selection, reference geometry,
revolve, shell, patterns, mirror, holes, feature deletion, assembly mates,
component listing, and drawings.

All API calls here were verified against SolidWorks 2026 (v34) before being added.
"""

import os
import math
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors, SwPlanes

logger = logging.getLogger(__name__)

_MATE_TYPES = {
    "coincident": 0, "concentric": 1, "perpendicular": 2, "parallel": 3,
    "tangent": 4, "distance": 5, "angle": 6,
}
_ALIGN = {"aligned": 0, "anti_aligned": 1, "closest": 2}


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _byref_int():
    return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


class ExtendedOperations:
    """Mixin with extra part, assembly and drawing operations."""

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _feature_list(self, doc) -> List:
        feats, f = [], doc.FirstFeature
        while f is not None:
            feats.append(f)
            f = f.GetNextFeature
        return feats

    def _feature_names(self, doc) -> List[str]:
        return [f.Name for f in self._feature_list(doc)]

    def _plane_name(self, plane: str) -> str:
        if plane and plane.lower() in ("front", "top", "right"):
            return SwPlanes.get(plane)
        return plane

    def _select_by_name(self, doc, name: str, types, append: bool, mark: int = 0) -> bool:
        for t in types:
            if doc.Extension.SelectByID2(name, t, 0, 0, 0, append, mark, _nothing(), 0):
                return True
        return False

    def _nearest_entity(self, bodies, kind: str, x: float, y: float, z: float):
        best, best_d = None, float("inf")
        for body in (bodies or []):
            ents = body.GetFaces() if kind == "face" else body.GetEdges()
            for ent in (ents or []):
                try:
                    cp = ent.GetClosestPointOn(x, y, z)
                    d = math.dist((x, y, z), tuple(cp[:3]))
                except Exception:
                    continue
                if d < best_d:
                    best, best_d = ent, d
        return best, best_d

    def _len(self, meters: float, unit: Optional[str]) -> float:
        return self._units.from_meters(meters, unit)

    def _unit_str(self, unit: Optional[str]) -> str:
        """Canonical unit name ('mm', 'inch', ...). Callers compare against 'inch', so an alias
        like 'in' must not leak through (it made analyze_part label inch values as mm)."""
        if not unit:
            return self._units.default_unit.value
        return self._units._parse_unit(unit).value

    def _need_selection(self, doc, what: str):
        if doc.SelectionManager.GetSelectedObjectCount2(-1) < 1:
            return self._result(False, f"Nothing selected. {what}", SwErrors.swFeatureError)
        return None

    # ------------------------------------------------------------------
    # Mass properties & material
    # ------------------------------------------------------------------

    def get_mass_properties(self, unit: str = None) -> Dict:
        """Volume, surface area, mass, density, center of mass, bounding box, material."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            mp = doc.Extension.CreateMassProperty
            if mp is None:
                return self._result(False, "No solid geometry to measure", SwErrors.swFeatureError)
            u = self._unit_str(unit)
            k = self._len(1.0, unit)  # meters -> unit factor
            com = mp.CenterOfMass
            data = {
                "unit": u,
                "volume": round(mp.Volume * k ** 3, 6),
                "volume_unit": f"{u}^3",
                "surface_area": round(mp.SurfaceArea * k ** 2, 6),
                "area_unit": f"{u}^2",
                "mass_g": round(mp.Mass * 1000, 6),
                "mass_kg": round(mp.Mass, 9),
                "density_kg_m3": round(mp.Density, 3),
                "center_of_mass": [round(c * k, 6) for c in com[:3]],
            }
            if doc.GetType == 1:  # part
                boxes = [b.GetBodyBox() for b in (doc.GetBodies2(0, True) or [])]
                if boxes:
                    lo = [min(b[i] for b in boxes) for i in range(3)]
                    hi = [max(b[i + 3] for b in boxes) for i in range(3)]
                    data["bounding_box"] = {
                        "min": [round(v * k, 6) for v in lo],
                        "max": [round(v * k, 6) for v in hi],
                        "size": [round((h - l) * k, 6) for l, h in zip(lo, hi)],
                    }
                try:
                    cfg = doc.ConfigurationManager.ActiveConfiguration.Name
                    db = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, "")
                    data["material"] = doc.GetMaterialPropertyName2(cfg, db) or "<not specified>"
                except Exception:
                    pass
            msg = (f"Volume {data['volume']} {u}^3, mass {data['mass_g']} g, "
                   f"density {data['density_kg_m3']} kg/m^3")
            return self._result(True, msg, SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"Mass properties error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def set_material(self, material: str, database: str = "SOLIDWORKS Materials") -> Dict:
        """Assign a material from a SOLIDWORKS material library (e.g. '6061 Alloy', 'AISI 304', 'ABS')."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if doc.GetType != 1:
                return self._result(False, "Materials can only be set on a part", SwErrors.swFeatureError)
            cfg = doc.ConfigurationManager.ActiveConfiguration.Name
            dbfile = database if database.lower().endswith(".sldmat") else database + ".sldmat"
            doc.SetMaterialPropertyName2(cfg, dbfile, material)
            db = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, "")
            try:
                now = doc.GetMaterialPropertyName2(cfg, db)
            except Exception:
                now = None
            dens = doc.Extension.CreateMassProperty.Density
            if (now or "").lower() != material.lower():
                return self._result(False, f"Material '{material}' not found in {database} (current: "
                                    f"{now or 'none'}). Use the exact library name, e.g. 'AISI 1020', "
                                    f"'AISI 4130 Steel, normalized at 870C', '6061-T6 (SS)', 'ABS'.",
                                    SwErrors.swFeatureError)
            return self._result(True, f"Material set: {material} (density {round(dens, 1)} kg/m^3)",
                                SwErrors.swSuccess, {"material": material, "density_kg_m3": round(dens, 3)})
        except Exception as e:
            logger.error(f"Set material error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    def export_file(self, filepath: str, overwrite: bool = False) -> Dict:
        """Export a copy of the active document. Format comes from the extension:
        .STEP/.STP, .IGS, .STL, .3MF, .X_T (parts/assemblies); .PDF, .DXF, .DWG (drawings);
        .SLDPRT/.SLDASM/.SLDDRW for a native copy (the open document stays as it is).
        An existing file (native or export: PDF, STEP, DXF, ...) is never replaced unless overwrite=True."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            from ..docguard import write_target_problem
            # a copy written over the document's own file is still an overwrite; an open-document
            # list that cannot be read (None) leaves the destination unverified, so nothing is written
            problem = write_target_problem(filepath, None, self._open_paths_or_none(), overwrite)
            if problem:
                return self._result(False, problem, SwErrors.swFileSaveError)
            folder = os.path.dirname(filepath)
            if folder and not os.path.isdir(folder):
                os.makedirs(folder, exist_ok=True)
            ok, code, refusal = self._save_as(doc, filepath, overwrite=overwrite, copy=True)  # silent | copy
            if refusal is not None:
                return refusal
            if not ok or code != 0 or not os.path.exists(filepath):
                return self._result(False, f"Export failed (error {code}). Check the file extension "
                                    f"is valid for this document type.", SwErrors.swFileSaveError)
            size = os.path.getsize(filepath)
            return self._result(True, f"Exported: {filepath} ({round(size / 1024, 1)} KB)",
                                SwErrors.swSuccess, {"path": filepath, "bytes": size})
        except Exception as e:
            logger.error(f"Export error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFileSaveError)

    # ------------------------------------------------------------------
    # Selection
    # ------------------------------------------------------------------

    def select_face(self, x: float, y: float, z: float, append: bool = False,
                    component: str = None, unit: str = None) -> Dict:
        """Select the face nearest a point (part coordinates; in an assembly give the component
        name and a point in that part's own coordinates)."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            xm, ym, zm = (self._units.to_meters(v, unit) for v in (x, y, z))
            if component:
                comp = self._find_component(doc, component)
                if comp is None:
                    return self._result(False, f"Component '{component}' not found", SwErrors.swFeatureError)
                bodies = comp.GetBodies2(0)
            else:
                if doc.GetType != 1:
                    return self._result(False, "In an assembly, give the component name", SwErrors.swFeatureError)
                bodies = doc.GetBodies2(0, True)
            face, d = self._nearest_entity(bodies, "face", xm, ym, zm)
            u = self._unit_str(unit)
            if face is None or d > 0.001:
                near = "" if face is None else f" Nearest face is {self._len(d, unit):.3g} {u} away."
                return self._result(False, f"No face within 1 mm of ({x}, {y}, {z}) {u}.{near}",
                                    SwErrors.swFeatureError)
            if not append:
                doc.ClearSelection2(True)
            face.Select4(bool(append), _nothing())
            area = self._len(1.0, unit) ** 2 * face.GetArea
            count = doc.SelectionManager.GetSelectedObjectCount2(-1)
            return self._result(True, f"Face selected (area {area:.4g} {u}^2)", SwErrors.swSuccess,
                                {"selected_count": count, "face_area": round(area, 6)})
        except Exception as e:
            logger.error(f"Select face error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def clear_selection(self) -> Dict:
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            doc.ClearSelection2(True)
            return self._result(True, "Selection cleared", SwErrors.swSuccess)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ------------------------------------------------------------------
    # Reference geometry
    # ------------------------------------------------------------------

    def create_ref_plane(self, reference: str = "Top", offset: float = 10, unit: str = None) -> Dict:
        """Create a plane offset from an existing plane. Negative offset flips the side."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            ref = self._plane_name(reference)
            doc.ClearSelection2(True)
            if not self._select_by_name(doc, ref, ["PLANE"], False):
                return self._result(False, f"Plane '{ref}' not found", SwErrors.swFeatureError)
            dist = self._units.to_meters(abs(offset), unit)
            constraint = 8 | (256 if offset < 0 else 0)  # distance (+ flip)
            plane = doc.FeatureManager.InsertRefPlane(constraint, dist, 0, 0, 0, 0)
            doc.ClearSelection2(True)
            if plane is None:
                return self._result(False, "Plane creation failed", SwErrors.swFeatureError)
            return self._result(True, f"Created {plane.Name} offset {offset} {self._unit_str(unit)} from {ref}. "
                                f"Sketch on it with create_sketch(plane='{plane.Name}').",
                                SwErrors.swSuccess, {"plane": plane.Name})
        except Exception as e:
            logger.error(f"Ref plane error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def create_axis(self, plane1: str = "Top", plane2: str = "Right") -> Dict:
        """Create a reference axis at the intersection of two planes (for circular patterns)."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            p1, p2 = self._plane_name(plane1), self._plane_name(plane2)
            doc.ClearSelection2(True)
            if not (self._select_by_name(doc, p1, ["PLANE"], False) and
                    self._select_by_name(doc, p2, ["PLANE"], True)):
                return self._result(False, f"Could not select planes {p1} and {p2}", SwErrors.swFeatureError)
            before = set(self._feature_names(doc))
            doc.InsertAxis2(True)
            doc.ClearSelection2(True)
            new = [f.Name for f in self._feature_list(doc)
                   if f.Name not in before and f.GetTypeName2 == "RefAxis"]
            if not new:
                return self._result(False, "Axis creation failed (are the planes parallel?)",
                                    SwErrors.swFeatureError)
            return self._result(True, f"Created {new[0]} at {p1} / {p2}", SwErrors.swSuccess, {"axis": new[0]})
        except Exception as e:
            logger.error(f"Axis error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------
    # Revolve / shell
    # ------------------------------------------------------------------

    def revolve_sketch(self, angle: float = 360, cut: bool = False) -> Dict:
        """Revolve the latest sketch around the centerline drawn in it (draw_centerline)."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            ok, sketch_name, msg = self._close_and_select_sketch(doc)
            if not ok:
                return self._result(False, f"Revolve failed: {msg}", SwErrors.swFeatureError)
            rad = math.radians(angle)
            feat = doc.FeatureManager.FeatureRevolve2(
                True, True, False, bool(cut), False, False, 0, 0, rad, 0,
                False, False, 0, 0, 0, 0, 0, True, True, True)
            if feat is None:
                return self._result(False, f"Revolve failed on {sketch_name}. The sketch needs a closed "
                                    f"profile and a centerline that doesn't cross it.", SwErrors.swFeatureError)
            kind = "Cut-revolve" if cut else "Revolve"
            warn, sk_def = self._take_sketch_definition() if hasattr(self, "_take_sketch_definition") else ("", None)
            data = {"feature": feat.Name, "sketch": sketch_name}
            if sk_def is not None:
                data["sketch_definition"] = sk_def
            return self._result(True, f"{kind} {angle} deg: {feat.Name}.{warn}", SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"Revolve error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def shell(self, thickness: float = 2, outward: bool = False, unit: str = None) -> Dict:
        """Hollow the part. Select the face(s) to remove first with select_geometry (kind=face)."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            sm = doc.SelectionManager
            types = [sm.GetSelectedObjectType3(i, -1) for i in range(1, sm.GetSelectedObjectCount2(-1) + 1)]
            if 2 not in types:  # swSelFACES
                return self._result(False, "No face selected. Select the face(s) to remove with select_geometry (kind=face) first.",
                                    SwErrors.swFeatureError)
            before = set(self._feature_names(doc))
            doc.InsertFeatureShell(self._units.to_meters(thickness, unit), bool(outward))
            new = [n for n in self._feature_names(doc) if n not in before]
            if not new:
                return self._result(False, "Shell failed (wall may be too thick for the geometry)",
                                    SwErrors.swFeatureError)
            return self._result(True, f"Shell {thickness} {self._unit_str(unit)}: {new[-1]}",
                                SwErrors.swSuccess, {"feature": new[-1]})
        except Exception as e:
            logger.error(f"Shell error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------
    # Patterns / mirror
    # ------------------------------------------------------------------

    def _select_features(self, doc, names, mark: int, append_first: bool = False) -> Optional[str]:
        first = True
        for n in names:
            if not self._select_by_name(doc, n, ["BODYFEATURE", "SKETCH"], append_first or not first, mark):
                return n
            first = False
        return None

    def _as_list(self, features) -> List[str]:
        if isinstance(features, str):
            return [s.strip() for s in features.split(",") if s.strip()]
        return list(features)

    def _select_edge_marked(self, doc, x, y, z, unit, mark) -> bool:
        xm, ym, zm = (self._units.to_meters(v, unit) for v in (x, y, z))
        edge, d = self._nearest_entity(doc.GetBodies2(0, True), "edge", xm, ym, zm)
        if edge is None or d > 0.001:
            return False
        sd = doc.SelectionManager.CreateSelectData
        sd.Mark = mark
        return bool(edge.Select4(True, sd))

    def linear_pattern_features(self, features, count: int, spacing: float,
                                edge_x: float, edge_y: float, edge_z: float, reverse: bool = False,
                                count2: int = 1, spacing2: float = 0,
                                edge2_x: float = None, edge2_y: float = None, edge2_z: float = None,
                                reverse2: bool = False, unit: str = None) -> Dict:
        """Linear pattern of feature(s). Direction = a model edge, picked by a point on it."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            names = self._as_list(features)
            doc.ClearSelection2(True)
            missing = self._select_features(doc, names, 4)
            if missing:
                return self._result(False, f"Feature '{missing}' not found", SwErrors.swFeatureError)
            if not self._select_edge_marked(doc, edge_x, edge_y, edge_z, unit, 1):
                doc.ClearSelection2(True)
                return self._result(False, "No edge within 1 mm of the direction point", SwErrors.swFeatureError)
            if count2 > 1:
                if edge2_x is None or edge2_y is None or edge2_z is None:
                    doc.ClearSelection2(True)
                    return self._result(False, "count2 > 1 needs a second direction edge point",
                                        SwErrors.swFeatureError)
                if not self._select_edge_marked(doc, edge2_x, edge2_y, edge2_z, unit, 2):
                    doc.ClearSelection2(True)
                    return self._result(False, "No edge within 1 mm of the second direction point",
                                        SwErrors.swFeatureError)
            feat = doc.FeatureManager.FeatureLinearPattern2(
                int(count), self._units.to_meters(spacing, unit),
                int(count2), self._units.to_meters(spacing2, unit),
                bool(reverse), bool(reverse2), "NULL", "NULL", False)
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Linear pattern failed (instances may run off the part; "
                                    "try reverse=true)", SwErrors.swFeatureError)
            return self._result(True, f"{feat.Name}: {count} x {spacing}{self._unit_str(unit)}"
                                + (f" by {count2} x {spacing2}" if count2 > 1 else ""),
                                SwErrors.swSuccess, {"feature": feat.Name})
        except Exception as e:
            logger.error(f"Linear pattern error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    linear_pattern = linear_pattern_features   # old tool name, still accepted (tool_aliases.py); tests/live call it

    def circular_pattern_features(self, features, count: int, axis: str,
                                  total_angle: float = 360, reverse: bool = False) -> Dict:
        """Circular pattern of feature(s) around a reference axis (see create_axis)."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            names = self._as_list(features)
            doc.ClearSelection2(True)
            missing = self._select_features(doc, names, 4)
            if missing:
                return self._result(False, f"Feature '{missing}' not found", SwErrors.swFeatureError)
            if not self._select_by_name(doc, axis, ["AXIS"], True, 1):
                doc.ClearSelection2(True)
                return self._result(False, f"Axis '{axis}' not found (create one with create_axis)",
                                    SwErrors.swFeatureError)
            count = int(count)
            if abs(total_angle - 360) < 1e-9:
                step = 2 * math.pi / count
            else:
                step = math.radians(total_angle) / max(count - 1, 1)
            feat = doc.FeatureManager.FeatureCircularPattern2(count, step, bool(reverse), "NULL", False)
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Circular pattern failed", SwErrors.swFeatureError)
            return self._result(True, f"{feat.Name}: {count} instances over {total_angle} deg",
                                SwErrors.swSuccess, {"feature": feat.Name})
        except Exception as e:
            logger.error(f"Circular pattern error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    circular_pattern = circular_pattern_features   # old tool name, still accepted (tool_aliases.py); tests/live call it

    def mirror_features(self, features, plane: str = "Right") -> Dict:
        """Mirror feature(s) across a plane."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            names = self._as_list(features)
            pl = self._plane_name(plane)
            doc.ClearSelection2(True)
            if not self._select_by_name(doc, pl, ["PLANE"], False, 2):
                return self._result(False, f"Plane '{pl}' not found", SwErrors.swFeatureError)
            missing = self._select_features(doc, names, 1, append_first=True)
            if missing:
                doc.ClearSelection2(True)
                return self._result(False, f"Feature '{missing}' not found", SwErrors.swFeatureError)
            feat = doc.FeatureManager.InsertMirrorFeature2(False, False, False, False, 0)
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Mirror failed", SwErrors.swFeatureError)
            return self._result(True, f"{feat.Name}: mirrored {', '.join(names)} across {pl}",
                                SwErrors.swSuccess, {"feature": feat.Name})
        except Exception as e:
            logger.error(f"Mirror error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------
    # Holes
    # ------------------------------------------------------------------

    def _ext_leave_sketch(self, doc):
        """Close a sketch left open by a failed step (InsertSketch toggles, so only when one is open)."""
        try:
            if doc.SketchManager.ActiveSketch is not None:
                doc.SketchManager.InsertSketch(True)
        except Exception as e:
            logger.debug(f"could not close the sketch: {e}")

    def add_custom_hole(self, face_x: float, face_y: float, face_z: float,
                        center_x: float, center_y: float, diameter: float,
                        depth: float = 10, through_all: bool = False,
                        cbore_diameter: float = 0, cbore_depth: float = 0, unit: str = None) -> Dict:
        """Plain or counterbored hole. face_x/y/z: any point on the face, NOT inside the hole or
        counterbore. center_x/y: hole center in that face's sketch coordinates."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            made = []
            if cbore_diameter and cbore_depth:
                if cbore_diameter <= diameter:
                    return self._result(False, "cbore_diameter must be larger than diameter",
                                        SwErrors.swFeatureError)
                # one step at a time: a tuple would run all three calls before checking the first
                for run in (lambda: self.create_sketch_on_face(face_x, face_y, face_z, unit),
                            lambda: self.draw_circle(center_x, center_y, cbore_diameter / 2, unit),
                            lambda: self.cut_extrude(cbore_depth, False, False, unit)):
                    step = run()
                    if not step.get("success"):
                        self._ext_leave_sketch(doc)
                        return self._result(False, f"Counterbore failed: {step.get('message')}",
                                            SwErrors.swFeatureError)
                made.append(self._feature_names(doc)[-1])
            for run in (lambda: self.create_sketch_on_face(face_x, face_y, face_z, unit),
                        lambda: self.draw_circle(center_x, center_y, diameter / 2, unit),
                        lambda: self.cut_extrude(depth, bool(through_all), False, unit)):
                step = run()
                if not step.get("success"):
                    self._ext_leave_sketch(doc)
                    return self._result(False, f"Hole failed: {step.get('message')}",
                                        SwErrors.swFeatureError, {"created": made})
            made.append(self._feature_names(doc)[-1])
            u = self._unit_str(unit)
            desc = f"dia {diameter} {u} " + ("through" if through_all else f"x {depth} {u} deep")
            if cbore_diameter and cbore_depth:
                desc += f", counterbore dia {cbore_diameter} x {cbore_depth} {u}"
            return self._result(True, f"Hole {desc}", SwErrors.swSuccess, {"features": made})
        except Exception as e:
            logger.error(f"Hole error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    add_hole = add_custom_hole   # old tool name, still accepted (tool_aliases.py); tests/live call it

    # ------------------------------------------------------------------
    # Feature management
    # ------------------------------------------------------------------

    def delete_feature(self, name: str) -> Dict:
        """Delete a feature, sketch, plane, axis or mate by name."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            doc.ClearSelection2(True)
            if not self._select_by_name(doc, name, ["BODYFEATURE", "SKETCH", "PLANE", "AXIS", "MATE",
                                                    "COMPONENT"], False):
                return self._result(False, f"'{name}' not found", SwErrors.swFeatureError)
            doc.EditDelete()
            doc.ClearSelection2(True)
            if name in self._feature_names(doc):
                return self._result(False, f"Could not delete '{name}' (other features may depend on it)",
                                    SwErrors.swFeatureError)
            return self._result(True, f"Deleted {name}", SwErrors.swSuccess)
        except Exception as e:
            logger.error(f"Delete error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------
    # Assemblies
    # ------------------------------------------------------------------

    def _find_component(self, doc, name: str):
        comps = doc.GetComponents(True) if doc.GetType == 2 else None
        for c in (comps or []):
            if c.Name2.lower() == name.lower():
                return c
        return None

    def list_components(self, unit: str = None) -> Dict:
        """List components in the active assembly with position and fixed state."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if doc.GetType != 2:
                return self._result(False, "Active document is not an assembly", SwErrors.swFeatureError)
            out = []
            for c in (doc.GetComponents(True) or []):
                t = c.Transform2.ArrayData
                out.append({
                    "name": c.Name2,
                    "path": c.GetPathName,
                    "fixed": bool(c.IsFixed),
                    "origin": [round(self._len(v, unit), 4) for v in t[9:12]],
                })
            return self._result(True, f"{len(out)} component(s)", SwErrors.swSuccess,
                                {"components": out, "unit": self._unit_str(unit)})
        except Exception as e:
            logger.error(f"List components error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def _mates(self, doc) -> List[str]:
        out = []
        for f in self._feature_list(doc):
            if f.GetTypeName2 == "MateGroup":
                s = f.GetFirstSubFeature
                while s is not None:
                    out.append(s.Name)
                    s = s.GetNextSubFeature
        return out

    def add_mate(self, mate_type: str, component1: str, x1: float, y1: float, z1: float,
                 component2: str, x2: float, y2: float, z2: float,
                 value: float = 0, flip: bool = False, align: str = "closest", unit: str = None) -> Dict:
        """Mate two component faces. Each face is picked by a point in that PART's own coordinates.
        Types: coincident, concentric, parallel, perpendicular, tangent, distance (value = length),
        angle (value = degrees)."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if doc.GetType != 2:
                return self._result(False, "Active document is not an assembly", SwErrors.swFeatureError)
            mt = _MATE_TYPES.get(mate_type.lower())
            if mt is None:
                return self._result(False, f"Unknown mate type '{mate_type}'. Use one of: "
                                    f"{', '.join(_MATE_TYPES)}", SwErrors.swFeatureError)
            faces = []
            for cname, pt in ((component1, (x1, y1, z1)), (component2, (x2, y2, z2))):
                comp = self._find_component(doc, cname)
                if comp is None:
                    return self._result(False, f"Component '{cname}' not found", SwErrors.swFeatureError)
                pm = [self._units.to_meters(v, unit) for v in pt]
                face, d = self._nearest_entity(comp.GetBodies2(0), "face", *pm)
                if face is None or d > 0.001:
                    return self._result(False, f"No face on {cname} within 1 mm of {pt}",
                                        SwErrors.swFeatureError)
                faces.append(face)
            doc.ClearSelection2(True)
            faces[0].Select4(False, _nothing())
            faces[1].Select4(True, _nothing())
            dist = self._units.to_meters(value, unit) if mt == 5 else 0.0
            ang = math.radians(value) if mt == 6 else 0.0
            before = set(self._mates(doc))
            e = _byref_int()
            doc.AddMate5(mt, _ALIGN.get(align.lower(), 2), bool(flip), dist, dist, dist, 1, 1,
                         ang, ang, ang, False, False, 0, e)
            doc.ClearSelection2(True)
            doc.ForceRebuild3(False)
            new = [m for m in self._mates(doc) if m not in before]
            if not new or e.value != 1:
                return self._result(False, f"Mate failed (code {e.value}). The faces may not suit a "
                                    f"{mate_type} mate, or it conflicts with existing mates.",
                                    SwErrors.swFeatureError)
            return self._result(True, f"Added {new[0]}", SwErrors.swSuccess, {"mate": new[0]})
        except Exception as e:
            logger.error(f"Mate error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------
    # Drawings
    # ------------------------------------------------------------------

    def _drawing_template(self, is_assembly: bool) -> Optional[str]:
        from ..utils import find_template
        from .. import paths
        # a custom template folder (env var) first, then template folders shipped with the install
        dirs = paths.template_dirs()
        want = "assy" if is_assembly else "part"
        for d in dirs:
            if not os.path.isdir(d):
                continue
            files = sorted(f for f in os.listdir(d) if f.lower().endswith(".drwdot"))
            for f in files:
                if want in f.lower():
                    return os.path.join(d, f)
            if files:
                return os.path.join(d, files[0])
        return find_template("drawing")

    _STD_SCALES = [10, 5, 4, 2, 1, 0.5, 0.25, 0.2, 0.1, 0.05, 0.02, 0.01]

    def _layout_views(self, drw, views, scale=None):
        """Scale (largest standard scale that fits, unless given) and place front/top/right
        views clear of the title block. Returns the scale used."""
        if len(views) < 3:
            return scale
        front, top, right = views[:3]
        props = drw.GetCurrentSheet.GetProperties2
        W, H = props[5], props[6]
        g, m = 0.012, 0.012
        tbx, tby = 0.545 * W, 0.36 * H  # title block top-left corner (lower-right block)
        regions = [("above_title", (m, tby + g, W - m, H - 0.03)),
                   ("left", (m, m, tbx - g, H - 0.03))]

        def size(v):
            o = v.GetOutline
            return o[2] - o[0], o[3] - o[1]

        def set_scale(sc):
            for v in views:
                v.UseSheetScale = 0
                v.ScaleDecimal = sc

        def fits_now(box):
            x0, y0, x1, y1 = box
            (Fw, Fh), (_, Th), (Rw, _) = size(front), size(top), size(right)
            return Fw + Rw + g <= x1 - x0 and Fh + Th + g <= y1 - y0

        # Measure real view sizes at each candidate scale (padding doesn't scale linearly)
        candidates = [float(scale)] if scale else self._STD_SCALES
        chosen, region = None, regions[1][1]
        for sc in candidates:
            set_scale(sc)
            hit = next((box for _, box in regions if fits_now(box)), None)
            if hit is not None or scale:
                chosen, region = sc, (hit or regions[1][1])
                break
        if chosen is None:
            chosen = self._STD_SCALES[-1]
            set_scale(chosen)
        (Fw, Fh), (_, Th), (Rw, _) = size(front), size(top), size(right)

        def P(x, y):
            return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [x, y])

        x0, y0 = region[0], region[1]
        fx, fy = x0 + Fw / 2, y0 + Fh / 2
        front.Position = P(fx, fy)
        top.Position = P(fx, fy + Fh / 2 + g + Th / 2)
        right.Position = P(fx + Fw / 2 + g + Rw / 2, fy)
        return chosen

    def create_drawing(self, model_path: str = None, scale: float = None,
                       insert_dimensions: bool = False, template: str = None) -> Dict:
        """Create a drawing with front/top/right views (3rd angle) of a saved part or assembly.
        Defaults to the active document. Export with export_file('...pdf').

        Plain views only. insert_dimensions asks SolidWorks to import the model's dimensions
        (InsertModelAnnotations3), which adds nothing on SW 2026 (docs/PORTING_NOTES.md), so it is
        off by default and the reply says when it added none. create_detailed_drawing dimensions a
        part itself; create_assembly_drawing adds the BOM and balloons."""
        try:
            if not self.is_connected:
                r = self.connect()
                if not r["success"]:
                    return r
            if not model_path:
                doc, err = self.get_active_doc()
                if err:
                    return err
                model_path = doc.GetPathName
                if not model_path:
                    return self._result(False, "Save the model first (drawings need a saved file)",
                                        SwErrors.swFileSaveError)
            if not os.path.exists(model_path):
                return self._result(False, f"Model not found: {model_path}", SwErrors.swFileLoadError)
            tmpl = template or self._drawing_template(model_path.lower().endswith(".sldasm"))
            if not tmpl:
                return self._result(False, "No drawing template found", SwErrors.swFileLoadError)
            # The model must be open for Create3rdAngleViews2 to work
            try:
                mtype = 2 if model_path.lower().endswith(".sldasm") else 1
                self._open_existing(model_path, mtype, 1)  # 1 = silent; left open for the drawing
            except Exception as ex:
                logger.debug(f"Pre-open of model failed: {ex}")
            drw = self._new_document(tmpl, 0, 0, 0)
            if drw is None:
                return self._result(False, f"Could not create drawing from {tmpl}", SwErrors.swFileLoadError)
            if not drw.Create3rdAngleViews2(model_path):
                return self._result(False, "Drawing created but views failed", SwErrors.swFeatureError)
            views, v = [], drw.GetFirstView
            while v is not None:
                views.append(v)
                v = v.GetNextView
            model_views = views[1:]  # first is the sheet
            try:
                scale = self._layout_views(drw, model_views, scale)
            except Exception as e:
                logger.debug(f"View layout failed: {e}")
            dims = 0
            if insert_dimensions:
                try:
                    ann = drw.InsertModelAnnotations3(0, 32776, True, True, False, True)
                    dims = len(ann) if ann else 0
                except Exception as e:
                    logger.debug(f"Model annotations failed: {e}")
            try:
                drw.EditRebuild3
            except Exception:
                pass
            scale_txt = (f"{scale:g}:1" if scale and scale >= 1 else f"1:{1/scale:g}") if scale else "template default"
            data = {"drawing": drw.GetTitle, "template": tmpl,
                    "views": [mv.Name for mv in model_views], "dimensions": dims, "scale": scale}
            msg = f"Drawing {drw.GetTitle}: {len(model_views)} views at scale {scale_txt}, {dims} dimensions"
            if not dims:
                hint = ("create_assembly_drawing makes an assembly drawing with a BOM and balloons"
                        if model_path.lower().endswith(".sldasm") else
                        "create_detailed_drawing makes a fully dimensioned part drawing")
                if insert_dimensions:
                    msg += " (SolidWorks imported no model dimensions; it imports none on SW 2026)"
                msg += f". For more, {hint}."
                data["hint"] = hint
            return self._result(True, msg, SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"Drawing error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
