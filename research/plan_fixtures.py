"""
SYNTHETIC sheet snapshots for the grouped layout planner (solidworks_mcp/automation/layoutplan.py).

None of these were read from a real SolidWorks drawing. The repository holds no sheet snapshots of
the NIST parts, so two STAND-INS are built here in their place, plus the plate fixture's drawing:

  ctc05_standin   a 200 x 120 mm plate on an A3 sheet with ten holes in five size groups; every hole
                  is sized by a callout and located by two baseline dimensions from the left and
                  bottom edges (datums). It stands in for CTC-05's crowded hole dimensioning. It is
                  NOT CTC-05's geometry, and its penalties are not comparable with the live runs.
  ctc04_standin   a 130 x 75 mm bracket with a 2 x 3 hole grid and its side view 30 mm away, so the
                  dimensions of both views compete for the gap. Not CTC-04's geometry either.
  plate_dims      the plate fixture (tests/offline/fixtures/plate/brief.json, configuration LONG) in
                  its "dims" scheme: top view with holes A and B, the 4-hole pattern and the notch,
                  and the front view with the thickness.

Each starts the way annotations look before any clean-up: placed one at a time near where they were
created, at rows too close together and in no particular order, callouts next to their holes.

``python -m research.plan_fixtures`` rewrites research/layouts/plan/*.json; a test keeps them equal.
"""

import json
import os
import sys

from .layout import SCHEMA, validate_snapshot
from .layout_fixtures import _box, _r, leader_note

PLAN_DIR = os.path.join(os.path.dirname(__file__), "layouts", "plan")
A3, A4 = (420.0, 297.0), (297.0, 210.0)


def loc_dim(name, view, axis, a, foot_a, b, foot_b, level, text=None, shift=0.0, h=3.5):
    """A linear dimension from coordinate a to b along `axis`. Its extension lines start at foot_a and
    foot_b (the other coordinate: y for an x dimension) and run to `level`, where the dimension line is.
    The text sits on the line (x) or in a gap of it (y), `shift` mm along it from the middle."""
    text = text or f"{abs(b - a):g}"
    mid = (a + b) / 2 + shift

    def ext(c, foot):
        s = 1 if level > foot else -1
        return _r((c, foot + s, c, level + 1.5 * s)) if axis == "x" else _r((foot + s, c, level + 1.5 * s, c))
    if axis == "x":
        cx, cy = mid, level + h / 2 + 0.75
        lines = [{"role": "ext", "points": ext(a, foot_a)}, {"role": "ext", "points": ext(b, foot_b)},
                 {"role": "dim", "points": _r((a, level, b, level))}]
    else:
        cx, cy = level, mid
        lo, hi = min(a, b), max(a, b)
        lines = [{"role": "ext", "points": ext(a, foot_a)}, {"role": "ext", "points": ext(b, foot_b)},
                 {"role": "dim", "points": _r((level, lo, level, max(lo, cy - h)))},
                 {"role": "dim", "points": _r((level, min(hi, cy + h), level, hi))}]
    return {"name": f"{name}@{view}", "view": view, "kind": "dimension", "type": 2,
            "value_mm": round(abs(b - a), 3), "axis": axis, "text": text, "height_mm": h,
            "position_mm": _r((cx, cy)), "boxes_mm": [_box(cx, cy, text, h)], "lines_mm": lines}


def view(name, x0, y0, w, h, holes=(), notch=None):
    """A rectangular view (optionally with a corner notch at the top right: (width, depth))."""
    x1, y1 = x0 + w, y0 + h
    if notch:
        nx, ny = x1 - notch[0], y1 - notch[1]
        pts = [(x0, y0), (x1, y0), (x1, ny), (nx, ny), (nx, y1), (x0, y1)]
    else:
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    segs = [_r((*pts[i], *pts[(i + 1) % len(pts)])) for i in range(len(pts))]
    return {"name": name, "outline_mm": _r((x0, y0, x1, y1)), "scale": 1}, segs, [_r(c) for c in holes]


def title_block(size):
    """Sheet-format text in the bottom-right corner and the general note bottom-left."""
    dx = size[0] - 297.0
    rows = [("TITLE", "BRACKET", 212, 28), ("DWG NO", "SW-0001", 212, 20), ("SCALE", "SCALE 1:1", 212, 12),
            ("REV", "REV A", 262, 12), ("SHEET", "SHEET 1 OF 1", 262, 20)]
    out = [{"name": f"{n}@Sheet1", "kind": "title_block", "type": 0, "text": t, "height_mm": 3.0,
            "position_mm": _r((x + dx + len(t) * 1.86 / 2, y)),
            "boxes_mm": [_r((x + dx, y - 1.5, x + dx + len(t) * 1.86, y + 1.5))]} for n, t, x, y in rows]
    note = ("UNITS: MILLIMETERS. TOLERANCES UNLESS OTHERWISE SPECIFIED: X.X ±0.1. "
            "INTERPRET DIMENSIONS AND TOLERANCES PER ASME Y14.5-2018")
    out.append({"name": "GeneralNote@Sheet1", "kind": "title_block", "type": 0, "text": note, "height_mm": 3.5,
                "position_mm": [50.0, 11.75], "boxes_mm": [[10.0, 10.0, 90.0, 13.5]]})
    return out


