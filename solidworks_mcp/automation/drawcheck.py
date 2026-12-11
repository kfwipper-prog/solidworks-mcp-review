"""
Drawing checks
--------------
check_drawing: a rule check of the active drawing, from the annotations' own display data (no
images): text that overlaps other text, text crossed by another annotation's lines, text off the
sheet or over the title block, views that overlap or leave the sheet, likely duplicate dimensions,
and model sizes with no dimension (overall extents, hole diameters). Returns a score (100 = clean)
and the issues with the item names, sheet positions (mm) and a suggested fix.

fix_drawing: check, move the text of the items the check flags to free space, check again; up to
`passes` times. Optionally renders a PNG of the sheet each pass for a visual check.
"""

import re
import math
import logging
import traceback
import time
from typing import Dict, List

from ..constants import SwErrors
from .fastcom import fast_call

logger = logging.getLogger(__name__)

_W = 0.62            # average character width / text height (drawing fonts)
_DIM, _NOTE, _CMARK = 4, 6, 13   # swAnnotationType_e
_ORD = {1, 7, 8}     # ordinate dimension types (swDimensionType_e)
# Each check maps to a rule of the ASME Y14.5-2018 / Y14.1 catalog (docs/DRAWING_RULES.md) and its
# severity; a score is 100 minus Error 5 / Warning 2 / Info 0.5 per issue. Severity 0 = listed only.
_UNIT_M = {"mm": 0.001, "cm": 0.01, "m": 1.0, "inch": 0.0254, "ft": 0.3048}   # drawing unit -> metres
_SEV_W = {"error": 5, "warning": 2, "info": 0.5, "reminder": 0}
_RULES = {
    "off_sheet": ("S2", "error"), "over_title_block": ("S2", "error"), "view_off_sheet": ("S2", "error"),
    "view_overlap": ("V2", "error"),
    "text_overlap": ("D22", "error"),          # text on text can't be read: treated as an error
    "text_crosses_line": ("D22", "warning"), "text_over_part": ("D22", "warning"),
    "line_over_part": ("D13", "warning"), "lines_cross": ("D13", "warning"), "far_from_view": ("D14", "info"),
    "too_close": ("D14", "warning"),
    "duplicate": ("D3", "error"), "missing_extent": ("D2", "error"), "missing_hole": ("D2", "error"),
    "small_text": ("S11", "warning"), "lowercase_note": ("S11", "warning"), "odd_scale": ("S7", "warning"),
    "odd_sheet_size": ("S1", "warning"), "no_units_note": ("S8", "error"), "no_tolerance_block": ("S8", "error"),
    "view_misaligned": ("V1", "error"), "pictorial_dimension": ("V8", "warning"),
    "no_center_mark": ("V9", "warning"), "process_word": ("D7", "warning"), "mm_format": ("D10", "warning"),
    "inch_format": ("D11", "error"), "not_unidirectional": ("D12", "warning"), "count_mismatch": ("D18", "error"),
    "no_standard_note": ("N1", "warning"), "empty_title_field": ("S4", "reminder"),
    # held back from the fix loop (check_drawing(final=True))
    "text_mismatch": ("D5", "error"), "unlocated_hole": ("D2", "error"), "chain_stackup": ("D6", "warning"),
    "closed_chain": ("D3", "error"),
}
_PENALTY = {k: _SEV_W[sev] for k, (_, sev) in _RULES.items()}


_STD_SCALES = [10, 5, 4, 3, 2, 1.5, 1, 0.75, 0.5, 1 / 3, 0.25, 0.2, 0.125, 0.1, 0.0625, 0.05, 0.04, 0.025, 0.02,
               0.01]


# ---------------------------------------------------------------- hole tables (pure helpers)
_NUM_RE = r"(?<![\w.])(\d*\.\d+|\d+)(?![\w])"


def _hole_table_columns(headers):
    """Which columns of a hole table hold the tag, X, Y and size, from its header texts.
    Without a SIZE header, size columns are the ones that are not TAG, X, Y or QTY: the X/Y
    location columns are never read as sizes."""
    tag = x = y = None
    size, other = [], []
    for c, h in enumerate(headers):
        u = re.sub(r"\s+", " ", _plain(str(h or "")).upper()).strip()
        if "SIZE" in u or "DESCRIPTION" in u:
            size.append(c)
        elif "TAG" in u:
            tag = c if tag is None else tag
        elif re.fullmatch(r"X( LOC(ATION)?)?|X[ -]?COORD(INATE)?", u):
            x = c if x is None else x
        elif re.fullmatch(r"Y( LOC(ATION)?)?|Y[ -]?COORD(INATE)?", u):
            y = c if y is None else y
        elif u in ("QTY", "QUANTITY", "COUNT", "") or u.startswith("QTY"):
            continue
        else:
            other.append(c)
    return {"tag": tag, "x": x, "y": y, "size": size or other}


def _first_num(text):
    m = re.search(_NUM_RE, _plain(str(text or "")).replace("−", "-"))
    if not m:
        return None
    neg = re.search(r"-\s*" + re.escape(m.group(1)), _plain(str(text or "")).replace("−", "-"))
    v = float(m.group(1))
    return -v if neg else v


def _parse_hole_table(cells, to_m):
    """Rows of one hole table from its cell texts (cells[0] is the header row):
    [{"tag", "x", "y" (m, None when the column is missing or empty), "sizes" (m)}]."""
    if not cells:
        return []
    cols = _hole_table_columns(cells[0])
    rows = []
    for r in cells[1:]:
        def cell(c):
            return r[c] if c is not None and c < len(r) else ""
        sizes = []
        for c in cols["size"]:
            for num in re.findall(_NUM_RE, re.sub(r"[Ø⌀∅#]", " ", _plain(str(cell(c))))):
                sizes.append(round(float(num) * to_m, 6))
        x, y = _first_num(cell(cols["x"])), _first_num(cell(cols["y"]))
        rows.append({"tag": _plain(str(cell(cols["tag"]))).strip(),
                     "x": None if x is None else x * to_m, "y": None if y is None else y * to_m,
                     "sizes": sizes})
    return rows


def _size_ok(row, r):
    """A row's size list matches a circle of model radius r (unknown either side: no veto)."""
    if r is None or not row.get("sizes"):
        return True
    d = 2 * r
    return any(abs(d - s) <= max(3e-5, 0.002 * d) for s in row["sizes"])


def _match_table(rows, circles, scale, tol=3e-4):
    """Match hole-table rows to circles of one view by position.

    rows: [{"x", "y" (m, model distances from the table's origin), "sizes"}]; circles: [((x, y) sheet
    m, model radius or None)]. The table's origin and axis directions on the sheet are unknown, so
    every (anchor row, circle) pair and axis sign proposes a placement; the placement that puts the
    most rows on a circle of the right size wins. Returns (indices of matched circles, rows placed).
    A placement tied with a different one is ambiguous and matches nothing, and a single-row table
    only matches when one circle on the view could be its hole."""
    pts = [r for r in rows if r.get("x") is not None and r.get("y") is not None]
    if not pts or not circles:
        return set(), 0
    best, best_n, tied = None, 0, False
    for sx in (1, -1):
        for sy in (1, -1):
            for a in pts[:3]:
                for (cx, cy), cr in circles:
                    if not _size_ok(a, cr):
                        continue
                    ox, oy = cx - sx * a["x"] * scale, cy - sy * a["y"] * scale
                    used = set()
                    for rw in pts:
                        px, py = ox + sx * rw["x"] * scale, oy + sy * rw["y"] * scale
                        for j, ((qx, qy), qr) in enumerate(circles):
                            if j not in used and abs(qx - px) <= tol and abs(qy - py) <= tol and _size_ok(rw, qr):
                                used.add(j)
                                break
                    n = len({(round(circles[j][0][0], 5), round(circles[j][0][1], 5)) for j in used})
                    if n > best_n:
                        best, best_n, tied = used, n, False
                    elif n == best_n and n and best is not None:
                        same = {(round(circles[j][0][0], 5), round(circles[j][0][1], 5)) for j in used} == \
                               {(round(circles[j][0][0], 5), round(circles[j][0][1], 5)) for j in best}
                        tied = tied or not same
    if best is None or tied:
        return set(), 0
    if best_n < len(pts) and best_n < 2:
        return set(), 0
    return best, best_n


