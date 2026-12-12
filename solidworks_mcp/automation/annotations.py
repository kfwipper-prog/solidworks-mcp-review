"""
Drawing annotations (SolidWorks 2026): GD&T feature control frames, datum feature symbols and
surface finish symbols on the active drawing.

Placement follows the other drawing tools here: sheet positions x, y in mm; a leader goes to the
visible edge nearest a MODEL point (leader_x/y/z) in a named view, or a GTol hangs under a
drawing dimension (dimension='RD1@Drawing View1', names from list_drawing_items).
Every annotation is read back after it is made, so a frame SolidWorks left empty is an error.

Credits (MIT, re-implemented):
- andrewbartels1/SolidworksMCP-python (c) 2025 ESPO Corporation: InsertGtol +
  SetFrameSymbols2 / SetFrameValues with read-back, InsertDatumTag2 + SetLabel (verified live on
  SolidWorks 2026 in that project).
- zachdean/Solidworks-MCP (c) 2026 Samsaam Ali Baig: the InsertSurfaceFinishSymbol3 argument
  order and the swSFSymType / swSFLaySym values.
"""

import logging
import traceback
from typing import Dict, List, Optional


from ..constants import SwErrors
from ..com_helpers import nothing as _nothing, com_val as _v

logger = logging.getLogger(__name__)

_GTOL = {"position": "<IGTOL-POSI>", "flatness": "<IGTOL-FLAT>", "perpendicularity": "<IGTOL-PERP>",
         "parallelism": "<IGTOL-PARA>", "profile_surface": "<IGTOL-SPROF>", "concentricity": "<IGTOL-CONC>"}
_FORM_ONLY = {"flatness"}           # takes no datums
_MOD = {"none": "", "mmc": "<MOD-MMC>", "lmc": "<MOD-LMC>"}
_SF_TYPE = {"basic": 0, "machining_required": 1, "machining_prohibited": 2}
_SF_LAY = {"none": 0, "circular": 1, "cross": 2, "multi_directional": 3, "parallel": 4,
           "perpendicular": 5, "radial": 6, "particulate": 7}


