"""
Assembly drawings (SolidWorks 2026)
-----------------------------------
create_assembly_drawing: isometric (optionally exploded) view of a saved assembly, scaled to fit,
a bill of materials (item, part number, description, material, qty), automatic balloons that match
the BOM item numbers, title block fields, saved .SLDDRW and a PDF to look at.
"""

import os
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

_BOM_DIR = r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\lang\english"
_BOM_TYPE = {"top": 1, "top-level": 1, "parts": 2, "parts-only": 2, "indented": 3}
_STD_SCALES = [10, 5, 4, 3, 2, 1.5, 1, 0.75, 0.5, 1 / 3, 0.25, 0.2, 1 / 6, 0.125, 0.1, 0.0625, 0.05, 0.04, 0.02, 0.01]


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _byref_int():
    return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


class AssemblyDrawingOperations:
    """Mixin: assembly drawing with BOM and balloons."""

    @staticmethod
    def _set_cell(table, row, col, text):
        o = table._oleobj_
        o.Invoke(o.GetIDsOfNames("Text"), 0, pythoncom.DISPATCH_PROPERTYPUT, False, row, col, text)

    def _bom_rows(self, bom) -> List[Dict]:
        heads = [bom.Text(0, c) for c in range(bom.ColumnCount)]
        rows = []
        for r in range(1, bom.RowCount):
            rows.append({heads[c] or f"col{c}": bom.Text(r, c) for c in range(bom.ColumnCount)})
        return rows

    def create_assembly_drawing(self, assembly: str = None, exploded: bool = False, bom_type: str = "parts",
                                material_column: bool = True, balloons: bool = True, scale: float = None,
                                save_path: str = None, pdf: bool = True, drawn_by: str = None,
                                drawn_date: str = None, description: str = None, project: str = None,
                                revision: str = None, template: str = None, overwrite: bool = False) -> Dict:
        """Assembly drawing: iso view + BOM + balloons + title block, saved with a PDF.

        assembly: path or title of a SAVED assembly (default: active document).
        bom_type: parts (every part, sub-assemblies flattened) | top (top-level items) | indented.
        exploded: show the assembly's exploded view (it must already have one).
        save_path: where the .SLDDRW goes. Default: next to the assembly; if a drawing with that
                   name already exists, a new name ('X (2).SLDDRW') is used instead of replacing it.
        overwrite: allow replacing an existing file at an explicit save_path.
        """
        drw = None
        try:
            if not self.is_connected:
                r = self.connect()
                if not r["success"]:
                    return r
            # ---- the assembly
            asm = None
            if assembly:
                asm = self._find_open_doc(assembly) if hasattr(self, "_find_open_doc") else None
                path = asm.GetPathName if asm is not None else assembly
            else:
                asm = self._sw_app.ActiveDoc
                if asm is None:
                    return self._result(False, "Open the assembly or give its path", SwErrors.swNoActiveDocument)
                path = asm.GetPathName
            if not path or not os.path.exists(path):
                return self._result(False, "The assembly must be saved to disk first (save_document)",
                                    SwErrors.swInvalidInput)
            if save_path:
                from ..docguard import write_target_problem as _wtp
                problem = _wtp(save_path, None, self._open_paths_or_none(), overwrite)
                if problem:
                    return self._result(False, problem, SwErrors.swFileSaveError)
            if not path.lower().endswith(".sldasm"):
                return self._result(False, f"{os.path.basename(path)} is not an assembly", SwErrors.swInvalidInput)
            bt = _BOM_TYPE.get((bom_type or "parts").lower())
            if bt is None:
                return self._result(False, "bom_type must be parts, top or indented", SwErrors.swInvalidInput)
            # ---- drawing
            tmpl = template or self._drawing_template(True)
            drw = self._new_document(tmpl, 0, 0, 0)
            if drw is None:
                return self._result(False, f"Could not create a drawing from {tmpl}", SwErrors.swFileLoadError)
            props = drw.GetCurrentSheet.GetProperties2
            W, H = props[5], props[6]
            view = drw.CreateDrawViewFromModelView3(path, "*Isometric", W * 0.4, H * 0.45, 0)
            if view is None:
                raise RuntimeError("could not create the view")
            cfg = view.ReferencedConfiguration
            if exploded:
                try:
                    view.ShowExploded(True)
                except Exception:
                    pass
            # ---- BOM (template's anchor = top-left of the sheet frame)
            btmpl = os.path.join(_BOM_DIR, "bom-standard.sldbomtbt")
            frame = 0.0127          # sheet border inset (A-size template)
            tb_top = 0.060          # title block top (A-size template)
            tb_left = 0.455 * W     # title block left edge
            bom = view.InsertBomTable4(False, W - frame, tb_top + 0.002, 4, bt, cfg, btmpl, False, 1, False)
            if bom is None:
                raise RuntimeError("could not insert the BOM")
            drw.ForceRebuild3(False)
            if material_column:
                try:
                    qty_col = bom.ColumnCount - 1
                    bom.InsertColumn2(2, qty_col, "MATERIAL", 1)   # (2 = next to that column) -> before QTY.
                    heads = [bom.Text(0, c).strip().upper() for c in range(bom.ColumnCount)]
                    mcol = heads.index("MATERIAL")
                    for r in range(1, bom.RowCount):
                        mats = set()
                        for c in (bom.GetComponents2(r, cfg) or []):
                            try:
                                md = c.GetModelDoc2
                                if md is not None and md.GetType == 1:
                                    db = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, "")
                                    m = md.GetMaterialPropertyName2(c.ReferencedConfiguration or "", db)
                                    if m:
                                        mats.add(m)
                            except Exception:
                                pass
                        if mats:
                            self._set_cell(bom, r, mcol, ", ".join(sorted(mats)))
                except Exception as e:
                    logger.debug(f"material column: {e}")
            # ---- BOM size -> free area for the view
            # tidy column widths so the table doesn't eat the sheet
            try:
                heads = [bom.Text(0, c).strip().upper() for c in range(bom.ColumnCount)]
                widths = {"ITEM NO.": 0.014, "PART NUMBER": 0.045, "DESCRIPTION": 0.050, "MATERIAL": 0.032,
                          "QTY.": 0.012}
                for c, hname in enumerate(heads):
                    if hname in widths:
                        longest = max(len(bom.Text(r, c) or "") for r in range(bom.RowCount))
                        w_ = max(widths[hname], min(0.08, 0.0022 * longest + 0.004))
                        bom.SetColumnWidth(c, w_, 0)
                drw.ForceRebuild3(False)
            except Exception as e:
                logger.debug(f"column widths: {e}")
            try:
                bw = sum(bom.GetColumnWidth(c) for c in range(bom.ColumnCount))
                bh = sum(bom.GetRowHeight(r) for r in range(bom.RowCount))
            except Exception:
                bw, bh = W * 0.7, 0.03
            g = 0.006
            rev_bottom = H - frame - 0.020      # revision block along the top right
            bom_left = W - frame - bw
            bom_top = tb_top + 0.002 + bh
            layouts = {
                # BOM sitting on the title block, view to the left / above
                "bom_right": [(frame + g, frame + g, min(bom_left, tb_left) - g, rev_bottom - g),
                              (frame + g, bom_top + g, W - frame - g, rev_bottom - g),
                              (frame + g, tb_top + g, bom_left - g, rev_bottom - g)],
                # BOM in the top-left corner, view below it / right of it
                "bom_top_left": [(frame + g, frame + g, tb_left - g, H - frame - bh - 2 * g),
                                 (frame + g, tb_top + g, W - frame - g, H - frame - bh - 2 * g),
                                 (frame + bw + 2 * g, tb_top + g, W - frame - g, rev_bottom - g)],
            }
            # ---- scale to fit the best region of the best layout
            o = view.GetOutline
            vw, vh = o[2] - o[0], o[3] - o[1]
            cur = view.ScaleDecimal
            best = None
            for lay, regions in layouts.items():
                for (x0, y0, x1, y1) in regions:
                    aw, ah = x1 - x0, y1 - y0
                    if aw <= 0 or ah <= 0:
                        continue
                    fit = min(aw / (vw / cur), ah / (vh / cur)) * 0.85
                    s = scale or next((s for s in _STD_SCALES if s <= fit), _STD_SCALES[-1])
                    if best is None or s > best[0] + 1e-9:
                        best = (s, (x0, y0, x1, y1), lay)
            s, (x0, y0, x1, y1), lay = best
            if lay == "bom_top_left":
                try:
                    # the table's position is its anchor corner (bottom-right, as inserted)
                    bom.GetAnnotation.SetPosition2(frame + g + bw, H - frame - g - bh, 0)
                except Exception as e:
                    logger.debug(f"move BOM: {e}")
            view.UseSheetScale = 0
            view.ScaleDecimal = s
            drw.ForceRebuild3(False)
            pos = list(view.Position)
            o = view.GetOutline
            cx, cy = (o[0] + o[2]) / 2, (o[1] + o[3]) / 2
            view.Position = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8,
                                                    [pos[0] + (x0 + x1) / 2 - cx, pos[1] + (y0 + y1) / 2 - cy])
            # ---- balloons
            n_balloons = 0
            if balloons:
                drw.ClearSelection2(True)
                drw.Extension.SelectByID2(view.Name, "DRAWINGVIEW", 0, 0, 0, False, 0, _nothing(), 0)
                opts = drw.CreateAutoBalloonOptions
                opts.Layout = 1          # square around the view
                opts.IgnoreMultiple = True
                opts.Style = 1           # circle
                opts.UpperTextContent = 1  # item number (default is an empty custom text)
                res = drw.AutoBalloon5(opts)
                n_balloons = len(res) if res else 0
                drw.ClearSelection2(True)
            # ---- title block
            try:
                self._fill_title(drw, None, drawn_by=drawn_by, drawn_date=drawn_date, revision=revision)
                dc = drw.Extension.CustomPropertyManager("")
                if description:
                    dc.Add3("Description", 30, description, 2)
                if project:
                    dc.Add3("Project", 30, project, 2)
                dc.Add3("Title", 30, description or os.path.splitext(os.path.basename(path))[0], 2)
            except Exception:
                pass
            drw.ForceRebuild3(False)
            rows = self._bom_rows(bom)
            # ---- save + pdf
            from ..docguard import unique_path, write_target_problem
            # None = the open documents could not be listed: no destination can be verified
            others = self._open_paths_or_none()
            if save_path:
                out = save_path
            else:
                # never replace the user's existing drawing of this assembly
                out = unique_path(os.path.splitext(path)[0] + ".SLDDRW")
            problem = write_target_problem(out, None, others, overwrite if save_path else False)
            if problem:
                self.doc_guard.keep(drw)            # the message says it is still open: leave it for the user
                return self._result(False, problem + " (the drawing was built but not saved; it is still open)",
                                    SwErrors.swFileSaveError, {"view": view.Name, "bom": rows})
            saved, _code, refusal = self._save_as(drw, out, overwrite=overwrite if save_path else False)
            if refusal is not None:
                return refusal
            pdf_path = None
            if pdf:
                pdf_path = os.path.splitext(out)[0] + ".pdf"
                pdf_over = bool(overwrite and save_path)
                if not pdf_over:
                    pdf_path = unique_path(pdf_path)    # never replace a PDF that is already there
                pdf_ok, _c, _r = self._save_as(drw, pdf_path, copy=True, overwrite=pdf_over)
                if not pdf_ok or not os.path.exists(pdf_path):
                    pdf_path = None
            msg = (f"Assembly drawing of {os.path.basename(path)}: iso view at 1:{1 / s:g}" if s < 1 else
                   f"Assembly drawing of {os.path.basename(path)}: iso view at {s:g}:1")
            msg += f", BOM with {len(rows)} item(s), {n_balloons} balloon(s)"
            msg += f"; saved {out}" if saved else "; NOT saved (save failed)"
            if pdf_path:
                msg += f"; PDF {pdf_path} (look at it before calling it done)"
            return self._result(True, msg, SwErrors.swSuccess,
                                {"drawing": out if saved else None, "pdf": pdf_path, "bom": rows,
                                 "balloons": n_balloons, "scale": s, "view": view.Name})
        except Exception as e:
            logger.error(f"create_assembly_drawing error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Assembly drawing failed: {e}", SwErrors.swFeatureError)
