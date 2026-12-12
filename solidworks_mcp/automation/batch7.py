"""
Batch 7 tools (SolidWorks 2026)
-------------------------------
Sketch: add_sketch_dimension, add_sketch_relation.
Features: delete_face.
Not included: domes (IModelDoc2.InsertDome makes no feature on SW 2026, on flat or round faces).
Drawings: add_projected_view, edit_drawing_note (old name edit_note).
Documents: delete_configuration, pack_and_go.

Signatures and enum values were checked against the SolidWorks 2026 interop assemblies.

Credits (MIT, re-implemented): andrewbartels1/SolidworksMCP-python (c) 2025 ESPO Corporation
(sketch dimensions and relations, delete faces, configurations, pack and go);
HarrierPigeon/Solidworks-MCP-Server (c) 2026 Joseph Robertson (sketch dimensions and relations);
zachdean/Solidworks-MCP (c) 2026 Samsaam Ali Baig (projected views, note editing).
"""

import os
import math
import shutil
import logging
import traceback
from typing import Dict, List

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

_INPUT_DIM_ON_CREATE = 10      # swInputDimValOnCreate: the Modify popup when a dimension is added

_RELATIONS = {
    "horizontal": "sgHORIZONTAL2D", "vertical": "sgVERTICAL2D", "coincident": "sgCOINCIDENT",
    "concentric": "sgCONCENTRIC", "coradial": "sgCORADIAL", "tangent": "sgTANGENT", "equal": "sgSAMELENGTH",
    "parallel": "sgPARALLEL", "perpendicular": "sgPERPENDICULAR", "collinear": "sgCOLINEAR",
    "midpoint": "sgATMIDDLE", "fix": "sgFIXED", "symmetric": "sgSYMMETRIC", "merge": "sgMERGEPOINTS",
}


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _v(obj, name, *args):
    val = getattr(obj, name)
    return val(*args) if callable(val) and not hasattr(val, "_oleobj_") else val


# swConstrainedStatus_e (same table as sketchdefine._STATUS)
_SKETCH_STATUS = {1: "unknown", 2: "under", 3: "fully defined", 4: "over", 5: "no solution",
                  6: "invalid solution", 7: "autosolve off"}

