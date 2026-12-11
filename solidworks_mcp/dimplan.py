"""
Dimension planner (pure Python, no SolidWorks)
----------------------------------------------
Decides WHAT a part drawing dimensions and roughly WHERE, the way an experienced designer does,
so partdrawing.py only has to place what was decided. Design: the Dec 10 auto-dimensioning report
(project doc "Smarter auto-dimensioning", algorithm section P1).

    plan = plan_dimensions(observed, spec=None, features=None, style="house", datums=None)

observed: dict keyed by read-only tool name, each value the tool's whole result
({"success": ..., "data": {...}}) or just its data, as in spec.py:

    analyze_part        envelope, bbox, hole groups (centres, thru, counterbore, bolt circle), OD
    recognize_holes     holes in mm (used when analyze_part has no hole groups)
    list_faces          planar faces (datum scoring, steps), cylinders (fillets, turned steps),
                        hole faces (to tell partial arcs from real holes)
    get_mass_properties bounding box fallback

spec: an optional part-spec@1 dict (spec.py). Its slots, pockets, chamfers and feature ids are
used; its holes only name the observed hole groups. features: optional extra features in model
mm, e.g. pockets from partdrawing._pd_pockets:

    {"id": "P1", "type": "pocket" | "slot" | "notch" | "boss" | "groove",
     "center": [x, y, z], "axis": "+z" (open side / normal), "size": {"x": 20, "y": 12},
     "depth": 4, "width": 8 (slots), "length_axis": "x" (slots)}

The method:
 1. Part class: turned (an outer diameter bounds the part), plate (thickness < 20 % of the
    smaller side) or prismatic.
 2. Functional datums: A = largest flat face on the envelope (bonus when hole axes run through
    it), B / C = the perpendicular envelope faces with the longest edges. Turned parts: the axis
    plus the largest face square to it. Two candidates within 10 % -> a question for the user.
 3. Requirements: every feature gets one size and one location per axis.
 4. Per-axis spanning tree over feature levels: forced overall and size edges first (a forced
    edge that closes a loop becomes REF or is dropped), then pattern pitch (cost 1), then
    datum-to-feature (cost 2). Every level is reached exactly once, so there is no redundancy and
    no size has to be found by subtraction.
 5. Scheme per stack: baseline (default); equal pitch -> "nX pitch"; >= ordinate_min_locations
    datum locations in one axis on a plate -> ordinate with horizontal text; >= hole_table
    thresholds on one face -> tagged hole table, and those holes leave the tree.
 6. Views: main view looks along datum A's normal (turned: profile view with the axis
    horizontal); each dimension goes where its feature is true shape, never to a hidden edge.
 7. Placement: per view side, shortest dimension nearest; row i at first_row_mm + i * row_gap_mm
    (sheet mm); dimensions whose spans don't overlap share a row.
 8. Self-check: dimrules.check_plan runs the DM1-DM16 rules on the plan itself.

Output (schema solidworks-mcp/dim-plan@1): views, datums, dimensions, callouts, hole_tables,
notes, questions, warnings, a "model" section the checker uses, and self_check.
"""

import copy
import math
from typing import Dict, List, Optional

from . import drawstyle

SCHEMA = "solidworks-mcp/dim-plan@1"
AX = "xyz"
TOL = 0.01            # mm: levels closer than this are the same level
DEG = "°"
DIA = "Ø"
DEPTH = "↧"           # ASME depth symbol; SolidWorks token <HOLE-DEPTH>
CBORE = "⌴"           # counterbore symbol; SolidWorks token <HOLE-SPOT>

# ------------------------------------------------------------------ style profiles
# house is the house style learned from the maintainer's own drawings (drawstyle.py, docs/HOUSE_STYLE.md);
# report_defaults is the Dec 10 report's placeholder profile, kept for comparison.
STYLES = {
    "house": copy.deepcopy(drawstyle.HOUSE_STYLE),
    "report_defaults": copy.deepcopy(drawstyle.REPORT_DEFAULTS),
}
_OLD_SIDES = {"main": {"horizontal": "top", "vertical": "right"},
              "above": {"horizontal": "top", "vertical": "left"},
              "right": {"horizontal": "bottom", "vertical": "right"}}


def get_style(style=None) -> Dict:
    """A style profile: a name from STYLES, a dict of overrides on house, or None (house)."""
    if isinstance(style, dict):
        base = STYLES.get(style.get("name", "house"), STYLES["house"])
        out = copy.deepcopy(base)
        out.update({k: v for k, v in style.items() if k != "name"})
        out["name"] = style.get("name", "house")
        return out
    name = style or "house"
    if name not in STYLES:
        raise ValueError(f"unknown style {name!r}; known: {sorted(STYLES)}")
    out = copy.deepcopy(STYLES[name])
    out["name"] = name
    return out


# ------------------------------------------------------------------ small helpers
def _data(observed, key):
    v = (observed or {}).get(key)
    if isinstance(v, dict) and "data" in v and ("success" in v or "message" in v):
        if v.get("success") is False:
            return None
        return v.get("data")
    return v


def _principal(vec, tol=1e-3):
    """(axis index, sign) of a principal direction, else None."""
    if vec is None:
        return None
    if isinstance(vec, str):
        s = vec.strip().lower()
        sign = -1 if s.startswith("-") else 1
        s = s.lstrip("+-")
        return (AX.index(s), sign) if s in AX else None
    v = [float(c) for c in vec]
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    v = [c / n for c in v]
    for i in range(3):
        if abs(abs(v[i]) - 1) < tol:
            return i, (1 if v[i] > 0 else -1)
    return None


def _close(a, b, tol=TOL):
    return abs(a - b) <= tol


def fmt_value(v_mm, unit="mm") -> str:
    """Y14.5 number format: mm without trailing zeros (6.6, 10), inch 3 places without the
    leading zero (.250)."""
    return drawstyle.fmt_number(v_mm, unit)


def _nx(n):
    return f"{n}X " if n > 1 else ""


# ------------------------------------------------------------------ part model
class _Part:
    """Everything the planner knows about the part, in model mm."""

    def __init__(self):
        self.unit = "mm"
        self.lo = [0.0, 0.0, 0.0]
        self.hi = [0.0, 0.0, 0.0]
        self.planes = []          # {axis, sign, level, area, point}
        self.cylinders = []       # convex cylinders: {dia, axis, center, point, length}
        self.hole_faces = []      # concave cylinder faces from list_faces
        self.holes = []           # hole groups (see _holes_from_*)
        self.features = []        # slots, pockets, steps, ... (generic form)
        self.chamfers = []
        self.fillets = []
        self.turned = None        # {axis, dia, center}
        self.spec_steps = []      # spec step ids and diameters
        self.spec_threads = {}    # spec feature id -> thread feature
        self.cls = "prismatic"
        self.warnings = []
        self.notes = []

    @property
    def size(self):
        return [self.hi[i] - self.lo[i] for i in range(3)]


_UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "inch": 25.4, "in": 25.4, "ft": 304.8}


def _mm_per(unit) -> float:
    """mm per unit of a tool's reported `unit` (the tools accept mm, cm, m, inch / in, ft)."""
    return _UNIT_MM.get(str(unit or "mm").strip().lower(), 1.0)


def _is_inch(unit) -> bool:
    return str(unit or "").strip().lower() in ("inch", "in")


def _read_envelope(p: _Part, observed):
    ap = _data(observed, "analyze_part") or {}
    mp = _data(observed, "get_mass_properties") or {}
    if ap.get("bbox_min") is not None and ap.get("bbox_max") is not None:
        k = _mm_per(ap.get("unit"))
        p.unit = "inch" if _is_inch(ap.get("unit")) else "mm"
        p.lo = [float(v) * k for v in ap["bbox_min"]]
        p.hi = [float(v) * k for v in ap["bbox_max"]]
        return True
    bb = mp.get("bounding_box") or {}
    if bb.get("min") is not None and bb.get("max") is not None:
        k = _mm_per(mp.get("unit"))
        p.unit = "inch" if _is_inch(mp.get("unit")) else "mm"
        p.lo = [float(v) * k for v in bb["min"]]
        p.hi = [float(v) * k for v in bb["max"]]
        return True
    size, k = ap.get("size"), _mm_per(ap.get("unit"))
    if not size:      # import_step reports size_mm: already mm whatever analyze_part's unit
        size, k = (_data(observed, "import_step") or {}).get("size_mm"), 1.0
    if size:
        p.lo = [0.0, 0.0, 0.0]
        p.hi = [float(v) * k for v in size]
        p.warnings.append("no bounding box position in the observations: levels measured from 0")
        return True
    return False


