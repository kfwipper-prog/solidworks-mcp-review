"""
Flat-pattern DXF checker (pure Python, reads the file with ezdxf; no SolidWorks)
--------------------------------------------------------------------------------
Reads a sheet-metal flat-pattern DXF the way a laser or punch shop would and reports:

* the outline: whether it is one closed loop (and where it is open), its width and height;
* cutouts inside it: how many, which are round holes (centre and diameter) and which are other
  shapes (slots, windows), plus loops that are not inside the outline at all;
* bend lines: the lines on the bend layer, and straight lines across the blank that sit on another
  layer (a shop reads those as a cut);
* the unit scale: the file's $INSUNITS, and, when an expected size is given, a blank that is 25.4,
  10 or 1000 times too big or too small;
* mirroring: when expected hole positions are given, whether the blank matches them as drawn,
  only turned (fine for cutting), or only mirrored (the part would be formed inside out).

Positions in the result are millimetres from the lower-left corner of the outline's bounding box.

Expected values (all optional, millimetres):

    {"width", "height", "cutouts": n, "holes": [{"x", "y", "d"}], "bend_lines": n,
     "bend_layer": "BEND" (exact name; default: any layer whose name contains "bend"),
     "units": "mm" | "inch" (what $INSUNITS should say), "tol": 0.1}

check_flat_dxf(path, expect) -> {"ok", "issues": [{"kind", "message"}], ...}; "ok" is False when
any issue is an error.
"""

import json
import math
import os
import re
from typing import Dict, List, Optional, Tuple

Pt = Tuple[float, float]

_INSUNITS_MM = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0, 13: 0.001}
_INSUNITS_NAME = {0: "unitless", 1: "inch", 2: "ft", 4: "mm", 5: "cm", 6: "m", 13: "micron"}
_UNIT_FACTORS = [(25.4, "inch drawn as mm (25.4x too big)"), (1 / 25.4, "mm drawn as inch (25.4x too small)"),
                 (1000.0, "1000x too big (m read as mm)"), (0.001, "1000x too small (mm read as m)"),
                 (10.0, "10x too big (cm/mm mix-up)"), (0.1, "10x too small (cm/mm mix-up)")]
_SKIP_TYPES = {"TEXT", "MTEXT", "DIMENSION", "ATTRIB", "ATTDEF", "HATCH", "POINT", "LEADER", "MULTILEADER",
               "MLEADER", "SOLID", "3DFACE", "IMAGE", "WIPEOUT", "VIEWPORT", "TOLERANCE", "XLINE", "RAY"}
_SEVERITY = {"cannot_read": "error", "no_outline": "error", "open_outline": "error", "stray_loop": "error",
             "nested_loop": "warning", "cutout_count": "error", "hole_missing": "error", "hole_extra": "error",
             "mirrored": "error", "turned": "info", "unit_scale": "error", "units_header": "warning",
             "size": "error", "bend_count": "error", "bend_wrong_layer": "error", "bend_layer_not_line": "warning",
             "bend_not_across": "warning", "unitless": "info"}


# ---------------------------------------------------------------- geometry helpers
def _close(a: Pt, b: Pt, tol: float) -> bool:
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def _area(poly: List[Pt]) -> float:
    s = 0.0
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        s += x1 * y2 - x2 * y1
    return s / 2


def _bbox(poly: List[Pt]) -> Tuple[float, float, float, float]:
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _inside(p: Pt, poly: List[Pt]) -> bool:
    x, y = p
    n, inside = len(poly), False
    for i in range(n):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if xi > x:
                inside = not inside
    return inside


def _seg_dist(p: Pt, a: Pt, b: Pt) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _on_boundary(p: Pt, poly: List[Pt], tol: float) -> bool:
    return any(_seg_dist(p, a, b) <= tol for a, b in zip(poly, poly[1:] + poly[:1]))


def _interior_point(poly: List[Pt]) -> Pt:
    """A point inside a simple polygon (centroid when that is inside, else a point just inside an edge)."""
    a = _area(poly)
    if abs(a) > 1e-12:
        cx = sum((x1 + x2) * (x1 * y2 - x2 * y1) for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]))
        cy = sum((y1 + y2) * (x1 * y2 - x2 * y1) for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]))
        c = (cx / (6 * a), cy / (6 * a))
        if _inside(c, poly):
            return c
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        L = math.hypot(x2 - x1, y2 - y1)
        if L < 1e-9:
            continue
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        nx, ny = -(y2 - y1) / L, (x2 - x1) / L
        for s in (1e-4, -1e-4):
            q = (mx + nx * s * max(L, 1), my + ny * s * max(L, 1))
            if _inside(q, poly):
                return q
    return poly[0]


