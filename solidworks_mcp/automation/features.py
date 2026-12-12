"""
SolidWorks Feature Operations
-----------------------------
Create 3D features: extrude, cut, fillet, chamfer, etc.

Version: 4.0.0 (Fixed for SolidWorks 2025 - v33)
Author: Samsaam Ali Baig

Fixes v4.0.0:
- FeatureExtrusion2 now uses correct 23 parameters for SW 2025
- Proper sketch close + select before extrude (fixes multi-profile sketches)
- Property vs method fixes (FirstFeature, GetNextFeature, GetTypeName2)
- Added _find_last_sketch helper for reliable sketch selection
- Added _get_sketch_info helper for better error diagnostics
- Better error messages with sketch profile count
"""

import math
import logging
import traceback
from typing import Optional, Dict

import win32com.client
import pythoncom

from ..constants import SwErrors, SwEndConditions

logger = logging.getLogger(__name__)


def _nothing_disp():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


# end_condition names accepted by extrude_sketch / cut_extrude -> swEndConditions_e
END_CONDITIONS = {
    "blind": SwEndConditions.swEndCondBlind,
    "through_all": SwEndConditions.swEndCondThroughAll,
    "up_to_next": SwEndConditions.swEndCondThroughNext,
    "up_to_vertex": SwEndConditions.swEndCondUpToVertex,
    "up_to_surface": SwEndConditions.swEndCondUpToSurface,
    "offset_from_surface": SwEndConditions.swEndCondOffsetFromSurface,
    "mid_plane": SwEndConditions.swEndCondMidPlane,
}
_NEEDS_REF = {"up_to_vertex": "vertex", "up_to_surface": "surface", "offset_from_surface": "surface"}


def resolve_end_condition(end_condition=None, both_directions=False, through_all=False, up_to=None,
                          offset=None):
    """Check and normalise the end condition of an extrude or cut.
    Returns (name, swEndConditions_e value, reference kind or None, error message or None).
    Without end_condition the old flags decide (through_all, both_directions = mid plane)."""
    if end_condition is None:
        name = "through_all" if through_all else ("mid_plane" if both_directions else "blind")
    else:
        name = str(end_condition).strip().lower().replace("-", "_").replace(" ", "_")
        name = {"midplane": "mid_plane", "throughall": "through_all", "up_to_face": "up_to_surface",
                "upto_surface": "up_to_surface", "offset_from_face": "offset_from_surface"}.get(name, name)
    if name not in END_CONDITIONS:
        return name, None, None, f"end_condition must be one of {', '.join(END_CONDITIONS)}"
    ref = _NEEDS_REF.get(name)
    if ref and up_to is None:
        return name, None, ref, (f"end_condition '{name}' needs up_to: a point [x, y, z] on the "
                                 f"{'vertex' if ref == 'vertex' else 'face'} to end at, or a plane name")
    if ref == "vertex" and isinstance(up_to, str):
        return name, None, ref, "up_to_vertex needs a point [x, y, z] at the vertex, not a name"
    if name == "offset_from_surface" and offset is None:
        return name, None, ref, "offset_from_surface needs offset (distance from the face)"
    return name, int(END_CONDITIONS[name]), ref, None