def _read_faces(p: _Part, observed):
    lf = _data(observed, "list_faces") or {}
    for f in lf.get("faces") or []:
        kind = f.get("kind")
        if kind == "plane":
            pr = _principal(f.get("normal"))
            if pr and f.get("point_mm") is not None:
                i, s = pr
                p.planes.append({"axis": i, "sign": s, "level": float(f["point_mm"][i]),
                                 "area": float(f.get("area_mm2") or 0), "point": [float(c) for c in f["point_mm"]]})
        elif kind in ("cylinder", "hole") and f.get("diameter_mm"):
            rec = {"dia": float(f["diameter_mm"]), "axis": _principal(f.get("axis")),
                   "center": [float(c) for c in (f.get("center_mm") or [0, 0, 0])],
                   "point": [float(c) for c in (f.get("point_mm") or f.get("center_mm") or [0, 0, 0])],
                   "length": float(f.get("length_mm") or 0), "area": float(f.get("area_mm2") or 0)}
            (p.cylinders if kind == "cylinder" else p.hole_faces).append(rec)


def _callout(h, unit, depth_symbol=True, style=None):
    """Hole callout text. style (a house-style profile) sets the decimal places, THRU wording,
    the tap drill line and the MIN qualifier on thread depth; None keeps the plain Y14.5 form."""
    st = style or {}

    def num(v, role):
        return drawstyle.fmt_number(v, unit, drawstyle.decimals(style, unit, role))
    n = h["count"]
    thru = " " + st.get("thru_text", "THRU")
    dp = (lambda v: f" {DEPTH} {num(v, 'depth')}") if depth_symbol else (lambda v: f" X {num(v, 'depth')} DEEP")
    size = f"{DIA}{num(h['dia'], 'hole_size')}"
    if h.get("tol"):
        size = f"{DIA}" + drawstyle.fmt_tolerance(h["dia"], h["tol"][0], h["tol"][1], unit,
                                                  drawstyle.decimals(style, unit, "hole_size"))["text"]
    t = f"{_nx(n)}{size}"
    if h.get("thread"):
        # tapped hole: thread line first, tap drill on the second line (Y14.5 / Y14.6)
        q = f" {st['thread_depth_qualifier']}" if st.get("thread_depth_qualifier") else ""
        th = f"{_nx(n)}{h['thread']}" + (thru if h["thru"] else (dp(h["thread_depth"]) + q if h.get("thread_depth")
                                                               else ""))
        if not st.get("tap_drill_line", True):
            return th
        t = th + "\n" + size
    if h["thru"]:
        t += thru
    elif h.get("depth"):
        t += dp(h["depth"])
    if h.get("cbore_dia"):
        t += f" {CBORE} {DIA}{num(h['cbore_dia'], 'hole_size')}"
        if h.get("cbore_depth"):
            t += dp(h["cbore_depth"])
    bc = h.get("bolt_circle")
    if bc and n > 1:
        t += (" EQ SP" if bc.get("equal") else "") + f" ON {DIA}{num(bc['dia'], 'hole_location')} BC"
    return t


def _holes_from_analyze(p: _Part, ap) -> bool:
    groups = ap.get("hole_groups")
    if not groups:
        return False
    k = _mm_per(ap.get("unit"))
    for g in groups:
        centers = [[float(c) * k for c in cc] for cc in (g.get("centers") or [])]
        h = {"dia": float(g["diameter"]) * k, "count": int(g.get("count") or len(centers) or 1),
             "thru": bool(g.get("thru")), "depth": float(g.get("depth") or 0) * k,
             "cbore_dia": float(g["cbore_diameter"]) * k if g.get("cbore_diameter") else None,
             "cbore_depth": float(g["cbore_depth"]) * k if g.get("cbore_depth") else None,
             "axis": _principal(g.get("axis")), "axis_vec": g.get("axis"), "centers": centers,
             "source_callout": g.get("callout")}
        if g.get("bolt_circle_diameter"):
            c = [sum(cc[i] for cc in centers) / len(centers) for i in range(3)] if centers else None
            h["bolt_circle"] = {"dia": float(g["bolt_circle_diameter"]) * k, "equal": bool(g.get("equally_spaced")),
                                "center": c}
        p.holes.append(h)
    return True


def _holes_from_recognize(p: _Part, rh) -> bool:
    """recognize_holes lists one entry per (axis line, diameter): coaxial entries are one
    counterbored hole (small = hole, large = counterbore)."""
    entries = rh.get("holes") or []
    if not entries:
        return False
    lines = []
    for e in entries:
        pr = _principal(e.get("axis"))
        c = [float(v) for v in e.get("center_mm") or [0, 0, 0]]
        for ln in lines:
            if ln["axis"] == pr and all(_close(ln["c"][i], c[i]) for i in range(3)):
                ln["d"].append(e)
                break
        else:
            lines.append({"axis": pr, "c": c, "d": [e], "vec": e.get("axis")})
    sig = {}
    for ln in lines:
        ds = sorted(ln["d"], key=lambda e: e["diameter_mm"])
        main, cb = ds[0], (ds[-1] if len(ds) > 1 else None)
        depth = sum(float(e.get("depth_mm") or 0) for e in ds)
        thru = False
        if ln["axis"]:
            thru = depth >= p.size[ln["axis"][0]] - 0.02
        c = list(ln["c"])
        if ln["axis"]:
            c[ln["axis"][0]] = p.hi[ln["axis"][0]]
        key = (round(main["diameter_mm"], 3), ln["axis"][0] if ln["axis"] else None, thru, round(depth, 2),
               round(cb["diameter_mm"], 3) if cb else None)
        g = sig.setdefault(key, {"dia": float(main["diameter_mm"]), "count": 0, "thru": thru, "depth": depth,
                                 "cbore_dia": float(cb["diameter_mm"]) if cb else None,
                                 "cbore_depth": float(cb.get("depth_mm") or 0) if cb else None,
                                 "axis": ln["axis"], "axis_vec": ln["vec"], "centers": []})
        g["count"] += 1
        g["centers"].append(c)
    p.holes.extend(sig.values())
    return True


def _hole_coverage(p: _Part, h, center):
    """Fraction of a full cylinder that list_faces shows for this hole, or None if no faces match."""
    if not p.hole_faces or not h["axis"]:
        return None
    i = h["axis"][0]
    area = 0.0
    length = 0.0
    for f in p.hole_faces:
        if not f["axis"] or f["axis"][0] != i or abs(f["dia"] - h["dia"]) > 0.01:
            continue
        if all(_close(f["center"][j], center[j], 0.02) for j in range(3) if j != i):
            area += f["area"]
            length = max(length, f["length"])
    if area == 0:
        return None
    return area / (math.pi * h["dia"] * max(length, 1e-9))


# ------------------------------------------------------------------ spec features
def _spec_to_model(p: _Part, spec, pos, axis_idx):
    """A spec position (from its datum, in its units) -> model mm [x, y, z] (None where unknown)."""
    k = 25.4 if spec.get("units") == "inch" else 1.0
    d = spec.get("datum", "origin")
    base = [0.0, 0.0, 0.0] if d == "origin" else (list(p.lo) if d == "bbox_min" else
                                                   [(p.lo[i] + p.hi[i]) / 2 for i in range(3)])
    if len(pos) == 3:
        return [base[i] + float(pos[i]) * k for i in range(3)]
    if axis_idx is None:
        return None
    plane = [j for j in range(3) if j != axis_idx]
    out = [None, None, None]
    for j, v in zip(plane, pos):
        out[j] = base[j] + float(v) * k
    out[axis_idx] = p.hi[axis_idx]
    return out


def _absorb_arcs(p: _Part, center, axis_idx, dia, pts):
    """Remove hole-group centres that are really slot ends / pocket corners (partial arcs)."""
    for h in p.holes:
        if not h["axis"] or h["axis"][0] != axis_idx or abs(h["dia"] - dia) > 0.02:
            continue
        keep = []
        for c in h["centers"]:
            if any(all(_close(c[j], q[j], 0.05) for j in range(3) if j != axis_idx) for q in pts):
                continue
            keep.append(c)
        if len(keep) != len(h["centers"]):
            h["centers"] = keep
            h["count"] = len(keep)
    p.holes = [h for h in p.holes if h["count"] > 0]


def _arc_axis(p: _Part, center, axis_idx, dia, half):
    """Which in-plane axis a slot's two end arcs lie along (from the observed hole groups)."""
    for h in p.holes:
        if not h["axis"] or h["axis"][0] != axis_idx or abs(h["dia"] - dia) > 0.02:
            continue
        for j in range(3):
            if j == axis_idx:
                continue
            other = [m for m in range(3) if m not in (j, axis_idx)][0]
            hits = [c for c in h["centers"] if _close(c[other], center[other], 0.05)
                    and _close(abs(c[j] - center[j]), half, 0.05)]
            if len(hits) >= 2:
                return j
    return None