def _circle_fit(poly: List[Pt], tol: float) -> Optional[Tuple[Pt, float]]:
    """(centre, radius) when the closed loop is a circle within tol, else None."""
    if len(poly) < 8:
        return None
    x0, y0, x1, y1 = _bbox(poly)
    c = ((x0 + x1) / 2, (y0 + y1) / 2)
    rs = [math.hypot(p[0] - c[0], p[1] - c[1]) for p in poly]
    r = sum(rs) / len(rs)
    if r > tol and max(abs(v - r) for v in rs) <= max(tol, r * 0.002) and abs((x1 - x0) - (y1 - y0)) <= 2 * tol:
        return c, r
    return None


# ---------------------------------------------------------------- reading
class _Piece:
    __slots__ = ("pts", "layer", "kind", "circle")

    def __init__(self, pts, layer, kind, circle=None):
        self.pts, self.layer, self.kind, self.circle = pts, layer, kind, circle


def _entities(layout_or_block, depth=0):
    for e in layout_or_block:
        t = e.dxftype()
        if t == "INSERT":
            if depth > 8:
                continue
            try:
                yield from _entities(list(e.virtual_entities()), depth + 1)
            except Exception:
                continue
        else:
            yield e


def _read(path: str, flat: float):
    import ezdxf
    from ezdxf import path as ezpath

    doc = ezdxf.readfile(path)
    # ezdxf fills in a default $INSUNITS (metres) when the file has none (every R12 file): only
    # trust the value when the file itself writes it
    with open(path, "rb") as fh:
        has_units = b"$INSUNITS" in fh.read()
    insunits = int(doc.header.get("$INSUNITS", 0) or 0) if has_units else 0
    pieces: List[_Piece] = []
    skipped: Dict[str, int] = {}
    for e in _entities(doc.modelspace()):
        t = e.dxftype()
        layer = str(e.dxf.get("layer", "0"))
        if t in _SKIP_TYPES:
            skipped[t] = skipped.get(t, 0) + 1
            continue
        if t == "CIRCLE":
            c = e.ocs().to_wcs(e.dxf.center)
            r = float(e.dxf.radius)
            n = 72
            pts = [(c.x + r * math.cos(2 * math.pi * k / n), c.y + r * math.sin(2 * math.pi * k / n)) for k in range(n)]
            pieces.append(_Piece(pts, layer, "closed", circle=((c.x, c.y), r)))
            continue
        try:
            p = ezpath.make_path(e)
        except Exception:
            skipped[t] = skipped.get(t, 0) + 1
            continue
        pts = [(v.x, v.y) for v in p.flattening(flat)]
        if len(pts) < 2:
            continue
        closed = len(pts) > 2 and _close(pts[0], pts[-1], flat)
        if closed:
            pts = pts[:-1]
        pieces.append(_Piece(pts, layer, "closed" if closed else "open"))
    return pieces, insunits, skipped


def _chain(pieces: List[_Piece], tol: float) -> Tuple[List[List[Pt]], List[List[Pt]]]:
    """Join open pieces end to end. Returns (closed loops, open chains)."""
    chains = [list(p.pts) for p in pieces]
    closed: List[List[Pt]] = []
    changed = True
    while changed:
        changed = False
        for i in range(len(chains)):
            a = chains[i]
            if a is None:
                continue
            if len(a) > 2 and _close(a[0], a[-1], tol):
                closed.append(a[:-1])
                chains[i] = None
                changed = True
                continue
            for j in range(len(chains)):
                b = chains[j]
                if j == i or b is None:
                    continue
                if _close(a[-1], b[0], tol):
                    a = a + b[1:]
                elif _close(a[-1], b[-1], tol):
                    a = a + b[::-1][1:]
                elif _close(a[0], b[-1], tol):
                    a = b + a[1:]
                elif _close(a[0], b[0], tol):
                    a = b[::-1] + a[1:]
                else:
                    continue
                chains[i], chains[j] = a, None
                changed = True
                break
    return closed, [c for c in chains if c is not None]


