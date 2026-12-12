"""
More drawing tools (SolidWorks 2026)
------------------------------------
Views: add_detail_view, add_auxiliary_view, add_broken_out_section.
Not included: break views. IView.InsertBreak2/3 returned nothing in SolidWorks 2026 with sheet or view
coordinates, with or without the view selected, so there is no tool for them. New sheets: NewSheet4
opened the modal Sheet Format/Size dialog in a live test (an automated run would stall there), so
there is no add_sheet.
Sheets and properties: activate_sheet, set_custom_properties, get_custom_properties.
Tables and symbols: add_hole_table, add_revision_table, add_center_marks, add_weld_symbol.
Output: export_pack (PDF + DXF of the drawing, STEP of its model, in one call).

Points are MODEL points (mm by default) mapped into the view, like the other drawing tools;
sheet positions are sheet mm. Every enum value was read from the installed swconst interop and
every call checked against the SolidWorks 2026 sldworks interop signatures.

Credits (MIT, re-implemented): zachdean/Solidworks-MCP (c) 2026 Samsaam Ali Baig for the choice
of calls (CreateDetailViewAt4, InsertHoleTable3 with a
datum on mark 1, ISheet.InsertRevisionTable2, InsertCenterMark3, InsertWeldSymbol3 + SetText,
CustomPropertyManager.Add3 / Get6) and the weld symbol codes.
"""

import os
import logging
import math
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

_WELD = {"fillet": "FILL", "plug": "PLUG", "spot": "SPOT", "seam": "SEAM", "backing": "BACK", "butt": "BUTT",
         "square_groove": "BUSQ", "v_groove": "BUSV", "bevel_groove": "BUSB", "u_groove": "BUSU",
         "j_groove": "BUSJ"}


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _v(obj, name, *args):
    val = getattr(obj, name)
    return val(*args) if callable(val) and not hasattr(val, "_oleobj_") else val


def _byref_int():
    return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