def _features_from_spec(p: _Part, spec):
    k = 25.4 if spec.get("units") == "inch" else 1.0
    ids = []
    for f in spec.get("features") or []:
        t = f.get("type")
        pr = _principal(f.get("axis")) if isinstance(f.get("axis"), (str, list)) else None
        ai = pr[0] if pr else 2
        positions = f.get("positions") or []
        if t == "thread" and f.get("on"):
            p.spec_threads[f["on"]] = f
        if t == "slot":
            w, L = float(f["width"]) * k, float(f["length"]) * k
            for n, pos in enumerate(positions or []):
                c = _spec_to_model(p, spec, pos, ai)
                if c is None:
                    continue
                la = _arc_axis(p, c, ai, w, (L - w) / 2)
                if la is None:
                    la = [j for j in range(3) if j != ai][0]
                    p.warnings.append(f"{f['id']}: slot direction not seen in the model, assumed along {AX[la]}")
                wa = [j for j in range(3) if j not in (ai, la)][0]
                ends = []
                for s in (-1, 1):
                    q = list(c)
                    q[la] += s * (L - w) / 2
                    ends.append(q)
                _absorb_arcs(p, c, ai, w, ends)
                fid = f["id"] if len(positions) == 1 else f"{f['id']}.{n + 1}"
                p.features.append({"id": fid, "type": "slot", "center": c, "open_axis": ai,
                                   "size": {la: L, wa: w}, "length_axis": la, "width_axis": wa,
                                   "width": w, "spec_id": f["id"],
                                   # spec units -> mm, like pockets ("thru" means no depth callout)
                                   "depth": None if f.get("depth") in (None, "thru") else float(f["depth"]) * k})
                ids.append(fid)
        elif t == "pocket":
            L, W = float(f["length"]) * k, float(f["width"]) * k
            R = float(f.get("corner_radius") or 0) * k
            for n, pos in enumerate(positions or []):
                c = _spec_to_model(p, spec, pos, ai)
                if c is None:
                    continue
                plane = [j for j in range(3) if j != ai]
                la = plane[0]
                if R > 0:
                    la2 = _arc_axis(p, c, ai, 2 * R, (L - 2 * R) / 2)
                    if la2 is not None:
                        la = la2
                wa = [j for j in plane if j != la][0]
                if R > 0:
                    corners = []
                    for s1 in (-1, 1):
                        for s2 in (-1, 1):
                            q = list(c)
                            q[la] += s1 * (L / 2 - R)
                            q[wa] += s2 * (W / 2 - R)
                            corners.append(q)
                    _absorb_arcs(p, c, ai, 2 * R, corners)
                depth = f.get("depth")
                fid = f["id"] if len(positions) == 1 else f"{f['id']}.{n + 1}"
                p.features.append({"id": fid, "type": "pocket", "center": c, "open_axis": ai,
                                   "open_sign": pr[1] if pr else 1,
                                   "size": {la: L, wa: W}, "corner_radius": R,
                                   "depth": None if depth == "thru" else (float(depth) * k if depth else None),
                                   "spec_id": f["id"]})
                ids.append(fid)
        elif t == "chamfer":
            p.chamfers.append({"id": f["id"], "size": float(f["size"]) * k, "angle": float(f.get("angle", 45)),
                               "count": int(f.get("count", 1))})
        elif t == "fillet":
            p.fillets.append({"id": f["id"], "dia": 2 * float(f["radius"]) * k, "count": int(f.get("count", 1)),
                              "from_spec": True})
    for f in spec.get("features") or []:
        if f.get("type") == "step":
            p.spec_steps.append({"id": f["id"], "dia": float(f["diameter"]) * k})
    # name observed hole groups after the spec's holes (same diameter and count)
    thread_on = {f.get("on"): f for f in spec.get("features") or [] if f.get("type") == "thread" and f.get("on")}
    for f in spec.get("features") or []:
        if f.get("type") != "hole":
            continue
        d = float(f["diameter"]) * k
        n = int(f.get("count") or len(f.get("positions") or []) or 1)
        cands = [h for h in p.holes if "id" not in h and abs(h["dia"] - d) <= 0.02]
        best = next((h for h in cands if h["count"] == n), cands[0] if cands else None)
        if best is not None:
            best["id"] = f["id"]
            tol = f.get("tol")
            if tol is not None:
                plus, minus = (tol, tol) if isinstance(tol, (int, float)) else (tol["plus"], tol["minus"])
                best["tol"] = (float(plus) * k, -float(minus) * k)
            if f["id"] in thread_on:
                best["thread"] = thread_on[f["id"]]["designation"]
                best["thread_class"] = thread_on[f["id"]].get("class")
                td = thread_on[f["id"]].get("depth")
                if td and td != "thru":
                    best["thread_depth"] = float(td) * k
    return ids


def _features_from_arg(p: _Part, features):
    for n, f in enumerate(features or []):
        pr = _principal(f.get("axis") or "+z")
        ai = pr[0] if pr else 2
        size = {AX.index(a): float(v) for a, v in (f.get("size") or {}).items()}
        rec = {"id": f.get("id") or f"F{n + 1}", "type": f.get("type", "pocket"),
               "center": [float(c) for c in f["center"]], "open_axis": ai, "open_sign": pr[1] if pr else 1,
               "size": size, "depth": f.get("depth"), "corner_radius": float(f.get("corner_radius") or 0)}
        if rec["type"] == "slot":
            la = AX.index(f.get("length_axis", AX[max(size, key=size.get)] if size else "x"))
            wa = [j for j in range(3) if j not in (ai, la)][0]
            w = float(f.get("width") or size.get(wa) or 0)
            rec.update(length_axis=la, width_axis=wa, width=w)
            rec["size"].setdefault(wa, w)
        p.features.append(rec)


# ------------------------------------------------------------------ recognition from observations
def _classify(p: _Part, observed, style):
    ap = _data(observed, "analyze_part") or {}
    od = ap.get("outer_diameter")
    if od:
        k = _mm_per(ap.get("unit"))
        od = float(od) * k
        axis = None
        for c in p.cylinders:
            if c["axis"] and abs(c["dia"] - od) < 0.02:
                axis = c["axis"][0]
                break
        if axis is None:
            # the axis is the bbox direction whose cross-section is the OD square
            sz = p.size
            cand = [i for i in range(3) if all(_close(sz[j], od, 0.05) for j in range(3) if j != i)]
            axis = cand[0] if cand else max(range(3), key=lambda i: sz[i])
        center = [(p.lo[i] + p.hi[i]) / 2 for i in range(3)]
        p.turned = {"axis": axis, "dia": od, "center": center}
        p.cls = "turned"
        return
    sz = sorted(p.size)
    p.cls = "plate" if sz[1] > 0 and sz[0] < style["plate_ratio"] * sz[1] else "prismatic"


def _clean_holes(p: _Part):
    """Drop partial arcs (fillets, slot ends) that the hole reader counted as holes."""
    for h in p.holes:
        keep, dropped = [], 0
        for c in h["centers"]:
            cov = _hole_coverage(p, h, c)
            if cov is not None and cov < 0.9:
                dropped += 1
                continue
            keep.append(c)
        if dropped:
            p.fillets.append({"dia": h["dia"], "count": dropped, "concave": True, "axis": h["axis"]})
            h["centers"] = keep
            h["count"] = len(keep)
    p.holes = [h for h in p.holes if h["count"] > 0]
    for n, h in enumerate(sorted(p.holes, key=lambda h: (-h["dia"], h["count"]))):
        h.setdefault("id", f"H{n + 1}")


def _turned_steps(p: _Part):
    t = p.turned["axis"]
    steps = []
    for c in p.cylinders:
        if not c["axis"] or c["axis"][0] != t:
            continue
        if not all(_close(c["center"][j], p.turned["center"][j], 0.05) for j in range(3) if j != t):
            continue
        mid = c["point"][t]
        lo, hi = mid - c["length"] / 2, mid + c["length"] / 2
        steps.append({"dia": c["dia"], "lo": max(lo, p.lo[t]), "hi": min(hi, p.hi[t])})
    steps.sort(key=lambda s: s["lo"])
    feats = []
    for n, s in enumerate(steps):
        prev_d = steps[n - 1]["dia"] if n > 0 else None
        next_d = steps[n + 1]["dia"] if n + 1 < len(steps) else None
        groove = prev_d is not None and next_d is not None and s["dia"] < prev_d and s["dia"] < next_d
        c = list(p.turned["center"])
        c[t] = (s["lo"] + s["hi"]) / 2
        feats.append({"id": f"{'G' if groove else 'ST'}{n + 1}", "type": "groove" if groove else "step",
                      "center": c, "open_axis": t, "size": {t: s["hi"] - s["lo"]}, "dia": s["dia"],
                      "lo": s["lo"], "hi": s["hi"]})
    for f in feats:               # spec step ids and external threads
        m = next((s for s in p.spec_steps if abs(s["dia"] - f["dia"]) <= 0.1), None)
        if m is not None:
            f["id"] = m["id"]
            th = p.spec_threads.get(m["id"])
            if th and th.get("internal") is False:
                f["thread"] = th["designation"]
                f["thread_class"] = th.get("class")
    p.features.extend(feats)


