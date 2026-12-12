"""
More modeling tools (SolidWorks 2026)
-------------------------------------
- cut_sweep / cut_loft: material removed along a path or through sketches (grooves, glands).
- add_rib: a rib from an open sketch line.
- add_draft: neutral-plane draft on faces picked by points.
- draw_slot, sketch_fillet, offset_sketch, add_sketch_text: more sketch geometry.
- list_bodies, combine_bodies, split_body: multi-body parts.
- suppress_component, replace_component: assembly edits (mates: suppress_feature finds them too).

Results come back measured (volume, bounding box), like advanced.py.

Credits (MIT, re-implemented):
- HarrierPigeon/Solidworks-MCP-Server (c) 2026 Joseph Robertson: InsertCutSwept5 argument list, CreateSketchSlot, SketchOffset2, InsertSketchText,
  InsertCombineFeature operation codes (15901 common, 15902 subtract, 15903 add), component
  SetSuppression2.
- hjbaard/SolidWorks-MCP (c) 2026 Henk Jan Baard: InsertRib argument list (SW 2026), text height
  through ITextFormat, PreSplitBody / PostSplitBody, ReplaceComponents2.
"""

import math
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors
from ..com_helpers import nothing as _nothing, com_val as _v

logger = logging.getLogger(__name__)

_COMBINE = {"add": 15903, "subtract": 15902, "common": 15901}