def snapshot(id_, description, size, views, items):
    vs, segs, circles = [], [], []
    for v, s, c in views:
        vs.append(v)
        segs += s
        circles += c
    doc = {"schema": SCHEMA, "id": id_, "synthetic": True, "description": description,
           "sheet": {"size_mm": list(size)}, "views": vs,
           "geometry": {"segments_mm": segs, "circles_mm": circles},
           "items": items + title_block(size)}
    return validate_snapshot(doc)


def _callout(name, v, text, hole, at):
    """A size callout at `at` with its leader to the hole's rim, on the side facing the text."""
    cx, cy, r = hole
    dx, dy = at[0] - cx, at[1] - cy
    n = max((dx * dx + dy * dy) ** 0.5, 1e-9)
    return leader_note(name, v, text, at, (round(cx + r * dx / n, 3), round(cy + r * dy / n, 3)))


# --------------------------------------------------------------------------------------- CTC-05
def ctc05_standin():
    v = "Drawing View1"
    x0, y0, w, h = 80.0, 100.0, 200.0, 120.0
    rel = [(20, 20, 8), (20, 100, 8), (180, 20, 8), (180, 100, 8), (60, 60, 12), (140, 60, 12),
           (100, 60, 20), (100, 25, 6), (100, 95, 6), (150, 95, 5)]
    holes = [(x0 + x, y0 + y, d / 2) for x, y, d in rel]
    H = {k: holes[i] for i, k in enumerate(("a1", "a2", "a3", "a4", "b1", "b2", "c", "d1", "d2", "e"))}
    items = []
    # x locations from the left edge (datum), on the bottom: rows 4-5 mm apart in creation order
    for k, (key, lvl, sh) in enumerate((("a1", -7, 0), ("b1", -12, 4), ("c", -16, -6), ("b2", -21, 8),
                                        ("e", -25, -12), ("a3", -30, 3))):
        cx, cy, r = H[key]
        items.append(loc_dim(f"X{k + 1}", v, "x", x0, y0, cx, cy - 1, y0 + lvl, shift=sh))
    items.append(loc_dim("XL", v, "x", x0, y0, x0 + w, y0, y0 - 9, shift=-30))
    # y locations from the bottom edge, on the left
    for k, (key, lvl, sh) in enumerate((("a1", -8, 0), ("d1", -13, 2), ("b1", -18, -4), ("d2", -23, 3),
                                        ("a2", -27, -2))):
        cx, cy, r = H[key]
        items.append(loc_dim(f"Y{k + 1}", v, "y", y0, x0, cy, cx - 1, x0 + lvl, shift=sh))
    items.append(loc_dim("YL", v, "y", y0, x0, y0 + h, x0, x0 - 11, shift=8))
    # callouts beside their holes: two on the part, three piled past the top-right corner
    items += [_callout("Note1", v, "4X Ø8 THRU", H["a1"], (x0 + 34, y0 + 30)),
              _callout("Note2", v, "2X Ø12 THRU", H["b1"], (x0 + 66, y0 + 74)),
              _callout("Note3", v, "Ø20 THRU", H["c"], (x0 + w + 14, y0 + h + 6)),
              _callout("Note4", v, "2X Ø6 THRU", H["d2"], (x0 + w + 16, y0 + h + 2)),
              _callout("Note5", v, "Ø5 THRU", H["e"], (x0 + w + 12, y0 + h + 10))]
    return snapshot("ctc05_standin", "STAND-IN for CTC-05 (not its geometry): ten holes in five size groups, "
                    "each sized by a callout and located from the left and bottom edges",
                    A3, [view(v, x0, y0, w, h, holes)], items)