def _plane_steps(p: _Part, n_axis):
    """Planar faces square to an axis at levels between the envelope faces: steps and shoulders."""
    out = []
    for pl in p.planes:
        i, lv = pl["axis"], pl["level"]
        if _close(lv, p.lo[i]) or _close(lv, p.hi[i]):
            continue
        q = pl["point"]
        inside = False
        for h in p.holes:          # counterbore floors and hole bottoms
            if not h["axis"] or h["axis"][0] != i:
                continue
            r = max(h["dia"], h.get("cbore_dia") or 0) / 2
            if any(math.dist([q[j] for j in range(3) if j != i], [c[j] for j in range(3) if j != i]) <= r + 0.05
                   for c in h["centers"]):
                inside = True
        for f in p.features:       # pocket and slot floors
            if f["open_axis"] == i and all(abs(q[j] - f["center"][j]) <= f["size"].get(j, 0) / 2 + 0.05
                                           for j in range(3) if j != i):
                inside = True
        if inside:
            continue
        if any(s["axis"] == i and _close(s["level"], lv) for s in out):
            continue
        out.append({"axis": i, "level": lv, "area": pl["area"]})
    for n, s in enumerate(out):
        c = [None, None, None]
        c[s["axis"]] = s["level"]
        p.features.append({"id": f"S{n + 1}", "type": "step_face", "center": c, "open_axis": s["axis"],
                           "size": {}, "level": s["level"], "area": s["area"]})


def _fillets_from_faces(p: _Part):
    if p.cls == "turned":
        t = p.turned["axis"]
        cyl = [c for c in p.cylinders if not (c["axis"] and c["axis"][0] == t and all(
            _close(c["center"][j], p.turned["center"][j], 0.05) for j in range(3) if j != t))]
    else:
        cyl = list(p.cylinders)
    if any(f.get("from_spec") for f in p.fillets):
        return
    by = {}
    for c in cyl:
        by.setdefault(round(c["dia"], 3), []).append(c)
    for d, cs in by.items():
        p.fillets.append({"dia": d, "count": len(cs), "concave": False, "axis": cs[0]["axis"]})


# ------------------------------------------------------------------ datums
def _datum_override(p: _Part, val):
    if isinstance(val, dict):
        i = AX.index(val["axis"])
        return {"axis": i, "sign": int(val.get("sign", -1)), "level": float(val["level_mm"]),
                "source": "override", "area": None}
    pr = _principal(val)
    if not pr:
        raise ValueError(f"datum {val!r}: use +x/-x/+y/-y/+z/-z or {{'axis': 'x', 'level_mm': 0}}")
    i, s = pr
    return {"axis": i, "sign": s, "level": p.hi[i] if s > 0 else p.lo[i], "source": "override", "area": None}


def _envelope_face(p: _Part, i, prefer_sign=-1):
    """The planar face on the envelope square to axis i (prefer the min side), or a virtual one."""
    best = None
    for s in (prefer_sign, -prefer_sign):
        lv = p.hi[i] if s > 0 else p.lo[i]
        faces = [pl for pl in p.planes if pl["axis"] == i and pl["sign"] == s and _close(pl["level"], lv)]
        if faces:
            area = max(f["area"] for f in faces)
            if best is None or area > 1.05 * best["area"]:
                best = {"axis": i, "sign": s, "level": lv, "area": area, "source": "face"}
    if best is None:
        lv = p.lo[i] if prefer_sign < 0 else p.hi[i]
        best = {"axis": i, "sign": prefer_sign, "level": lv, "area": None, "source": "bounding box"}
    return best


def _select_datums(p: _Part, style, override):
    override = override or {}
    questions = []
    sz = p.size
    if p.cls == "turned":
        t = p.turned["axis"]
        A = {"axis": t, "kind": "axis", "center": p.turned["center"], "source": "turning axis"}
        if "B" in override:
            B = _datum_override(p, override["B"])
        else:
            cands = [pl for pl in p.planes if pl["axis"] == t]
            if cands:
                pl = max(cands, key=lambda q: q["area"])
                B = {"axis": t, "sign": pl["sign"], "level": pl["level"], "area": pl["area"], "source": "face"}
                others = [q for q in cands if not _close(q["level"], pl["level"])
                          and q["area"] >= (1 - style["datum_ask_margin"]) * pl["area"]]
                if others:
                    questions.append({"id": "datum_B", "question": "Which end face or shoulder locates the shaft "
                                      "(datum B)?", "options": [f"{AX[t]} = {fmt_value(pl['level'])} mm"] +
                                      [f"{AX[t]} = {fmt_value(q['level'])} mm" for q in others],
                                      "chosen": 0})
            else:
                B = {"axis": t, "sign": -1, "level": p.lo[t], "area": None, "source": "bounding box"}
        return {"A": A, "B": B, "C": None, "main_axis": None, "questions": questions}

    # A: the mounting face
    if "A" in override:
        A = _datum_override(p, override["A"])
    else:
        hole_axes = {h["axis"][0] for h in p.holes if h["axis"]}
        cands = []
        for i in range(3):
            f = _envelope_face(p, i, -1)
            other = [sz[j] for j in range(3) if j != i]
            area = f["area"] if f["area"] is not None else other[0] * other[1]
            score = area * (1.25 if i in hole_axes else 1.0)
            cands.append((score, f))
        cands.sort(key=lambda c: -c[0])
        A = cands[0][1]
        if len(cands) > 1 and cands[1][0] >= (1 - style["datum_ask_margin"]) * cands[0][0]:
            questions.append({"id": "datum_A", "question": "Which face does the part mount on (datum A)?",
                              "options": [f"{'+' if c[1]['sign'] > 0 else '-'}{AX[c[1]['axis']]} face"
                                          for c in cands[:2]], "chosen": 0})
    n = A["axis"]
    plane = [j for j in range(3) if j != n]
    # B: square to A, longest edge: the face square to the shorter in-plane axis has edges along the longer
    if "B" in override:
        B = _datum_override(p, override["B"])
    else:
        bi = min(plane, key=lambda j: (sz[[m for m in plane if m != j][0]] * -1, j))
        B = _envelope_face(p, bi, -1)
    ci = [j for j in plane if j != B["axis"]][0]
    C = _datum_override(p, override["C"]) if "C" in override else _envelope_face(p, ci, -1)
    return {"A": A, "B": B, "C": C, "main_axis": n, "questions": questions}


# ------------------------------------------------------------------ levels and the per-axis tree
class _Levels:
    """Distinct levels along one axis, each with the features it serves."""

    def __init__(self, axis):
        self.axis = axis
        self.nodes = []     # {"v": value, "tags": [(feature id, role)], "views": set}

    def add(self, v, fid, role, views=None):
        for nd in self.nodes:
            if _close(nd["v"], v):
                nd["tags"].append((fid, role))
                if views:
                    nd["views"].append(set(views))
                return self.nodes.index(nd)
        self.nodes.append({"v": float(v), "tags": [(fid, role)], "views": [set(views)] if views else []})
        return len(self.nodes) - 1

    def find(self, v):
        for k, nd in enumerate(self.nodes):
            if _close(nd["v"], v):
                return k
        return None


class _UF:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        self.p[ra] = rb
        return True


def _equal_spacing(vals):
    if len(vals) < 3:
        return False
    gaps = [b - a for a, b in zip(vals, vals[1:])]
    return max(gaps) - min(gaps) <= TOL


# ------------------------------------------------------------------ views
def _views(p: _Part, datums):
    """Main view and its two neighbours, described by what they show.
    main looks along n and shows h (horizontal) and v (vertical); 'above' looks along v and shows
    h and n; 'right' looks along h and shows n and v. CreateUnfoldedViewAt3 above / right of the
    main view gives exactly these whatever the projection angle."""
    sw = {0: "*Right", 1: "*Top", 2: "*Front"}
    if p.cls == "turned":
        t = p.turned["axis"]
        cross = [h["axis"][0] for h in p.holes if h["axis"] and h["axis"][0] != t]
        others = [j for j in range(3) if j != t]
        n = cross[0] if cross else (2 if 2 in others else others[0])
        h_ax, v_ax = t, [j for j in others if j != n][0]
    else:
        n = datums["main_axis"]
        plane = [j for j in range(3) if j != n]
        h_ax = max(plane, key=lambda j: (p.size[j], -j))       # longer side horizontal
        v_ax = [j for j in plane if j != h_ax][0]
    return {
        "main": {"role": "main", "looks_along": AX[n], "sw_view": sw[n], "h": AX[h_ax], "v": AX[v_ax]},
        "above": {"role": "above", "looks_along": AX[v_ax], "sw_view": sw[v_ax], "h": AX[h_ax], "v": AX[n]},
        "right": {"role": "right", "looks_along": AX[h_ax], "sw_view": sw[h_ax], "h": AX[n], "v": AX[v_ax]},
    }