# ---------------------------------------------------------------- the check
def _load_expect(expect) -> Dict:
    if expect is None or expect == "":
        return {}
    if isinstance(expect, str):
        s = expect.strip()
        if os.path.exists(s):
            with open(s, "r", encoding="utf-8") as fh:
                return json.load(fh)
        return json.loads(s)
    if not isinstance(expect, dict):
        raise ValueError("expect must be an object, its JSON text or a .json path")
    return dict(expect)


def _transforms(W: float, H: float):
    """The 8 ways a W x H blank can lie: name, whether it is a mirror image, the size it then has,
    and the map of an expected (x, y) to where it then sits."""
    return [
        ("as drawn", False, (W, H), lambda x, y: (x, y)),
        ("turned 180", False, (W, H), lambda x, y: (W - x, H - y)),
        ("turned 90", False, (H, W), lambda x, y: (H - y, x)),
        ("turned 270", False, (H, W), lambda x, y: (y, W - x)),
        ("mirrored left-right", True, (W, H), lambda x, y: (W - x, y)),
        ("mirrored top-bottom", True, (W, H), lambda x, y: (x, H - y)),
        ("mirrored across the diagonal", True, (H, W), lambda x, y: (y, x)),
        ("mirrored across the other diagonal", True, (H, W), lambda x, y: (H - y, W - x)),
    ]


def _match_holes(exp: List[Dict], got: List[Dict], tol: float, fn) -> Tuple[int, List[Dict], List[Dict]]:
    left = list(got)
    missing = []
    for h in exp:
        x, y = fn(float(h["x"]), float(h["y"]))
        d = float(h.get("d", 0) or 0)
        best = None
        for g in left:
            if abs(g["x"] - x) <= tol and abs(g["y"] - y) <= tol and (not d or abs(g["d"] - d) <= tol):
                dist = math.hypot(g["x"] - x, g["y"] - y)
                if best is None or dist < best[0]:
                    best = (dist, g)
        if best is None:
            missing.append(h)
        else:
            left.remove(best[1])
    return len(exp) - len(missing), missing, left