class DrawingAnnotationOperations:
    """Mixin: GD&T, datum tags, surface finish. Needs DrawingOperations helpers in the class."""

    def _ann_leader(self, drw, view, leader_x, leader_y, leader_z, unit):
        """Select the visible view edge nearest a model point; returns an error result or None."""
        if leader_x is None or leader_y is None or leader_z is None:
            return None
        v = self._view(drw, view)
        if v is None:
            return self._result(False, f"View '{view}' not found", SwErrors.swFeatureError)
        p = tuple(self._units.to_meters(c, unit) for c in (leader_x, leader_y, leader_z))
        e, d = self._nearest_view_edge(v, p)
        if e is None or d > 0.001:
            return self._result(False, "No visible edge within 1 mm of the leader point", SwErrors.swFeatureError)
        v.SelectEntity(e, False)
        return None

    def _ann_place(self, item, x, y):
        an = _v(item, "GetAnnotation")
        if an is not None and x is not None and y is not None:
            an.SetPosition2(self._mm(x), self._mm(y), 0)
        return an

    def add_gtol(self, characteristic: str, tolerance: float, x: float = None, y: float = None,
                 datums: List[str] = None, diameter_zone: bool = False, material_condition: str = "none",
                 dimension: str = None, view: str = None, leader_x: float = None, leader_y: float = None,
                 leader_z: float = None, unit: str = None) -> Dict:
        """Feature control frame. characteristic: position | flatness | perpendicularity | parallelism |
        profile_surface | concentricity. Attach to a drawing dimension (dimension=...), to an edge
        (view + leader point), or free-standing at sheet x, y mm."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            ch = (characteristic or "").strip().lower()
            if ch not in _GTOL:
                return self._result(False, f"characteristic must be one of {sorted(_GTOL)}", SwErrors.swInvalidInput)
            if not isinstance(tolerance, (int, float)) or tolerance <= 0:
                return self._result(False, "tolerance must be a positive number", SwErrors.swInvalidInput)
            mc = (material_condition or "none").lower()
            if mc not in _MOD:
                return self._result(False, "material_condition must be none, mmc or lmc", SwErrors.swInvalidInput)
            letters = [d.strip().upper() for d in (datums or []) if d and d.strip()]
            if len(letters) > 3 or any(len(l) != 1 or not l.isalpha() for l in letters):
                return self._result(False, "datums: up to three single letters, primary first", SwErrors.swInvalidInput)
            if ch in _FORM_ONLY and letters:
                return self._result(False, f"{ch} is a form tolerance and takes no datums", SwErrors.swInvalidInput)
            if ch not in _FORM_ONLY and ch != "profile_surface" and not letters:
                return self._result(False, f"{ch} needs at least one datum", SwErrors.swInvalidInput)
            if dimension is None and leader_x is None and (x is None or y is None):
                return self._result(False, "Give x, y (sheet mm), a leader point, or a dimension", SwErrors.swInvalidInput)
            drw.ClearSelection2(True)
            attached = "free-standing"
            if dimension:
                if not drw.Extension.SelectByID2(dimension, "DIMENSION", 0, 0, 0, False, 0, _nothing(), 0):
                    return self._result(False, f"Dimension '{dimension}' not found (see list_drawing_items)",
                                        SwErrors.swInvalidInput)
                attached = f"dimension {dimension}"
            else:
                bad = self._ann_leader(drw, view, leader_x, leader_y, leader_z, unit)
                if bad:
                    return bad
                if leader_x is not None:
                    attached = "edge (leader)"
            g = _v(drw, "InsertGtol")
            drw.ClearSelection2(True)
            if g is None:
                return self._result(False, "InsertGtol made nothing", SwErrors.swFeatureError)
            text = f"{tolerance:g}"
            padded = (letters + ["", "", ""])[:3]
            g.SetFrameSymbols2(1, _GTOL[ch], bool(diameter_zone), _MOD[mc], False, "", "", "", "")
            g.SetFrameValues(1, text, "", *padded)
            if not dimension:
                self._ann_place(g, x, y)
            drw.GraphicsRedraw2()
            read = [str(v) for v in (_v(g, "GetFrameValues", 1) or [])]
            if not read or read[0] != text or read[2:5] != padded:
                return self._result(False, f"The frame did not take its values (read back {read})", SwErrors.swFeatureError)
            frame = ("Ø" if diameter_zone else "") + text + (f" {mc.upper()}" if mc != "none" else "")
            return self._result(True, f"GTol {ch} {frame} {'|'.join(letters)} ({attached})", SwErrors.swSuccess,
                                {"characteristic": ch, "tolerance": text, "datums": letters,
                                 "diameter_zone": bool(diameter_zone), "material_condition": mc, "attached": attached})
        except Exception as e:
            logger.error(f"add_gtol error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def add_datum_tag(self, label: str, view: str, leader_x: float, leader_y: float, leader_z: float,
                      x: float = None, y: float = None, unit: str = None) -> Dict:
        """Datum feature symbol (A, B, C...) on the visible edge nearest a model point in a view;
        the symbol goes to sheet x, y mm if given."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            letter = (label or "").strip().upper()
            if len(letter) != 1 or not letter.isalpha() or letter in "IOQ":
                return self._result(False, "label must be one letter (not I, O or Q)", SwErrors.swInvalidInput)
            drw.ClearSelection2(True)
            bad = self._ann_leader(drw, view, leader_x, leader_y, leader_z, unit)
            if bad:
                return bad
            tag = _v(drw, "InsertDatumTag2")
            drw.ClearSelection2(True)
            if tag is None:
                return self._result(False, "InsertDatumTag2 made nothing", SwErrors.swFeatureError)
            tag.SetLabel(letter)
            self._ann_place(tag, x, y)
            read = str(_v(tag, "GetLabel") or "")
            if read != letter:
                return self._result(False, f"The datum tag reads '{read}', not '{letter}'", SwErrors.swFeatureError)
            return self._result(True, f"Datum {letter} added", SwErrors.swSuccess, {"label": letter})
        except Exception as e:
            logger.error(f"add_datum_tag error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def add_surface_finish(self, view: str, leader_x: float, leader_y: float, leader_z: float,
                           x: float, y: float, roughness: str = None, symbol: str = "machining_required",
                           lay: str = "none", method: str = None, unit: str = None) -> Dict:
        """Surface finish symbol with a leader to the visible edge nearest a model point in a view,
        placed at sheet x, y mm. roughness: text such as '1.6' or '63'; symbol: basic |
        machining_required | machining_prohibited; lay: none | parallel | perpendicular | cross |
        multi_directional | circular | radial | particulate."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            st = _SF_TYPE.get((symbol or "").lower())
            ly = _SF_LAY.get((lay or "none").lower())
            if st is None or ly is None:
                return self._result(False, f"symbol: {sorted(_SF_TYPE)}; lay: {sorted(_SF_LAY)}", SwErrors.swInvalidInput)
            drw.ClearSelection2(True)
            bad = self._ann_leader(drw, view, leader_x, leader_y, leader_z, unit)
            if bad:
                return bad
            sf = drw.Extension.InsertSurfaceFinishSymbol3(
                st, 1, self._mm(x), self._mm(y), 0.0,   # type, straight leader, location (m)
                ly, 0, "", "", method or "", "",         # lay, open arrow, allowance, other, method, sample len
                str(roughness or ""), "", "")            # max / min roughness, spacing
            drw.ClearSelection2(True)
            if sf is None:
                return self._result(False, "InsertSurfaceFinishSymbol3 made nothing", SwErrors.swFeatureError)
            name = None
            try:
                name = _v(_v(sf, "GetAnnotation"), "GetName")
            except Exception:
                pass
            return self._result(True, f"Surface finish {roughness or ''} added", SwErrors.swSuccess,
                                {"name": name, "roughness": roughness, "symbol": symbol, "lay": lay})
        except Exception as e:
            logger.error(f"add_surface_finish error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)