class Batch7Operations:
    """Mixin. Uses _sketch_doc, _adv_part, _adv_done, _adv_measure, _nearest_entity, _active_drawing,
    _view, _views, _find_note, _feature_names from the other mixins."""

    # ------------------------------------------------------------------ sketch
    def _b7_select(self, doc, pts, m, mark=0):
        """Pick a sketch point when [x, y] is on one (within 0.01 mm), otherwise the segment there.
        (SelectByID2 with SKETCHPOINT also grabs a nearby point, so points are matched by position.)"""
        sk = doc.SketchManager.ActiveSketch
        spts = list(_v(sk, "GetSketchPoints2") or [])
        for i, p in enumerate(pts):
            x, y = m(p[0]), m(p[1])
            hit = next((q for q in spts if math.hypot(q.X - x, q.Y - y) < 1e-5), None)
            if hit is not None:
                ok = hit.Select4(i > 0, _nothing())
            else:
                ok = doc.Extension.SelectByID2("", "SKETCHSEGMENT", x, y, 0.0, i > 0, mark, _nothing(), 0)
            if not ok:
                return f"Nothing in the sketch at ({p[0]}, {p[1]})"
        return None

    def add_sketch_dimension(self, entities: List[List[float]], x: float, y: float, value: float = None,
                             unit: str = None) -> Dict:
        """Dimension in the active sketch. entities: one or two picks [x, y] (a vertex is picked when
        the point is on one, otherwise the segment there): a line gives its length, a circle its
        diameter, two points or lines their distance, two non-parallel lines their angle. Placed at
        x, y; value (mm, or degrees for angles) drives the geometry."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            m = lambda v: self._units.to_meters(v, unit)
            doc.ClearSelection2(True)
            msg = self._b7_select(doc, entities, m)
            if msg:
                doc.ClearSelection2(True)
                return self._result(False, msg, SwErrors.swSelectionError)
            old = self._sw_app.GetUserPreferenceToggle(_INPUT_DIM_ON_CREATE)
            self._sw_app.SetUserPreferenceToggle(_INPUT_DIM_ON_CREATE, False)
            try:
                dd = doc.AddDimension2(m(x), m(y), 0.0)
            finally:
                self._sw_app.SetUserPreferenceToggle(_INPUT_DIM_ON_CREATE, old)
            doc.ClearSelection2(True)
            if dd is None:
                return self._result(False, "No dimension for that selection", SwErrors.swSketchError)
            dim = _v(dd, "GetDimension2", 0)
            angular = _v(dim, "GetType") == 1
            if value is not None:
                sysval = math.radians(value) if angular else m(value)
                dim.SetSystemValue3(sysval, 2, _nothing())          # all configurations
            got = dim.SystemValue
            shown = round(math.degrees(got), 6) if angular else round(self._units.from_meters(got, unit), 6)
            ok = value is None or abs(shown - value) < 1e-4
            status = _v(doc.SketchManager.ActiveSketch, "GetConstrainedStatus")
            return self._result(ok, f"{dim.FullName} = {shown}{' deg' if angular else ''}" if ok else
                                f"Dimension reads {shown}, not {value} (over-defined?)",
                                SwErrors.swSuccess if ok else SwErrors.swSketchError,
                                {"name": dim.FullName, "value": shown, "angular": angular,
                                 "sketch_status": _SKETCH_STATUS.get(status, status)})
        except Exception as e:
            logger.error(f"sketch dim error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    def add_sketch_relation(self, relation: str, entities: List[List[float]], unit: str = None) -> Dict:
        """Relation between sketch entities picked at [x, y] (vertex when on one, else the segment):
        horizontal, vertical, coincident, concentric, coradial, tangent, equal, parallel, perpendicular,
        collinear, midpoint, fix, symmetric (2 entities + centreline last), merge."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            cmd = _RELATIONS.get((relation or "").lower())
            if cmd is None:
                return self._result(False, f"relation: {', '.join(_RELATIONS)}", SwErrors.swInvalidInput)
            sk = doc.SketchManager.ActiveSketch
            rm = _v(sk, "RelationManager")
            n0 = rm.GetRelationsCount(0)
            m = lambda v: self._units.to_meters(v, unit)
            doc.ClearSelection2(True)
            msg = self._b7_select(doc, entities, m)
            if msg:
                doc.ClearSelection2(True)
                return self._result(False, msg, SwErrors.swSelectionError)
            doc.SketchAddConstraints(cmd)
            doc.ClearSelection2(True)
            added = rm.GetRelationsCount(0) - n0
            status = _v(sk, "GetConstrainedStatus")
            ok = added > 0 or cmd == "sgMERGEPOINTS"
            return self._result(ok, f"{relation} added" if ok else f"{relation} not added (wrong entities?)",
                                SwErrors.swSuccess if ok else SwErrors.swSketchError,
                                {"sketch_status": _SKETCH_STATUS.get(status, status)})
        except Exception as e:
            logger.error(f"sketch relation error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    # ------------------------------------------------------------------ features
    def delete_face(self, faces: List[List[float]], fill: str = "patch", unit: str = None) -> Dict:
        """Delete faces (MODEL points on each) and heal the gap: patch (extend neighbours, e.g. remove a
        fillet, chamfer or hole) or fill. The body stays solid when the gap can be healed."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            opt = {"patch": 1, "fill": 2}.get((fill or "").lower())
            if opt is None:
                return self._result(False, "fill: patch | fill", SwErrors.swInvalidInput)
            m = lambda v: self._units.to_meters(v, unit)
            doc.ClearSelection2(True)
            for i, p in enumerate(faces):
                face, d = self._nearest_entity(doc.GetBodies2(0, True), "face", m(p[0]), m(p[1]), m(p[2]))
                if face is None or d > 0.001:
                    doc.ClearSelection2(True)
                    return self._result(False, f"No face within 1 mm of {p}", SwErrors.swSelectionError)
                face.Select4(i > 0, _nothing())
            before_names = self._feature_names(doc)
            before = self._adv_measure(doc).get("volume_mm3")
            doc.Extension.InsertDeleteFace(opt)
            doc.ClearSelection2(True)
            new = [n for n in self._feature_names(doc) if n not in before_names]
            if not new:
                return self._result(False, "Faces not deleted (gap cannot be healed?)", SwErrors.swFeatureError)
            return self._adv_done(doc, self._adv_feature(doc, new[-1]), "delete face",
                                  {"solid_bodies": len(list(doc.GetBodies2(0, True) or []))}, before)
        except Exception as e:
            logger.error(f"delete face error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ drawings
    def add_projected_view(self, direction: str = "right", view: str = None, gap: float = 20) -> Dict:
        """Projected view of a drawing view (default the first), placed to its right/left/above/below
        with `gap` mm between them."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            v = self._view(drw, view)
            if v is None:
                return self._result(False, f"View '{view}' not found", SwErrors.swInvalidInput)
            ol = list(_v(v, "GetOutline"))
            cx, cy = (ol[0] + ol[2]) / 2, (ol[1] + ol[3]) / 2
            w, h = ol[2] - ol[0], ol[3] - ol[1]
            g = gap / 1000.0
            off = {"right": (w + g, 0), "left": (-(w + g), 0), "above": (0, h + g), "below": (0, -(h + g))}
            if direction not in off:
                return self._result(False, "direction: right | left | above | below", SwErrors.swInvalidInput)
            dx, dy = off[direction]
            drw.ClearSelection2(True)
            drw.Extension.SelectByID2(v.Name, "DRAWINGVIEW", 0, 0, 0, False, 0, _nothing(), 0)
            nv = drw.CreateUnfoldedViewAt3(cx + dx, cy + dy, 0, False)
            drw.ClearSelection2(True)
            if nv is None:
                return self._result(False, "Projected view not created", SwErrors.swFeatureError)
            o2 = list(_v(nv, "GetOutline"))
            return self._result(True, f"{nv.Name} {direction} of {v.Name}", SwErrors.swSuccess,
                                {"view": nv.Name, "outline_mm": [round(c * 1000, 2) for c in o2]})
        except Exception as e:
            logger.error(f"projected view error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def edit_drawing_note(self, name: str, text: str) -> Dict:
        """Replace the text of a drawing note (name from list_drawing_items)."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            n = self._find_note(drw, name)
            if n is None:
                return self._result(False, f"No note '{name}'", SwErrors.swInvalidInput)
            n.SetText(text)
            drw.GraphicsRedraw2()
            got = _v(n, "GetText")
            ok = got == text
            return self._result(ok, "Note updated" if ok else f"Note reads '{got}'",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError, {"text": got})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    edit_note = edit_drawing_note   # old tool name, still accepted (tool_aliases.py); tests/live call it

    # ------------------------------------------------------------------ documents
    def delete_configuration(self, name: str) -> Dict:
        """Delete a configuration of the active part or assembly (not the active one)."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            names = list(doc.GetConfigurationNames or [])
            if name not in names:
                return self._result(False, f"No configuration '{name}'", SwErrors.swInvalidInput)
            if _v(_v(doc, "GetActiveConfiguration"), "Name") == name:
                return self._result(False, "Activate another configuration first", SwErrors.swInvalidInput)
            ok = doc.DeleteConfiguration2(name)
            left = list(doc.GetConfigurationNames or [])
            ok = bool(ok) and name not in left
            return self._result(ok, f"Deleted {name}" if ok else "Delete refused",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError, {"configurations": left})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def pack_and_go(self, folder: str, prefix: str = "", suffix: str = "", include_drawings: bool = False) -> Dict:
        """Copy the active (saved) assembly or part and every file it references into `folder`, with
        an optional prefix/suffix on the file names. The open documents are not changed."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if not doc.GetPathName:
                return self._result(False, "Save the document first", SwErrors.swInvalidInput)
            folder = os.path.abspath(folder)
            src_dir = os.path.dirname(doc.GetPathName)
            if os.path.normcase(folder) == os.path.normcase(src_dir) and not (prefix or suffix):
                return self._result(False, "Pick another folder or a prefix/suffix (would overwrite the originals)",
                                    SwErrors.swInvalidInput)
            os.makedirs(folder, exist_ok=True)
            # IModelDocExtension.GetPackAndGo is not callable through late binding (it asks for a parameter
            # the interop does not list) and CopyDocument refuses open files, so: copy the saved files,
            # then point every copied assembly/drawing at the copies with ReplaceReferencedDocument
            # (works on closed files; the open originals are untouched).
            sw = self._sw_app
            src = doc.GetPathName
            raw = list(sw.GetDocumentDependencies2(src, True, True, False) or [])
            deps = [raw[k + 1] for k in range(0, len(raw) - 1, 2)]
            if include_drawings:
                stem = os.path.splitext(src)[0]
                if os.path.exists(stem + ".SLDDRW"):
                    deps.append(stem + ".SLDDRW")
            mapping = {}
            for d in [src] + deps:
                base, ext = os.path.splitext(os.path.basename(d))
                mapping[d] = os.path.join(folder, f"{prefix}{base}{suffix}{ext}")
            if len(set(os.path.normcase(v) for v in mapping.values())) < len(mapping):
                return self._result(False, "Two referenced files have the same name", SwErrors.swInvalidInput)
            # Never copy over (and then re-point) a file that already exists: it may be one of the
            # originals (a reference that already lives in `folder`) or someone else's file.
            clash = [new for old, new in mapping.items()
                     if os.path.normcase(os.path.abspath(old)) == os.path.normcase(new) or os.path.exists(new)]
            if clash:
                names = ", ".join(os.path.basename(c) for c in clash[:5])
                return self._result(False, f"{len(clash)} target file(s) already exist in {folder} ({names}); "
                                    "use an empty folder or a prefix/suffix", SwErrors.swInvalidInput,
                                    {"existing": clash})
            unsaved = bool(_v(doc, "GetSaveFlag"))
            for old, new in mapping.items():
                shutil.copy2(old, new)
            bad = {}
            for old, new in mapping.items():
                if not new.lower().endswith((".sldasm", ".slddrw")):
                    continue
                raw_r = list(sw.GetDocumentDependencies2(new, False, False, False) or [])
                for k in range(0, len(raw_r) - 1, 2):
                    ref = raw_r[k + 1]
                    tgt = next((v for o, v in mapping.items() if os.path.normcase(o) == os.path.normcase(ref)), None)
                    if tgt and not sw.ReplaceReferencedDocument(new, ref, tgt):
                        bad[os.path.basename(new)] = ref
            to = list(mapping.values())
            files = sorted(os.path.basename(v) for v in to if os.path.exists(v))
            # every reference of the copy must point into the folder
            raw2 = list(sw.GetDocumentDependencies2(mapping[src], True, False, False) or [])
            outside = [raw2[k + 1] for k in range(0, len(raw2) - 1, 2)
                       if os.path.normcase(os.path.dirname(raw2[k + 1])) != os.path.normcase(folder)]
            ok = len(files) == len(mapping) and not bad and not outside
            msg = f"{len(files)} file(s) in {folder}" if ok else                 f"Copy problems: not re-pointed {bad}, references outside the folder {outside}"
            return self._result(ok, msg, SwErrors.swSuccess if ok else SwErrors.swFileSaveError,
                                {"folder": folder, "files": files, "references_outside": outside,
                                 **({"note": "the document has unsaved changes; the copy holds the last save"}
                                    if unsaved else {})})
        except Exception as e:
            logger.error(f"pack and go error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFileSaveError)
