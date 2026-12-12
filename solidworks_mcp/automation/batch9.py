"""
Batch 9 tools (SolidWorks 2026): drawing housekeeping
-----------------------------------------------------
crop_view, list_layers, create_layer, set_layer, set_view_exploded.

Signatures were checked against the SolidWorks 2026 interop assemblies.

Credits (MIT, re-implemented): zachdean/Solidworks-MCP (c) 2026 Samsaam Ali Baig (crop views, layers);
andrewbartels1/SolidworksMCP-python (c) 2025 ESPO Corporation (exploded drawing views).
"""

import logging
import traceback
from typing import Dict, List


from ..constants import SwErrors
from ..com_helpers import nothing as _nothing, com_val as _v

logger = logging.getLogger(__name__)


def _rgb_int(c):
    r, g, b = (max(0, min(255, int(x))) for x in c)
    return r + g * 256 + b * 65536            # COLORREF


def _rgb_list(n):
    n = int(n)
    return [n & 255, (n >> 8) & 255, (n >> 16) & 255]


class Batch9Operations:
    """Mixin. Uses _active_drawing, _view, _views, _d2_view, _d2_pt, _to_view_sketch from the other mixins."""

    def crop_view(self, corner1: List[float], corner2: List[float], view: str = None, unit: str = None) -> Dict:
        """Crop a drawing view to the rectangle between two MODEL points (projected into the view)."""
        try:
            drw, v, err = self._d2_view(view)
            if err:
                return err
            f = self._to_view_sketch(v)
            x1, y1 = f(self._d2_pt(*corner1, unit))
            x2, y2 = f(self._d2_pt(*corner2, unit))
            if abs(x1 - x2) < 1e-6 or abs(y1 - y2) < 1e-6:
                return self._result(False, "The corners make an empty rectangle in this view", SwErrors.swInvalidInput)
            drw.ActivateView(v.Name)
            drw.ClearSelection2(True)
            segs = list(drw.SketchManager.CreateCornerRectangle(x1, y1, 0, x2, y2, 0) or [])
            if not segs:
                return self._result(False, "Could not sketch the crop rectangle", SwErrors.swSketchError)
            drw.ClearSelection2(True)
            for k, sg in enumerate(segs):
                sg.Select4(k > 0, _nothing())
            _v(v, "Crop")
            drw.ClearSelection2(True)
            ok = bool(_v(v, "IsCropped"))
            if not ok:
                return self._result(False, "Crop failed", SwErrors.swFeatureError)
            o = list(v.GetOutline)
            return self._result(True, f"Cropped {v.Name}", SwErrors.swSuccess,
                                {"view": v.Name, "outline_mm": [round(c * 1000, 2) for c in o]})
        except Exception as e:
            logger.error(f"crop view error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ layers
    def _b9_layers(self, drw):
        lm = drw.GetLayerManager
        out = []
        for n in list(_v(lm, "GetLayerList") or []):
            ly = lm.GetLayer(n)
            if ly is not None:
                out.append({"name": n, "color": _rgb_list(ly.Color), "visible": bool(ly.Visible)})
        return lm, out

    def list_layers(self) -> Dict:
        """Layers of the active drawing: name, colour [r, g, b], visible; and the current layer."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            lm, out = self._b9_layers(drw)
            cur = _v(lm, "GetCurrentLayer")
            return self._result(True, f"{len(out)} layer(s), current: {cur or '(none)'}", SwErrors.swSuccess,
                                {"layers": out, "current": cur})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def create_layer(self, name: str, color: List[float] = None, visible: bool = True,
                     printable: bool = True, make_current: bool = False) -> Dict:
        """Create a drawing layer (colour [r, g, b], 0-255). make_current: new annotations go on it."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            lm, out = self._b9_layers(drw)
            if any(l["name"].lower() == name.lower() for l in out):
                return self._result(False, f"Layer '{name}' exists", SwErrors.swInvalidInput)
            ok = drw.CreateLayer2(name, "", _rgb_int(color or [0, 0, 0]), 0, 0, bool(visible), bool(printable))
            if not ok:
                return self._result(False, f"Could not create layer '{name}'", SwErrors.swFeatureError)
            if make_current:
                drw.SetCurrentLayer(name)
            elif _v(lm, "GetCurrentLayer") == name:
                drw.SetCurrentLayer("")           # CreateLayer2 makes the new layer current
            return self._result(True, f"Created layer {name}", SwErrors.swSuccess,
                                {"layers": self._b9_layers(drw)[1], "current": _v(lm, "GetCurrentLayer")})
        except Exception as e:
            logger.error(f"create layer error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def set_layer(self, layer: str, kind: str = "dimensions", view: str = None, visible: bool = None,
                  color: List[float] = None) -> Dict:
        """Put annotations on a layer: kind dimensions | notes | all, in one view or every view. Optionally
        also show/hide the layer or change its colour. kind none changes only the layer itself."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            lm = drw.GetLayerManager
            ly = lm.GetLayer(layer)
            if ly is None:
                return self._result(False, f"No layer '{layer}' (create_layer)", SwErrors.swInvalidInput)
            kind = (kind or "none").lower()
            types = {"dimensions": {4}, "notes": {6}, "all": None, "none": set()}   # swAnnotationType_e
            if kind not in types:
                return self._result(False, "kind: dimensions | notes | all | none", SwErrors.swInvalidInput)
            want = types[kind]
            if view:
                v = self._view(drw, view)
                if v is None:
                    return self._result(False, f"No view '{view}'", SwErrors.swInvalidInput)
                views = [v]
            else:
                views = self._views(drw)
            moved = 0
            if want != set():
                for v in views:
                    for ann in list(_v(v, "GetAnnotations") or []):
                        if want is None or ann.GetType in want:
                            ann.Layer = layer
                            moved += 1
            if visible is not None:
                ly.Visible = bool(visible)
            if color is not None:
                ly.Color = _rgb_int(color)
            drw.GraphicsRedraw2()
            return self._result(True, f"{moved} annotation(s) on {layer}", SwErrors.swSuccess,
                                {"moved": moved, "layer": {"name": layer, "color": _rgb_list(ly.Color),
                                                           "visible": bool(ly.Visible)}})
        except Exception as e:
            logger.error(f"set layer error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ assemblies in drawings
    def set_view_exploded(self, exploded: bool = True, view: str = None) -> Dict:
        """Show an assembly drawing view exploded or collapsed (the assembly needs an exploded view,
        see explode_assembly)."""
        try:
            drw, v, err = self._d2_view(view)
            if err:
                return err
            v.ShowExploded(bool(exploded))
            drw.ForceRebuild3(False)
            now = bool(_v(v, "IsExploded"))
            ok = now == bool(exploded)
            return self._result(ok, f"{v.Name} {'exploded' if now else 'collapsed'}" if ok else
                                f"{v.Name} could not be {'exploded' if exploded else 'collapsed'} "
                                "(does the assembly have an exploded view?)",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError,
                                {"view": v.Name, "exploded": now})
        except Exception as e:
            logger.error(f"view exploded error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)