def check_flat_dxf(path: str, expect=None, unit: Optional[str] = None) -> Dict:
    """Check a flat-pattern DXF (see the module docstring). `unit` ("mm"/"inch") says how to read a
    file whose $INSUNITS is unset (default mm)."""
    issues: List[Dict] = []

    def add(kind, msg, **extra):
        issues.append(dict({"kind": kind, "severity": _SEVERITY.get(kind, "warning"), "message": msg}, **extra))

    try:
        exp = _load_expect(expect)
    except Exception as e:
        return {"ok": False, "issues": [{"kind": "bad_expect", "severity": "error",
                                         "message": f"Could not read the expected values: {e}"}]}
    tol = float(exp.get("tol", 0.1) or 0.1)
    try:
        import ezdxf  # noqa: F401
    except ImportError:
        return {"ok": False, "issues": [{"kind": "cannot_read", "severity": "error",
                                         "message": "The DXF checker needs the ezdxf package: pip install ezdxf"}]}
    if not path or not os.path.isfile(path):
        return {"ok": False, "issues": [{"kind": "cannot_read", "severity": "error",
                                         "message": f"No DXF file at {path!r}"}]}
    try:
        # read once coarsely to learn the scale, then flatten curves at ~0.01 mm
        pieces, insunits, skipped = _read(path, 0.01)
        to_mm = _INSUNITS_MM.get(insunits)
        if to_mm is None:
            to_mm = 25.4 if (unit or "").lower() in ("inch", "in") else 1.0
            add("unitless", f"$INSUNITS is {_INSUNITS_NAME.get(insunits, insunits)}: read as "
                f"{'inch' if to_mm == 25.4 else 'mm'}")
        if to_mm != 1.0:
            pieces, _, _ = _read(path, 0.01 / to_mm)
    except Exception as e:
        return {"ok": False, "issues": [{"kind": "cannot_read", "severity": "error",
                                         "message": f"Could not read {os.path.basename(path)}: {e}"}]}

    for p in pieces:
        p.pts = [(x * to_mm, y * to_mm) for x, y in p.pts]
        if p.circle:
            (cx, cy), r = p.circle
            p.circle = ((cx * to_mm, cy * to_mm), r * to_mm)

    want_units = (exp.get("units") or "").lower()
    if want_units in ("in", "inch"):
        want_units = "inch"
    if want_units and _INSUNITS_NAME.get(insunits) not in (want_units,):
        add("units_header", f"$INSUNITS says {_INSUNITS_NAME.get(insunits, insunits)}, expected {want_units}")

    bend_name = exp.get("bend_layer")
    bend_re = None if bend_name else re.compile("bend", re.I)

    def is_bend_layer(name):
        return name == bend_name if bend_name else bool(bend_re.search(name))

    bend_pieces = [p for p in pieces if is_bend_layer(p.layer)]
    cut_pieces = [p for p in pieces if not is_bend_layer(p.layer)]

    gap = max(0.01, min(tol / 2, 0.05))
    circles = [p for p in cut_pieces if p.circle]
    closed, open_chains = _chain([p for p in cut_pieces if not p.circle and p.kind == "open"], gap)
    closed += [p.pts for p in cut_pieces if not p.circle and p.kind == "closed"]
    loops = [{"pts": c, "circle": _circle_fit(c, tol)} for c in closed] + \
        [{"pts": p.pts, "circle": p.circle} for p in circles]
    loops = [lp for lp in loops if abs(_area(lp["pts"])) > 1e-9]

    result: Dict = {"file": os.path.basename(path), "units": _INSUNITS_NAME.get(insunits, str(insunits)),
                    "skipped_entities": skipped}
    if not loops:
        if open_chains:
            ends = [(round(c[0][0], 3), round(c[0][1], 3)) for c in open_chains[:5]]
            add("open_outline", f"The outline is not closed: {len(open_chains)} open chain(s), starting near {ends}")
        add("no_outline", "No closed outline found")
        result.update(ok=False, issues=issues)
        return result

    outline = max(loops, key=lambda lp: abs(_area(lp["pts"])))
    opts = outline["pts"]
    x0, y0, x1, y1 = _bbox(opts)
    W, H = x1 - x0, y1 - y0

    def rel(p):
        return (round(p[0] - x0, 4), round(p[1] - y0, 4))

    # open chains: across the blank and straight = a bend line on the wrong layer; else a gap
    wrong_bends = []
    for c in open_chains:
        straight = len(c) == 2 or all(_seg_dist(q, c[0], c[-1]) <= gap for q in c)
        if straight and _on_boundary(c[0], opts, tol) and _on_boundary(c[-1], opts, tol):
            wrong_bends.append(c)
        else:
            add("open_outline", f"A cut line is open from {rel(c[0])} to {rel(c[-1])} (mm from the blank's "
                "lower-left corner): the outline or a cutout is not closed")

    cutouts, holes, shapes = [], [], []
    for lp in loops:
        if lp is outline:
            continue
        ip = lp["circle"][0] if lp["circle"] else _interior_point(lp["pts"])
        if not _inside(ip, opts):
            add("stray_loop", f"A closed shape at {rel(ip)} is outside the outline")
            continue
        cutouts.append(lp)
    for lp in cutouts:
        ip = lp["circle"][0] if lp["circle"] else _interior_point(lp["pts"])
        if any(o is not lp and abs(_area(o["pts"])) > abs(_area(lp["pts"])) and _inside(ip, o["pts"])
               for o in cutouts):
            add("nested_loop", f"A closed shape at {rel(ip)} sits inside another cutout")
        if lp["circle"]:
            (cx, cy), r = lp["circle"]
            x, y = rel((cx, cy))
            holes.append({"x": x, "y": y, "d": round(2 * r, 4)})
        else:
            bx0, by0, bx1, by1 = _bbox(lp["pts"])
            x, y = rel(((bx0 + bx1) / 2, (by0 + by1) / 2))
            shapes.append({"x": x, "y": y, "width": round(bx1 - bx0, 4), "height": round(by1 - by0, 4)})
    holes.sort(key=lambda h: (h["y"], h["x"]))
    shapes.sort(key=lambda s: (s["y"], s["x"]))

    bends = []
    for p in bend_pieces:
        a, b = p.pts[0], p.pts[-1]
        straight = all(_seg_dist(q, a, b) <= gap for q in p.pts) and p.kind == "open"
        if not straight:
            add("bend_layer_not_line", f"Layer {p.layer} holds a shape that is not a straight line near {rel(a)}")
            continue
        across = _on_boundary(a, opts, tol) and _on_boundary(b, opts, tol)
        if not across:
            add("bend_not_across", f"The bend line from {rel(a)} to {rel(b)} does not run edge to edge")
        horiz = abs(b[0] - a[0]) >= abs(b[1] - a[1])
        bends.append({"layer": p.layer, "from": rel(a), "to": rel(b),
                      "direction": "horizontal" if horiz else "vertical",
                      "at": round((a[1] + b[1]) / 2 - y0 if horiz else (a[0] + b[0]) / 2 - x0, 4)})
    for c in wrong_bends:
        layer = next((p.layer for p in cut_pieces if p.kind == "open" and
                      (_close(p.pts[0], c[0], gap) or _close(p.pts[-1], c[0], gap))), "?")
        want = f"layer {bend_name}" if bend_name else "a bend layer"
        add("bend_wrong_layer", f"A straight line across the blank from {rel(c[0])} to {rel(c[-1])} is on "
            f"layer {layer}, not {want}: a shop would cut it", layer=layer)

    result.update(outline={"closed": True, "width": round(W, 4), "height": round(H, 4),
                           "layer": next((p.layer for p in cut_pieces if p.pts and _on_boundary(p.pts[0], opts, gap)),
                                         None)},
                  cutouts=len(cutouts), holes=holes, other_cutouts=shapes, bend_lines=bends)

    # ---- expectations
    scale = 1.0
    eW, eH = exp.get("width"), exp.get("height")
    if eW and eH:
        eW, eH = float(eW), float(eH)
        fits = [(sz, sw) for sz, sw in (((eW, eH), False), ((eH, eW), True))
                if abs(W - sz[0]) <= tol and abs(H - sz[1]) <= tol]
        if not fits:
            for f, why in _UNIT_FACTORS:
                if any(abs(W - sz[0] * f) <= tol * f and abs(H - sz[1] * f) <= tol * f
                       for sz in ((eW, eH), (eH, eW))):
                    add("unit_scale", f"The blank is {W:g} x {H:g} mm for an expected {eW:g} x {eH:g} mm: {why}",
                        factor=f)
                    scale = f
                    break
            else:
                add("size", f"The blank is {W:g} x {H:g} mm, expected {eW:g} x {eH:g} mm")
    if "cutouts" in exp and int(exp["cutouts"]) != len(cutouts):
        add("cutout_count", f"{len(cutouts)} cutout(s) inside the outline, expected {int(exp['cutouts'])}")
    if "bend_lines" in exp and int(exp["bend_lines"]) != len(bends):
        add("bend_count", f"{len(bends)} bend line(s) on the bend layer, expected {int(exp['bend_lines'])}")

    if exp.get("holes"):
        got = [{"x": h["x"] / scale, "y": h["y"] / scale, "d": h["d"] / scale} for h in holes]
        gW, gH = W / scale, H / scale
        best = None
        for name, mirror, size, fn in _transforms(*(float(exp["width"]), float(exp["height"]))
                                                  if eW and eH else (gW, gH)):
            if abs(size[0] - gW) > tol or abs(size[1] - gH) > tol:
                continue
            n, missing, extra = _match_holes(exp["holes"], got, tol, fn)
            key = (n, not mirror, name == "as drawn")
            if best is None or key > best[0]:
                best = (key, name, mirror, missing, extra)
        if best is None:
            add("hole_missing", "Hole positions not checked: the blank's size does not match the expected size")
        else:
            _, name, mirror, missing, extra = best
            full = not missing
            if full and mirror:
                add("mirrored", f"The holes match only when the blank is {name}: the flat pattern is a mirror "
                    "image (the part would be formed inside out)")
            elif full and name != "as drawn":
                add("turned", f"The holes match with the blank {name} (fine for cutting)")
            for h in missing:
                add("hole_missing", f"No Ø{float(h.get('d', 0) or 0):g} hole at ({float(h['x']):g}, {float(h['y']):g})"
                    + (f" (checked with the blank {name})" if name != "as drawn" else ""))
            for g in extra:
                add("hole_extra", f"An extra Ø{g['d'] * scale:g} hole at ({g['x'] * scale:g}, {g['y'] * scale:g})")
            result["orientation"] = name

    result["issues"] = issues
    result["ok"] = not any(i["severity"] == "error" for i in issues)
    return result