class _Hs(list):
    """Text heights of an annotation; .angles holds the text angles (rad) in the same order."""
    angles = ()


def _span(d):
    """(axis, lo, hi) a linear dimension measures on the sheet, from its extension lines (the
    segments across its dimension line, the longest segment); None if it can't tell."""
    segs = [(p, q) for p, q in d["lines"] if math.dist(p, q) > 1e-6]
    if len(segs) < 3:
        return None
    flags = _dim_line_flags(dict(d, lines=segs))
    on = [sg for sg, f in zip(segs, flags) if f]
    # the dimension line passes through the text; fall back to the longest segment
    dl = max(on if 0 < len(on) < len(segs) else segs, key=lambda s: math.dist(*s))
    ax = 0 if abs(dl[1][0] - dl[0][0]) >= abs(dl[1][1] - dl[0][1]) else 1
    ext = [s for s in segs if s is not dl and abs(s[1][ax] - s[0][ax]) < 1e-6
           and abs(s[1][1 - ax] - s[0][1 - ax]) > 1e-6]
    if len(ext) < 2:
        return None
    cs = sorted({round(s[0][ax], 6) for s in ext})
    return (ax, cs[0], cs[-1]) if len(cs) >= 2 else None


def _chains(dims):
    """Chained linear dimensions per view and axis: lists of 2+ dims placed end to end."""
    out = []
    by = {}
    for d in dims:
        if d["type"] != 2:
            continue
        sp = _span(d)
        if sp:
            by.setdefault((d["view"], sp[0]), []).append((sp[1], sp[2], d))
    for key, lst in by.items():
        lst.sort(key=lambda t: t[0])
        used = set()
        for i, (lo, hi, d) in enumerate(lst):
            if id(d) in used:
                continue
            chain, end = [d], hi
            for lo2, hi2, d2 in lst[i + 1:]:
                if abs(lo2 - end) < 1e-4 and id(d2) not in used:
                    chain.append(d2)
                    end = hi2
            if len(chain) >= 2:
                used.update(id(c) for c in chain)
                out.append((key, chain, lst))
    return out


def _is_ref(d):
    try:
        return bool(_v(d["obj"], "ShowParenthesis"))
    except Exception:
        return False


def _issue(kind, msg, names, where, fix):
    rule, sev = _RULES.get(kind, ("", "warning"))
    return {"kind": kind, "rule": rule, "severity": sev, "message": msg, "items": names, "where_mm": _mm(where),
            "fix": fix}


def _split(issues):
    """(scored issues, unscored reminders such as empty title-block fields)."""
    return ([i for i in issues if _PENALTY.get(i["kind"], 2) > 0],
            [i for i in issues if _PENALTY.get(i["kind"], 2) == 0])


def _ratio(sc):
    return f"{sc:g}:1" if sc >= 1 else f"1:{1 / sc:g}"


def _v(obj, name, *args):
    val = getattr(obj, name)
    return val(*args) if callable(val) and not hasattr(val, "_oleobj_") else val


def _plain(txt):
    """Display text without SolidWorks tokens; a symbol token counts as one character."""
    return re.sub(r"<[^>]+>", "#", txt or "")


def _box_overlap(a, b, gap=0.0):
    return a[0] < b[2] - gap and b[0] < a[2] - gap and a[1] < b[3] - gap and b[1] < a[3] - gap


def _seg_hits_box(p, q, b, shrink=0.0003):
    """Does segment p-q pass through box b (shrunk a little so touching does not count)?"""
    x0, y0, x1, y1 = b[0] + shrink, b[1] + shrink, b[2] - shrink, b[3] - shrink
    if x0 >= x1 or y0 >= y1:
        return False
    t0, t1 = 0.0, 1.0
    dx, dy = q[0] - p[0], q[1] - p[1]
    for pk, qk in ((-dx, p[0] - x0), (dx, x1 - p[0]), (-dy, p[1] - y0), (dy, y1 - p[1])):
        if pk == 0:
            if qk < 0:
                return False
        else:
            t = qk / pk
            if pk < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
            if t0 > t1:
                return False
    return True


def _dim_line_flags(it):
    """For each line of a dimension: True when it is (part of) the dimension line, i.e. it lies on
    the line through the text centre; extension lines run away from the text."""
    lines = it.get("lines") or []
    bx = (it.get("boxes") or [None])[0]
    if not bx or not lines:
        return [True] * len(lines)
    cx, cy = (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2
    tol = max(abs(bx[3] - bx[1]), 1e-4) * 0.75
    out = []
    for p, q in lines:
        dx, dy = q[0] - p[0], q[1] - p[1]
        n = math.hypot(dx, dy)
        if n < 1e-9:
            out.append(False)
            continue
        out.append(abs((cx - p[0]) * dy - (cy - p[1]) * dx) / n < tol)
    return out if any(out) else [True] * len(lines)      # can't tell: treat every line as a dimension line


def _seg_cross(p, q, a, b, end_gap=0.0008):
    """Do segments p-q and a-b cross at a point away from p-q's ends (extension lines start on the part)?"""
    d1 = (q[0] - p[0], q[1] - p[1])
    d2 = (b[0] - a[0], b[1] - a[1])
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) < 1e-15:
        return False
    t = ((a[0] - p[0]) * d2[1] - (a[1] - p[1]) * d2[0]) / den
    u = ((a[0] - p[0]) * d1[1] - (a[1] - p[1]) * d1[0]) / den
    L = math.hypot(*d1)
    if L < 1e-9 or not (0 <= u <= 1):
        return False
    return end_gap / L < t < 1 - end_gap / L


def _inside_len(p, q, box):
    """Length of segment p-q inside box."""
    t0, t1 = 0.0, 1.0
    dx, dy = q[0] - p[0], q[1] - p[1]
    for pk, qk in ((-dx, p[0] - box[0]), (dx, box[2] - p[0]), (-dy, p[1] - box[1]), (dy, box[3] - p[1])):
        if pk == 0:
            if qk < 0:
                return 0.0
        else:
            t = qk / pk
            if pk < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
    return max(0.0, t1 - t0) * math.hypot(dx, dy)


def _extent_along(p, q, box):
    """Box size along the segment's main direction."""
    return (box[2] - box[0]) if abs(q[0] - p[0]) >= abs(q[1] - p[1]) else (box[3] - box[1])


def _box_crosses_circle(b, c, shrink=0.0003):
    """Does circle c = (cx, cy, r) pass through box b (box neither all inside nor all outside it)?"""
    x0, y0, x1, y1 = b[0] + shrink, b[1] + shrink, b[2] - shrink, b[3] - shrink
    if x0 >= x1 or y0 >= y1:
        return False
    cx, cy, r = c
    near = math.hypot(max(x0 - cx, 0, cx - x1), max(y0 - cy, 0, cy - y1))
    far = max(math.hypot(x - cx, y - cy) for x in (x0, x1) for y in (y0, y1))
    return near < r < far


def _mm(b):
    return [round(c * 1000, 1) for c in b]


