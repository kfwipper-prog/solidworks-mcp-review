"""
SYNTHETIC drawing snapshots for the layout research (research/layout.py).

None of these were read from a real SolidWorks drawing: they are built here, in millimetres, to
look like the crowded spots the fix loop meets (stacked baseline dimensions, hole callouts piled
into one corner, text against the title block or the sheet edge, two views sharing a gap). The
committed JSON in research/layouts/ is this module's output; a test keeps the two equal.

``python -m research.layout_fixtures`` rewrites research/layouts/*.json.
"""

import json
import os
import random
import sys

from .layout import LAYOUT_DIR, SCHEMA, validate_snapshot

SHEET = (297.0, 210.0)                       # A4 landscape
TEXT_W = 0.62                                # character width / text height, as in drawcheck


def _r(v):
    return [round(float(x), 3) for x in v]


def _box(cx, cy, text, h):
    w = max(1, len(text)) * h * TEXT_W
    return _r((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))


def plate(name, x0, y0, w, h, holes=()):
    """A rectangular view: its outline, edges and hole circles."""
    x1, y1 = x0 + w, y0 + h
    segs = [(x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)]
    return ({"name": name, "outline_mm": _r((x0, y0, x1, y1)), "scale": 1},
            [_r(s) for s in segs], [_r(c) for c in holes])


def lin_dim(name, view, axis, a, b, start, level, text=None, shift=0.0, h=3.5):
    """A linear dimension measuring a..b along `axis`. Extension lines leave the part at `start`
    (y for an x dimension, x for a y dimension) and reach `level`, where the dimension line runs.
    The text sits on (x) or in a gap of (y) the dimension line, `shift` mm along it from the middle."""
    text = text or f"{abs(b - a):g}"
    mid = (a + b) / 2 + shift
    s = 1 if level > start else -1
    if axis == "x":
        cx, cy = mid, level + h / 2 + 0.75
        lines = [{"role": "ext", "points": _r((a, start + s, a, level + 1.5 * s))},
                 {"role": "ext", "points": _r((b, start + s, b, level + 1.5 * s))},
                 {"role": "dim", "points": _r((a, level, b, level))}]
    else:
        cx, cy = level, mid
        lo, hi = min(a, b), max(a, b)
        lines = [{"role": "ext", "points": _r((start + s, a, level + 1.5 * s, a))},
                 {"role": "ext", "points": _r((start + s, b, level + 1.5 * s, b))},
                 {"role": "dim", "points": _r((level, lo, level, max(lo, cy - h)))},
                 {"role": "dim", "points": _r((level, min(hi, cy + h), level, hi))}]
    return {"name": f"{name}@{view}", "view": view, "kind": "dimension", "type": 2,
            "value_mm": round(abs(b - a), 3), "axis": axis, "text": text, "height_mm": h,
            "position_mm": _r((cx, cy)), "boxes_mm": [_box(cx, cy, text, h)], "lines_mm": lines}


def leader_note(name, view, text, at, anchor, h=3.5):
    """A note at `at` with a leader to `anchor` (a hole edge, say)."""
    box = _box(at[0], at[1], text, h)
    side = box[0] if anchor[0] < at[0] else box[2]
    return {"name": f"{name}@{view}", "view": view, "kind": "note", "type": 0, "axis": None,
            "text": text, "height_mm": h, "position_mm": _r(at), "boxes_mm": [box],
            "lines_mm": [{"role": "leader", "points": _r((side, at[1], anchor[0], anchor[1]))}]}


def _title_block():
    """Sheet-format text in the bottom-right corner (the rule check builds the title-block region
    from it) and the general note bottom-left."""
    rows = [("TITLE", "BRACKET", 212, 28), ("DWG NO", "SW-0001", 212, 20), ("SCALE", "SCALE 1:1", 212, 12),
            ("REV", "REV A", 262, 12), ("SHEET", "SHEET 1 OF 1", 262, 20)]
    out = [{"name": f"{n}@Sheet1", "kind": "title_block", "type": 0, "text": t, "height_mm": 3.0,
            "position_mm": _r((x + len(t) * 1.86 / 2, y)), "boxes_mm": [_r((x, y - 1.5, x + len(t) * 1.86, y + 1.5))]}
           for n, t, x, y in rows]
    note = ("UNITS: MILLIMETERS. TOLERANCES UNLESS OTHERWISE SPECIFIED: X.X ±0.1. "
            "INTERPRET DIMENSIONS AND TOLERANCES PER ASME Y14.5-2018")
    out.append({"name": "GeneralNote@Sheet1", "kind": "title_block", "type": 0, "text": note, "height_mm": 3.5,
                "position_mm": [50.0, 11.75], "boxes_mm": [[10.0, 10.0, 90.0, 13.5]]})
    return out


def snapshot(id_, description, views, items):
    vs, segs, circles = [], [], []
    for v, s, c in views:
        vs.append(v)
        segs += s
        circles += c
    doc = {"schema": SCHEMA, "id": id_, "synthetic": True, "description": description,
           "sheet": {"size_mm": list(SHEET)}, "views": vs,
           "geometry": {"segments_mm": segs, "circles_mm": circles},
           "items": items + _title_block()}
    return validate_snapshot(doc)


# --------------------------------------------------------------------------- hand-made drawings
def pair_overlap():
    v = "Drawing View1"
    return snapshot("pair_overlap", "a width dimension and a note on the same spot above the view",
                    [plate(v, 60, 70, 120, 70)],
                    [lin_dim("D1", v, "x", 60, 180, 140, 150),
                     leader_note("Note1", v, "BREAK EDGES", (121, 152.5), (150, 140))])