def _views_showing(views, axis):
    return [r for r, v in views.items() if axis in (v["h"], v["v"])]


def _view_along(views, axis_idx):
    for r, v in views.items():
        if v["looks_along"] == AX[axis_idx]:
            return r
    return None


# ------------------------------------------------------------------ the planner
def plan_dimensions(observed: Dict, spec: Optional[Dict] = None, features: Optional[List[Dict]] = None,
                    style=None, datums: Optional[Dict] = None, density: Optional[str] = None,
                    unit: Optional[str] = None, check: bool = True, stock=None) -> Dict:
    """Plan a part drawing's dimensions from read-only observations (see module doc).
    datums: overrides, e.g. {"A": "-z", "B": "-y", "C": "-x"} or {"B": {"axis": "x", "level_mm": 12}}.
    density: sparse | normal | full (default from the style). unit: mm | inch for the drawing.
    check: run the DM rules on the plan (self_check).
    stock: the stock size, e.g. '1/2" x 2" x 4"', [12.7, 50.8, 101.6] (mm) or {"size": [...],
    "unit": "inch"}. With the style's stock_ref, an overall dimension equal to a stock size is shown
    as REF (the stock size goes in the title block), when nothing else is located from that face."""
    st = get_style(style)
    if density:
        st["density"] = density
    p = _Part()
    if not _read_envelope(p, observed):
        raise ValueError("observed needs analyze_part (bbox_min/bbox_max) or get_mass_properties (bounding_box)")
    _read_faces(p, observed)
    ap = _data(observed, "analyze_part") or {}
    rh = _data(observed, "recognize_holes") or {}
    if not _holes_from_analyze(p, ap):
        _holes_from_recognize(p, rh)
    _classify(p, observed, st)
    out_unit = unit or st.get("unit") or (spec or {}).get("units") or p.unit
    if out_unit not in ("mm", "inch"):
        raise ValueError("unit must be mm or inch")
    if spec:
        _features_from_spec(p, spec)
    if features:
        _features_from_arg(p, features)
    _clean_holes(p)
    if p.cls == "turned":
        _turned_steps(p)
    dat = _select_datums(p, st, datums)
    if p.cls != "turned" and st["density"] != "sparse":
        _plane_steps(p, dat["main_axis"])
    _fillets_from_faces(p)
    views = _views(p, dat)
    planner = _Planner(p, st, dat, views, out_unit, drawstyle.parse_stock(stock), stock)
    plan = planner.run()
    if check:
        from . import dimrules
        plan["self_check"] = dimrules.check_plan(plan, final=True)
    return plan