class DrawingCheckOperations:
    """Mixin. Uses _active_drawing, _views, _lin_unit, _geo_holes from the other mixins."""

    # ------------------------------------------------------------------ gathering
    def _dc_text_boxes(self, dd_or_ann, heights=None):
        """Sheet boxes (m) of the text strings in an annotation's display data."""
        boxes, texts = [], []
        data = _v(dd_or_ann, "GetDisplayData")
        if data is None:
            return boxes, texts, []
        for i in range(int(_v(data, "GetTextCount") or 0)):
            txt = data.GetTextAtIndex(i)
            pos = list(data.GetTextPositionAtIndex(i) or [])
            h = float(data.GetTextHeightAtIndex(i) or 0)
            if not txt or len(pos) < 2 or h <= 0:
                continue
            w = max(1, len(_plain(txt))) * h * _W
            ang = float(data.GetTextAngleAtIndex(i) or 0)
            ref = int(data.GetTextRefPositionAtIndex(i))
            # box in text axes: (left, bottom) offsets from the reference point
            ox = {0: 0, 1: 0, 2: -w / 2, 3: -w, 4: -w, 5: -w / 2}.get(ref, 0)
            oy = {0: -h, 1: 0, 2: -h / 2, 3: -h, 4: 0, 5: -h}.get(ref, 0)
            c, s = math.cos(ang), math.sin(ang)
            pts = [(pos[0] + (ox + a) * c - (oy + b) * s, pos[1] + (ox + a) * s + (oy + b) * c)
                   for a, b in ((0, 0), (w, 0), (w, h), (0, h))]
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            boxes.append((min(xs), min(ys), max(xs), max(ys)))
            texts.append(txt)
            if heights is not None:
                heights.append(h)
                heights.angles = list(getattr(heights, "angles", ())) + [ang]
        lines = []
        for i in range(int(_v(data, "GetLineCount") or 0)):
            ln = list(data.GetLineAtIndex(i) or [])
            if len(ln) >= 7:                   # [kind, x1, y1, z1, x2, y2, z2]
                lines.append(((ln[1], ln[2]), (ln[4], ln[5])))
            elif len(ln) == 6:
                lines.append(((ln[0], ln[1]), (ln[3], ln[4])))
        return boxes, texts, lines

    def _dc_items(self, drw):
        """Every dimension and note: name, view, kind, text boxes, lines, value (m) and numbers in its text."""
        items = []
        sheet = drw.GetFirstView
        for v in [sheet] + self._views(drw):
            if v is not sheet:
                dd = v.GetFirstDisplayDimension5
                while dd is not None:
                    try:
                        hs = _Hs()
                        boxes, texts, lines = self._dc_text_boxes(dd, hs)
                        dim = dd.GetDimension2(0)
                        items.append({"name": dd.GetNameForSelection, "view": v.Name, "kind": "dimension",
                                      "type": int(dd.GetType), "value": abs(float(dim.SystemValue)),
                                      "boxes": boxes, "texts": texts, "lines": lines, "obj": dd,
                                      "ann": dd.GetAnnotation, "heights": hs, "angles": list(hs.angles)})
                    except Exception:
                        pass
                    dd = dd.GetNext5
            n = v.GetFirstNote
            while n is not None:
                try:
                    ann = n.GetAnnotation
                    title = v is sheet
                    hs = _Hs()
                    boxes, texts, lines = self._dc_text_boxes(ann, hs)
                    if not boxes:
                        ext = list(n.GetExtent or [])
                        if len(ext) >= 6:
                            boxes = [(min(ext[0], ext[3]), min(ext[1], ext[4]), max(ext[0], ext[3]), max(ext[1], ext[4]))]
                            texts = [n.GetText]
                    if boxes:
                        items.append({"name": n.GetName + "@" + v.Name, "view": v.Name,
                                      "kind": "title_block" if title else "note", "type": 0, "value": None,
                                      "boxes": boxes, "texts": texts, "lines": lines, "obj": n, "ann": ann,
                                      "heights": hs, "angles": list(hs.angles)})
                except Exception:
                    pass
                n = n.GetNext
        return items

    def _dc_center_marks(self, view):
        """Positions (sheet, m) of a view's centre marks (annotations of type 13)."""
        pts = []
        try:
            for a in (_v(view, "GetAnnotations") or []):
                if a is not None and _v(a, "GetType") == _CMARK:
                    # the mark's lines all start at its centre
                    dd = _v(a, "GetDisplayData")
                    ln = list(dd.GetLineAtIndex(0) or []) if dd is not None and _v(dd, "GetLineCount") else []
                    if len(ln) >= 7:
                        pts.append((ln[1], ln[2]))
        except Exception:
            logger.debug(traceback.format_exc())
        return pts

    def _dc_empty_fields(self, drw):
        """Title-block notes linked to a property that evaluates to nothing: [(property text, note name)]."""
        out = []
        try:
            sheet = drw.GetFirstView
            n = sheet.GetFirstNote
            while n is not None:
                try:
                    link = str(_v(n, "PropertyLinkedText") or "")
                    if "$PRP" in link.upper() and not str(n.GetText or "").strip():
                        out.append((link, n.GetName))
                except Exception:
                    pass
                n = n.GetNext
        except Exception:
            logger.debug(traceback.format_exc())
        return out

    def _dc_geometry(self, drw):
        """Visible model edges of every view on the sheet: (segments, circles (cx, cy, r)) in metres."""
        segs, circles = [], []
        for v in self._views(drw):
            try:
                sc = float(_v(v, "ScaleDecimal") or 1)
                for it in self._pd_view_items(v):
                    if it["kind"] in ("line", "edgecircle"):
                        segs.append(it["s"])
                    elif it["kind"] in ("circle", "arc"):
                        circles.append((it["cs"][0], it["cs"][1], it["r"] * sc))
            except Exception:
                logger.debug(traceback.format_exc())
        return segs, circles

    def _dc_model(self, drw):
        """Model of the first view: its box extents (m) and hole diameters (m). Cached while the fix
        loop runs (the model doesn't change)."""
        cache = getattr(self, "_vi_cache", None)
        if cache is not None:
            if "_dc_model" not in cache:
                cache["_dc_model"] = self._dc_model_raw(drw)
            return cache["_dc_model"]
        return self._dc_model_raw(drw)

    def _dc_model_raw(self, drw):
        for v in self._views(drw):
            m = v.ReferencedDocument
            if m is None:
                continue
            ext, holes = [], []
            try:
                lo, hi = [1e9] * 3, [-1e9] * 3
                bodies = list(m.GetBodies2(0, True) or []) if _v(m, "GetType") == 1 else []
                for b in bodies:
                    bx = list(_v(b, "GetBodyBox"))
                    lo = [min(lo[i], bx[i]) for i in range(3)]
                    hi = [max(hi[i], bx[i + 3]) for i in range(3)]
                if bodies:
                    ext = [hi[i] - lo[i] for i in range(3)]
                    hs, _ = self._geo_holes(m)
                    holes = sorted({round(h["diameter_mm"] / 1000, 6) for h in hs if h.get("diameter_mm")})
            except Exception:
                logger.warning(f"drawing check: model read failed\n{traceback.format_exc()}")
            return m, ext, holes
        return None, [], []

    # ------------------------------------------------------------------ rules
    def _dc_item_problems(self, it, others, ctx):
        """Problems of one annotation against everything else: [(kind, other_name or None)]."""
        size, tb_box, segs, circles, outline = ctx
        out = []
        for b in it["boxes"]:
            if b[0] < 0.003 or b[1] < 0.003 or b[2] > size[0] - 0.003 or b[3] > size[1] - 0.003:
                out.append(("off_sheet", None))
            elif tb_box and _box_overlap(b, tb_box):
                out.append(("over_title_block", None))
            if any(_seg_hits_box(p, q, b) for p, q in segs) or any(_box_crosses_circle(b, c) for c in circles):
                out.append(("text_over_part", None))
        for o in others:
            if any(_box_overlap(b, d, 0.0002) for b in it["boxes"] for d in o["boxes"]):
                out.append(("text_overlap", o["name"]))
            if any(_seg_hits_box(p, q, b) for p, q in o["lines"] for b in it["boxes"]):
                out.append(("text_crosses_line", o["name"]))
        if it["kind"] == "dimension":
            # extension lines from a feature should leave the part by the nearest side, not run across it
            if outline and any(_inside_len(p, q, outline) > 0.75 * _extent_along(p, q, outline)
                               for p, q in it["lines"]):
                out.append(("line_over_part", None))
            # a linear dimension line on or hugging the outline reads as part of the part (Y14.2: 10 mm out)
            sp_ = _span(it) if outline and it.get("type") == 2 else None
            if sp_:
                for p, q in it["lines"]:
                    if (abs(q[0] - p[0]) >= abs(q[1] - p[1])) != (sp_[0] == 0) or math.dist(p, q) < 1e-4:
                        continue          # only segments along the measured direction: the dimension line
                    mx_, my_ = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
                    dx = max(outline[0] - mx_, 0, mx_ - outline[2])
                    dy = max(outline[1] - my_, 0, my_ - outline[3])
                    horiz = abs(q[0] - p[0]) >= abs(q[1] - p[1])
                    near = (dy < 0.005 and dx == 0 and horiz and
                            min(abs(my_ - outline[1]), abs(my_ - outline[3])) < 0.005) or \
                           (dx < 0.005 and dy == 0 and not horiz and
                            min(abs(mx_ - outline[0]), abs(mx_ - outline[2])) < 0.005)
                    if near:
                        out.append(("too_close", None))
                        break
            if outline and it["boxes"]:
                b = it["boxes"][0]
                dx = max(outline[0] - b[2], 0, b[0] - outline[2])
                dy = max(outline[1] - b[3], 0, b[1] - outline[3])
                if math.hypot(dx, dy) > 0.035:
                    out.append(("far_from_view", None))
        seen, uniq = set(), []
        for k in out:
            if k not in seen:
                seen.add(k)
                uniq.append(k)
        return uniq

    def _dc_skip(self, kind):
        """Record a rule check that raised instead of running (check_drawing reports checks_skipped)."""
        if not hasattr(self, "_dc_skipped") or self._dc_skipped is None:
            self._dc_skipped = set()
        self._dc_skipped.add(kind)

    def _dc_issues(self, drw):
        unit = self._lin_unit(drw)
        to_m = _UNIT_M.get(unit, 0.001)
        sheet = drw.GetCurrentSheet
        sw_, sh_ = (float(x) for x in list(sheet.GetProperties2)[5:7])
        items = self._dc_items(drw)
        views = [(v.Name, tuple(v.GetOutline)) for v in self._views(drw)]
        issues = []

        def add(kind, msg, names, where, fix):
            issues.append(_issue(kind, msg, names, where, fix))

        # title block region: the box around the sheet-format text near the bottom-right corner
        tb = [it for it in items if it["kind"] == "title_block"]
        tb_box = None
        tb_boxes = [b for it in tb for b in it["boxes"] if b[1] < sh_ * 0.4 and b[0] > sw_ * 0.4
                    and not (b[2] - b[0] < 0.005 and (b[1] < 0.012 or b[0] > sw_ - 0.012))]  # not zone labels
        if tb_boxes:
            tb_box = (min(b[0] for b in tb_boxes) - 0.003, 0, sw_, max(b[3] for b in tb_boxes) + 0.003)

        anns = [it for it in items if it["kind"] != "title_block"]
        segs, circles = self._dc_geometry(drw)
        outlines = dict(views)
        msgs = {"off_sheet": "text is off the sheet border", "over_title_block": "text is over the title block",
                "text_over_part": "text sits on the part's outline",
                "line_over_part": "dimension lines run across the part", "far_from_view": "is far from its view",
                "too_close": "dimension line is closer than 5 mm to the part",
                "text_crosses_line": "text is crossed by a line of"}
        fixes = {"off_sheet": "move it inside the border", "over_title_block": "move it out of the title block",
                 "text_over_part": "move the text off the part",
                 "line_over_part": "place it on the side of the view nearest its feature",
                 "far_from_view": "move it closer to its view", "text_overlap": "move one of them",
                 "too_close": "move the dimension line 10 mm out from the part",
                 "text_crosses_line": "move the text clear of the line"}
        pairs = set()
        for a in anns:
            ctx = ((sw_, sh_), tb_box, segs, circles, outlines.get(a["view"]))
            for kind, other in self._dc_item_problems(a, [o for o in anns if o is not a], ctx):
                if other:
                    key = (kind, a["name"], other) if kind == "text_crosses_line" else \
                        (kind,) + tuple(sorted((a["name"], other)))
                    if key in pairs:
                        continue
                    pairs.add(key)
                    names = [a["name"], other]
                    msg = f"{a['name']} {msgs[kind]} {other}" if kind == "text_crosses_line" else \
                        f"{a['name']} and {other} text overlap"
                else:
                    names, msg = [a["name"]], f"{a['name']} {msgs[kind]}"
                add(kind, msg, names, a["boxes"][0] if a["boxes"] else (0, 0, 0, 0), fixes[kind])

        # dimension lines crossing other dimensions' lines
        dims_ = [it for it in anns if it["kind"] == "dimension"]
        for i, a in enumerate(dims_):
            for c in dims_[i + 1:]:
                if a["view"] != c["view"]:
                    continue
                # extension lines may cross each other (Y14.5); a dimension line may not be crossed
                la, lc = _dim_line_flags(a), _dim_line_flags(c)
                if any(_seg_cross(p, q, u, w) and _seg_cross(u, w, p, q)
                       for (p, q), fa in zip(a["lines"], la) for (u, w), fc in zip(c["lines"], lc) if fa or fc):
                    add("lines_cross", f"{a['name']} and {c['name']} dimension lines cross", [a["name"], c["name"]],
                        a["boxes"][0] if a["boxes"] else (0, 0, 0, 0),
                        "put the shorter dimension closer to the part, or move one to another side")

        # closed loop: a chain of toleranced dimensions plus a toleranced overall (Y14.5 rule c)
        for (vn, ax), chain, lst in _chains(dims_):
            a, b = _span(chain[0])[1], _span(chain[-1])[2]
            for lo, hi, d in lst:
                if d in chain or abs(lo - a) > 1e-4 or abs(hi - b) > 1e-4:
                    continue
                if not _is_ref(d) and not any(_is_ref(c) for c in chain):
                    add("closed_chain", f"{d['name']} closes a loop with the chain "
                        f"{', '.join(c['name'] for c in chain)}: every link is toleranced",
                        [d["name"]] + [c["name"] for c in chain], d["boxes"][0] if d["boxes"] else (0, 0, 0, 0),
                        "show the overall (or one link) as a reference dimension in parentheses")

        # lettering at least 2.5 mm high (ISO 3098 / ASME Y14.2 minimum; title-block text not checked)
        for a in anns:
            hs = [h for h in a.get("heights") or [] if h > 0]
            if hs and min(hs) < 0.0024:
                add("small_text", f"{a['name']} text is {min(hs) * 1000:.1f} mm high", [a["name"]], a["boxes"][0],
                    "use at least 2.5 mm (0.10 in) lettering")

        vobjs = {v.Name: v for v in self._views(drw)}
        for vn, v in vobjs.items():
            # standard scales
            try:
                sc = float(_v(v, "ScaleDecimal") or 1)
                if sc > 0 and not any(abs(sc - k) / k < 0.002 for k in _STD_SCALES):
                    add("odd_scale", f"{vn} scale {_ratio(sc)} is not a standard scale", [vn],
                        dict(views).get(vn, (0, 0, 0, 0)), "use a standard scale such as 1:1, 1:2, 1:4, 1:5 or 2:1")
            except Exception:
                pass
            # every hole / round seen end-on should have a centre mark
            try:
                cent = {}
                for it in self._pd_view_items(v):
                    if it["kind"] == "circle":
                        cent.setdefault((round(it["cs"][0], 4), round(it["cs"][1], 4)), it["cs"])
                if cent:
                    marks = self._dc_center_marks(v)
                    miss = [c for c in cent.values() if not any(math.dist(c, m) < 0.0005 for m in marks)]
                    if miss:
                        add("no_center_mark", f"{vn}: {len(miss)} circle centre(s) without a centre mark", [vn],
                            (miss[0][0], miss[0][1], miss[0][0], miss[0][1]), "add centre marks (add_center_marks)")
            except Exception:
                logger.debug(traceback.format_exc())
                self._dc_skip("no_center_mark")   # the check did not run: reported, never a pass


        # ---- sheet, notes and format rules (ASME Y14.1 / Y14.100 / Y14.5)
        sz = sorted((round(sw_ * 1000, 1), round(sh_ * 1000, 1)))
        std = [(215.9, 279.4), (279.4, 431.8), (431.8, 558.8), (558.8, 863.6), (863.6, 1117.6),
               (210, 297), (297, 420), (420, 594), (594, 841), (841, 1189)]
        if not any(abs(sz[0] - a) <= 1 and abs(sz[1] - b) <= 1 for a, b in std):
            add("odd_sheet_size", f"sheet {sz[1]:g} x {sz[0]:g} mm is not a standard size", [], (0, 0, sw_, sh_),
                "use an ASME (A-E) or ISO (A4-A0) sheet")
        all_text = " ".join(_plain(t).upper() for it in items for t in it["texts"])
        if not re.search(r"UNIT|INCH|MILLIMET|DIMENSIONS ARE IN", all_text):
            add("no_units_note", "no units are stated on the sheet", [], (0, 0, 0, 0),
                "state the units in the title block or a note")
        # the standard note ("INTERPRET DIMENSIONS AND TOLERANCES PER ASME Y14.5") is not a tolerance block
        tol_text = re.sub(r"DIMENSIONS\s+AND\s+TOLERANCES\s+PER\s+(ASME\s+)?Y14\.5\S*", "", all_text)
        if "TOLERANC" not in tol_text:
            add("no_tolerance_block", "no general tolerance block or note", [], (0, 0, 0, 0),
                "add the general tolerances (title block or note)")
        if "Y14.5" not in all_text:
            add("no_standard_note", "no note names the governing standard", [], (0, 0, 0, 0),
                "add the note INTERPRET DIMENSIONS AND TOLERANCES PER ASME Y14.5-2018")
        for it in anns:
            if it["kind"] != "note":
                continue
            txt = " ".join(re.sub(r"<[^>]+>", "", t) for t in it["texts"])
            if re.search(r"[a-z]", txt):
                add("lowercase_note", f"{it['name']} is not in capitals", [it["name"]], it["boxes"][0],
                    "write notes in capital letters")
        for it in anns:
            txt = " ".join(_plain(t).upper() for t in it["texts"])
            w = re.search(r"\b(DRILL|REAM|MILL|BORE|PUNCH)\b", txt)
            if w:
                add("process_word", f"{it['name']} says {w.group(1)}: dimensions shouldn't name the process",
                    [it["name"]], it["boxes"][0], "state the size only, or mark the method NONMANDATORY")
        for d in dims_:
            txt = " ".join(_plain(t) for t in d["texts"])
            nums = re.findall(r"(?<![\w.])(\d*\.\d+)(?![\w])", txt)
            if unit == "inch" and any(n.startswith("0.") for n in nums):
                add("inch_format", f"{d['name']} shows a leading zero ({txt.strip()}) on an inch drawing",
                    [d["name"]], d["boxes"][0], "inch values are written .500, without the leading zero")
            if unit != "inch" and any(n.startswith(".") for n in nums):
                add("mm_format", f"{d['name']} has no leading zero ({txt.strip()}) on a mm drawing",
                    [d["name"]], d["boxes"][0], "mm values below 1 are written 0.5")
            if d["type"] not in _ORD and any(abs(math.sin(a)) > 0.02 or math.cos(a) < 0 for a in d.get("angles") or []):
                add("not_unidirectional", f"{d['name']} text is not horizontal", [d["name"]], d["boxes"][0],
                    "dimension text reads from the bottom of the sheet (unidirectional), never upside down")
        # nX counts against the model's holes
        try:
            m = self._dc_model(drw)[0]
            groups = self._geo_holes(m)[1] if m is not None and _v(m, "GetType") == 1 else []
            for d in dims_:
                txt = " ".join(_plain(t) for t in d["texts"])
                mc = re.match(r"\s*(\d+)\s*X\b", txt)
                nums = re.findall(r"(?<![\w.])(\d*\.\d+|\d+)(?![\w])", txt[mc.end():] if mc else "")
                if not mc or not nums:
                    continue
                dia = float(nums[0]) * to_m
                g = [g for g in groups if abs(g["diameter_mm"] / 1000 - dia) <= max(dia * 0.002, 3e-5)]
                if g and sum(x["count"] for x in g) != int(mc.group(1)):
                    add("count_mismatch", f"{d['name']} says {mc.group(1)}X but the model has "
                        f"{sum(x['count'] for x in g)} holes of that size", [d["name"]], d["boxes"][0],
                        "correct the count or the callout")
        except Exception:
            logger.debug(traceback.format_exc())
            self._dc_skip("count_mismatch")   # the check did not run: reported, never a pass

        for vn, v in vobjs.items():
            # projected views line up with their parent (third-angle positions)
            try:
                if int(_v(v, "Type")) == 4:
                    base = _v(v, "GetBaseView")
                    if base is not None:
                        a, b = tuple(v.GetOutline), tuple(base.GetOutline)
                        ca = ((a[0] + a[2]) / 2, (a[1] + a[3]) / 2)
                        cb = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
                        if abs(ca[0] - cb[0]) > 0.0005 and abs(ca[1] - cb[1]) > 0.0005:
                            add("view_misaligned", f"{vn} is not lined up with its parent {base.Name}", [vn], a,
                                "keep projected views aligned with the view they come from")
            except Exception:
                logger.debug(traceback.format_exc())
                self._dc_skip("view_misaligned")   # the check did not run: reported, never a pass
            # pictorial views carry no dimensions
            try:
                vd = self._view_dir(v)
                if sum(1 for c in vd if abs(c) > 1e-3) > 1:
                    n = sum(1 for d in dims_ if d["view"] == vn)
                    if n:
                        add("pictorial_dimension", f"{vn} is a pictorial view with {n} dimension(s)", [vn],
                            dict(views).get(vn, (0, 0, 0, 0)), "move those dimensions to an orthographic view")
            except Exception:
                logger.debug(traceback.format_exc())
                self._dc_skip("pictorial_dimension")   # the check did not run: reported, never a pass

        # title-block fields linked to properties that are empty (reported, not scored)
        for link, nm in self._dc_empty_fields(drw):
            add("empty_title_field", f"title block field {link} is empty", [nm], (0, 0, 0, 0),
                "fill it with set_title_block or set_custom_properties")

        # views
        for i, (na, oa) in enumerate(views):
            if oa[0] < 0 or oa[1] < 0 or oa[2] > sw_ or oa[3] > sh_:
                add("view_off_sheet", f"{na} runs off the sheet", [na], oa, "move the view or lower the scale")
            elif tb_box and _box_overlap(oa, tb_box, 0.001):
                add("over_title_block", f"{na} overlaps the title block", [na], oa, "move the view")
            for nb, ob in views[i + 1:]:
                if _box_overlap(oa, ob, 0.001):
                    add("view_overlap", f"{na} and {nb} overlap", [na, nb], oa, "move a view apart")

        # likely duplicates: same non-ordinate value and type in the same view
        dims = [it for it in anns if it["kind"] == "dimension"]
        seen = {}
        for d in dims:
            if d["type"] in _ORD or d["value"] is None or d["value"] < 1e-9:
                continue
            sp = _span(d) if d["type"] == 2 else None    # a width and a height of equal size aren't repeats
            key = (d["view"], d["type"], round(d["value"], 6), sp[0] if sp else None)
            if key in seen:
                add("duplicate", f"{d['name']} repeats {seen[key]['name']} ({d['value'] * 1000:.3f} mm)",
                    [seen[key]["name"], d["name"]], d["boxes"][0] if d["boxes"] else (0, 0, 0, 0),
                    "delete one unless both are needed")
            else:
                seen[key] = d

        # sizes the drawing shows: dimension values, ordinate spans, and numbers in callout text
        shown = set()
        ords = {}
        for d in dims:
            if d["value"] is not None:
                shown.add(round(d["value"], 5))
            if d["type"] in _ORD:
                ords.setdefault((d["view"], d["type"]), []).append(d["value"])
            for t in d["texts"]:
                for num in re.findall(r"(?<![\w.])(\d*\.\d+|\d+)(?![\w])", _plain(t)):
                    try:
                        shown.add(round(float(num) * to_m, 5))
                    except ValueError:
                        pass
        for vals in ords.values():
            shown.add(round(max(vals) - min(vals), 5))
            shown.add(round(max(vals), 5))
        shown |= self._dc_other_sheets_shown(drw, to_m)     # a multi-sheet drawing sizes things once

        def has(val, rel=0.002):
            tol = max(abs(val) * rel, 0.5 * (0.0254 / 1000 if unit == "inch" else 1e-5) + 2.6e-5)
            return any(abs(s - val) <= tol for s in shown)

        model, ext, holes = self._dc_model(drw)
        for vals in self._dc_hole_tables(drw, to_m).values():
            shown |= vals                         # a hole table row sizes its holes
        for k, e in enumerate(ext):
            if e > 1e-6 and not has(e):
                add("missing_extent", f"overall size {e * 1000:.3f} mm ({'XYZ'[k]}) has no dimension", [], (0, 0, 0, 0),
                    "add an overall dimension")
        for hd in holes:
            if not has(hd):
                add("missing_hole", f"hole Ø{hd * 1000:.3f} mm has no size dimension or callout", [], (0, 0, 0, 0),
                    "add a diameter dimension or hole callout")
        score = max(0, round(100 - sum(_PENALTY.get(i["kind"], 2) for i in issues), 1))
        return score, issues, items, (sw_, sh_), tb_box, views, (segs, circles)

    def _dc_other_sheets_shown(self, drw, to_m):
        """Sizes shown on the drawing's other sheets: dimension values, ordinate spans and the
        numbers in notes (callouts). Empty for a one-sheet drawing."""
        out = set()
        try:
            if int(drw.GetSheetCount) < 2:
                return out
            cur = drw.GetCurrentSheet.GetName
            import win32com.client as _wc
            num_re = r"(?<![\w.])(\d*\.\d+|\d+)(?![\w])"
            for vs in drw.GetViews or []:
                vs = [x if hasattr(x, "_oleobj_") else _wc.Dispatch(x) for x in vs]
                if not vs or vs[0].Name == cur:
                    continue
                for v in vs[1:]:
                    ords = []
                    dd = v.GetFirstDisplayDimension5
                    while dd is not None:
                        try:
                            val = dd.GetDimension2(0).SystemValue
                            out.add(round(abs(val), 5))
                            if int(dd.Type2) in _ORD:
                                ords.append(val)
                        except Exception:
                            pass
                        dd = dd.GetNext5
                    if ords:
                        out.add(round(max(ords) - min(ords), 5))
                    for n in v.GetNotes or []:
                        try:
                            for num in re.findall(num_re, _plain(str(n.GetText))):
                                out.add(round(float(num) * to_m, 5))
                        except Exception:
                            pass
        except Exception:
            logger.debug(traceback.format_exc())
        return out

    @staticmethod
    def _dc_disp(x):
        if hasattr(x, "_oleobj_") or hasattr(x, "Name"):
            return x
        import win32com.client as _wc
        return _wc.Dispatch(x)

    def _dc_view_sheets(self, drw):
        """{view name: sheet name} from the drawing's views per sheet; empty when unreadable."""
        out = {}
        try:
            for vs in drw.GetViews or []:
                vs = [self._dc_disp(x) for x in vs]
                if not vs:
                    continue
                for v in vs[1:]:
                    out[v.Name] = vs[0].Name
        except Exception:
            logger.debug(traceback.format_exc())
        return out

    def _dc_hole_table_list(self, drw, to_m):
        """Every hole table on every sheet: [{"sheet": sheet name or None, "rows": _parse_hole_table}]
        (SolidWorks keeps hole tables on the sheet, not on the view they were made from)."""
        found = []
        try:                                   # every sheet: a big table may sit on sheet 2
            for vs in drw.GetViews or []:
                try:
                    sv = self._dc_disp(vs[0])
                    found += [(sv.Name, t) for t in (sv.GetTableAnnotations or [])]
                except Exception:
                    pass
        except Exception:
            pass
        if not found:
            try:
                found = [(None, t) for t in (drw.GetFirstView.GetTableAnnotations or [])]
            except Exception:
                return []
        out = []
        for sheet, t in found:
            try:
                if int(t.Type) != 1:          # swTableAnnotation_HoleChart
                    continue
                nr, nc = int(t.RowCount), int(t.ColumnCount)
                cells = [[str(t.Text(r, c)) for c in range(nc)] for r in range(nr)]
                out.append({"sheet": sheet, "rows": _parse_hole_table(cells, to_m)})
            except Exception:
                logger.debug(traceback.format_exc())
        return out

    def _dc_hole_tables(self, drw, to_m):
        """Hole sizes (m) listed in the size column of the drawing's hole tables, as {"*": set()}."""
        nums = set()
        for t in self._dc_hole_table_list(drw, to_m):
            for r in t["rows"]:
                nums |= {round(v, 5) for v in r["sizes"]}
        return {"*": nums} if nums else {}

    def _dc_tabled_circles(self, drw, to_m, views):
        """{view name: set of sheet centres (rounded) that a hole table locates}. Each table's rows are
        matched by position to the circles of the views on its own sheet; the view where most rows
        land is the table's view, and only the circles matched there are located by it."""
        tables = self._dc_hole_table_list(drw, to_m)
        if not tables:
            return {}
        sheet_of = self._dc_view_sheets(drw)
        out = {}
        for t in tables:
            cands = []
            for v in views:
                if t["sheet"] is not None and sheet_of and sheet_of.get(v.Name) != t["sheet"]:
                    continue
                try:
                    circ = [(tuple(c["cs"][:2]), c.get("r")) for c in self._pd_view_items(v) if c["kind"] == "circle"]
                    sc = float(_v(v, "ScaleDecimal") or 1)
                except Exception:
                    continue
                idx, n = _match_table(t["rows"], circ, sc)
                if n:
                    cands.append((n, v.Name, {(round(circ[j][0][0], 4), round(circ[j][0][1], 4)) for j in idx}))
            if not cands:
                continue
            cands.sort(key=lambda c: -c[0])
            if len(cands) > 1 and cands[1][0] == cands[0][0]:
                continue                       # two views fit equally well: locate nothing
            out.setdefault(cands[0][1], set()).update(cands[0][2])
        return out

    # ------------------------------------------------------------------ final (held-back) rules
    def _dc_final_issues(self, drw, items):
        """Rules fix_drawing never optimises for, so a final check can't be gamed by moving text:
        - text_mismatch: a dimension whose displayed number is not the model value (overridden text)
        - unlocated_hole: a circle seen end-on with no dimension line lined up with its centre
          both ways. A hole table locates only the circles its rows land on, by position, in its own
          view; in a turned part's end view, circles concentric with the outline circle are exempt."""
        unit = self._lin_unit(drw)
        to_m = _UNIT_M.get(unit, 0.001)
        out = []

        def add(kind, msg, names, where, fix):
            out.append(_issue(kind, msg, names, where, fix))

        dims = [it for it in items if it["kind"] == "dimension"]
        for d in dims:
            if d["value"] is None or len(d["texts"]) != 1 or d["type"] not in (1, 2, 5, 6, 7, 8):
                continue
            nums = re.findall(r"(?<![\w.])(\d*\.\d+|\d+)(?![\w])", _plain(d["texts"][0]))
            if not nums:
                continue
            shown = nums[0]
            dec = len(shown.split(".")[1]) if "." in shown else 0
            if abs(float(shown) - d["value"] / to_m) > 0.5 * 10 ** -dec + 1e-9:
                add("text_mismatch", f"{d['name']} shows {shown} but the model is "
                    f"{d['value'] / to_m:.{max(dec, 3)}f} {unit}", [d["name"]], d["boxes"][0],
                    "remove the text override (edit_drawing_dimension)")

        for (vn, ax), chain, _ in _chains(dims):
            # Three or more in a row stack up. A pair (edge to first hole, then hole to hole) is the
            # house style and agrees with Y14.5; the old "any text has a decimal point" test flagged
            # every pair on an inch drawing.
            if len(chain) >= 3:
                add("chain_stackup", f"{vn}: {len(chain)} dimensions are chained end to end "
                    f"({', '.join(c['name'] for c in chain)}); their tolerances add up",
                    [c["name"] for c in chain], chain[0]["boxes"][0] if chain[0]["boxes"] else (0, 0, 0, 0),
                    "locate related features from one datum (baseline) unless the stack-up doesn't matter")

        views = self._views(drw)
        tabled = {}
        try:
            tabled = self._dc_tabled_circles(drw, to_m, views)
        except Exception:
            logger.debug(traceback.format_exc())
        for v in views:
            try:
                allc = [it for it in self._pd_view_items(v) if it["kind"] == "circle"]
                # a hole table locates (X/Y columns) the circles its rows land on in this view, and the
                # circles concentric with them (counterbores, countersinks)
                located = tabled.get(v.Name, set())
                circ = [c for c in allc if (round(c["cs"][0], 4), round(c["cs"][1], 4)) not in located]
                if not circ:
                    continue
                axis = self._dc_turned_axis(v, allc)    # a turned part's axis: its own datum
                lines = [ln for d in dims if d["view"] == v.Name for ln in d["lines"]]
                seen = set()
                for c in circ:
                    cx, cy = c["cs"][0], c["cs"][1]
                    key = (round(cx, 4), round(cy, 4))
                    if key in seen or (axis is not None and math.dist((cx, cy), axis) < 5e-4):
                        continue
                    seen.add(key)
                    vert = any(abs(p[0] - q[0]) < 1e-5 and abs(p[0] - cx) < 2e-4 for p, q in lines)
                    horz = any(abs(p[1] - q[1]) < 1e-5 and abs(p[1] - cy) < 2e-4 for p, q in lines)
                    if not (vert and horz):
                        add("unlocated_hole", f"{v.Name}: the circle at {_mm((cx, cy))} mm on the sheet is not "
                            f"located {'horizontally' if not vert else 'vertically'}", [v.Name], (cx, cy, cx, cy),
                            "add ordinate or linear dimensions to its centre")
            except Exception:
                logger.debug(traceback.format_exc())
                self._dc_skip("unlocated_hole")   # the check did not run: reported, never a pass
        return out

    def _dc_turned_axis(self, v, circles):
        """Sheet centre of a turned part's axis in an end view: the centre of the view's largest circle,
        when that circle is the part's outline (it spans most of the view). None otherwise, so a hole
        that merely sits at the middle of a plate is never exempt."""
        sized = [c for c in circles if c.get("r")]
        if not sized:
            return None
        big = max(sized, key=lambda c: c["r"])
        try:
            sc = float(_v(v, "ScaleDecimal") or 1)
            ol = tuple(v.GetOutline)
            span = min(ol[2] - ol[0], ol[3] - ol[1])
        except Exception:
            return None
        if span <= 0 or 2 * big["r"] * sc < 0.8 * span:
            return None
        return (big["cs"][0], big["cs"][1])

    @fast_call
    def check_drawing(self, render: bool = False, output_path: str = None, final: bool = False) -> Dict:
        """Rule check of the active drawing (see module doc). render: also save a PNG of the sheet.
        final: add the held-back rules (overridden dimension text, holes not located) for a last check."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            self._dc_skipped = set()
            score, issues, items, size, _, views, _ = self._dc_issues(drw)
            if final:
                extra = self._dc_final_issues(drw, items)
                issues += extra
                score = max(0, round(score - sum(_PENALTY.get(i["kind"], 2) for i in extra), 1))
            issues, reminders = _split(issues)
            data = {"score": score, "issues": issues, "reminders": reminders, "counts": {}, "sheet_mm": _mm(size),
                    "dimensions": sum(1 for i in items if i["kind"] == "dimension"),
                    "notes": sum(1 for i in items if i["kind"] == "note"), "views": len(views),
                    # benchmark scoring withholds credit from a non-final check and from skipped checks
                    "final": bool(final), "checks_skipped": sorted(self._dc_skipped)}
            for i in issues:
                data["counts"][i["kind"]] = data["counts"].get(i["kind"], 0) + 1
            if render:
                r = self.capture_view(views="sheet", output_path=output_path)
                data["image"] = (r.get("data") or {}).get("files", [None])[0]
            msg = f"Score {score}/100, {len(issues)} issue(s)" + (
                ": " + ", ".join(f"{n} {k}" for k, n in data["counts"].items()) if issues else "")
            return self._result(True, msg, SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"check drawing error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ------------------------------------------------------------------ fixing
    def _dc_refresh(self, it):
        hs = _Hs()
        it["boxes"], it["texts"], it["lines"] = self._dc_text_boxes(it["obj"] if it["kind"] == "dimension"
                                                                    else it["ann"], hs)
        it["heights"] = hs
        it["angles"] = list(hs.angles)

    def _dc_cost(self, it, others, ctx, p0, p):
        probs = self._dc_item_problems(it, others, ctx)
        return sum(_PENALTY.get(k, 2) for k, _ in probs) + math.dist(p0[:2], p[:2]) * 1.0, probs

    def _dc_move(self, it, position, *, trial=False):
        """Apply a text position and update the measured geometry only after readback."""
        ann = it["ann"]
        x, y = position[:2]
        z = position[2] if len(position) > 2 else 0
        if not ann.SetPosition2(x, y, z):
            if trial:
                return None
            raise RuntimeError(f"SolidWorks refused to move {it['name']}")
        actual = tuple(ann.GetPosition)
        if len(actual) < 2 or not all(math.isfinite(v) for v in actual[:2]):
            raise RuntimeError(f"Unreadable position for {it['name']}")
        if not trial and math.dist(actual[:2], (x, y)) > 1e-5:     # 10 um: SolidWorks rounds positions
            raise RuntimeError(f"Could not verify the new position of {it['name']}")
        self._dc_refresh(it)
        return actual

    def _dc_restore(self, it, original):
        try:
            unchanged = tuple(it["ann"].GetPosition) == tuple(original)
        except Exception:
            unchanged = False
        if unchanged:
            self._dc_refresh(it)
        else:
            self._dc_move(it, original)

    def _dc_relocate(self, it, others, ctx, deadline):
        """Try the text at spots around where it is; keep the spot with the fewest problems (then the
        shortest move). Returns the move (m) or None when nothing was better."""
        ann = it["ann"]
        p0 = list(ann.GetPosition)
        z = p0[2] if len(p0) > 2 else 0
        best_cost = self._dc_cost(it, others, ctx, p0, p0)[0]
        best = None
        cands = []
        for r in (0.003, 0.006, 0.009, 0.012, 0.016, 0.02, 0.025, 0.03, 0.04, 0.05):
            for k in range(8):
                a = k * math.pi / 4
                cands.append((r * math.cos(a), r * math.sin(a)))
        outline = ctx[4]
        if outline:      # the same gap on the opposite side of the view (dimension placed on the wrong side)
            gx = p0[0] - outline[2] if p0[0] > outline[2] else (outline[0] - p0[0] if p0[0] < outline[0] else None)
            gy = p0[1] - outline[3] if p0[1] > outline[3] else (outline[1] - p0[1] if p0[1] < outline[1] else None)
            for g in ((gx,) if gx is not None else ()) + (0.004, 0.008, 0.012, 0.016):
                if gx is None:
                    break
                nx = outline[0] - g if p0[0] > outline[2] else outline[2] + g
                cands.append((nx - p0[0], 0.0))
            for g in ((gy,) if gy is not None else ()) + (0.004, 0.008, 0.012, 0.016):
                if gy is None:
                    break
                ny = outline[1] - g if p0[1] > outline[3] else outline[3] + g
                cands.append((0.0, ny - p0[1]))
        if outline:      # straight back toward the view, for text that wandered off
            cx, cy = (outline[0] + outline[2]) / 2, (outline[1] + outline[3]) / 2
            d = math.hypot(cx - p0[0], cy - p0[1])
            if d > 0.03:
                for f in (0.3, 0.5, 0.6, 0.7):
                    cands.append(((cx - p0[0]) * f, (cy - p0[1]) * f))
        changed = False
        committed = False
        try:
            for dx, dy in cands:
                if time.monotonic() >= deadline:
                    return None
                position = (p0[0] + dx, p0[1] + dy, z)
                changed = True
                actual = self._dc_move(it, position, trial=True)
                if actual is None:
                    continue
                cost = self._dc_cost(it, others, ctx, p0, actual)[0]
                if cost < best_cost - 1e-9:
                    best_cost, best = cost, (actual[0] - p0[0], actual[1] - p0[1])
            if best is not None and time.monotonic() < deadline:
                self._dc_move(it, (p0[0] + best[0], p0[1] + best[1], z))
                committed = True
            else:
                best = None
        finally:
            if changed and not committed:
                self._dc_restore(it, p0)
        return best

    @fast_call
    def fix_drawing(self, passes: int = 3, render: bool = False, output_path: str = None,
                    budget_s: float = 120.0) -> Dict:
        self._vi_cache = {}
        self._circ_cache = {}
        try:
            return self._fix_drawing(passes, render, output_path, budget_s)
        finally:
            self._vi_cache = None

    def _fix_drawing(self, passes, render, output_path, budget_s) -> Dict:
        """Check, then move each flagged annotation's text to the nearby spot with the fewest problems
        (trying each spot in SolidWorks and measuring it), and check again; up to `passes` times. Only
        text positions change; missing dimensions and duplicates are reported for you to decide."""
        try:
            drw, err = self._active_drawing()
            if err:
                return err
            deadline = time.monotonic() + (max(0.0, float(budget_s)) if budget_s is not None else 1e9)
            history, moved = [], []
            out_of_time = False
            movable = {"text_overlap", "text_crosses_line", "off_sheet", "over_title_block", "text_over_part",
                       "line_over_part", "far_from_view", "too_close"}
            score, issues, items, size, tb_box, views, geo = self._dc_issues(drw)
            history.append(score)
            outlines = dict(views)

            # missing centre marks are added outright
            marked = []
            for iss in [i for i in issues if i["kind"] == "no_center_mark"]:
                if time.monotonic() >= deadline:
                    out_of_time = True
                    break
                r = self.add_center_marks(view=iss["items"][0])
                if r.get("success"):
                    marked.append(iss["items"][0])
            if marked:
                drw.ActivateSheet(drw.GetCurrentSheet.GetName)
                score, issues, items, size, tb_box, views, geo = self._dc_issues(drw)
                history.append(score)

            def snapshot():
                return {it["name"]: list(it["ann"].GetPosition) for it in items if it["kind"] != "title_block"}

            def pen(iss):
                # the score stops at 0: busy drawings are compared on the unclamped penalty
                # text moved onto the part reads worse than text touching a line: it costs double here
                return sum(_PENALTY.get(i["kind"], 0) * (2 if i["kind"] == "text_over_part" else 1) for i in iss)
            cur_pen = pen(issues)
            best = (-cur_pen, snapshot())
            for _ in range(max(0, int(passes))):
                todo = [i for i in issues if i["kind"] in movable]
                if not todo:
                    break
                by_name = {it["name"]: it for it in items}
                anns = [it for it in items if it["kind"] != "title_block"]
                # move the item with the most problems first; of a pair, the one with more problems
                count = {}
                for i in todo:
                    for nm in i["items"]:
                        if nm in by_name and by_name[nm]["kind"] != "title_block":
                            count[nm] = count.get(nm, 0) + 1
                changed = 0
                for nm in sorted(count, key=lambda n: -count[n]):
                    if time.monotonic() >= deadline:     # big drawings: stop moving, keep what helped
                        out_of_time = True
                        break
                    it = by_name[nm]
                    if not it["boxes"]:
                        continue
                    ctx = (size, tb_box, geo[0], geo[1], outlines.get(it["view"]))
                    others = [o for o in anns if o is not it]
                    if not self._dc_item_problems(it, others, ctx):
                        continue
                    before = list(it["ann"].GetPosition)
                    off = self._dc_relocate(it, others, ctx, deadline)
                    if time.monotonic() >= deadline:
                        if off:
                            self._dc_move(it, before)
                        out_of_time = True
                        break
                    if off:
                        # keep the move only if the whole drawing did not get worse
                        try:
                            r_ = self._dc_issues(drw)
                            new_score, new_pen = r_[0], pen(r_[1])
                        except Exception:
                            self._dc_move(it, before)
                            raise
                        if new_pen > cur_pen:
                            self._dc_move(it, before)
                            continue
                        score, cur_pen = new_score, new_pen
                        changed += 1
                        moved.append({"item": nm, "moved_mm": [round(off[0] * 1000, 1), round(off[1] * 1000, 1)]})
                drw.GraphicsRedraw2()
                score, issues, items, size, tb_box, views, geo = self._dc_issues(drw)
                history.append(score)
                cur_pen = pen(issues)
                if -cur_pen > best[0]:
                    best = (-cur_pen, snapshot())
                if not changed or out_of_time:
                    break
            if -cur_pen < best[0]:       # a later pass made it worse: put back the best positions
                for it in items:
                    pos = best[1].get(it["name"])
                    if pos:
                        self._dc_move(it, pos)
                drw.GraphicsRedraw2()
                score, issues, items, size, tb_box, views, geo = self._dc_issues(drw)
                history.append(score)
            issues, reminders = _split(issues)
            data = {"score": score, "scores": history, "moved": moved, "center_marks_added": marked,
                    "issues": issues, "reminders": reminders, "out_of_time": out_of_time}
            if render:
                r = self.capture_view(views="sheet", output_path=output_path)
                data["image"] = (r.get("data") or {}).get("files", [None])[0]
            return self._result(True, f"Score {history[0]} -> {score} after {len(history) - 1} pass(es), "
                                f"{len(moved)} move(s), {len(issues)} issue(s) left", SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"fix drawing error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
