"""
Batch 8 tools (SolidWorks 2026)
-------------------------------
Features: full_round_fillet.
Assemblies: linear_pattern_components (old name pattern_components), circular_pattern_components, mirror_components,
explode_assembly, set_assembly_exploded (old name show_exploded).

Signatures and enum values were checked against the SolidWorks 2026 interop assemblies.
Component patterns and mirrors pre-select their references with the marks the API help gives
(local patterns: components 1, direction/axis 2), then
FeatureManager.CreateDefinition / CreateFeature. Mirror components set the plane and
components on the definition (as in the API help's Mirror Components II example), with no selection.

Credits (MIT, re-implemented): andrewbartels1/SolidworksMCP-python (c) 2025 ESPO Corporation
(component patterns, mirror components, exploded views, full-round fillets were on its list).
"""

import logging
import traceback
from typing import Dict, List

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

_FM_FILLET, _FM_LOCAL_LP, _FM_LOCAL_CP, _FM_MIRROR_COMP = 1, 108, 109, 116
_FULL_ROUND, _FR_SET1, _FR_CENTER, _FR_SET2 = 3, 3, 4, 5
# global axis -> the two default planes it is the intersection of
_AXIS_PLANES = {"x": ("Top", "Front"), "y": ("Front", "Right"), "z": ("Top", "Right")}


def _v(obj, name, *args):
    val = getattr(obj, name)
    return val(*args) if callable(val) and not hasattr(val, "_oleobj_") else val


def _disp_array(objs):
    return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, list(objs))