class _Planner:
    def __init__(self, p: _Part, st, dat, views, unit, stock_mm=None, stock_text=None):
        self.p, self.st, self.dat, self.views, self.unit = p, st, dat, views, unit
        self.stock_mm = list(stock_mm or [])
        self.stock_used = [False] * len(self.stock_mm)
        self.stock_text = stock_text if isinstance(stock_text, str) else None
        self._centred = {h.get("id") for h in p.holes if h.get("id")} | {
            f["id"] for f in p.features if f["type"] == "slot"}
        self.dims: List[Dict] = []
        self.callouts: List[Dict] = []
        self.tables: List[Dict] = []
        self.notes: List[str] = []
        self.warnings = list(p.warnings)
        self.levels = {i: _Levels(i) for i in range(3)}
        self.forced = {i: [] for i in range(3)}      # (priority, a, b, purpose, feature)
        self.pitch = {i: [] for i in range(3)}       # (a, b, group id)
        self.patterns = {i: [] for i in range(3)}    # equal-pitch groups: (group id, [level values])
        self.feature_views = {}                      # feature id -> preferred view roles
        self.table_holes = set()
        self.own_sizes = []                          # (axis, lo, hi, feature, view): not in the tree
        self.n = 0

    # ---------------------------------------------------------------- helpers
    def _id(self):
        self.n += 1
        return f"D{self.n}"

    def _datum_level(self, i):
        p, d = self.p, self.dat
        if p.cls == "turned":
            if i == d["B"]["axis"]:
                return d["B"]["level"], "datum B"
            return p.turned["center"][i], "datum A (axis)"
        for name in ("A", "B", "C"):
            if d[name] and d[name]["axis"] == i:
                return d[name]["level"], f"datum {name}"
        return p.lo[i], "envelope"

    def _hole_view(self, h):
        return _view_along(self.views, h["axis"][0]) if h["axis"] else None

    # ---------------------------------------------------------------- requirements
    def _hole_table_due(self):
        """Hole groups on one face that go in a tagged hole table instead of callouts."""
        st = self.st
        by_axis = {}
        for h in self.p.holes:
            if h["axis"]:
                by_axis.setdefault(h["axis"][0], []).append(h)
        for ai, hs in by_axis.items():
            n = sum(h["count"] for h in hs)
            sizes = len({round(h["dia"], 3) for h in hs})
            regular = len(hs) == 1 and (hs[0].get("bolt_circle") or self._is_grid(hs[0]))
            due = n >= st["hole_table_min_rows"] and (
                sizes >= st["hole_table_min_sizes"] or (n >= st["hole_table_min_holes"] and not regular))
            if due:
                self._make_table(ai, hs)

    def _is_grid(self, h):
        """Members form a regular grid (equal pitch along each in-plane axis)."""
        ai = h["axis"][0]
        for j in range(3):
            if j == ai:
                continue
            vals = sorted({round(c[j], 3) for c in h["centers"]})
            if len(vals) >= 3 and not _equal_spacing(vals):
                return False
        return True

    def _make_table(self, ai, hs):
        u = self.unit
        plane = [j for j in range(3) if j != ai]
        org = [self._datum_level(j)[0] for j in range(3)]
        rows = []
        for letter, h in zip("ABCDEFGHJKLMNPRSTUVWXYZ", sorted(hs, key=lambda h: -h["dia"])):
            hh = dict(h, count=1, bolt_circle=None)
            size = _callout(hh, u, self.st["depth_symbol"], self.st)
            for k, c in enumerate(sorted(h["centers"], key=lambda c: (c[plane[0]], c[plane[1]]))):
                rows.append({"tag": f"{letter}{k + 1}", "feature": h["id"],
                             AX[plane[0]]: round(c[plane[0]] - org[plane[0]], 4),
                             AX[plane[1]]: round(c[plane[1]] - org[plane[1]], 4), "size": size})
            self.table_holes.add(h["id"])
        self.tables.append({"view": _view_along(self.views, ai), "face_axis": AX[ai],
                            "origin_mm": [round(org[j], 4) for j in range(3)], "columns": ["tag", AX[plane[0]],
                                                                                         AX[plane[1]], "size"],
                            "rows": rows, "unit": u, "features": sorted(self.table_holes)})

    def _requirements(self):
        p, st = self.p, self.st
        L = self.levels
        # envelope
        axes = [p.turned["axis"]] if p.cls == "turned" else [0, 1, 2]
        for i in axes:
            a = L[i].add(p.lo[i], "envelope", "min")
            b = L[i].add(p.hi[i], "envelope", "max")
            if st["overall_dims"]:
                self.forced[i].append((0, a, b, "overall", None))
        for i in range(3):
            v, name = self._datum_level(i)
            if p.cls != "turned" or i == p.turned["axis"]:
                L[i].add(v, "datum", name)
        # holes
        self._hole_table_due()
        for h in p.holes:
            hv = self._hole_view(h)
            if h["axis"] is None:
                self.warnings.append(f"{h['id']}: hole axis {h.get('axis_vec')} is not along x, y or z; "
                                     "it needs an auxiliary view (callout only)")
                continue
            self.feature_views[h["id"]] = {hv} if hv else set()
            if h["id"] in self.table_holes:
                continue
            ai = h["axis"][0]
            plane = [j for j in range(3) if j != ai]
            if p.cls == "turned":
                t = p.turned["axis"]
                if ai == t:
                    plane = []            # on the turning axis: no location needed beyond the axis
                else:
                    plane = [t]           # a cross hole: its position along the axis
            bc = h.get("bolt_circle")
            if bc and h["count"] >= 3:
                for j in plane:
                    L[j].add(bc["center"][j], h["id"], "bolt circle centre", {hv} if hv else None)
                continue
            for j in plane:
                vals = sorted({round(c[j], 4) for c in h["centers"]})
                idx = [L[j].add(v, h["id"], "centre", {hv} if hv else None) for v in vals]
                if len(vals) == 2 or _equal_spacing(vals):
                    for a, b in zip(idx, idx[1:]):
                        self.pitch[j].append((a, b, h["id"]))
                    if len(vals) >= 3:
                        self.patterns[j].append((h["id"], vals))
        # slots, pockets, grooves, steps
        for f in p.features:
            t = f["type"]
            if t == "step_face":
                vs = set(_views_showing(self.views, AX[f["open_axis"]])) - {"main"}
                L[f["open_axis"]].add(f["level"], f["id"], "face", vs or None)
                self.feature_views[f["id"]] = vs
                continue
            if t in ("step", "groove"):
                i = f["open_axis"]
                a = L[i].add(f["lo"], f["id"], "end", {"main"})
                b = L[i].add(f["hi"], f["id"], "end", {"main"})
                if t == "groove":
                    self.forced[i].append((1, a, b, "size", f["id"]))
                self.feature_views[f["id"]] = {"main"}
                continue
            fv = _view_along(self.views, f["open_axis"])
            self.feature_views[f["id"]] = {fv} if fv else set()
            for j, s in f["size"].items():
                c = f["center"][j]
                if t == "slot":
                    # a slot is located by its centre lines; its length and width are its own sizes
                    L[j].add(c, f["id"], "centre line", {fv} if fv else None)
                    self.own_sizes.append((j, c - s / 2, c + s / 2, f["id"], fv or "main"))
                    continue
                a = L[j].add(c - s / 2, f["id"], "wall", {fv} if fv else None)
                b = L[j].add(c + s / 2, f["id"], "wall", {fv} if fv else None)
                self.forced[j].append((1, a, b, "size", f["id"]))

    # ---------------------------------------------------------------- the tree
    def _solve_axis(self, i):
        L = self.levels[i]
        n = len(L.nodes)
        if n < 2:
            return []
        uf = _UF(n)
        datum_v, _ = self._datum_level(i)
        droot = L.find(datum_v)
        chosen = []
        for pri, a, b, purpose, fid in sorted(self.forced[i], key=lambda e: e[0]):
            if a == b:
                continue
            if uf.union(a, b):
                chosen.append({"a": a, "b": b, "purpose": purpose, "feature": fid, "ref": False})
            elif any({e["a"], e["b"]} == {a, b} for e in chosen):
                continue                         # the same two levels already dimensioned
            elif self.st["closed_chain"] == "ref":
                chosen.append({"a": a, "b": b, "purpose": purpose, "feature": fid, "ref": True})
            else:
                self.warnings.append(f"{fid or 'overall'} {AX[i]} dimension omitted: it would close a chain")
        for a, b, gid in self.pitch[i]:
            if uf.union(a, b):
                chosen.append({"a": a, "b": b, "purpose": "pitch", "feature": gid, "ref": False})
        for k in sorted(range(n), key=lambda k: abs(L.nodes[k]["v"] - datum_v)):
            if k != droot and uf.union(droot, k):
                fid = next((t[0] for t in L.nodes[k]["tags"] if t[0] not in ("envelope", "datum")), None)
                chosen.append({"a": droot, "b": k, "purpose": "location", "feature": fid, "ref": False})
        return chosen

    # ---------------------------------------------------------------- views per dimension
    def _pick_view(self, i, a, b, feature=None):
        L = self.levels[i]
        allowed = set(_views_showing(self.views, AX[i]))
        prefs = []
        for k in (a, b):
            for vs in L.nodes[k]["views"]:
                if vs:
                    prefs.append(vs & allowed)
        if feature and self.feature_views.get(feature):
            prefs.append(self.feature_views[feature] & allowed)
        prefs = [s for s in prefs if s]
        common = set(allowed)
        for s in prefs:
            if common & s:
                common &= s
        if not common:
            common = prefs[0] if prefs else allowed
        order = ["main", "above", "right"]
        return sorted(common, key=order.index)[0]

    # ---------------------------------------------------------------- dimensions
    def _fmt(self, v, role):
        return drawstyle.fmt_number(v, self.unit, drawstyle.decimals(self.st, self.unit, role))

    def _role(self, purpose, feature, ref=False):
        """The house-style number role of a dimension (picks its decimal places in inch)."""
        if ref:
            return "reference"
        centred = feature is not None and feature in self._centred
        if purpose in ("location", "pitch"):
            return "hole_location" if centred else "location"
        if purpose == "size":
            return "hole_size" if centred else "size"
        return "overall"

    def _value_text(self, v, ref=False, count=None, role="size"):
        t = self._fmt(v, role)
        if count and count > 1:
            t = f"{count}X {t}"
        return f"({t})" if ref else t

    def _orientation(self, view, i):
        return "horizontal" if self.views[view]["h"] == AX[i] else "vertical"

    def _emit_axis(self, i, edges):
        L = self.levels[i]
        p = self.p
        datum_v, datum_name = self._datum_level(i)
        droot = L.find(datum_v)
        # equal-pitch patterns collapse into one "nX pitch" dimension
        pattern_of = {}
        for gid, vals in self.patterns[i]:
            ks = [L.find(v) for v in vals]
            pattern_of[gid] = ks
        done_pattern = set()
        for e in edges:
            a, b = e["a"], e["b"]
            va, vb = L.nodes[a]["v"], L.nodes[b]["v"]
            if e["purpose"] == "pitch" and e["feature"] in pattern_of:
                gid = e["feature"]
                if gid in done_pattern:
                    continue
                ks = pattern_of[gid]
                vals = [L.nodes[k]["v"] for k in ks]
                if all(any({x["a"], x["b"]} == {ka, kb} for x in edges) for ka, kb in zip(ks, ks[1:])):
                    done_pattern.add(gid)
                    pitch = vals[1] - vals[0]
                    view = self._pick_view(i, ks[0], ks[1], gid)
                    self.dims.append(self._dim(i, vals[0], vals[1], "pitch", gid, view, "chain",
                                               count=len(vals) - 1, levels=vals,
                                               text=self._value_text(abs(pitch), count=len(vals) - 1,
                                                                     role=self._role("pitch", gid)),
                                               labels=(self._label(ks[0]), self._label(ks[1]))))
                    continue
            if b == droot or (a != droot and abs(vb - datum_v) < abs(va - datum_v) and e["purpose"] != "location"):
                a, b, va, vb = b, a, vb, va
            scheme = {"location": "baseline", "overall": "baseline" if _close(va, datum_v) else "direct",
                      "size": "direct", "pitch": "chain"}[e["purpose"]]
            view = self._pick_view(i, a, b, e["feature"])
            ref = e["ref"]
            stock = False
            if e["purpose"] == "overall" and not ref and self._stock_ref_ok(edges, a, b, abs(vb - va)):
                ref = stock = True
            d = self._dim(i, va, vb, e["purpose"], e["feature"], view, scheme, ref=ref,
                          labels=(self._label(a), self._label(b)))
            if stock:
                d["stock"] = True
            self.dims.append(d)
        for j, lo, hi, fid, view in self.own_sizes:
            if j == i:
                d = self._dim(i, lo, hi, "size", fid, view, "direct", labels=(f"{fid} end", f"{fid} end"))
                d["own_size"] = True
                self.dims.append(d)
        # ordinate switch: plate-like parts with many datum locations in one axis and view
        # other prismatic parts switch too once a view/axis is crowded (rows would not fit the sheet)
        n_min = self.st["ordinate_min_locations"] if p.cls == "plate" else \
            self.st.get("ordinate_min_locations_crowded", 9)
        if p.cls != "turned" or self.st["ordinate_on_turned"]:
            by_view = {}
            for d in self.dims:
                if d["axis"] == AX[i] and d["scheme"] in ("baseline", "chain") and d["purpose"] in (
                        "location", "pitch", "overall") and not d["reference"]:
                    by_view.setdefault(d["view"], []).append(d)
            for view, ds in by_view.items():
                locs = {round(v, 3) for d in ds for v in (d.get("levels") or [d["to_mm"]])}
                locs.discard(round(datum_v, 3))
                if len(locs) >= n_min:
                    self._to_ordinate(i, view, ds, datum_v, datum_name)

    def _stock_ref_ok(self, edges, a, b, value):
        """House-style habit: a face left at stock size gets a REF dimension. Only when one end of the
        overall is a bare envelope face that nothing else is dimensioned to (so no feature is
        located from a REF), and the value equals an unused stock dimension."""
        if not (self.st.get("stock_ref") and self.stock_mm):
            return False
        deg = {}
        for e in edges:
            for k in (e["a"], e["b"]):
                deg[k] = deg.get(k, 0) + 1
        nodes = self._cur_levels.nodes
        if not any(deg.get(k, 0) == 1 and {t[0] for t in nodes[k]["tags"]} <= {"envelope", "datum"}
                   for k in (a, b)):
            return False
        return drawstyle.match_stock(value, self.stock_mm, self.stock_used)

    def _to_ordinate(self, i, view, ds, datum_v, datum_name):
        for d in ds:
            self.dims.remove(d)
        vals = sorted({round(v, 4) for d in ds for v in (d.get("levels") or [d["from_mm"], d["to_mm"]])})
        feats = {}
        for d in ds:
            for v in (d.get("levels") or [d["from_mm"], d["to_mm"]]):
                feats.setdefault(round(v, 4), d["feature"])
        base = self._dim(i, datum_v, datum_v, "location", None, view, "ordinate", text="0",
                         labels=(datum_name, datum_name))
        base["ordinate_base"] = True
        self.dims.append(base)
        for v in vals:
            if _close(v, datum_v):
                continue
            purpose = "overall" if (_close(v, self.p.lo[i]) or _close(v, self.p.hi[i])) else "location"
            self.dims.append(self._dim(i, datum_v, v, purpose, feats.get(round(v, 4)), view, "ordinate",
                                       labels=(datum_name, self._label(self.levels[i].find(v)))))

    def _label(self, k):
        if k is None:
            return ""
        nd = self._cur_levels.nodes[k]
        return ", ".join(f"{f} {r}" if f not in ("envelope", "datum") else (r if f == "datum" else f"envelope {r}")
                         for f, r in nd["tags"])

    def _dim(self, i, a, b, purpose, feature, view, scheme, ref=False, count=None, levels=None, text=None,
             labels=("", "")):
        return {"id": self._id(), "kind": "ordinate" if scheme == "ordinate" else "linear", "purpose": purpose,
                "feature": feature, "axis": AX[i], "from_mm": round(a, 4), "to_mm": round(b, 4),
                "from": labels[0], "to": labels[1], "value_mm": round(abs(b - a), 4),
                "text": text if text is not None else self._value_text(abs(b - a), ref,
                                                                       role=self._role(purpose, feature, ref)),
                "reference": bool(ref), "scheme": scheme, "count": count, "levels": levels,
                "view": view, "orientation": self._orientation(view, i), "text_angle_deg": 0.0}

    def _diameters(self):
        p = self.p
        if p.cls != "turned":
            return
        t = p.turned["axis"]
        steps = [f for f in p.features if f["type"] in ("step", "groove")]
        if not steps:
            c = list(p.turned["center"])
            steps = [{"id": None, "dia": p.turned["dia"], "lo": p.lo[t], "hi": p.hi[t], "center": c}]
        for f in steps:
            at = list(f["center"])
            text = f.get("thread") or f"{DIA}{fmt_value(f['dia'], self.unit)}"
            self.dims.append({"id": self._id(), "kind": "diameter", "purpose": "size", "feature": f["id"],
                              "axis": None, "value_mm": round(f["dia"], 4),
                              "text": text, "reference": False,
                              "scheme": None, "view": "main",
                              "orientation": "vertical" if self.views["main"]["h"] == AX[t] else "horizontal",
                              "at_mm": [round(c, 4) for c in at], "text_angle_deg": 0.0,
                              "arc_sweep_deg": 360.0})

    def _callouts(self):
        p, u, st = self.p, self.unit, self.st
        for h in p.holes:
            if h["id"] in self.table_holes:
                continue
            view = self._hole_view(h) or "main"
            c0 = h["centers"][0] if h["centers"] else None
            self.callouts.append({"id": self._id(), "kind": "callout", "purpose": "hole", "feature": h["id"],
                                  "text": _callout(h, u, st["depth_symbol"], st), "count": h["count"],
                                  "view": view, "at_mm": [round(c, 4) for c in c0] if c0 else None,
                                  "leader_angle_deg": st["leader_angle_deg"], "text_angle_deg": 0.0,
                                  "arc_sweep_deg": 360.0, "source_callout": h.get("source_callout")})
            bc = h.get("bolt_circle")
            if bc and h["count"] >= 3 and bc.get("center") and h.get("axis"):   # angled holes have no principal axis
                ai = h["axis"][0]
                plane = [j for j in range(3) if j != ai]
                on_axis = any(any(_close(c[j], bc["center"][j], 0.05) for j in plane) for c in h["centers"])
                if not on_axis and h["centers"]:
                    c = h["centers"][0]
                    ang = math.degrees(math.atan2(c[plane[1]] - bc["center"][plane[1]],
                                                  c[plane[0]] - bc["center"][plane[0]])) % 360
                    ang = ang % 90
                    self.dims.append({"id": self._id(), "kind": "angle", "purpose": "location", "feature": h["id"],
                                      "axis": None, "value_mm": None, "value_deg": round(ang, 3),
                                      "text": f"{fmt_value(ang)}{DEG}", "reference": False, "scheme": None,
                                      "view": view, "at_mm": [round(v, 4) for v in bc["center"]],
                                      "text_angle_deg": 0.0})
        for f in p.features:
            if f["type"] == "pocket" and f.get("depth"):
                i = f["open_axis"]
                open_side = any(_close(f["center"][j] + s * f["size"][j] / 2, (p.hi if s > 0 else p.lo)[j])
                                for j in f["size"] for s in (-1, 1))
                if not open_side:
                    t = f"{DEPTH} {fmt_value(f['depth'], u)}" if st["depth_symbol"] else \
                        f"{fmt_value(f['depth'], u)} DEEP"
                    if f.get("corner_radius"):
                        t = f"4X R{fmt_value(f['corner_radius'], u)} " + t
                    self.callouts.append({"id": self._id(), "kind": "callout", "purpose": "depth",
                                          "feature": f["id"], "text": t, "view": _view_along(self.views, i) or "main",
                                          "at_mm": [round(c, 4) for c in f["center"]],
                                          "leader_angle_deg": st["leader_angle_deg"], "text_angle_deg": 0.0})
                else:
                    # open pocket / notch: the floor is a visible edge in a side view
                    top = p.hi[i] if f.get("open_sign", 1) > 0 else p.lo[i]
                    floor = top - f.get("open_sign", 1) * f["depth"]
                    a = self.levels[i].add(top, f["id"], "top")
                    b = self.levels[i].add(floor, f["id"], "floor",
                                           set(_views_showing(self.views, AX[i])) - {"main"} or None)
                    self.forced[i].append((1, a, b, "size", f["id"]))
        for c in p.chamfers:
            self.callouts.append({"id": self._id(), "kind": "callout", "purpose": "chamfer", "feature": c["id"],
                                  "text": f"{_nx(c['count'])}{fmt_value(c['size'], u)} X {fmt_value(c['angle'])}{DEG}",
                                  "count": c["count"], "view": "main", "at_mm": None,
                                  "leader_angle_deg": st["leader_angle_deg"], "text_angle_deg": 0.0})
        fl = [f for f in p.fillets if f.get("dia")]
        if fl:
            total = sum(f["count"] for f in fl)
            if len({round(f["dia"], 3) for f in fl}) == 1 and total >= 6:
                self.notes.append(f"ALL FILLETS AND ROUNDS R{fmt_value(fl[0]['dia'] / 2, u)}")
            else:
                for f in fl:
                    view = _view_along(self.views, f["axis"][0]) if f.get("axis") else "main"
                    self.callouts.append({"id": self._id(), "kind": "radius", "purpose": "fillet",
                                          "feature": f.get("id"), "text": f"{_nx(f['count'])}R"
                                          f"{fmt_value(f['dia'] / 2, u)}", "count": f["count"],
                                          "value_mm": round(f["dia"] / 2, 4), "view": view or "main",
                                          "at_mm": None, "leader_angle_deg": st["leader_angle_deg"],
                                          "text_angle_deg": 0.0, "arc_sweep_deg": 90.0})
        for f in p.features:
            if f["type"] == "slot":
                self.callouts.append({"id": self._id(), "kind": "radius", "purpose": "slot ends",
                                      "feature": f["id"], "text": "2X R",   # full R ends: no value (Y14.5)
                                      "count": 2, "value_mm": round(f["width"] / 2, 4),
                                      "view": _view_along(self.views, f["open_axis"]) or "main",
                                      "at_mm": [round(c, 4) for c in f["center"]],
                                      "leader_angle_deg": st["leader_angle_deg"], "text_angle_deg": 0.0,
                                      "arc_sweep_deg": 180.0})

    # ---------------------------------------------------------------- placement
    def _place(self):
        st = self.st
        first, gap = st["first_row_mm"], st["row_gap_mm"]
        sides = copy.deepcopy(_OLD_SIDES)
        for role, m in (st.get("sides") or {}).items():
            sides.setdefault(role, {}).update(m)
        if self.p.cls == "turned":
            sides["main"] = {"horizontal": "top", "vertical": "left"}
        stacks = {}
        for d in self.dims:
            if d["kind"] not in ("linear", "ordinate"):
                continue
            d["side"] = sides[d["view"]][d["orientation"]]
            d["stack"] = f"{d['view']}:{d['side']}"
            stacks.setdefault(d["stack"], []).append(d)
        for key, ds in stacks.items():
            ords = [d for d in ds if d["kind"] == "ordinate"]
            lin = [d for d in ds if d["kind"] == "linear"]
            for d in ords:
                d["row"] = 0
                d["offset_mm"] = first
            row0 = 1 if ords else 0
            placed = []
            for d in sorted(lin, key=lambda d: (d["value_mm"] if d["count"] in (None, 1) else
                                                abs(d["levels"][-1] - d["levels"][0]), d["id"])):
                lo, hi = self._span(d)
                r = row0
                for q in placed:
                    qlo, qhi = self._span(q)
                    if lo < qhi - 1e-6 and qlo < hi - 1e-6:
                        r = max(r, q["row"] + 1)
                d["row"] = r
                d["offset_mm"] = round(first + r * gap, 3)
                placed.append(d)
        for d in self.dims + self.callouts:
            d.setdefault("side", None)

    @staticmethod
    def _span(d):
        vs = d.get("levels") or [d["from_mm"], d["to_mm"]]
        return min(vs + [d["from_mm"], d["to_mm"]]), max(vs + [d["from_mm"], d["to_mm"]])

    # ---------------------------------------------------------------- run
    def _threads(self):
        """Thread designations get their class (Y14.6) when the style asks for it."""
        for h in self.p.holes:
            if h.get("thread"):
                h["thread"], w = drawstyle.thread_text(h["thread"], h.get("thread_class"), self.st)
                if w:
                    self.warnings.append(f"{h.get('id')}: {w}")
        for f in self.p.features:
            if f.get("thread"):
                f["thread"], w = drawstyle.thread_text(f["thread"], f.get("thread_class"), self.st,
                                                       external=True)
                if w:
                    self.warnings.append(f"{f.get('id')}: {w}")

    def _title_block(self):
        tb = self.st.get("title_block")
        if not tb:
            return None
        u = "inch" if self.unit == "inch" else "mm"
        out = {"units_note": (tb.get("units_note") or {}).get(u),
               "tolerance_heading": tb.get("tolerance_heading"),
               "general_tolerances": (tb.get("general_tolerances") or {}).get(u),
               "stock_size": self.stock_text,
               "fields": list(tb.get("fields") or []),
               "date_format": tb.get("date_format"), "projection": tb.get("projection"),
               "first_revision": tb.get("first_revision")}
        if any(d.get("stock") for d in self.dims) and not out["stock_size"]:
            out["stock_size"] = " x ".join(self._fmt(v, "reference") for v in self.stock_mm)
        return out

    def run(self):
        p = self.p
        self._threads()
        self._requirements()
        self._callouts()           # may add open-pocket depth edges to the tree
        for i in range(3):
            self._cur_levels = self.levels[i]
            self._emit_axis(i, self._solve_axis(i))
        self._diameters()
        self._place()
        used = {d["view"] for d in self.dims + self.callouts if d.get("view")}
        used |= {t["view"] for t in self.tables if t.get("view")}
        used.add("main")
        views = [dict(self.views[r]) for r in ("main", "above", "right") if r in used]
        pos = {"main": "center", "above": self.st.get("edge_view_position", "above"), "right": "right"}
        for v in views:
            v["position"] = pos[v["role"]]
        if p.cls == "turned":
            views[0]["role_name"] = "profile"
            for v in views[1:]:
                v["role_name"] = "end" if v["looks_along"] == AX[p.turned["axis"]] else v["role"]
        dat = self.dat

        def dj(d):
            if d is None:
                return None
            out = {"axis": AX[d["axis"]], "source": d.get("source")}
            if d.get("kind") == "axis":
                out.update(kind="axis", center_mm=[round(c, 4) for c in d["center"]])
            else:
                out.update(kind="face", side=("+" if d["sign"] > 0 else "-") + AX[d["axis"]],
                           level_mm=round(d["level"], 4), area_mm2=d.get("area"))
            return out
        model = self._model_section()
        return {
            "schema": SCHEMA, "unit": self.unit, "style": dict(self.st), "part_class": p.cls,
            "envelope_mm": {"min": [round(v, 4) for v in p.lo], "max": [round(v, 4) for v in p.hi],
                            "size": [round(v, 4) for v in p.size]},
            "datums": {"A": dj(dat["A"]), "B": dj(dat["B"]), "C": dj(dat["C"])},
            "origin_mm": [round(self._datum_level(i)[0], 4) for i in range(3)],
            "views": views,
            "dimensions": self.dims,
            "callouts": self.callouts,
            "hole_tables": self.tables,
            "notes": self.notes,
            "questions": dat["questions"],
            "warnings": self.warnings,
            "model": model,
            "summary": self._summary(views),
            "title_block": self._title_block(),
        }

    def _model_section(self):
        """What the DM rules need to know about the part (dimrules reads only this and the dims)."""
        p = self.p
        feats = []
        for h in p.holes:
            feats.append({"id": h["id"], "type": "hole", "axis": AX[h["axis"][0]] if h["axis"] else None,
                          "dia_mm": round(h["dia"], 4), "count": h["count"],
                          "centers_mm": [[round(c, 4) for c in cc] for cc in h["centers"]],
                          "bolt_circle": bool(h.get("bolt_circle")), "in_table": h["id"] in self.table_holes})
        for f in p.features:
            rec = {"id": f["id"], "type": f["type"], "open_axis": AX[f["open_axis"]],
                   "center_mm": [None if c is None else round(c, 4) for c in f["center"]]}
            walls = {}
            for j, s in f["size"].items():
                walls[AX[j]] = [round(f["center"][j] - s / 2, 4), round(f["center"][j] + s / 2, 4)]
            rec["walls_mm"] = walls
            rec["located_by"] = "centre" if f["type"] == "slot" else "wall"
            if f.get("dia"):
                rec["dia_mm"] = round(f["dia"], 4)
            feats.append(rec)
        levels = {}
        for i in range(3):
            areas = {}
            for pl in p.planes:
                if pl["axis"] == i:
                    k = round(pl["level"], 3)
                    areas[k] = max(areas.get(k, 0), pl["area"])
            levels[AX[i]] = [{"v": round(nd["v"], 4), "features": sorted({t[0] for t in nd["tags"]}),
                              "face_area_mm2": areas.get(round(nd["v"], 3))} for nd in self.levels[i].nodes]
        return {"part_class": p.cls, "envelope_mm": {"min": [round(v, 4) for v in p.lo],
                                                    "max": [round(v, 4) for v in p.hi]},
                "turned": {"axis": AX[p.turned["axis"]], "dia_mm": round(p.turned["dia"], 4)} if p.turned else None,
                "datum_levels_mm": {AX[i]: round(self._datum_level(i)[0], 4) for i in range(3)},
                "features": feats, "levels": levels, "max_face_area_mm2": {
                    AX[i]: max([pl["area"] for pl in p.planes if pl["axis"] == i] or [0]) for i in range(3)}}

    def _summary(self, views):
        by = {}
        for d in self.dims:
            by[d["scheme"] or d["kind"]] = by.get(d["scheme"] or d["kind"], 0) + 1
        parts = [f"{len(self.dims)} dimension(s) ({', '.join(f'{n} {k}' for k, n in sorted(by.items()))})",
                 f"{len(self.callouts)} callout(s)", f"{len(self.tables)} hole table(s)",
                 f"views: {', '.join(v['role'] + ' ' + v['sw_view'] for v in views)}"]
        return "; ".join(parts)