class DrawingOperations2:
    """Mixin. Uses the drawing helpers of DrawingOperations (_active_drawing, _view, _views,
    _to_sheet, _to_view_sketch, _nearest_view_edge, _visible_edges, _mm)."""

    # ------------------------------------------------------------------ helpers
    def _d2_view(self, view):
        drw, err = self._active_drawing()
        if err:
            return None, None, err
        v = self._view(drw, view)
        if v is None:
            names = [x.Name for x in self._views(drw)]
            return drw, None, self._result(False, f"View '{view}' not found. Views: {names}", SwErrors.swInvalidInput)
        return drw, v, None

    def _d2_pt(self, x, y, z, unit):
        return tuple(self._units.to_meters(c, unit) for c in (x, y, z))

    def _d2_outline_mm(self, v):
        o = list(_v(v, "GetOutline"))
        return [round(c * 1000, 3) for c in o[:4]]

    def _d2_select_view(self, drw, v):
        drw.ClearSelection2(True)
        return drw.Extension.SelectByID2(v.Name, "DRAWINGVIEW", 0, 0, 0, False, 0, _nothing(), 0)

    def _d2_circle_in_view(self, drw, v, x, y, z, radius, unit):
        f = self._to_view_sketch(v)
        cx, cy = f(self._d2_pt(x, y, z, unit))
        drw.ActivateView(v.Name)
        drw.ClearSelection2(True)
        seg = drw.SketchManager.CreateCircleByRadius(cx, cy, 0, self._units.to_meters(radius, unit))
        return seg

    # ------------------------------------------------------------------ views
    def add_detail_view(self, x: float, y: float, z: float, radius: float, sheet_x: float, sheet_y: float,
                        view: str = None, scale: float = 2.0, label: str = "", unit: str = None) -> Dict:
        """Detail view of the circle (radius, model units) around a MODEL point of a view, placed at
        sheet_x, sheet_y mm, at `scale` times the sheet (2 = 2:1)."""
        try:
            drw, v, err = self._d2_view(view)
            if err:
                return err
            seg = self._d2_circle_in_view(drw, v, x, y, z, radius, unit)
            if seg is None:
                return self._result(False, "Could not sketch the detail circle", SwErrors.swSketchError)
            drw.ClearSelection2(True)
            seg.Select4(False, _nothing())
            det = drw.CreateDetailViewAt4(self._mm(sheet_x), self._mm(sheet_y), 0, 0, float(scale), 1.0,
                                          label or "", 1, False, False, False, 5)
            drw.ClearSelection2(True)
            if det is None:
                return self._result(False, "Detail view failed", SwErrors.swFeatureError)
            return self._result(True, f"Created {det.Name} at {scale}:1", SwErrors.swSuccess,
                                {"view": det.Name, "scale": _v(det, "ScaleDecimal"),
                                 "outline_mm": self._d2_outline_mm(det)})
        except Exception as e:
            logger.error(f"detail view error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def add_auxiliary_view(self, x: float, y: float, z: float, sheet_x: float, sheet_y: float,
                           view: str = None, label: str = "", unit: str = None) -> Dict:
        """Auxiliary view looking square onto the (angled) edge nearest a MODEL point in a view."""
        try:
            drw, v, err = self._d2_view(view)
            if err:
                return err
            e, _d = self._nearest_view_edge(v, self._d2_pt(x, y, z, unit), "line")
            if e is None:
                return self._result(False, "No straight edge near that point in the view", SwErrors.swSelectionError)
            drw.ClearSelection2(True)
            v.SelectEntity(e, False)
            aux = drw.CreateAuxiliaryViewAt2(self._mm(sheet_x), self._mm(sheet_y), 0, False, label or "", True, False)
            drw.ClearSelection2(True)
            if aux is None:
                return self._result(False, "Auxiliary view failed", SwErrors.swFeatureError)
            return self._result(True, f"Created {aux.Name}", SwErrors.swSuccess,
                                {"view": aux.Name, "outline_mm": self._d2_outline_mm(aux)})
        except Exception as e:
            logger.error(f"aux view error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def add_broken_out_section(self, x: float, y: float, z: float, radius: float, depth: float,
                               view: str = None, unit: str = None) -> Dict:
        """Broken-out section: cut away a circle (radius, around a MODEL point) of a view to depth
        (model units, from the front of the view) to show the inside."""
        try:
            drw, v, err = self._d2_view(view)
            if err:
                return err
            seg = self._d2_circle_in_view(drw, v, x, y, z, radius, unit)
            if seg is None:
                return self._result(False, "Could not sketch the boundary", SwErrors.swSketchError)
            drw.ClearSelection2(True)
            seg.Select4(False, _nothing())
            ok = drw.CreateBreakOutSection(self._units.to_meters(depth, unit))
            drw.ClearSelection2(True)
            if not ok:
                return self._result(False, "Broken-out section failed (depth must reach material)",
                                    SwErrors.swFeatureError)
            return self._result(True, f"Broken-out section in {v.Name}", SwErrors.swSuccess, {"view": v.Name})
        except Exception as e:
            logger.error(f"broken-out error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ sheets
    def _d2_sheets(self, drw):
        return list(_v(drw, "GetSheetNames") or [])

    def activate_sheet(self, name: str) -> Dict:
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            sheets = self._d2_sheets(drw)
            if name not in sheets:
                return self._result(False, f"No sheet '{name}'. Sheets: {sheets}", SwErrors.swInvalidInput)
            drw.ActivateSheet(name)
            return self._result(True, f"Active sheet: {name}", SwErrors.swSuccess, {"sheets": sheets})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def _d2_new_sheet_like_current(self, drw, name, fmt_path=None):
        """Add a sheet the same size and format as the current one and make it current.
        NewSheet4 always opens the modal Sheet Format/Size dialog (even with the 'show sheet format
        dialog' option off), and the sheet already exists by then: a short-lived watcher presses
        that dialog's Cancel so the call returns (Cancel keeps the size and format asked for; OK
        applies whatever the dialog shows, an A sheet). Only a '#32770' window titled 'Sheet Format/Size'
        in a SLDWORKS process is touched. Returns the new sheet's name, or None."""
        import threading
        import time
        try:
            import win32gui
            import win32con
            import win32process
        except Exception:
            win32gui = None
        sh = drw.GetCurrentSheet
        p = list(sh.GetProperties2)
        fmt = sh.GetTemplateName
        stop = threading.Event()

        def watch():
            if win32gui is None:
                return
            t0 = time.time()
            while not stop.is_set() and time.time() - t0 < 30:
                hits, sw_pids, dlgs = [], set(), []

                def cb(h, _):
                    try:
                        if not win32gui.IsWindowVisible(h):
                            return
                        t = win32gui.GetWindowText(h)
                        pid = win32process.GetWindowThreadProcessId(h)[1]
                        if t.startswith("SOLIDWORKS"):
                            sw_pids.add(pid)           # the SolidWorks main window's process
                        elif win32gui.GetClassName(h) == "#32770" and t == "Sheet Format/Size":
                            dlgs.append((h, pid))
                    except Exception:
                        pass
                win32gui.EnumWindows(cb, None)
                hits = [h for h, pid in dlgs if pid in sw_pids]
                for h in hits:
                    kids = []
                    win32gui.EnumChildWindows(h, lambda c, _: kids.append(c), None)
                    for c in kids:
                        if win32gui.GetClassName(c) == "Button" and win32gui.GetWindowText(c).replace("&", "") == "Cancel":
                            win32gui.PostMessage(c, win32con.BM_CLICK, 0, 0)
                            return
                time.sleep(0.2)

        th = threading.Thread(target=watch, daemon=True)
        th.start()
        try:
            before = set(self._d2_sheets(drw))
            k_ = len(before) + 1
            while name in before:              # NewSheet4 with a taken name: pick the next free one
                name = f"Sheet{k_}"
                k_ += 1
            drw.NewSheet4(name, int(p[0]), int(p[1]), p[2], p[3], bool(p[4]), fmt, p[5], p[6], "",
                          0.0, 0.0, 0.0, 0.0, 4, 6)
        finally:
            stop.set()
        new = [n for n in self._d2_sheets(drw) if n not in before]
        if not new:
            return None
        drw.ActivateSheet(new[0])
        if fmt_path and os.path.isfile(fmt_path):
            # a format embedded in the drawing template has only a bare name, which the new sheet
            # cannot load (it came out blank): give it the format file itself
            try:
                ns = drw.GetCurrentSheet
                ns.SetTemplateName(fmt_path)
                ns.ReloadTemplate(False)
            except Exception:
                logger.debug(traceback.format_exc())
        try:                                    # the dialog may still have changed it: check
            q = list(drw.GetCurrentSheet.GetProperties2)
            if abs(q[5] - p[5]) > 1e-4 or abs(q[6] - p[6]) > 1e-4:
                logger.warning(f"new sheet is {q[5]}x{q[6]} m, not {p[5]}x{p[6]}")
                return None
        except Exception:
            pass
        return new[0]

    # ------------------------------------------------------------------ custom properties
    def _d2_props(self, doc, configuration):
        ext = doc.Extension
        try:
            return ext.CustomPropertyManager(configuration or "")
        except TypeError:
            return ext.CustomPropertyManager

    def _d2_read_props(self, mgr):
        out = {}
        for n in list(_v(mgr, "GetNames") or []):
            sv = lambda t, x: win32com.client.VARIANT(pythoncom.VT_BYREF | t, x)
            val, res = sv(pythoncom.VT_BSTR, ""), sv(pythoncom.VT_BSTR, "")
            mgr.Get6(n, False, val, res, sv(pythoncom.VT_BOOL, False), sv(pythoncom.VT_BOOL, False))
            out[n] = {"value": val.value, "resolved": res.value}
        return out

    def set_custom_properties(self, properties: Dict[str, str], configuration: str = "") -> Dict:
        """Set custom properties (text) on the active part, assembly or drawing ('' = file-wide,
        or a configuration name). Values like '"SW-Mass@Part1.SLDPRT"' link to SolidWorks values."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if not isinstance(properties, dict) or not properties:
                return self._result(False, "properties must be a {name: value} object", SwErrors.swInvalidInput)
            mgr = self._d2_props(doc, configuration)
            bad = [k for k, val in properties.items() if mgr.Add3(str(k), 30, str(val), 2) not in (0, 1)]
            props = self._d2_read_props(mgr)
            missing = [k for k in properties if k not in props]
            ok = not bad and not missing
            return self._result(ok, f"Set {len(properties) - len(missing)} propert{'y' if len(properties) == 1 else 'ies'}"
                                if ok else f"Could not set {bad or missing}",
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError, {"properties": props})
        except Exception as e:
            logger.error(f"custom props error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def get_custom_properties(self, configuration: str = "") -> Dict:
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            props = self._d2_read_props(self._d2_props(doc, configuration))
            return self._result(True, f"{len(props)} custom properties", SwErrors.swSuccess, {"properties": props})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ------------------------------------------------------------------ tables
    def add_hole_table(self, datum_x: float, datum_y: float, datum_z: float, x: float, y: float,
                       view: str = None, tags: str = "letters", template: str = None, unit: str = None,
                       centers=None, tag_start: str = None) -> Dict:
        """Hole table for the holes seen in a view, X/Y measured from the corner (vertex) or edge
        nearest a MODEL datum point. Table's top-left at sheet x, y mm. Returns the rows.
        centers (internal use): only the holes whose sheet centre (m) is in this list, so a long
        table can be split into several; tag_start: first tag (e.g. 'G' for the second part)."""
        try:
            drw, v, err = self._d2_view(view)
            if err:
                return err
            from .. import paths
            tmpl = template or os.path.join(paths.lang_dir(), f"standard hole table--{'numbers' if tags == 'numbers' else 'letters'}.sldholtbt")
            if not os.path.isfile(tmpl):
                return self._result(False, f"Template not found: {tmpl}", SwErrors.swInvalidInput)
            e, _d = self._nearest_view_edge(v, self._d2_pt(datum_x, datum_y, datum_z, unit), "line")
            circles = []
            f = self._to_sheet(v) if centers is not None else None
            for ed in self._visible_edges(v):
                try:
                    if _v(ed.GetCurve, "IsCircle"):
                        if f is not None:
                            c = f(tuple(ed.GetCurve.CircleParams[0:3]))
                            if not any(abs(c[0] - q[0]) < 2e-5 and abs(c[1] - q[1]) < 2e-5 for q in centers):
                                continue
                        circles.append(ed)
                except Exception:
                    pass
            if centers is not None:
                # one edge per hole (the largest: a counterbore/countersink edge carries the hole's
                # full callout); a through hole seen at both faces would otherwise get two rows
                best = {}
                for ed in circles:
                    try:
                        cp = ed.GetCurve.CircleParams
                        c = f(tuple(cp[0:3]))
                        k = (round(c[0], 4), round(c[1], 4))
                        if k not in best or cp[6] > best[k][0]:
                            best[k] = (cp[6], ed)
                    except Exception:
                        pass
                circles = [e_ for _, e_ in best.values()]
            if e is None or not circles:
                return self._result(False, "Need a straight datum edge and hole edges in the view",
                                    SwErrors.swSelectionError)
            drw.ActivateView(v.Name)
            drw.ClearSelection2(True)
            sm = drw.SelectionManager
            if not v.SelectEntity(e, False):
                drw.ClearSelection2(True)
                return self._result(False, "Could not select the datum edge for the hole table",
                                    SwErrors.swSelectionError)
            sm.SetSelectedObjectMark(1, 1, 0)
            missed, n_sel = [], 1
            for c in circles:
                if not v.SelectEntity(c, True):      # a hole that is not selected gets no row: report it
                    try:
                        missed.append([round(k * 1000, 3) for k in c.GetCurve.CircleParams[0:3]])
                    except Exception:
                        missed.append(None)
                    continue
                n_sel += 1
                sm.SetSelectedObjectMark(n_sel, 2, 0)
            # UseAnchorPoint False: the table goes at x, y (True snaps it to the sheet format's anchor)
            tbl = v.InsertHoleTable3(False, self._mm(x), self._mm(y), 1,
                                     tag_start or ("1" if tags == "numbers" else "A"),
                                     tmpl, 1, 2 if tags == "numbers" else 1, _nothing())
            drw.ClearSelection2(True)
            if tbl is None:
                return self._result(False, "Hole table failed", SwErrors.swFeatureError)
            rows = self._d2_table_rows(tbl)
            msg = f"Hole table with {max(len(rows) - 1, 0)} rows"
            if missed:
                msg += (f". WARNING: {len(missed)} hole edge(s) could not be selected and have no row "
                        f"(centres, model mm: {missed})")
            return self._result(True, msg, SwErrors.swSuccess, {"rows": rows, "selection_failed": missed})
        except Exception as e:
            logger.error(f"hole table error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def _d2_table_rows(self, tbl):
        t = tbl
        try:
            t = _v(tbl, "GetTableAnnotations")[0]
        except Exception:
            pass
        rows = []
        try:
            nr, nc = _v(t, "RowCount"), _v(t, "ColumnCount")
            for r in range(nr):
                row = []
                for c in range(nc):
                    try:
                        row.append(str(t.Text(r, c)))
                    except Exception:
                        row.append(str(t.Text2(r, c, True)))
                rows.append(row)
        except Exception as e:
            logger.debug(f"table read: {e}")
        return rows

    def add_revision_table(self, x: float = None, y: float = None, symbol: str = "circle",
                           template: str = None) -> Dict:
        """Revision table on the current sheet (top-right corner at sheet x, y mm; default the sheet's
        top-right corner). Use add_revision to add rows."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            sheet = _v(drw, "GetCurrentSheet")
            existing = _v(sheet, "RevisionTable")
            if existing is not None:   # many drawing templates already carry one
                return self._result(True, "This sheet already has a revision table; add_revision adds rows",
                                    SwErrors.swSuccess, {"rows": self._d2_table_rows(existing), "existing": True})
            from .. import paths
            tmpl = template or os.path.join(paths.lang_dir(), "standard revision block.sldrevtbt")
            props = list(_v(sheet, "GetProperties2"))
            xm = self._mm(x) if x is not None else props[5] - 0.01
            ym = self._mm(y) if y is not None else props[6] - 0.01
            shapes = {"circle": 1, "square": 2, "triangle": 3, "hexagon": 4}
            # UseAnchorPoint=True makes SolidWorks ignore x/y, so only use the anchor when no position was given
            use_anchor = x is None and y is None
            tbl = sheet.InsertRevisionTable2(use_anchor, xm, ym, 2, tmpl, shapes.get(symbol, 1), True)
            if tbl is None:
                return self._result(False, "Revision table failed", SwErrors.swFeatureError)
            return self._result(True, "Revision table added", SwErrors.swSuccess, {"rows": self._d2_table_rows(tbl)})
        except Exception as e:
            logger.error(f"revision table error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ symbols
    def add_center_marks(self, view: str = None) -> Dict:
        """Center marks on every circular edge (holes, bosses) visible in a view."""
        try:
            drw, v, err = self._d2_view(view)
            if err:
                return err
            drw.ActivateView(v.Name)
            n = 0
            seen = set()
            # one mark per centre as seen on the sheet (a counterbore and its hole share one); keep existing marks
            have = list(self._dc_center_marks(v)) if hasattr(self, "_dc_center_marks") else []
            f = self._to_sheet(v)
            for ed in self._visible_edges(v):
                try:
                    c = ed.GetCurve
                    if not _v(c, "IsCircle"):
                        continue
                    cs = f(tuple(list(_v(c, "CircleParams"))[:3]))
                    key = (round(cs[0], 5), round(cs[1], 5))
                    if key in seen or any(math.dist(cs[:2], m) < 0.0005 for m in have):
                        continue
                    seen.add(key)
                except Exception:
                    continue
                drw.ClearSelection2(True)
                v.SelectEntity(ed, False)
                if drw.InsertCenterMark3(2, False, False) is not None:
                    n += 1
            drw.ClearSelection2(True)
            if not n and have:
                return self._result(True, f"Every circle in {v.Name} already has a center mark", SwErrors.swSuccess,
                                    {"count": 0})
            if not n:
                return self._result(False, "No circular edges got a center mark", SwErrors.swFeatureError)
            return self._result(True, f"{n} center mark(s) in {v.Name}", SwErrors.swSuccess, {"count": n})
        except Exception as e:
            logger.error(f"center marks error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    def add_weld_symbol(self, x: float, y: float, z: float, symbol: str = "fillet", size: str = "",
                        length: str = "", other_side: str = None, all_around: bool = False,
                        field_weld: bool = False, view: str = None, unit: str = None) -> Dict:
        """Weld symbol on the edge nearest a MODEL point in a view. symbol: fillet, plug, spot, seam,
        backing, butt, square_groove, v_groove, bevel_groove, u_groove, j_groove."""
        try:
            drw, v, err = self._d2_view(view)
            if err:
                return err
            code = _WELD.get((symbol or "").lower(), (symbol or "").upper())
            if code not in _WELD.values():
                return self._result(False, f"symbol: one of {sorted(_WELD)}", SwErrors.swInvalidInput)
            e, _d = self._nearest_view_edge(v, self._d2_pt(x, y, z, unit))
            if e is None:
                return self._result(False, "No edge near that point", SwErrors.swSelectionError)
            drw.ActivateView(v.Name)
            drw.ClearSelection2(True)
            v.SelectEntity(e, False)
            w = _v(drw, "InsertWeldSymbol3")
            drw.ClearSelection2(True)
            if w is None:
                return self._result(False, "Weld symbol not created", SwErrors.swFeatureError)
            ok = w.SetText(True, str(size), code, str(length), "", 1)
            if other_side:
                oc = _WELD.get(other_side.lower(), other_side.upper())
                ok = w.SetText(False, str(size), oc, str(length), "", 1) and ok
            if all_around:
                w.SetPeripheral(True)
            if field_weld:
                w.SetFieldWeld(2)
            drw.GraphicsRedraw2()
            return self._result(bool(ok), f"Weld symbol {symbol} {size}".strip(),
                                SwErrors.swSuccess if ok else SwErrors.swFeatureError, {"code": code})
        except Exception as e:
            logger.error(f"weld symbol error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFeatureError)

    # ------------------------------------------------------------------ export pack
    def export_pack(self, folder: str, name: str = None, formats: List[str] = None,
                    overwrite: bool = False) -> Dict:
        """From the active drawing: PDF and DXF of the drawing and STEP of the part/assembly it
        shows, into one folder (copies; nothing is saved or changed). If any of the files already
        exists, nothing is written unless overwrite=True."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            formats = [f.lower().lstrip(".") for f in (formats or ["pdf", "dxf", "step"])]
            allowed = {"pdf", "dxf", "dwg", "step", "stp", "igs", "x_t", "stl"}
            bad = [f for f in formats if f not in allowed]
            if bad:
                return self._result(False, f"Unsupported format(s) {bad}; use {sorted(allowed)}",
                                    SwErrors.swInvalidInput)
            views = self._views(drw)
            model = _v(views[0], "ReferencedDocument") if views else None
            base = name or os.path.splitext(drw.GetTitle.split(" - ")[0])[0]
            if os.path.basename(base) != base or base in (".", ".."):
                return self._result(False, f"name '{base}' must be a file name without folders; put the folder "
                                    f"in 'folder'", SwErrors.swInvalidInput)
            # all or nothing: a pack that half-replaces an older one is worse than none
            from ..docguard import existing_targets
            clash = [] if overwrite else \
                existing_targets(os.path.join(folder, f"{base}.{f.upper()}") for f in formats)
            if clash:
                names = ", ".join(os.path.basename(c) for c in clash)
                return self._result(False, f"{len(clash)} file(s) already exist in {folder} ({names}); nothing "
                                    "was exported. Use another folder or name, or pass overwrite=true only if "
                                    "the user said these files may be replaced.", SwErrors.swFileSaveError,
                                    {"existing": clash})
            os.makedirs(folder, exist_ok=True)
            out, failed = [], []
            for fmt in formats:
                doc = model if fmt in ("step", "stp", "igs", "x_t", "stl") else drw
                if doc is None:
                    failed.append(fmt)
                    continue
                path = os.path.join(folder, f"{base}.{fmt.upper()}")
                ok, _code, refusal = self._save_as(doc, path, copy=True, overwrite=overwrite)
                if refusal is None and ok and os.path.exists(path):
                    out.append({"path": path, "bytes": os.path.getsize(path)})
                else:
                    failed.append(fmt)
            return self._result(not failed, f"Exported {len(out)} file(s)" + (f"; failed: {failed}" if failed else ""),
                                SwErrors.swSuccess if not failed else SwErrors.swFileSaveError, {"files": out})
        except Exception as e:
            logger.error(f"export pack error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFileSaveError)