class Batch8Operations:
    """Mixin. Uses _adv_part, _adv_done, _adv_measure, _nearest_entity, _find_component, _plane_name,
    _feature_names, create_axis from the other mixins."""

    # ------------------------------------------------------------------ fillet
    def full_round_fillet(self, side1: List[float], center: List[float], side2: List[float],
                          unit: str = None) -> Dict:
        """Full-round fillet: replaces the centre face with a round tangent to the two side faces
        (e.g. round off the end of a rib or tab). Each face is picked by a MODEL point on it."""
        try:
            doc, err = self._adv_part()
            if err:
                return err
            m = lambda v: self._units.to_meters(v, unit)
            faces = []
            for nm, p in (("side1", side1), ("center", center), ("side2", side2)):
                f, d = self._nearest_entity(doc.GetBodies2(0, True), "face", m(p[0]), m(p[1]), m(p[2]))
                if f is None or d > 0.001:
                    return self._result(False, f"No face within 1 mm of {nm} {p}", SwErrors.swSelectionError)
                faces.append(f)
            fm = doc.FeatureManager
            fd = fm.CreateDefinition(_FM_FILLET)
            fd.Initialize(_FULL_ROUND)
            fd.SetFaces(_FR_SET1, _disp_array([faces[0]]))
            fd.SetFaces(_FR_CENTER, _disp_array([faces[1]]))
            fd.SetFaces(_FR_SET2, _disp_array([faces[2]]))
            before = self._adv_measure(doc).get("volume_mm3")
            feat = fm.CreateFeature(fd)
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Full-round fillet failed (side faces must be on either side of "
                                    "the centre face)", SwErrors.swFeatureError)
            return self._adv_done(doc, feat, "full-round fillet", None, before)
        except Exception as e:
            logger.error(f"full round fillet error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ assemblies
    def _b8_asm(self):
        doc, err = self.get_active_doc()
        if err:
            return None, err
        if doc.GetType != 2:
            return None, self._result(False, "Active document is not an assembly", SwErrors.swInvalidInput)
        return doc, None

    def _b8_comps(self, doc, names):
        if isinstance(names, str):
            names = [n.strip() for n in names.split(",") if n.strip()]
        comps = []
        for n in names:
            c = self._find_component(doc, n)
            if c is None:
                return None, n
            comps.append(c)
        return comps, None

    def _b8_select_feat(self, doc, feat, mark):
        return bool(feat.Select2(True, mark))

    def _b8_axis(self, doc, axis):
        """An axis feature: an existing one by name, or x / y / z (made from two default planes once,
        then reused)."""
        key = (axis or "").strip().lower()
        if key in _AXIS_PLANES:
            p1, p2 = (self._plane_name(p) for p in _AXIS_PLANES[key])
            tag = f"Axis {key.upper()}"
            f = doc.FeatureByName(tag)
            if f is None:
                r = self.create_axis(*_AXIS_PLANES[key])
                if not r.get("success"):
                    return None
                f = doc.FeatureByName(r["data"]["axis"])
                f.Name = tag
            return f
        return doc.FeatureByName(axis)

    def _b8_select_comps(self, doc, comps, mark, append):
        sd = doc.SelectionManager.CreateSelectData
        sd.Mark = mark
        for k, c in enumerate(comps):
            if not c.Select4(append or k > 0, sd, False):
                return False
        return True

    def _b8_new_comps(self, doc, before):
        return [c.Name2 for c in (doc.GetComponents(True) or []) if c.Name2 not in before]

    def linear_pattern_components(self, components, count: int, spacing: float, direction: str = "x",
                                  reverse: bool = False, count2: int = 1, spacing2: float = 0,
                                  direction2: str = "y", reverse2: bool = False, unit: str = None) -> Dict:
        """Linear pattern of components (instances, no new files). direction / direction2: x, y, z
        (an assembly axis is made from the default planes) or the name of an axis feature."""
        try:
            doc, err = self._b8_asm()
            if err:
                return err
            comps, bad = self._b8_comps(doc, components)
            if bad:
                return self._result(False, f"No component '{bad}'", SwErrors.swInvalidInput)
            ax = self._b8_axis(doc, direction)
            if ax is None:
                return self._result(False, f"No axis '{direction}'", SwErrors.swInvalidInput)
            # Resolve the second axis before selecting anything: making it (create_axis) clears the
            # selection, which used to drop the components and the first direction.
            ax2 = self._b8_axis(doc, direction2) if count2 > 1 else None
            if count2 > 1 and ax2 is None:
                return self._result(False, f"No axis '{direction2}'", SwErrors.swInvalidInput)
            doc.ClearSelection2(True)
            if not self._b8_select_comps(doc, comps, 1, False) or not self._b8_select_feat(doc, ax, 2):
                doc.ClearSelection2(True)
                return self._result(False, "Could not select the components and direction", SwErrors.swSelectionError)
            if count2 > 1:
                if not self._b8_select_feat(doc, ax2, 4):
                    doc.ClearSelection2(True)
                    return self._result(False, f"No axis '{direction2}'", SwErrors.swInvalidInput)
            fm = doc.FeatureManager
            fd = fm.CreateDefinition(_FM_LOCAL_LP)
            fd.D1TotalInstances = int(count)
            fd.D1Spacing = self._units.to_meters(spacing, unit)
            fd.D1ReverseDirection = bool(reverse)
            if count2 > 1:
                fd.D2TotalInstances = int(count2)
                fd.D2Spacing = self._units.to_meters(spacing2, unit)
                fd.D2ReverseDirection = bool(reverse2)
            else:
                fd.D2TotalInstances = 1
            before = {c.Name2 for c in (doc.GetComponents(True) or [])}
            feat = fm.CreateFeature(fd)
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Component pattern failed", SwErrors.swFeatureError)
            new = self._b8_new_comps(doc, before)
            return self._result(True, f"{feat.Name}: {count}" + (f" x {count2}" if count2 > 1 else "")
                                + f" of {len(comps)} component(s), {len(new)} new instances",
                                SwErrors.swSuccess, {"feature": feat.Name, "new_components": new})
        except Exception as e:
            logger.error(f"component pattern error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    pattern_components = linear_pattern_components   # old tool name, still accepted (tool_aliases.py); tests/live call it

    def circular_pattern_components(self, components, count: int, axis: str = "z",
                                    total_angle: float = 360, reverse: bool = False) -> Dict:
        """Circular pattern of components around an axis (x, y, z through the assembly origin, or an axis
        feature name). count includes the seed; instances are spread evenly over total_angle degrees."""
        try:
            doc, err = self._b8_asm()
            if err:
                return err
            comps, bad = self._b8_comps(doc, components)
            if bad:
                return self._result(False, f"No component '{bad}'", SwErrors.swInvalidInput)
            ax = self._b8_axis(doc, axis)
            if ax is None:
                return self._result(False, f"No axis '{axis}'", SwErrors.swInvalidInput)
            import math
            fm = doc.FeatureManager
            doc.ClearSelection2(True)
            if not self._b8_select_comps(doc, comps, 1, False) or not self._b8_select_feat(doc, ax, 2):
                doc.ClearSelection2(True)
                return self._result(False, "Could not select the components and axis", SwErrors.swSelectionError)
            fd = fm.CreateDefinition(_FM_LOCAL_CP)
            fd.TotalInstances = int(count)
            fd.EqualSpacing = True
            fd.Spacing = math.radians(total_angle)
            fd.ReverseDirection = bool(reverse)
            before = {c.Name2 for c in (doc.GetComponents(True) or [])}
            feat = fm.CreateFeature(fd)
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Circular component pattern failed", SwErrors.swFeatureError)
            new = self._b8_new_comps(doc, before)
            return self._result(True, f"{feat.Name}: {count} over {total_angle} deg, {len(new)} new instances",
                                SwErrors.swSuccess, {"feature": feat.Name, "new_components": new})
        except Exception as e:
            logger.error(f"circular component pattern error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def mirror_components(self, components, plane: str = "Right") -> Dict:
        """Mirror components across a plane as copies of the same parts (no new files): right for
        symmetric parts; a non-symmetric part comes out as a mirrored-position copy, not an opposite hand."""
        try:
            doc, err = self._b8_asm()
            if err:
                return err
            comps, bad = self._b8_comps(doc, components)
            if bad:
                return self._result(False, f"No component '{bad}'", SwErrors.swInvalidInput)
            pl = doc.FeatureByName(self._plane_name(plane))
            if pl is None:
                return self._result(False, f"No plane '{plane}'", SwErrors.swInvalidInput)
            doc.ClearSelection2(True)
            fm = doc.FeatureManager
            fd = fm.CreateDefinition(_FM_MIRROR_COMP)
            fd.MirrorPlane = pl
            fd.MirrorType = 2                                   # swMirrorType_ComponentOrigin
            fd.ComponentsToInstanceAlignToComponentOrigin = _disp_array(comps)
            fd.ComponentOrientationsAlignToComponentOrigin = win32com.client.VARIANT(
                pythoncom.VT_ARRAY | pythoncom.VT_I4, [0] * len(comps))   # mirrored X, mirrored Y
            before = {c.Name2 for c in (doc.GetComponents(True) or [])}
            feat = fm.CreateFeature(fd)
            doc.ClearSelection2(True)
            if feat is None:
                return self._result(False, "Mirror components failed", SwErrors.swFeatureError)
            new = self._b8_new_comps(doc, before)
            return self._result(True, f"{feat.Name}: {len(new)} mirrored instance(s)", SwErrors.swSuccess,
                                {"feature": feat.Name, "new_components": new})
        except Exception as e:
            logger.error(f"mirror components error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def explode_assembly(self, steps: List[Dict], unit: str = None) -> Dict:
        """Exploded view of the active configuration. steps: [{"components": [...], "distance": d,
        "direction": "x"|"y"|"z"|"-x"|...}], applied in order. Use set_assembly_exploded to collapse/explode."""
        try:
            doc, err = self._b8_asm()
            if err:
                return err
            cfg = doc.GetActiveConfiguration
            n0 = int(_v(doc, "GetExplodedViewCount"))
            if n0 == 0 and not _v(doc, "CreateExplodedView"):
                return self._result(False, "Could not create an exploded view", SwErrors.swFeatureError)
            names = list(_v(doc, "GetExplodedViewNames") or [])
            if not names:
                return self._result(False, "Could not create an exploded view", SwErrors.swFeatureError)
            doc.ShowExploded2(True, names[-1])           # steps are added to the active exploded view
            o = cfg._oleobj_
            dispid = o.GetIDsOfNames("AddExplodeStep2")
            made = []
            for i, st in enumerate(steps):
                comps, bad = self._b8_comps(doc, st.get("components") or [])
                if bad or not comps:
                    return self._result(False, f"Step {i + 1}: no component '{bad}'", SwErrors.swInvalidInput,
                                        {"steps_made": made})
                d = (st.get("direction") or "z").strip().lower()
                rev = d.startswith("-")
                idx = {"x": 0, "y": 1, "z": 2}.get(d.lstrip("+-"))
                if idx is None:
                    return self._result(False, f"Step {i + 1}: direction x, y, z, -x, -y or -z",
                                        SwErrors.swInvalidInput, {"steps_made": made})
                doc.ClearSelection2(True)
                if not self._b8_select_comps(doc, comps, 1, False):      # components to move: mark 1
                    return self._result(False, f"Step {i + 1}: could not select the components",
                                        SwErrors.swSelectionError, {"steps_made": made})
                dist = self._units.to_meters(float(st.get("distance", 0)), unit)
                res = o.InvokeTypes(dispid, 0, pythoncom.DISPATCH_METHOD, (pythoncom.VT_DISPATCH, 0),
                                    ((pythoncom.VT_R8, 1), (pythoncom.VT_I4, 1), (pythoncom.VT_BOOL, 1),
                                     (pythoncom.VT_R8, 1), (pythoncom.VT_I4, 1), (pythoncom.VT_BOOL, 1),
                                     (pythoncom.VT_BOOL, 1), (pythoncom.VT_BOOL, 1),
                                     (pythoncom.VT_I4 | pythoncom.VT_BYREF, 3)),
                                    dist, idx, rev, 0.0, 0, False, False, False, 0)
                step, code = (res if isinstance(res, tuple) else (res, 0))
                doc.ClearSelection2(True)
                _v(doc, "EditRebuild3")
                if step is None or code:
                    return self._result(False, f"Step {i + 1} failed (error {code})", SwErrors.swFeatureError,
                                        {"steps_made": made})
                made.append({"components": [c.Name2 for c in comps], "distance": st.get("distance"),
                             "direction": d})
            names = list(_v(doc, "GetExplodedViewNames") or names)
            view = names[-1] if names else None
            if view:
                doc.ShowExploded2(True, view)
            return self._result(True, f"{view}: {len(made)} step(s) "
                                f"({int(_v(cfg, 'GetNumberOfExplodeSteps'))} in total)", SwErrors.swSuccess,
                                {"exploded_view": view, "steps": made})
        except Exception as e:
            logger.error(f"explode error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def set_assembly_exploded(self, exploded: bool = True, view: str = None) -> Dict:
        """Explode or collapse the active assembly (an exploded view by name, default the first)."""
        try:
            doc, err = self._b8_asm()
            if err:
                return err
            names = list(_v(doc, "GetExplodedViewNames") or [])
            if not names:
                return self._result(False, "No exploded view (make one with explode_assembly)",
                                    SwErrors.swInvalidInput)
            name = view or names[0]
            if name not in names:
                return self._result(False, f"No exploded view '{name}' ({', '.join(names)})",
                                    SwErrors.swInvalidInput)
            ok = bool(doc.ShowExploded2(bool(exploded), name))
            return self._result(ok, f"{name} {'exploded' if exploded else 'collapsed'}" if ok else
                                "Could not change the exploded state",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError, {"exploded_view": name})
        except Exception as e:
            logger.error(f"show exploded error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    show_exploded = set_assembly_exploded   # old tool name, still accepted (tool_aliases.py); tests/live call it