class FeatureOperations:
    """
    Mixin class for feature operations
    
    Requires parent class to have:
    - get_active_doc(): Document access method
    - _result(): Result factory method
    - _units: UnitConverter instance
    """
    
    # ========================================================================
    # Helper Methods
    # ========================================================================
    
    def _find_last_sketch(self, doc) -> Optional[str]:
        """
        Find the name of the last sketch in the feature tree.
        Uses properties (not method calls) for SW 2025 compatibility.
        
        Returns:
            Sketch name string or None
        """
        last_sketch = None
        try:
            feat = doc.FirstFeature
            while feat is not None:
                try:
                    feat_type = feat.GetTypeName2
                    if feat_type == "ProfileFeature":
                        last_sketch = feat.Name
                except:
                    pass
                try:
                    feat = feat.GetNextFeature
                except:
                    break
        except Exception as e:
            logger.debug(f"_find_last_sketch error: {e}")
        return last_sketch
    
    def _get_sketch_info(self, doc) -> Dict:
        """
        Get diagnostic info about sketches in the document.
        Useful for error messages.
        
        Returns:
            Dict with sketch_count, sketch_names, has_active_sketch
        """
        info = {
            "sketch_count": 0,
            "sketch_names": [],
            "has_active_sketch": False,
            "feature_count": 0
        }
        try:
            # Check if sketch is active
            try:
                active_sketch = doc.SketchManager.ActiveSketch
                info["has_active_sketch"] = active_sketch is not None
            except:
                pass
            
            # Count sketches and features
            feat = doc.FirstFeature
            while feat is not None:
                try:
                    feat_type = feat.GetTypeName2
                    info["feature_count"] += 1
                    if feat_type == "ProfileFeature":
                        info["sketch_count"] += 1
                        info["sketch_names"].append(feat.Name)
                except:
                    pass
                try:
                    feat = feat.GetNextFeature
                except:
                    break
        except Exception as e:
            logger.debug(f"_get_sketch_info error: {e}")
        return info
    
    def _close_and_select_sketch(self, doc) -> tuple:
        """
        Close active sketch if open, find and select the last sketch.
        
        Returns:
            Tuple of (success: bool, sketch_name: str, error_msg: str)
        """
        self._last_sketch_definition = None
        try:
            # Step 1: Close active sketch if one is open
            try:
                active_sketch = doc.SketchManager.ActiveSketch
                if active_sketch is not None:
                    # make the sketch fully defined before it becomes a feature (sketchdefine.py)
                    if getattr(self, "auto_define_sketches", False) and hasattr(self, "_define_active_sketch"):
                        try:
                            rep = self._define_active_sketch(doc, smart=True)
                            self._last_sketch_definition = rep
                            logger.debug(f"auto define: {rep}")
                        except Exception as e:
                            logger.debug(f"auto define failed: {e}")
                    doc.SketchManager.InsertSketch(True)
                    logger.debug("Closed active sketch")
            except:
                # Try closing anyway
                try:
                    doc.InsertSketch2(True)
                except:
                    pass
            
            # Step 2: Clear selection
            doc.ClearSelection2(True)
            
            # Step 3: Find the last sketch
            sketch_name = self._find_last_sketch(doc)
            if not sketch_name:
                return False, "", "No sketch found in feature tree"
            
            # Step 3b: Join line/arc endpoints that overlap but aren't connected
            try:
                self._merge_sketch_endpoints(doc, sketch_name)
            except Exception as e:
                logger.debug(f"Endpoint merge skipped: {e}")
            doc.ClearSelection2(True)

            # Step 4: Select the sketch
            empty_callout = win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)
            selected = doc.Extension.SelectByID2(
                sketch_name, "SKETCH", 0, 0, 0, False, 0, empty_callout, 0
            )
            
            if not selected:
                # Fallback: try pythoncom.Nothing
                selected = doc.Extension.SelectByID2(
                    sketch_name, "SKETCH", 0, 0, 0, False, 0, pythoncom.Nothing, 0
                )
            
            if not selected:
                return False, sketch_name, f"Could not select sketch '{sketch_name}'"
            
            return True, sketch_name, ""
            
        except Exception as e:
            return False, "", f"Error in sketch selection: {e}"
    
    def _select_end_reference(self, doc, ref_kind, up_to, unit, mark=1):
        """Append-select the face / plane / vertex an extrude or cut ends at (selection mark 1 =
        end condition reference, per IFeatureManager.FeatureExtrusion3 remarks). up_to: a model point
        [x, y, z] on the face or at the vertex (in `unit`), or a reference plane name.
        Returns an error message or None."""
        if isinstance(up_to, str):
            for t in ("PLANE", "FACE"):
                if doc.Extension.SelectByID2(up_to, t, 0, 0, 0, True, mark, _nothing_disp(), 0):
                    return None
            return f"No plane or face named '{up_to}'"
        try:
            x, y, z = (self._units.to_meters(float(v), unit) for v in up_to)
        except Exception:
            return "up_to must be [x, y, z] or a plane name"
        bodies = list(doc.GetBodies2(0, True) or [])
        best, best_d = None, float("inf")
        if ref_kind == "vertex":
            for b in bodies:
                for e in list(b.GetEdges() or []):
                    for v in (e.GetStartVertex, e.GetEndVertex):
                        if v is None:
                            continue
                        d = math.dist((x, y, z), tuple(v.GetPoint)[:3])
                        if d < best_d:
                            best, best_d = v, d
        else:
            for b in bodies:
                for f in list(b.GetFaces() or []):
                    try:
                        d = math.dist((x, y, z), tuple(f.GetClosestPointOn(x, y, z))[:3])
                    except Exception:
                        continue
                    if d < best_d:
                        best, best_d = f, d
        if best is None or best_d > 0.001:
            return f"No {'vertex' if ref_kind == 'vertex' else 'face'} within 1 mm of up_to {list(up_to)}"
        sd = doc.SelectionManager.CreateSelectData
        sd.Mark = mark
        if not best.Select4(True, sd):
            return "Could not select the up_to reference"
        return None

    # ========================================================================
    # Extrude
    # ========================================================================
    
    def extrude_sketch(self, depth: float = 10, both_directions: bool = False,
                       unit: str = None, end_condition: str = None, up_to=None,
                       offset: float = None, reverse: bool = False, flip_offset: bool = False) -> Dict:
        """
        Extrude the active sketch (Boss-Extrude)
        FIXED v4.0: Properly closes sketch, selects it, uses 23-param FeatureExtrusion2
        
        Args:
            depth: Extrusion depth
            both_directions: Extrude in both directions (mid-plane)
            unit: Unit for depth, up_to and offset
            end_condition: blind | mid_plane | up_to_next | up_to_surface | offset_from_surface |
                up_to_vertex | through_all (default: blind, or mid_plane with both_directions).
                Ending at a face keeps the feature tied to it when that face moves.
            up_to: for up_to_surface / offset_from_surface / up_to_vertex: a model point [x, y, z]
                on the face or at the vertex, or a reference plane name
            offset: distance from that face (offset_from_surface)
            reverse: extrude the other way; flip_offset: put the offset on the far side of the face
        
        Returns:
            Result dictionary
        """
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            
            # Convert depth to meters
            depth_m = self._units.to_meters(depth, unit)
            unit_str = unit or self._units.default_unit.value
            
            # Step 1: Close sketch and select it
            success, sketch_name, error_msg = self._close_and_select_sketch(doc)
            if not success:
                sketch_info = self._get_sketch_info(doc)
                return self._result(False,
                    f"Extrusion failed: {error_msg}. "
                    f"Sketches found: {sketch_info['sketch_count']} {sketch_info['sketch_names']}. "
                    f"Active sketch: {sketch_info['has_active_sketch']}. "
                    f"Try: create_sketch → draw geometry → extrude_sketch",
                    SwErrors.swFeatureError,
                    {"diagnostics": sketch_info})
            
            # Step 2: Determine end condition
            ec_name, end_cond, ref_kind, ec_err = resolve_end_condition(
                end_condition, both_directions=both_directions, up_to=up_to, offset=offset)
            if ec_err:
                doc.ClearSelection2(True)
                return self._result(False, ec_err, SwErrors.swInvalidInput)
            if ec_name == "offset_from_surface":
                depth_m = self._units.to_meters(offset, unit)
            if ref_kind:
                ref_err = self._select_end_reference(doc, ref_kind, up_to, unit)
                if ref_err:
                    doc.ClearSelection2(True)
                    return self._result(False, f"Extrusion not made: {ref_err}", SwErrors.swSelectionError)
            
            # Step 3: Try extrusion methods
            feat = None
            method_used = ""
            
            # Method 1: FeatureExtrusion2 with 23 params (SW 2025 / v33)
            try:
                feat = doc.FeatureManager.FeatureExtrusion2(
                    True,           # Sd - single direction
                    False,          # Flip
                    bool(reverse),  # Dir - reverse direction
                    end_cond,       # T1 - end condition (swEndConditions_e)
                    0,              # T2 - end condition 2
                    depth_m,        # D1 - depth
                    depth_m,        # D2 - depth 2
                    False,          # Dchk1 - draft on/off
                    False,          # Dchk2 - draft on/off 2
                    False,          # Ddir1 - draft outward
                    False,          # Ddir2 - draft outward 2
                    0.0,            # Dang1 - draft angle (radians)
                    0.0,            # Dang2 - draft angle 2
                    bool(flip_offset),  # OffsetReverse1
                    False,          # OffsetReverse2
                    False,          # TranslateSurface1
                    False,          # TranslateSurface2
                    True,           # Merge - merge result
                    True,           # UseFeatScope
                    True,           # UseAutoSelect
                    0,              # T0 - start condition
                    0.0,            # StartOffset
                    False           # FlipStartOffset
                )
                if feat:
                    method_used = "FeatureExtrusion2_23p"
            except Exception as e:
                logger.debug(f"FeatureExtrusion2 (23p) failed: {e}")
            
            # Method 2: FeatureExtrusion2 with 20 params (older SW versions)
            if feat is None:
                try:
                    feat = doc.FeatureManager.FeatureExtrusion2(
                        True, False, bool(reverse), end_cond, 0,
                        depth_m, depth_m,
                        False, False, False, False,
                        0.0, 0.0,
                        False, False, False,
                        True, True, True, True
                    )
                    if feat:
                        method_used = "FeatureExtrusion2_20p"
                except Exception as e:
                    logger.debug(f"FeatureExtrusion2 (20p) failed: {e}")
            
            # Method 3: FeatureExtrusion3 (some SW versions)
            if feat is None:
                try:
                    feat = doc.FeatureManager.FeatureExtrusion3(   # 23 arguments
                        True, False, bool(reverse), end_cond, 0,
                        depth_m, 0,
                        False, False, False, False,
                        0.0, 0.0,
                        bool(flip_offset), False, False, False,   # OffsetReverse1/2, TranslateSurface1/2
                        True, True, True,
                        0, 0.0, False
                    )
                    if feat:
                        method_used = "FeatureExtrusion3"
                except Exception as e:
                    logger.debug(f"FeatureExtrusion3 failed: {e}")
            
            if feat is None:
                sketch_info = self._get_sketch_info(doc)
                return self._result(False,
                    f"Extrusion failed on sketch '{sketch_name}'. "
                    f"Ensure sketch has a closed profile (circle, rectangle, etc). "
                    f"Sketches in model: {sketch_info['sketch_names']}",
                    SwErrors.swFeatureError,
                    {"sketch_name": sketch_name, "diagnostics": sketch_info})
            
            if ec_name == "blind":
                how = f"{depth}{unit_str} (one direction)"
            elif ec_name == "mid_plane":
                how = f"{depth}{unit_str} (both directions, mid-plane)"
            elif ec_name == "offset_from_surface":
                how = f"to {offset}{unit_str} from the selected face"
            else:
                how = ec_name.replace("_", " ")
            warn, sk_def = self._take_sketch_definition() if hasattr(self, "_take_sketch_definition") else ("", None)
            data = {"depth": depth, "unit": unit_str,
                    "both_directions": ec_name == "mid_plane",
                    "end_condition": ec_name,
                    "sketch_name": sketch_name,
                    "feature": getattr(feat, "Name", None),
                    "api_method": method_used}
            if sk_def is not None:
                data["sketch_definition"] = sk_def
            return self._result(True, f"Extruded {how} [{method_used}].{warn}", SwErrors.swSuccess, data)
            
        except Exception as e:
            logger.error(f"Extrude error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)
    
    # ========================================================================
    # Cut Extrude
    # ========================================================================
    
    def cut_extrude(self, depth: float = 10, through_all: bool = False,
                    both_directions: bool = False, unit: str = None, end_condition: str = None,
                    up_to=None, offset: float = None, reverse: bool = False,
                    flip_offset: bool = False) -> Dict:
        """
        Cut extrude (remove material)
        FIXED v4.0: Proper sketch handling and parameter counts
        
        Args:
            depth: Cut depth (ignored if through_all=True)
            through_all: Cut through entire model
            both_directions: Cut in both directions
            unit: Unit for depth, up_to and offset
            end_condition: blind | through_all | mid_plane | up_to_next | up_to_surface |
                offset_from_surface | up_to_vertex (default from through_all / both_directions).
                through_all with both_directions cuts both ways.
            up_to, offset, reverse, flip_offset: as extrude_sketch
        
        Returns:
            Result dictionary
        """
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            
            # Convert depth to meters
            depth_m = self._units.to_meters(depth, unit)
            unit_str = unit or self._units.default_unit.value
            
            # Step 1: Close sketch and select it
            success, sketch_name, error_msg = self._close_and_select_sketch(doc)
            if not success:
                sketch_info = self._get_sketch_info(doc)
                return self._result(False,
                    f"Cut failed: {error_msg}. "
                    f"Sketches: {sketch_info['sketch_names']}. "
                    f"Ensure sketch is on an existing face.",
                    SwErrors.swFeatureError,
                    {"diagnostics": sketch_info})
            
            # Determine end condition
            # Through all in both directions = two directions, each swEndCondThroughAll (1).
            # (Old code passed 2 here, which is swEndCondUpToNext: it cut only one side, or failed
            # when the sketch plane was on the outside of the body. Found by tests/live.)
            ec_name, end_cond, ref_kind, ec_err = resolve_end_condition(
                end_condition, both_directions=both_directions, through_all=through_all,
                up_to=up_to, offset=offset)
            if ec_err:
                doc.ClearSelection2(True)
                return self._result(False, ec_err, SwErrors.swInvalidInput)
            single_dir = True
            end_cond2 = 0
            cut_depth = depth_m
            if ec_name == "through_all":
                cut_depth = 0
                if both_directions:
                    single_dir = False
                    end_cond2 = int(SwEndConditions.swEndCondThroughAll)
            elif ec_name == "offset_from_surface":
                cut_depth = self._units.to_meters(offset, unit)
            if ref_kind:
                ref_err = self._select_end_reference(doc, ref_kind, up_to, unit)
                if ref_err:
                    doc.ClearSelection2(True)
                    return self._result(False, f"Cut not made: {ref_err}", SwErrors.swSelectionError)
            
            feat = None
            method_used = ""
            
            # Method 1: FeatureCut3 (26 params - most reliable for SW 2025)
            # Verified working parameter signature from SolidWorks API testing
            try:
                feat = doc.FeatureManager.FeatureCut3(
                    single_dir,     # Sd - single direction
                    False,          # Flip
                    bool(reverse),  # Dir - reverse direction
                    end_cond,       # T1 - end condition
                    end_cond2,      # T2 - end condition 2
                    cut_depth,      # D1 - depth
                    0,              # D2 - depth 2
                    False, False,   # Dchk1, Dchk2 - draft on/off
                    False, False,   # Ddir1, Ddir2 - draft direction
                    0.0, 0.0,       # Dang1, Dang2 - draft angle
                    bool(flip_offset), False,   # OffsetReverse1, OffsetReverse2
                    False, False,   # TranslateSurface1, TranslateSurface2
                    False, False, False,  # NormalCut, UseFeatScope, UseAutoSelect
                    False, False, False,  # AssemblyFeatureScope, AutoSelectComponents, PropagateFeatureToParts
                    0,              # T0 - start condition
                    0.0,            # StartOffset
                    False           # FlipStartOffset
                )
                if feat:
                    method_used = "FeatureCut3"
            except Exception as e:
                logger.debug(f"FeatureCut3 (26p) failed: {e}")
            
            # Method 2: FeatureCut4 (SW 2014+ - may need different param count)
            if feat is None:
                try:
                    feat = doc.FeatureManager.FeatureCut4(
                        single_dir,     # Sd
                        False,          # Flip
                        bool(reverse),  # Dir
                        end_cond,       # T1
                        end_cond2,      # T2
                        cut_depth,      # D1
                        0,              # D2
                        False, False,   # Dchk1, Dchk2
                        False, False,   # Ddir1, Ddir2
                        0.0, 0.0,       # Dang1, Dang2
                        bool(flip_offset), False,   # OffsetReverse1, OffsetReverse2
                        False, False,   # TranslateSurface1, TranslateSurface2
                        False, False, False,  # NormalCut, UseFeatScope, UseAutoSelect
                        False, False, False,  # AssemblyFeatureScope, AutoSelectComponents, PropagateFeatureToParts
                        0,              # T0
                        0.0,            # StartOffset
                        False,          # FlipStartOffset
                        False           # OptimizeGeometry (extra param in Cut4)
                    )
                    if feat:
                        method_used = "FeatureCut4"
                except Exception as e:
                    logger.debug(f"FeatureCut4 failed: {e}")
            
            if feat is None:
                return self._result(False,
                    f"Cut failed on sketch '{sketch_name}'. "
                    f"Ensure sketch is drawn on an existing face with a closed profile.",
                    SwErrors.swFeatureError,
                    {"sketch_name": sketch_name})
            
            if ec_name == "blind":
                cut_type = f"{depth}{unit_str}"
            elif ec_name == "mid_plane":
                cut_type = f"{depth}{unit_str} mid-plane"
            elif ec_name == "offset_from_surface":
                cut_type = f"to {offset}{unit_str} from the selected face"
            else:
                cut_type = ec_name.replace("_", " ") + (" (both directions)" if not single_dir else "")
            warn, sk_def = self._take_sketch_definition() if hasattr(self, "_take_sketch_definition") else ("", None)
            data = {"depth": depth, "through_all": ec_name == "through_all",
                    "end_condition": ec_name,
                    "sketch_name": sketch_name,
                    "feature": getattr(feat, "Name", None),
                    "api_method": method_used}
            if sk_def is not None:
                data["sketch_definition"] = sk_def
            return self._result(True, f"Cut extrude: {cut_type} [{method_used}].{warn}", SwErrors.swSuccess, data)
            
        except Exception as e:
            logger.error(f"Cut extrude error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)
    
    # ========================================================================
    # Fillet
    # ========================================================================
    
    def fillet_edges(self, radius: float = 2, unit: str = None) -> Dict:
        """
        Add fillet to selected edges
        
        Args:
            radius: Fillet radius
            unit: Unit for radius
        
        Returns:
            Result dictionary
        
        Note: Select edges first using execute_python or manual selection
        """
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            

            _sm = doc.SelectionManager
            _types = [_sm.GetSelectedObjectType3(i, -1) for i in range(1, _sm.GetSelectedObjectCount2(-1) + 1)]
            if not any(t in (1, 2) for t in _types):  # swSelEDGES / swSelFACES
                return self._result(False,
                    "No edges selected. Use select_edge first.",
                    SwErrors.swFeatureError)
            radius_m = self._units.to_meters(radius, unit)
            
            feat = None
            method_used = ""
            
            # Method 1: FeatureFillet3
            try:
                feat = doc.FeatureManager.FeatureFillet3(
                    195, radius_m, 0, 0, 0, 0, 0  # SW 2026: 7 args
                )
                if feat:
                    method_used = "FeatureFillet3"
            except Exception as e:
                logger.debug(f"FeatureFillet3 failed: {e}")
            
            # Method 2: SimpleFillet
            if feat is None:
                try:
                    feat = doc.FeatureManager.SimpleFillet(radius_m, True, True, True)
                    if feat:
                        method_used = "SimpleFillet"
                except Exception as e:
                    logger.debug(f"SimpleFillet failed: {e}")
            
            if feat is None:
                return self._result(False,
                    "Fillet failed - select edges first (use execute_python to select edges programmatically)",
                    SwErrors.swFeatureError)
            
            unit_str = unit or self._units.default_unit.value
            
            return self._result(True, f"Fillet: r={radius}{unit_str} [{method_used}]",
                              SwErrors.swSuccess,
                              {"radius": radius, "unit": unit_str})
            
        except Exception as e:
            logger.error(f"Fillet error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)
    
    # ========================================================================
    # Chamfer
    # ========================================================================
    
    def chamfer_edges(self, distance: float = 2, angle: float = 45,
                      unit: str = None) -> Dict:
        """
        Add chamfer to selected edges
        """
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            

            _sm = doc.SelectionManager
            _types = [_sm.GetSelectedObjectType3(i, -1) for i in range(1, _sm.GetSelectedObjectCount2(-1) + 1)]
            if not any(t in (1, 2) for t in _types):  # swSelEDGES / swSelFACES
                return self._result(False,
                    "No edges selected. Use select_edge first.",
                    SwErrors.swFeatureError)
            import math
            dist_m = self._units.to_meters(distance, unit)
            angle_rad = math.radians(angle)
            
            feat = None
            
            try:
                feat = doc.FeatureManager.InsertFeatureChamfer(
                    4, 1, dist_m, angle_rad, dist_m, 0, 0, 0  # SW 2026: options, angle-distance type, 8 args
                )
            except Exception as e:
                logger.debug(f"InsertFeatureChamfer failed: {e}")
            
            if feat is None:
                return self._result(False,
                    "Chamfer failed - select edges first",
                    SwErrors.swFeatureError)
            
            unit_str = unit or self._units.default_unit.value
            
            return self._result(True, f"Chamfer: {distance}{unit_str} x {angle}\u00b0",
                              SwErrors.swSuccess,
                              {"distance": distance, "angle": angle, "unit": unit_str})
            
        except Exception as e:
            logger.error(f"Chamfer error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)
    
    # ========================================================================
    # Sketch endpoint merge (SW 2026: separately drawn entities don't share points)
    # ========================================================================

    def _merge_sketch_endpoints(self, doc, sketch_name: str, tol: float = 1e-7) -> int:
        """Add coincident relations between sketch points that overlap. Returns pairs merged."""
        nothing = win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)
        doc.ClearSelection2(True)
        if not doc.Extension.SelectByID2(sketch_name, "SKETCH", 0, 0, 0, False, 0, nothing, 0):
            return 0
        doc.EditSketch()
        merged = 0
        try:
            for _ in range(200):
                sk = doc.SketchManager.ActiveSketch
                if sk is None:
                    break
                pts = sk.GetSketchPoints2
                pts = list(pts) if pts else []
                pair = None
                for i in range(len(pts)):
                    for j in range(i + 1, len(pts)):
                        a, b = pts[i], pts[j]
                        if (abs(a.X - b.X) < tol and abs(a.Y - b.Y) < tol
                                and abs(a.Z - b.Z) < tol):
                            pair = (a, b)
                            break
                    if pair:
                        break
                if not pair:
                    break
                doc.ClearSelection2(True)
                pair[0].Select4(False, nothing)
                pair[1].Select4(True, nothing)
                doc.SketchAddConstraints("sgCOINCIDENT")
                merged += 1
        finally:
            doc.ClearSelection2(True)
            if doc.SketchManager.ActiveSketch is not None:
                doc.SketchManager.InsertSketch(True)
        if merged:
            logger.info(f"Merged {merged} overlapping endpoint pair(s) in {sketch_name}")
        return merged

    # ========================================================================
    # Edge selection (for fillet / chamfer)
    # ========================================================================

    def select_edge(self, x: float, y: float, z: float, append: bool = False,
                    unit: str = None) -> Dict:
        """Select the model edge nearest a point. Use append=True to add to the selection."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            nothing = win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)
            xm = self._units.to_meters(x, unit)
            ym = self._units.to_meters(y, unit)
            zm = self._units.to_meters(z, unit)
            import math
            unit_str = unit or self._units.default_unit.value
            # Geometric search: nearest body edge to the point (works for hidden edges,
            # unlike SelectByID2 which picks along the current view direction)
            best, best_d = None, float("inf")
            bodies = doc.GetBodies2(0, True)  # 0 = solid bodies
            for body in (bodies or []):
                for edge in (body.GetEdges() or []):
                    try:
                        cp = edge.GetClosestPointOn(xm, ym, zm)
                        d = math.dist((xm, ym, zm), tuple(cp[:3]))
                    except Exception:
                        continue
                    if d < best_d:
                        best, best_d = edge, d
            tol_m = 0.001  # must be within 1 mm of an edge
            if best is None or best_d > tol_m:
                count = doc.SelectionManager.GetSelectedObjectCount2(-1)
                near = "" if best is None else f" Nearest edge is {self._units.from_meters(best_d, unit):.3g} {unit_str} away."
                return self._result(False,
                    f"No edge within 1 mm of ({x}, {y}, {z}) {unit_str}.{near}",
                    SwErrors.swFeatureError, {"selected_count": count})
            if not append:
                doc.ClearSelection2(True)
            best.Select4(bool(append), nothing)
            count = doc.SelectionManager.GetSelectedObjectCount2(-1)
            return self._result(True, f"Edge selected at ({x}, {y}, {z}) {unit_str}",
                                SwErrors.swSuccess, {"selected_count": count})
        except Exception as e:
            logger.error(f"Select edge error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ========================================================================
    # Assembly: insert component
    # ========================================================================

    def insert_component(self, filepath: str, x: float = 0, y: float = 0, z: float = 0,
                         unit: str = None) -> Dict:
        """Insert a part or sub-assembly file into the active assembly."""
        try:
            import os
            doc, err = self.get_active_doc()
            if err:
                return err
            if doc.GetType != 2:
                return self._result(False, "Active document is not an assembly. Use create_new_assembly first.",
                                    SwErrors.swFeatureError)
            if not os.path.exists(filepath):
                return self._result(False, f"File not found: {filepath}", SwErrors.swFeatureError)
            # A component must be open (or loadable) before it can be added
            try:
                errs = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
                ext = os.path.splitext(filepath)[1].lower()
                doc_type = 2 if ext == ".sldasm" else 1
                self._open_existing(filepath, doc_type, 1)  # 1 = silent
                # Return focus to the assembly
                self._sw_app.ActivateDoc3(doc.GetTitle, False, 0, errs)
            except Exception as e:
                logger.debug(f"Pre-open of component skipped: {e}")
            comp = doc.AddComponent5(filepath, 0, "", False, "",
                                     self._units.to_meters(x, unit),
                                     self._units.to_meters(y, unit),
                                     self._units.to_meters(z, unit))
            if comp is None:
                return self._result(False, f"Could not insert {filepath}", SwErrors.swFeatureError)
            try:
                doc.EditRebuild3  # property in SW 2026; accessing it rebuilds
            except Exception:
                pass
            return self._result(True, f"Inserted component: {comp.Name2}", SwErrors.swSuccess,
                                {"component": comp.Name2, "path": filepath})
        except Exception as e:
            logger.error(f"Insert component error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ========================================================================
    # List Features (one tool: summary list, or detail="full" for describe_features)
    # ========================================================================

    def list_features(self, detail: str = "summary", document: str = None,
                      include_sketches: bool = False) -> Dict:
        """Feature tree of a document in order.

        detail="summary" (default): every feature, origin and planes included, with name, type and
        suppressed. detail="full": model features only, with what each is, its sketch contents,
        dimensions and where its faces are (this was describe_features; include_sketches also lists
        sketches as their own entries).
        """
        detail = (detail or "summary").strip().lower()
        if detail == "full":
            return self.describe_features(document=document, include_sketches=include_sketches)
        if detail != "summary":
            return self._result(False, f"detail must be 'summary' or 'full', not '{detail}'",
                                SwErrors.swInvalidInput)
        try:
            if document:
                doc, err = self._mt_doc(document)
            else:
                doc, err = self.get_active_doc()
            if err:
                return err
            features = []
            # SolidWorks 2025+ exposes these as COM properties, older type libraries as methods.
            # Never call() a returned feature: a COM object is callable (its default member).
            try:
                feat = doc.FirstFeature
            except AttributeError:
                feat = doc.FirstFeature()
            while feat is not None:
                try:
                    try:
                        name = feat.Name
                    except Exception:
                        name = "<unknown>"
                    try:
                        feat_type = feat.GetTypeName2
                        if callable(feat_type):
                            feat_type = feat_type()
                    except Exception:
                        try:
                            feat_type = feat.GetTypeName()
                        except Exception:
                            feat_type = "<unknown>"
                    try:
                        suppressed = feat.IsSuppressed
                        if not isinstance(suppressed, bool):
                            suppressed = feat.IsSuppressed()
                    except Exception:
                        suppressed = False
                    features.append({"name": name, "type": feat_type, "suppressed": bool(suppressed)})
                except Exception as e:
                    features.append({"name": "<error>", "type": str(e), "suppressed": False})
                try:
                    feat = feat.GetNextFeature
                except Exception:
                    break
            return self._result(True, f"{len(features)} features found", SwErrors.swSuccess,
                                {"features": features, "count": len(features)})
        except Exception as e:
            logger.error(f"List features error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ========================================================================
    # Edge Selection Helper
    # ========================================================================
    
    # (old placeholder select_edge removed; real one is above)