# --------------------------------------------------------------------------------------- CTC-04
def ctc04_standin():
    t, s = "Drawing View1", "Drawing View2"
    x0, y0, w, h = 50.0, 70.0, 130.0, 75.0
    holes = [(x0 + x, y0 + y, 3.5) for y in (20, 55) for x in (25, 65, 105)]
    sx0 = x0 + w + 30
    items = [loc_dim("X1", t, "x", x0, y0, holes[0][0], holes[0][1] - 1, y0 - 6),
             loc_dim("X2", t, "x", x0, y0, holes[1][0], holes[1][1] - 1, y0 - 10, shift=-8),
             loc_dim("X3", t, "x", x0, y0, holes[2][0], holes[2][1] - 1, y0 - 14, shift=10),
             loc_dim("XL", t, "x", x0, y0, x0 + w, y0, y0 - 8, shift=20),
             loc_dim("Y1", t, "y", y0, x0 + w, holes[2][1], holes[2][0] + 1, x0 + w + 8),
             loc_dim("Y2", t, "y", y0, x0 + w, holes[5][1], holes[5][0] + 1, x0 + w + 13, shift=-6),
             loc_dim("YL", t, "y", y0, x0 + w, y0 + h, x0 + w, x0 + w + 18),
             _callout("Note1", t, "6X Ø7 THRU", holes[3], (x0 + 30, y0 + 66)),
             loc_dim("T1", s, "x", sx0, y0, sx0 + 12, y0, y0 - 7),
             loc_dim("H1", s, "y", y0, sx0, y0 + h, sx0, sx0 - 9, shift=4)]
    return snapshot("ctc04_standin", "STAND-IN for CTC-04 (not its geometry): a bracket with a 2 x 3 hole "
                    "grid and its side view 30 mm away; both views' dimensions in the gap",
                    A4, [view(t, x0, y0, w, h, holes), view(s, sx0, y0, 12, h)], items)


# ------------------------------------------------------------------------------- the plate fixture
def plate_dims():
    t, f = "Drawing View1", "Drawing View2"
    x0, y0, w, h = 60.0, 95.0, 127.0, 76.2
    rel = {"A": (19.05, 38.1, 3.0), "B": (44.45, 19.05, 3.0), "P1": (63.5, 25.4, 2.5), "P2": (101.6, 25.4, 2.5),
           "P3": (63.5, 50.8, 2.5), "P4": (101.6, 50.8, 2.5)}
    H = {k: (x0 + x, y0 + y, r) for k, (x, y, r) in rel.items()}
    nx, ny = x0 + w - 19.05, y0 + h - 12.7
    items = [loc_dim("D-LEN", t, "x", x0, y0, x0 + w, y0, y0 - 8, text="127"),
             loc_dim("D-AX", t, "x", x0, y0, H["A"][0], H["A"][1] - 1, y0 - 8, text="19.05"),
             loc_dim("D-BX", t, "x", x0, y0, H["B"][0], H["B"][1] - 1, y0 - 8, text="44.45"),
             loc_dim("D-PX1", t, "x", x0, y0, H["P1"][0], H["P1"][1] - 1, y0 - 12, text="63.5"),
             loc_dim("D-PX2", t, "x", x0, y0, H["P2"][0], H["P2"][1] - 1, y0 - 12, text="101.6", shift=-14),
             loc_dim("D-WID", t, "y", y0, x0, y0 + h, x0, x0 - 8, text="76.2"),
             loc_dim("D-AY", t, "y", y0, x0, H["A"][1], H["A"][0] - 1, x0 - 8, text="38.1"),
             loc_dim("D-BY", t, "y", y0, x0, H["B"][1], H["B"][0] - 1, x0 - 13, text="19.05"),
             loc_dim("D-PY1", t, "y", y0, x0 + w, H["P2"][1], H["P2"][0] + 1, x0 + w + 7, text="25.4"),
             loc_dim("D-PY2", t, "y", y0, x0 + w, H["P4"][1], H["P4"][0] + 1, x0 + w + 7, text="50.8", shift=6),
             loc_dim("D-NW", t, "x", nx, ny, x0 + w, ny, y0 + h + 6, text="19.05"),
             loc_dim("D-ND", t, "y", ny, nx, y0 + h, nx, x0 + w + 5, text="12.7"),
             _callout("Note-A", t, "Ø6 THRU", H["A"], (x0 + 30, y0 + 46)),
             _callout("Note-B", t, "Ø6 THRU", H["B"], (x0 + 50, y0 + 12)),
             _callout("Note-P", t, "4X Ø5 THRU", H["P3"], (x0 + 74, y0 + 58)),
             loc_dim("D-THK", f, "y", 40.0, x0, 49.525, x0, x0 - 8, text="9.525")]
    return snapshot("plate_dims", "the plate fixture's drawing (configuration LONG, dims scheme), built by "
                    "hand from tests/offline/fixtures/plate/brief.json: holes A and B, the 4-hole pattern, "
                    "the notch, and the thickness in the front view",
                    A4, [view(t, x0, y0, w, h, list(H.values()), notch=(19.05, 12.7)), view(f, x0, 40.0, w, 9.525)],
                    items)


PLAN_SNAPSHOTS = (ctc05_standin, ctc04_standin, plate_dims)


def committed():
    from .layout import load_snapshot
    return [load_snapshot(os.path.join(PLAN_DIR, f"{mk.__name__}.json")) for mk in PLAN_SNAPSHOTS]


def write_all(folder=PLAN_DIR):
    os.makedirs(folder, exist_ok=True)
    paths = []
    for make in PLAN_SNAPSHOTS:
        doc = make()
        p = os.path.join(folder, f"{make.__name__}.json")
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(doc, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
        paths.append(p)
    return paths


if __name__ == "__main__":
    for p in write_all():
        print(p)
    sys.exit(0)