def baseline_stack():
    v = "Drawing View1"
    items = [lin_dim(f"D{i + 1}", v, "x", 60, x, 140, 147 + 3 * i, shift=-(x - 60) / 2 + 12 + 2 * i)
             for i, x in enumerate((95, 120, 150, 180))]
    return snapshot("baseline_stack", "four baseline dimensions stacked 3 mm apart, their text bunched at the "
                    "left: text on text and dimension lines through text", [plate(v, 60, 70, 120, 70)], items)


def hole_callouts():
    v = "Drawing View1"
    holes = [(80 + 30 * c, 90 + 30 * r, 3) for r in range(2) for c in range(3)]
    notes = [leader_note(f"Note{i + 1}", v, t, (182, 146 - 3 * i), (holes[i][0] + 3, holes[i][1]))
             for i, t in enumerate(("2X Ø6 THRU", "Ø6 THRU", "M5X0.8 - 6H", "Ø6 THRU ALL"))]
    return snapshot("hole_callouts", "four hole callouts piled up past the view's top-right corner, leaders crossing",
                    [plate(v, 60, 70, 120, 70, holes)], notes)


def corner_squeeze():
    v = "Drawing View1"
    items = [lin_dim("D1", v, "y", 45, 105, 280, 292),
             lin_dim("D2", v, "y", 45, 80, 280, 286),
             lin_dim("D3", v, "x", 200, 280, 45, 27),
             lin_dim("D4", v, "x", 200, 245, 45, 21, shift=4)]
    return snapshot("corner_squeeze", "a view just above the title block: dimensions over it and against the sheet edge",
                    [plate(v, 200, 45, 80, 60)], items)


def text_on_part():
    v = "Drawing View1"
    holes = [(100, 100, 8), (150, 115, 5)]
    items = [lin_dim("D1", v, "x", 60, 180, 140, 137, shift=-20),
             lin_dim("D2", v, "y", 70, 140, 60, 63),
             lin_dim("D3", v, "x", 60, 100, 70, 98, shift=2),
             leader_note("Note1", v, "Ø16 THRU", (104, 112), (106, 105))]
    return snapshot("text_on_part", "dimensions and a callout whose text was left on the part",
                    [plate(v, 60, 70, 120, 70, holes)], items)


def two_views():
    f, r = "Drawing View1", "Drawing View2"
    items = [lin_dim("D1", f, "y", 70, 140, 160, 168),
             lin_dim("D2", f, "y", 70, 110, 160, 175),
             lin_dim("D3", r, "y", 70, 140, 190, 183),
             lin_dim("D4", r, "y", 90, 140, 190, 176, shift=-6)]
    return snapshot("two_views", "front and right views 30 mm apart, both views' dimensions in the gap",
                    [plate(f, 40, 70, 120, 70), plate(r, 190, 70, 40, 70)], items)


HANDMADE = (pair_overlap, baseline_stack, hole_callouts, corner_squeeze, text_on_part, two_views)


# ----------------------------------------------------------------------------------- random ones
def random_snapshot(seed):
    """A seeded random plate drawing with 5 to 10 dimensions and 0 to 3 callouts, placed carelessly
    (close levels, text shifted along the line), so most have something for the loop to fix."""
    rnd = random.Random(seed)
    v = "Drawing View1"
    w, h = rnd.uniform(60, 140), rnd.uniform(40, 80)
    x0, y0 = rnd.uniform(30, 250 - w), rnd.uniform(55, 190 - h)
    x1, y1 = x0 + w, y0 + h
    holes = [(rnd.uniform(x0 + 8, x1 - 8), rnd.uniform(y0 + 8, y1 - 8), rnd.choice((2.5, 3, 4.5)))
             for _ in range(rnd.randint(0, 4))]
    items = []
    for i in range(rnd.randint(5, 10)):
        axis = rnd.choice("xy")
        lo, hi = (x0, x1) if axis == "x" else (y0, y1)
        a = lo
        b = rnd.uniform(lo + 10, hi) if rnd.random() < 0.7 else hi
        if axis == "x":
            up = rnd.random() < 0.7
            start, level = (y1, y1 + rnd.uniform(4, 22)) if up else (y0, y0 - rnd.uniform(4, 22))
        else:
            right = rnd.random() < 0.6
            start, level = (x1, x1 + rnd.uniform(4, 22)) if right else (x0, x0 - rnd.uniform(4, 22))
        items.append(lin_dim(f"D{i + 1}", v, axis, a, b, start, level, shift=rnd.uniform(-0.4, 0.4) * (b - a)))
    for j, (cx, cy, r) in enumerate(holes[:rnd.randint(0, 3)]):
        at = (rnd.uniform(x1 - 10, x1 + 25), rnd.uniform(y1 - 5, y1 + 15))
        items.append(leader_note(f"Note{j + 1}", v, rnd.choice(("Ø6 THRU", "2X Ø5 THRU", "M4X0.7 - 6H")), at,
                                 (cx + r, cy)))
    return snapshot(f"random_{seed:02d}", f"seeded random plate drawing (seed {seed})",
                    [plate(v, x0, y0, w, h, holes)], items)


def write_all(folder=LAYOUT_DIR):
    os.makedirs(folder, exist_ok=True)
    paths = []
    for make in HANDMADE:
        doc = make()
        p = os.path.join(folder, f"{doc['id']}.json")
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(doc, f, indent=1, ensure_ascii=False)
            f.write("\n")
        paths.append(p)
    return paths


if __name__ == "__main__":
    for p in write_all():
        print(p)
    sys.exit(0)