def plan_to_markdown(plan: Dict) -> str:
    """A short human-readable listing of a plan (for Claude to show the user before drawing)."""
    lines = [f"Dimension plan ({plan['part_class']}, {plan['unit']}): {plan['summary']}"]
    for k in ("A", "B", "C"):
        d = plan["datums"].get(k)
        if d:
            where = d.get("side") or "axis"
            lines.append(f"- Datum {k}: {where} {d['axis']}" + (f" at {d['level_mm']} mm" if "level_mm" in d else ""))
    for d in plan["dimensions"]:
        lines.append(f"- {d['id']} {d['view']} {d.get('scheme') or d['kind']}: {d['text']}"
                     + (f"  ({d.get('from')} -> {d.get('to')})" if d.get("axis") else ""))
    for c in plan["callouts"]:
        lines.append(f"- {c['id']} {c['view']} {c['kind']}: {c['text']}")
    for t in plan["hole_tables"]:
        lines.append(f"- hole table on the {t['face_axis']} face, {len(t['rows'])} holes")
    for q in plan["questions"]:
        lines.append(f"- QUESTION: {q['question']} {q['options']}")
    for w in plan["warnings"]:
        lines.append(f"- warning: {w}")
    return "\n".join(lines)


def copy_plan(plan: Dict) -> Dict:
    return copy.deepcopy(plan)

