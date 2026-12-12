"""
View Capture (SolidWorks 2026)
------------------------------
Save images of a part, assembly or drawing so Claude can look at the model.
Captures one or more standard orientations, optionally tiled into a single
labeled grid image, and puts the user's view and active window back afterwards.
"""

import os
import time
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

# swStandardViews_e ids for ShowNamedView2
_VIEWS = {
    "front": ("*Front", 1), "back": ("*Back", 2), "left": ("*Left", 3), "right": ("*Right", 4),
    "top": ("*Top", 5), "bottom": ("*Bottom", 6), "isometric": ("*Isometric", 7),
    "trimetric": ("*Trimetric", 8), "dimetric": ("*Dimetric", 9),
}
DEFAULT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "captures")


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _byref_int():
    return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


class ViewCaptureOperations:
    """Mixin: capture model/drawing images."""

    def _find_open_doc(self, name: str):
        """Open document by title (with or without extension) or full path."""
        want = name.lower()
        d = self._sw_app.GetFirstDocument
        while d is not None:
            title = (d.GetTitle or "").lower()
            path = (d.GetPathName or "").lower()
            stem = os.path.splitext(os.path.basename(path))[0] if path else title
            if want in (title, path, stem) or os.path.splitext(want)[0] in (title, stem):
                return d
            d = d.GetNext
        return None

    def _active_title(self):
        try:
            a = self._sw_app.ActiveDoc
            return a.GetTitle if a is not None else None
        except Exception:
            return None

    def _activate(self, title: str) -> bool:
        try:
            e = _byref_int()
            self._sw_app.ActivateDoc3(title, False, 0, e)
            a = self._sw_app.ActiveDoc
            return a is not None and a.GetTitle == title
        except Exception:
            return False

    def capture_view(self, document: str = None, views: str = "isometric", zoom_to_fit: bool = True,
                     grid: bool = True, output_path: str = None, restore: bool = True,
                     focus: str = None, overwrite: bool = False) -> Dict:
        """Save image(s) of a part, assembly or drawing.

        document: title or path of an open document (default: active). A saved file that
                  isn't open is opened and closed again afterwards.
        views: comma list from front, back, left, right, top, bottom, isometric, trimetric,
               dimetric, current, or 'standard' (front, top, right, isometric). Ignored for drawings.
        grid: when several views, also tile them into one labeled image.
        restore: put the document's view and the previously active window back afterwards.
        focus: in an assembly, a component name (e.g. 'Drill Plate-1', or part of a name) to
               zoom in on, with a little surrounding context.
        overwrite: replace image files that already exist (otherwise nothing is captured).
        """
        opened_here = False
        prev_active = None
        doc = None
        try:
            if not self.is_connected:
                r = self.connect()
                if not r["success"]:
                    return r
            prev_active = self._active_title()

            # ---- resolve the document
            if document:
                doc = self._find_open_doc(document)
                if doc is None:
                    if os.path.exists(document):
                        ext = os.path.splitext(document)[1].lower()
                        t = {".sldprt": 1, ".sldasm": 2, ".slddrw": 3}.get(ext, 1)
                        # OpenDoc6 can hand back a document that is already open: opened_here is
                        # True only when it verifiably was not (see _open_existing)
                        doc, opened_here, code = self._open_existing(document, t, 1)
                        if doc is None:
                            return self._result(False, f"Could not open {document} (error {code})",
                                                SwErrors.swFileLoadError)
                    else:
                        return self._result(False, f"'{document}' is not open and no such file exists",
                                            SwErrors.swFileNotFoundError)
            else:
                doc, err = self.get_active_doc()
                if err:
                    return err
            title = doc.GetTitle
            if not self._activate(title):
                return self._result(False, f"Could not bring '{title}' to the front", SwErrors.swUnknownError)
            is_drawing = doc.GetType == 3

            # ---- which orientations
            req = [v.strip().lower() for v in (views or "isometric").split(",") if v.strip()]
            if "standard" in req:
                req = ["front", "top", "right", "isometric"]
            if is_drawing:
                req = ["sheet"]
            bad = [v for v in req if v not in _VIEWS and v not in ("current", "sheet")]
            if bad:
                return self._result(False, f"Unknown view(s): {', '.join(bad)}. Use front, back, left, right, "
                                    f"top, bottom, isometric, trimetric, dimetric, current or standard.",
                                    SwErrors.swInvalidInput)

            folder = os.path.dirname(output_path) if output_path else DEFAULT_DIR
            os.makedirs(folder, exist_ok=True)
            stem = (os.path.splitext(os.path.basename(output_path))[0] if output_path
                    else f"{os.path.splitext(title)[0].replace(' ', '_')}_{time.strftime('%Y%m%d_%H%M%S')}")

            # ---- remember the user's view (orientation, pan, zoom) without touching the document
            saved = None
            if restore and not is_drawing:
                try:
                    mv0 = doc.ActiveView
                    saved = (mv0.Orientation3, mv0.Translation3, mv0.Scale2)
                except Exception as e:
                    logger.debug(f"Could not read current view: {e}")

            focus_comp = None
            if focus:
                if doc.GetType != 2:
                    return self._result(False, "focus works in assemblies only", SwErrors.swInvalidInput)
                comps = doc.GetComponents(False) or []
                import re
                fl = focus.lower().strip()

                def base(n):
                    return re.sub(r"-\d+$", "", n.split("/")[-1].lower())
                exact = [c for c in comps if c.Name2.lower() == fl or c.Name2.split("/")[-1].lower() == fl
                         or base(c.Name2) == re.sub(r"-\d+$", "", fl)]
                partial = [c for c in comps if fl in c.Name2.split("/")[-1].lower()]
                hits = sorted(exact or partial, key=lambda c: c.Name2.count("/"))
                if not hits:
                    return self._result(False, f"No component matching '{focus}'", SwErrors.swInvalidInput)
                # several hits that are all the same top-most component's children: take the top one
                top = hits[0].Name2
                if all(h.Name2 == top or h.Name2.startswith(top + "/") for h in hits):
                    hits = [hits[0]]
                if len(hits) > 1:
                    names = ", ".join(c.Name2 for c in hits[:8])
                    return self._result(False, f"'{focus}' matches several components: {names}. Be more specific.",
                                        SwErrors.swInvalidInput)
                focus_comp = hits[0]
                stem = stem + "_" + focus_comp.Name2.split("/")[-1].replace(" ", "_")
            from ..docguard import existing_targets, unique_path
            outs = [os.path.join(folder, f"{stem}_{v}.png" if len(req) > 1 else f"{stem}.png") for v in req]
            if grid and len(req) > 1:
                outs.append(os.path.join(folder, f"{stem}_grid.png"))
            clash = [] if overwrite else existing_targets(outs)
            if clash:
                return self._result(False, f"{', '.join(clash)} already exist(s); nothing was captured. Pick "
                                    "another output_path, or pass overwrite=true only if the user said these "
                                    "images may be replaced.", SwErrors.swFileSaveError, {"existing": clash})
            # the probe is this server's own scratch image: a free name, rewritten while framing, removed after
            probe = unique_path(os.path.join(folder, f"_{stem}_probe.png"))
            files = []
            try:
                for v in req:
                    if v in _VIEWS:
                        name, vid = _VIEWS[v]
                        doc.ShowNamedView2(name, vid)
                    if focus_comp is not None and v != "current":
                        doc.ClearSelection2(True)
                        ok = False
                        try:
                            ok = bool(focus_comp.Select4(False, _nothing(), False))
                        except Exception:
                            ok = False
                        if not ok and hasattr(self, "_select_component"):
                            self._select_component(doc, focus_comp, False)
                        doc.ViewZoomToSelection()
                        doc.ClearSelection2(True)
                        try:
                            doc.ActiveView.ZoomByFactor(0.75)  # a little context around it
                        except Exception:
                            pass
                    elif zoom_to_fit and not is_drawing and v != "current":
                        doc.ViewZoomtofit2()
                        self._frame(doc, probe)
                    try:
                        doc.GraphicsRedraw2()
                    except Exception:
                        pass
                    path = os.path.join(folder, f"{stem}_{v}.png" if len(req) > 1 else f"{stem}.png")
                    ok, code, refusal = self._save_as(doc, path, copy=True, overwrite=overwrite)
                    if refusal is not None:
                        return refusal
                    if not ok or not os.path.exists(path):
                        return self._result(False, f"Image export failed for view '{v}' (error {code})",
                                            SwErrors.swExportError, {"files": files})
                    files.append({"view": v, "path": path})
            finally:
                if saved:
                    try:
                        mv1 = doc.ActiveView
                        # order matters: orientation, then zoom, then pan
                        mv1.Orientation3 = saved[0]
                        mv1.Scale2 = saved[2]
                        mv1.Translation3 = saved[1]
                        doc.GraphicsRedraw2()
                    except Exception as e:
                        logger.debug(f"Could not restore view: {e}")
                try:
                    if os.path.exists(probe):
                        os.remove(probe)
                except Exception:
                    pass

            # ---- tile into one labeled image
            grid_path = None
            if grid and len(files) > 1:
                grid_path = self._tile(files, os.path.join(folder, f"{stem}_grid.png"), title)

            data = {"document": title, "files": [f["path"] for f in files], "views": [f["view"] for f in files]}
            if grid_path:
                data["grid"] = grid_path
            return self._result(True, f"Captured {len(files)} view(s) of {title}"
                                + (f"; grid image: {grid_path}" if grid_path else f": {files[0]['path']}"),
                                SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"Capture error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
        finally:
            try:
                self._close_if_opened_here(doc, opened_here)
                if restore and prev_active and self._active_title() != prev_active:
                    self._activate(prev_active)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Framing: measure where the model lands in a test shot, then pan/zoom
    # (zoom-to-fit alone can be fooled by hidden sketches/planes far away)
    # ------------------------------------------------------------------

    def _content_box(self, doc, probe):
        self._save_as(doc, probe, copy=True, overwrite=True)      # our own probe file
        from PIL import Image
        im = Image.open(probe).convert("RGB")
        W, H = im.size
        try:
            import numpy as np
            a = np.asarray(im).astype(np.int16)
            mx, mn = a.max(axis=2), a.min(axis=2)
            r, g, b = a[..., 0], a[..., 1], a[..., 2]
            marker = (b > r + 60) & (b > g + 60)          # blue origin/sketch markers aren't the model
            mask = ((mx < 150) | (mx - mn > 12)) & ~marker  # edges/dark pixels, or coloured faces
            ys, xs = np.nonzero(mask)
            if len(xs) < 20:
                return None, (W, H)
            return (xs.min() / W, (xs.max() + 1) / W, ys.min() / H, (ys.max() + 1) / H), (W, H)
        except ImportError:
            pass
        small = im.resize((W // 4, H // 4))
        px = small.load()
        sw_, sh_ = small.size
        xs, ys = [], []
        for y in range(sh_):
            for x in range(sw_):
                r, g, b = px[x, y]
                if max(r, g, b) - min(r, g, b) > 12 or max(r, g, b) < 150:
                    xs.append(x)
                    ys.append(y)
        if not xs:
            return None, (W, H)
        return (min(xs) / sw_, (max(xs) + 1) / sw_, min(ys) / sh_, (max(ys) + 1) / sh_), (W, H)

    def _frame(self, doc, probe, fill=0.85):
        try:
            from PIL import Image  # noqa: F401
        except Exception:
            return
        try:
            mv = doc.ActiveView
            box, (W, H) = self._content_box(doc, probe)
            if box is None:
                return
            # calibrate pan: how far a known TranslateBy moves the content
            u = 0.02
            for _ in range(3):
                mv.TranslateBy(u, 0.0)
                doc.GraphicsRedraw2()
                b2, _ = self._content_box(doc, probe)
                mv.TranslateBy(-u, 0.0)
                if b2 is None:
                    u /= 10
                    continue
                shift = (b2[0] + b2[1]) / 2 - (box[0] + box[1]) / 2
                if abs(shift) < 0.01:
                    u *= 10
                    continue
                break
            else:
                doc.GraphicsRedraw2()
                return
            k = u / shift  # pan units per image-width fraction
            ysign = 1.0
            last_dy = None
            for _ in range(6):
                box, _ = self._content_box(doc, probe)
                if box is None:
                    return
                cx, cy = (box[0] + box[1]) / 2, (box[2] + box[3]) / 2
                bw, bh = box[1] - box[0], box[3] - box[2]
                if last_dy is not None and abs(cy - 0.5) > abs(last_dy) + 0.005:
                    ysign = -ysign  # vertical pan went the wrong way: flip
                if abs(cx - 0.5) > 0.01 or abs(cy - 0.5) > 0.01:
                    # vertical pan uses the same units per pixel; image y runs downward
                    last_dy = cy - 0.5
                    mv.TranslateBy(-(cx - 0.5) * k, ysign * (cy - 0.5) * k * H / W)
                    doc.GraphicsRedraw2()
                    continue
                last_dy = None
                z = fill / max(bw, bh)
                if abs(z - 1) < 0.05:
                    break
                mv.ZoomByFactor(z)
                k = k / z
                doc.GraphicsRedraw2()
            doc.GraphicsRedraw2()
        except Exception as e:
            logger.debug(f"Framing failed, using zoom to fit: {e}")

    def _tile(self, files: List[Dict], out: str, title: str) -> Optional[str]:
        """Tile captured images into a 2-column labeled grid (needs Pillow)."""
        try:
            from PIL import Image, ImageDraw, ImageFont
        except Exception:
            logger.debug("Pillow not available; skipping grid")
            return None
        try:
            imgs = [Image.open(f["path"]).convert("RGB") for f in files]
            w = max(i.width for i in imgs)
            h = max(i.height for i in imgs)
            # keep the grid a manageable size
            scale = min(1.0, 900 / w)
            tw, th = int(w * scale), int(h * scale)
            cols = 2 if len(imgs) > 1 else 1
            rows = (len(imgs) + cols - 1) // cols
            label_h = 28
            sheet = Image.new("RGB", (cols * tw, rows * (th + label_h)), "white")
            draw = ImageDraw.Draw(sheet)
            try:
                font = ImageFont.truetype("arial.ttf", 18)
            except Exception:
                font = ImageFont.load_default()
            for k, (img, f) in enumerate(zip(imgs, files)):
                r, c = divmod(k, cols)
                im = img.resize((int(img.width * scale), int(img.height * scale)))
                x, y = c * tw, r * (th + label_h)
                draw.text((x + 8, y + 4), f"{title}  |  {f['view'].upper()}", fill="black", font=font)
                sheet.paste(im, (x, y + label_h))
                draw.rectangle([x, y, x + tw - 1, y + th + label_h - 1], outline=(180, 180, 180))
            sheet.save(out)
            return out
        except Exception as e:
            logger.debug(f"Grid failed: {e}")
            return None