class ModelingOperations2:
    """Mixin. Uses AdvancedFeatureOperations helpers (_adv_*) from the same class."""

    # ------------------------------------------------------------------ cut sweep / loft
    def cut_sweep(self, path_sketch: str = None, profile_sketch: str = None) -> Dict:
        """Cut a closed profile sketch along a path sketch (path must leave the profile's plane).
        Defaults: path = last sketch, profile = the one before."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            self._adv_close_sketch(doc)
            names = self._adv_sketch_names(doc)
            path = path_sketch or (names[-1] if names else None)
            prof = profile_sketch or ([n for n in names if n != path] or [None])[-1]
            if path not in names or prof not in names:
                return self._result(False, f"Need a profile and a path sketch. Sketches: {names}", SwErrors.swInvalidInput)
            before = self._adv_measure(doc).get("volume_mm3")
            doc.ClearSelection2(True)
            if not (self._adv_select_sketch(doc, prof, False, 1) and self._adv_select_sketch(doc, path, True, 4)):
                return self._result(False, "Could not select the profile and path", SwErrors.swSelectionError)
            feat = doc.FeatureManager.InsertCutSwept5(
                False, False, 0, False, False, False, True,   # propagate, align, twist, path align, tangency, scope, auto
                0, 0.0, 0.0, False, 0, 0, False, 0.0,         # thin settings, tangents, thin body, twist angle
                False, True, 0, 0, 0, 0, 0)                   # merge smooth, normal cut, trailing defaults
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Cut sweep failed: closed profile, path through the solid, path not in "
                                    "the profile's plane", SwErrors.swFeatureError)
            return self._adv_done(doc, feat, f"cut {prof} along {path}", {"path": path, "profile": prof}, before)
        except Exception as e:
            logger.error(f"cut_sweep error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def cut_loft(self, sketches: List[str] = None, count: int = None) -> Dict:
        """Cut a loft through closed sketches in order (or the last `count` sketches)."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            self._adv_close_sketch(doc)
            names = self._adv_sketch_names(doc)
            if isinstance(sketches, str):
                sketches = [s.strip() for s in sketches.split(",") if s.strip()]
            sketches = sketches or names[-int(count or 2):]
            if len(sketches) < 2 or any(s not in names for s in sketches):
                return self._result(False, f"Need 2+ existing sketches. Sketches: {names}", SwErrors.swInvalidInput)
            before = self._adv_measure(doc).get("volume_mm3")
            doc.ClearSelection2(True)
            for i, s in enumerate(sketches):
                if not self._adv_select_sketch(doc, s, i > 0, 1):
                    return self._result(False, f"Could not select '{s}'", SwErrors.swSelectionError)
            # SW 2026 has InsertCutBlend (12 args); InsertCutBlend2 is gone
            feat = doc.FeatureManager.InsertCutBlend(
                False, True, True, 1.0, 0, 0,          # closed, tangency, non-rational, tess, start/end match
                False, 0.0, 0.0, 0, True, True)        # thin off, feature scope, auto select
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Cut loft failed: closed sketches on different planes, inside the solid",
                                    SwErrors.swFeatureError)
            return self._adv_done(doc, feat, f"cut loft through {', '.join(sketches)}", {"sketches": sketches}, before)
        except Exception as e:
            logger.error(f"cut_loft error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ rib
    def add_rib(self, thickness: float, sketch: str = None, both_sides: bool = True,
                flip_material: bool = False, unit: str = None) -> Dict:
        """Rib from an open sketch (usually one line between two walls); thickness centred on the
        line (both_sides) or to one side. flip_material if the rib grows away from the part."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            self._adv_close_sketch(doc)
            names = self._adv_sketch_names(doc)
            sk = sketch or (names[-1] if names else None)
            if sk not in names:
                return self._result(False, f"Sketch '{sk}' not found. Sketches: {names}", SwErrors.swInvalidInput)
            before_feats = {f for f in self._feature_names(doc)}
            before = self._adv_measure(doc).get("volume_mm3")
            doc.ClearSelection2(True)
            self._adv_select_sketch(doc, sk, False, 0)
            doc.FeatureManager.InsertRib(bool(both_sides), False, self._units.to_meters(thickness, unit), 0,
                                         bool(flip_material), False, False, 0.0, False, False)
            doc.ClearSelection2(True)
            new = [f for f in self._feature_names(doc) if f not in before_feats]
            feat = self._adv_feature(doc, new[-1]) if new else None
            if feat is None:
                return self._result(False, "No rib: the sketch must meet material; try flip_material",
                                    SwErrors.swFeatureError)
            return self._adv_done(doc, feat, f"rib {thickness} thick from {sk}", {"sketch": sk}, before)
        except Exception as e:
            logger.error(f"add_rib error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ draft
    def add_draft(self, angle: float, neutral: List[float], faces: List[List[float]],
                  outward: bool = False, unit: str = None) -> Dict:
        """Neutral-plane draft. neutral: [x, y, z] on the neutral face (or a plane name);
        faces: [[x, y, z], ...] points on the faces to draft."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            picked = []                      # (object, mark): neutral = 1, faces to draft = 2
            if isinstance(neutral, str):
                doc.ClearSelection2(True)
                if not self._select_by_name(doc, self._plane_name(neutral), ["PLANE"], False, 0):
                    return self._result(False, f"Plane '{neutral}' not found", SwErrors.swSelectionError)
                picked.append((doc.SelectionManager.GetSelectedObject6(1, -1), 1))
            else:
                if not self.select_face(*neutral, append=False, unit=unit).get("success"):
                    return self._result(False, f"No neutral face at {neutral}", SwErrors.swSelectionError)
                picked.append((doc.SelectionManager.GetSelectedObject6(1, -1), 1))
            for p in faces or []:
                if not self.select_face(*p, append=False, unit=unit).get("success"):
                    doc.ClearSelection2(True)
                    return self._result(False, f"No face at {p}", SwErrors.swSelectionError)
                picked.append((doc.SelectionManager.GetSelectedObject6(1, -1), 2))
            doc.ClearSelection2(True)
            for k, (obj, mark) in enumerate(picked):
                if isinstance(neutral, str) and k == 0:     # a plane is a feature: Select2(append, mark)
                    ok = obj.Select2(False, mark)
                else:
                    data = _v(doc.SelectionManager, "CreateSelectData")
                    data.Mark = mark
                    ok = obj.Select4(k > 0, data)
                if not ok:
                    doc.ClearSelection2(True)
                    return self._result(False, "Could not select the draft faces", SwErrors.swSelectionError)
            before = self._adv_measure(doc).get("volume_mm3")
            feat = doc.FeatureManager.InsertMultiFaceDraft(math.radians(angle), bool(outward), False, 0, False, False)
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Draft failed: check the neutral face and the faces", SwErrors.swFeatureError)
            return self._adv_done(doc, feat, f"{angle} deg draft on {len(faces)} face(s)", None, before)
        except Exception as e:
            logger.error(f"add_draft error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ sketch tools
    def _sketch_doc(self):
        doc, err = self.get_active_doc()
        if err:
            return None, err
        if doc.SketchManager.ActiveSketch is None:
            return None, self._result(False, "No active sketch: call create_sketch first", SwErrors.swSketchError)
        return doc, None

    def draw_slot(self, x1: float, y1: float, x2: float, y2: float, width: float, unit: str = None) -> Dict:
        """Straight slot between two arc centres, in the active sketch."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            m = lambda v: self._units.to_meters(v, unit)
            obj = doc.SketchManager.CreateSketchSlot(0, 0, m(width), m(x1), m(y1), 0.0, m(x2), m(y2), 0.0,
                                                     0.0, 0.0, 0.0, 1, False)
            if obj is None:
                return self._result(False, "Slot not drawn", SwErrors.swSketchError)
            return self._result(True, f"Slot {width} wide", SwErrors.swSuccess)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    def sketch_fillet(self, x: float, y: float, radius: float, unit: str = None) -> Dict:
        """Round the sketch corner at (x, y) of the active sketch."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            m = lambda v: self._units.to_meters(v, unit)
            doc.ClearSelection2(True)
            if not doc.Extension.SelectByID2("", "SKETCHPOINT", m(x), m(y), 0.0, False, 0, _nothing(), 0):
                return self._result(False, f"No sketch corner at ({x}, {y})", SwErrors.swSelectionError)
            seg = doc.SketchManager.CreateFillet(m(radius), 1)
            doc.ClearSelection2(True)
            if seg is None:
                return self._result(False, "Fillet not made (radius too big?)", SwErrors.swSketchError)
            return self._result(True, f"Sketch fillet R{radius}", SwErrors.swSuccess)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    def offset_sketch(self, x: float, y: float, distance: float, chain: bool = True, unit: str = None) -> Dict:
        """Offset the sketch segment at (x, y) (and its connected chain) by distance; negative = other side."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            m = lambda v: self._units.to_meters(v, unit)
            doc.ClearSelection2(True)
            if not doc.Extension.SelectByID2("", "SKETCHSEGMENT", m(x), m(y), 0.0, False, 0, _nothing(), 0):
                return self._result(False, f"No sketch segment at ({x}, {y})", SwErrors.swSelectionError)
            ok = doc.SketchManager.SketchOffset2(m(distance), False, bool(chain), 0, False, False)
            doc.ClearSelection2(True)
            if not ok:
                return self._result(False, "Offset failed; try the other sign", SwErrors.swSketchError)
            return self._result(True, f"Offset {distance}", SwErrors.swSuccess)
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    def add_sketch_text(self, text: str, x: float, y: float, height: float, font: str = None,
                        unit: str = None) -> Dict:
        """Text in the active sketch, lower-left at (x, y). Then extrude_sketch (emboss) or cut_extrude (engrave)."""
        try:
            doc, err = self._sketch_doc()
            if err:
                return err
            m = lambda v: self._units.to_meters(v, unit)
            st = doc.InsertSketchText(m(x), m(y), 0.0, str(text), 1, 0, 0, 100, 100)
            if st is None:
                return self._result(False, "Text not inserted", SwErrors.swSketchError)
            height_set = False
            try:
                tf = _v(st, "GetTextFormat")
                tf.CharHeight = m(height)
                if font:
                    tf.TypeFaceName = font
                height_set = bool(st.SetTextFormat(False, tf))
            except Exception as e:
                logger.debug(f"text format: {e}")
            return self._result(True, f"Text '{text}'" + ("" if height_set else " (height not set: default size)"),
                                SwErrors.swSuccess, {"height_set": height_set})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swSketchError)

    # ------------------------------------------------------------------ bodies
    def _bodies(self, doc):
        return list(doc.GetBodies2(0, True) or [])

    def list_bodies(self) -> Dict:
        try:
            doc, err = self._adv_part()
            if err:
                return err
            rows = []
            for b in self._bodies(doc):
                box = b.GetBodyBox()
                row = {"name": b.Name, "size_mm": [round((box[i + 3] - box[i]) * 1000, 4) for i in range(3)]}
                try:
                    row["volume_mm3"] = round(b.GetMassProperties(1.0)[3] * 1e9, 3)
                except Exception:
                    pass
                rows.append(row)
            return self._result(True, f"{len(rows)} solid bod{'y' if len(rows) == 1 else 'ies'}", SwErrors.swSuccess,
                                {"bodies": rows})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def combine_bodies(self, operation: str = "add", main_body: str = None) -> Dict:
        """Combine the part's solid bodies: add (union), subtract (others from main_body) or common."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            op = (operation or "").lower()
            if op not in _COMBINE:
                return self._result(False, "operation: add | subtract | common", SwErrors.swInvalidInput)
            doc.ForceRebuild3(True)
            bodies = self._bodies(doc)
            if len(bodies) < 2:
                return self._result(False, f"Needs 2+ solid bodies (found {len(bodies)})", SwErrors.swInvalidInput)
            before = self._adv_measure(doc).get("volume_mm3")
            doc.ClearSelection2(True)
            arr = lambda items: win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, items)
            if op == "subtract":
                main = next((b for b in bodies if b.Name == main_body), bodies[0]) if main_body else bodies[0]
                feat = doc.FeatureManager.InsertCombineFeature(_COMBINE[op], main, arr([b for b in bodies if b is not main]))
            else:
                feat = doc.FeatureManager.InsertCombineFeature(_COMBINE[op], _nothing(), arr(bodies))
            if feat is None:
                return self._result(False, f"Combine {op} failed (common/subtract need overlapping bodies)",
                                    SwErrors.swFeatureError)
            return self._adv_done(doc, feat, f"combine {op}", {"bodies_after": len(self._bodies(doc))}, before)
        except Exception as e:
            logger.error(f"combine error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def split_body(self, plane: str = "Right") -> Dict:
        """Split the part's body along a plane (Front/Top/Right or a plane name) into bodies kept in the part."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            doc.ClearSelection2(True)
            if not self._select_by_name(doc, self._plane_name(plane), ["PLANE"], False, 0):
                return self._result(False, f"Plane '{plane}' not found", SwErrors.swInvalidInput)
            fm = doc.FeatureManager
            pieces = list(_v(fm, "PreSplitBody") or [])
            if len(pieces) < 2:
                doc.ClearSelection2(True)
                return self._result(False, f"{plane} does not cut through the part", SwErrors.swFeatureError)
            n = len(pieces)
            feat = fm.PostSplitBody(
                win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH,
                                        [getattr(p, "_oleobj_", p) for p in pieces]), False,
                win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [None] * n),
                win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [""] * n))
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, f"Could not split along {plane}", SwErrors.swFeatureError)
            return self._adv_done(doc, feat, f"split along {plane}",
                                  {"bodies": [b.Name for b in self._bodies(doc)]})
        except Exception as e:
            logger.error(f"split error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ assembly edits
    def suppress_component(self, name: str, suppress: bool = True) -> Dict:
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            comp = self._find_component(doc, name)
            if comp is None:
                return self._result(False, f"No component '{name}'", SwErrors.swInvalidInput)
            comp.SetSuppression2(0 if suppress else 3)   # suppressed / resolved
            doc.ForceRebuild3(True)
            state = _v(comp, "GetSuppression2")
            ok = (state == 0) == bool(suppress)
            return self._result(ok, f"{name} {'suppressed' if suppress else 'resolved'}" if ok else
                                f"Could not change {name}", SwErrors.swSuccess if ok else SwErrors.swFeatureError,
                                {"component": name, "suppression_state": state})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def replace_component(self, name: str, path: str, reattach_mates: bool = True) -> Dict:
        """Put the saved part/assembly at path in place of component name, keeping mates where possible."""
        import os
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if not os.path.isfile(path):
                return self._result(False, f"No such file: {path}", SwErrors.swInvalidInput)
            comp = self._find_component(doc, name)
            if comp is None:
                return self._result(False, f"No component '{name}'", SwErrors.swInvalidInput)
            doc.ClearSelection2(True)
            comp.Select4(False, _nothing(), False)
            ok = doc.ReplaceComponents2(os.path.abspath(path), "", False, 0, bool(reattach_mates))
            doc.ClearSelection2(True)
            doc.ForceRebuild3(False)
            target = os.path.normcase(os.path.abspath(path))
            hits = [c.Name2 for c in (doc.GetComponents(True) or []) if os.path.normcase(_v(c, "GetPathName")) == target]
            if not ok or not hits:
                return self._result(False, f"Could not replace {name}", SwErrors.swFeatureError)
            return self._result(True, f"Replaced {name} with {os.path.basename(path)}", SwErrors.swSuccess,
                                {"components": hits})
        except Exception as e:
            logger.error(f"replace error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
