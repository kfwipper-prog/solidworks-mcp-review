"""
Dimensioning-method rules DM1-DM16 (pure Python, no SolidWorks)
----------------------------------------------------------------
drawcheck.py scores how a drawing LOOKS (overlaps, text, sheet). These rules score how it is
DIMENSIONED: datums, redundancy, sizes given directly, row spacing, true-shape views, patterns,
hole tables and the style profile. They come from the Dec 10 auto-dimensioning report (section 7)
and are listed in docs/DRAWING_RULES.md.

They work on plain data, so the same code checks a dimension plan before anything is drawn
(check_plan) and a finished drawing once the live SolidWorks side has turned its dimensions into records
(check_dimensions):

    check_plan(plan, final=True)
    check_dimensions(dims, model, views=None, hole_tables=None, style=None, final=False,
                     with_drawcheck=False)

dims: one record per dimension or callout (the plan's "dimensions" + "callouts" have this shape):

    id            name (e.g. "D1@Drawing View1")
    kind          linear | ordinate | diameter | radius | angle | callout
    axis          model axis the dimension measures along: "x" | "y" | "z" (linear / ordinate)
    from_mm/to_mm model levels (mm) along that axis at the two ends; ordinate: base level / value
    levels        optional, for an "nX pitch" dimension: every level of the pattern
    count         nX count (pitch dimensions, callouts)
    reference     True when shown in parentheses (REF)
    ordinate_base True for the 0 of an ordinate set
    view          view key (role or name) matching views[*]["role"] or ["name"]
    side, offset_mm  side of the view and distance of the dimension line from the part (sheet mm)
    stack         optional stack key; default view + side
    text, text_angle_deg, feature, purpose, scheme, own_size     optional
    ends_hidden   True when an end sits on a hidden edge (the live adapter fills this in)
    arc_sweep_deg sweep of the arc a radius / diameter dimension points at (the live adapter fills this in)
    value_mm      value (diameter / radius dimensions)

model: the plan's "model" section (dimplan._model_section): part class, envelope, turned axis and
diameter, datum levels, features (holes with centres and axis; slots / pockets / grooves with
walls), and per-axis levels with the features each serves.

views: [{"role" or "name": key, "looks_along": "x" | "y" | "z"}].

Each issue: {"kind", "rule" (DM#), "catalog" (the 56-rule ID it refines), "severity", "message",
"items", "where_mm", "fix"}, like drawcheck's. Score = 5 per error, 2 per warning, 0.5 per info.

with_drawcheck=True: drawcheck already checks closed loops (closed_chain, D3) and same-view
duplicates on the sheet, so DM1 and same-view exact repeats are left out to avoid counting twice.
"""

from typing import Dict, List, Optional

TOL = 0.01      # mm

SEV_W = {"error": 5.0, "warning": 2.0, "info": 0.5}

# kind: (rule id, catalog rule it refines, severity, hidden = only with final=True)
RULES = {
    "closed_chain": ("DM1", "D3", "error", False),
    "double_location": ("DM2", "D3", "error", False),
    "mixed_origins": ("DM3", "D6", "warning", False),
    "origin_not_functional": ("DM4", "D6", "warning", False),
    "size_by_subtraction": ("DM5", "D2", "error", False),
    "missing_overall": ("DM6", "D2", "warning", False),
    "hidden_line_dim": ("DM7", "D8", "error", False),
    "not_true_shape": ("DM8", "V3", "warning", False),
    "row_spacing": ("DM9", "D14", "warning", False),
    "larger_inside": ("DM10", "D13", "warning", False),
    "pattern_unrolled": ("DM11", "D2", "warning", False),
    "hole_table_due": ("DM12", "D2", "info", False),
    "ordinate_misuse": ("DM13", "D6", "info", False),
    "turned_dia_in_end_view": ("DM14", "V3", "warning", False),
    "arc_type": ("DM15", "D17", "warning", False),
    "style_mismatch": ("DM16", "D12", "info", True),
}
PENALTY = {k: SEV_W[v[2]] for k, v in RULES.items()}
COVERED_BY_DRAWCHECK = {"closed_chain"}

DEFAULT_STYLE = {"first_row_mm": 10.0, "row_gap_mm": 6.0, "ordinate_min_locations": 6, "ordinate_on_turned": False,
                 "hole_table_min_holes": 8, "hole_table_min_sizes": 3, "hole_table_min_rows": 4,
                 "text": "horizontal", "scheme_default": "baseline"}


def _issue(kind, msg, items, fix, where=None):
    rule, cat, sev, _ = RULES[kind]
    return {"kind": kind, "rule": rule, "catalog": cat, "severity": sev, "message": msg, "items": list(items),
            "where_mm": where, "fix": fix}


def _close(a, b, tol=TOL):
    return a is not None and b is not None and abs(a - b) <= tol


def _span(d):
    vs = [v for v in (d.get("levels") or []) + [d.get("from_mm"), d.get("to_mm")] if v is not None]
    return (min(vs), max(vs)) if vs else (0.0, 0.0)


def _edges_of(d):
    """Level pairs a linear / ordinate dimension ties together."""
    if d.get("kind") not in ("linear", "ordinate") or d.get("axis") is None or d.get("ordinate_base"):
        return []
    lv = d.get("levels")
    if lv and len(lv) >= 2:
        return list(zip(lv, lv[1:]))
    if d.get("from_mm") is None or d.get("to_mm") is None or _close(d["from_mm"], d["to_mm"]):
        return []
    return [(d["from_mm"], d["to_mm"])]


class _Ctx:
    def __init__(self, dims, model, views, tables, style):
        self.dims = [d for d in dims if d]
        self.model = model or {}
        self.views = views or []
        self.tables = tables or []
        self.st = dict(DEFAULT_STYLE)
        self.st.update(style or {})
        env = self.model.get("envelope_mm") or {}
        self.lo = env.get("min")
        self.hi = env.get("max")
        self.levels = self.model.get("levels") or {}
        self.feats = {f["id"]: f for f in self.model.get("features") or []}
        self.look = {}
        for v in self.views:
            for key in (v.get("role"), v.get("name"), v.get("sw_view")):
                if key:
                    self.look[key] = v.get("looks_along")

    def level_tags(self, axis, v):
        for lv in self.levels.get(axis) or []:
            if _close(lv["v"], v):
                return set(lv.get("features") or [])
        return None

    def level(self, axis, v):
        for lv in self.levels.get(axis) or []:
            if _close(lv["v"], v):
                return lv
        return None

    def is_feature_level(self, axis, v):
        tags = self.level_tags(axis, v)
        if tags is None:
            return True            # unknown level: assume it belongs to some feature
        return bool(tags - {"envelope", "datum"})

    def is_origin_level(self, axis, v):
        """The level is a datum or envelope face (it may also hold features)."""
        tags = self.level_tags(axis, v)
        return bool(tags and tags & {"envelope", "datum"})

    def is_overall(self, d):
        if self.lo is None or d.get("axis") is None:
            return False
        i = "xyz".index(d["axis"])
        a, b = _span(d)
        return _close(a, self.lo[i]) and _close(b, self.hi[i])


# ------------------------------------------------------------------ DM1 / DM2: loops in the level graph
def _loops(c: _Ctx, with_drawcheck):
    out = []
    for axis in "xyz":
        ds = [d for d in c.dims if d.get("axis") == axis and not d.get("reference") and not d.get("own_size")
              and _edges_of(d)]
        if not ds:
            continue

        def order(d):
            if c.is_overall(d):
                return 2
            if d.get("purpose") == "size":
                return 0
            return 1
        ds.sort(key=lambda d: (order(d), d.get("id") or ""))
        nodes = []

        def node(v):
            for k, x in enumerate(nodes):
                if _close(x, v):
                    return k
            nodes.append(v)
            return len(nodes) - 1
        parent = {}

        def find(a):
            parent.setdefault(a, a)
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a
        adj = {}
        for d in ds:
            for a_v, b_v in _edges_of(d):
                a, b = node(a_v), node(b_v)
                if a == b:
                    continue
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[ra] = rb
                    adj.setdefault(a, []).append((b, d))
                    adj.setdefault(b, []).append((a, d))
                    continue
                path = _path(adj, a, b)
                others = []
                for x in path:
                    if x is not d and x not in others:
                        others.append(x)
                overall = c.is_overall(d) or any(c.is_overall(x) for x in others)
                names = [d.get("id")] + [x.get("id") for x in others]
                if overall and len(others) >= 2:
                    if not with_drawcheck:
                        out.append(_issue("closed_chain", f"{axis}: {d.get('id')} closes a loop with "
                                          f"{', '.join(n for n in names[1:])}; no member is a reference",
                                          names, "show the overall (or the least important link) as REF in "
                                          "parentheses, or drop one link"))
                else:
                    same = len(others) == 1 and others[0].get("view") == d.get("view") and \
                        _close(abs(others[0].get("to_mm", 0) - others[0].get("from_mm", 0)),
                               abs(d.get("to_mm", 0) - d.get("from_mm", 0)))
                    if with_drawcheck and same:
                        continue
                    out.append(_issue("double_location", f"{axis} = {nodes[b]:g} mm is located twice: by "
                                      f"{d.get('id')} and through {', '.join(n for n in names[1:])}",
                                      names, "keep one location per level: delete one, or mark it REF"))
    return out


def _path(adj, a, b):
    """Dimensions on the tree path from node a to node b."""
    prev = {a: None}
    q = [a]
    while q:
        x = q.pop(0)
        if x == b:
            break
        for y, d in adj.get(x, []):
            if y not in prev:
                prev[y] = (x, d)
                q.append(y)
    out = []
    x = b
    while prev.get(x):
        x, d = prev[x]
        out.append(d)
    return out


# ------------------------------------------------------------------ DM3 / DM4: origins
def _location_origin(c: _Ctx, d):
    """The non-feature end a location dimension starts from, or None if it isn't one."""
    if d.get("reference") or d.get("own_size") or d.get("ordinate_base") or d.get("axis") is None:
        return None
    if d.get("kind") == "ordinate":
        return d.get("from_mm")
    if d.get("kind") != "linear" or d.get("levels") or (d.get("count") or 1) > 1 or c.is_overall(d):
        return None
    a, b = d.get("from_mm"), d.get("to_mm")
    if a is None or b is None:
        return None
    fa, fb = c.is_feature_level(d["axis"], a), c.is_feature_level(d["axis"], b)
    if fa and fb:
        # Both ends hold a feature, but one of them may also be the datum / envelope face (a hole
        # pattern flush with the datum edge): that end is still where the location starts from.
        oa, ob = c.is_origin_level(d["axis"], a), c.is_origin_level(d["axis"], b)
        if oa != ob:
            return a if oa else b
        return None
    if fa == fb:
        return None
    return b if fa else a


def _origins(c: _Ctx):
    out = []
    groups = {}
    for d in c.dims:
        o = _location_origin(c, d)
        if o is not None:
            groups.setdefault((d["axis"], d.get("view")), []).append((o, d))
    for (axis, view), lst in groups.items():
        vals = []
        for o, _ in lst:
            if not any(_close(o, v) for v in vals):
                vals.append(o)
        if len(vals) > 1:
            out.append(_issue("mixed_origins", f"{view}: {axis} locations start from {len(vals)} origins "
                              f"({', '.join(f'{v:g}' for v in vals)} mm)", [d.get("id") for _, d in lst],
                              "locate every feature in this direction from one datum"))
        # DM4: the most used origin should be a real, sizeable face
        common = max(vals, key=lambda v: sum(1 for o, _ in lst if _close(o, v)))
        lv = c.level(axis, common)
        biggest = (c.model.get("max_face_area_mm2") or {}).get(axis) or 0
        if lv is not None:
            weak = lv.get("weak")
            area = lv.get("face_area_mm2")
            small = area is not None and biggest > 0 and area < 0.1 * biggest
            if weak or small:
                why = "a chamfer edge or fillet tangent" if weak else f"a face of {area:g} mm2 " \
                    f"(under 10 % of the largest {axis} face, {biggest:g} mm2)"
                out.append(_issue("origin_not_functional", f"{view}: the {axis} origin at {common:g} mm is {why}",
                                  [d.get("id") for o, d in lst if _close(o, common)],
                                  "measure from the mounting or locating face (datum B / C)"))
    return out


# ------------------------------------------------------------------ DM5 / DM6: sizes and overall
def _sizes(c: _Ctx):
    out = []
    for f in c.feats.values():
        if f.get("type") not in ("pocket", "slot", "groove", "boss", "notch"):
            continue
        for axis, (lo, hi) in (f.get("walls_mm") or {}).items():
            direct = any(d.get("axis") == axis and d.get("kind") == "linear" and not d.get("levels")
                         and ((_close(d.get("from_mm"), lo) and _close(d.get("to_mm"), hi))
                              or (_close(d.get("from_mm"), hi) and _close(d.get("to_mm"), lo)))
                         for d in c.dims)
            if not direct:
                out.append(_issue("size_by_subtraction", f"{f['id']} ({f['type']}): its {axis} size "
                                  f"{hi - lo:g} mm is not dimensioned directly", [f["id"]],
                                  f"add a {hi - lo:g} mm dimension between its two walls"))
    return out


def _overall(c: _Ctx):
    out = []
    if c.lo is None:
        return out
    turned = c.model.get("turned")
    axes = [turned["axis"]] if turned else ["x", "y", "z"]
    for axis in axes:
        i = "xyz".index(axis)
        lo, hi = c.lo[i], c.hi[i]
        ok = False
        for d in c.dims:
            if d.get("axis") != axis:
                continue
            if d.get("kind") == "linear" and c.is_overall(d):
                ok = True
            if d.get("kind") == "ordinate" and not d.get("ordinate_base") and (
                    (_close(d.get("from_mm"), lo) and _close(d.get("to_mm"), hi)) or
                    (_close(d.get("from_mm"), hi) and _close(d.get("to_mm"), lo))):
                ok = True
        if not ok:
            out.append(_issue("missing_overall", f"overall {axis} size {hi - lo:g} mm is not shown", [],
                              "add the overall dimension (outermost row), or as REF if it closes a chain"))
    if turned:
        od = turned.get("dia_mm")
        if od and not any(d.get("kind") == "diameter" and _close(d.get("value_mm"), od, 0.05) for d in c.dims):
            out.append(_issue("missing_overall", f"outside diameter {od:g} mm is not shown", [],
                              "add the outside diameter in the profile view"))
    return out


# ------------------------------------------------------------------ DM7 / DM8 / DM14 / DM15: views and arcs
def _views(c: _Ctx):
    out = []
    for d in c.dims:
        if d.get("ends_hidden"):
            out.append(_issue("hidden_line_dim", f"{d.get('id')} ends on a hidden edge", [d.get("id")],
                              "dimension it in a view where the edge is visible, or add a section"))
    looks = set(c.look.values())
    holes = {f["id"]: f for f in c.feats.values() if f.get("type") == "hole" and f.get("axis")}
    for d in c.dims:
        if d.get("kind") not in ("linear", "ordinate", "diameter", "callout") or d.get("ordinate_base"):
            continue
        hid = d.get("feature") if d.get("feature") in holes else None
        if hid is None and d.get("axis") and d.get("kind") in ("linear", "ordinate"):
            tags = c.level_tags(d["axis"], d.get("to_mm")) or set()
            tags -= {"envelope", "datum"}
            if tags and tags <= set(holes) and len({holes[t]["axis"] for t in tags}) == 1:
                hid = sorted(tags)[0]
        if hid is None:
            continue
        ax = holes[hid]["axis"]
        seen = c.look.get(d.get("view"))
        if seen is not None and seen != ax and ax in looks:
            out.append(_issue("not_true_shape", f"{d.get('id')} dimensions hole {hid} in a view where it is not a "
                              f"circle; the view along {ax} shows it true shape", [d.get("id")],
                              f"move it to the view looking along {ax}"))
    turned = c.model.get("turned")
    if turned:
        t = turned["axis"]
        profile = any(v != t for v in c.look.values())
        for d in c.dims:
            if d.get("kind") == "diameter" and c.look.get(d.get("view")) == t and profile:
                out.append(_issue("turned_dia_in_end_view", f"{d.get('id')} gives a turned diameter in the end "
                                  "view", [d.get("id")], "dimension the diameter in the profile view"))
    for d in c.dims:
        sw = d.get("arc_sweep_deg")
        if sw is None:
            continue
        if d.get("kind") == "radius" and sw > 181:
            out.append(_issue("arc_type", f"{d.get('id')}: R on an arc of {sw:g}°; arcs over 180° take Ø",
                              [d.get("id")], "use a diameter dimension"))
        elif d.get("kind") == "diameter" and sw < 179:
            out.append(_issue("arc_type", f"{d.get('id')}: Ø on an arc of {sw:g}°; arcs under 180° take R",
                              [d.get("id")], "use a radius dimension"))
    return out


# ------------------------------------------------------------------ DM9 / DM10: rows
def _stacks(c: _Ctx):
    st = {}
    for d in c.dims:
        if d.get("kind") != "linear" or d.get("offset_mm") is None:
            continue
        key = d.get("stack") or f"{d.get('view')}:{d.get('side')}"
        st.setdefault(key, []).append(d)
    return st


def _rows(c: _Ctx):
    out = []
    first, gap = c.st["first_row_mm"], c.st["row_gap_mm"]
    for key, ds in _stacks(c).items():
        offs = sorted({round(d["offset_mm"], 2) for d in ds})
        if offs and offs[0] < first - 0.5:
            out.append(_issue("row_spacing", f"{key}: first row {offs[0]:g} mm from the part (minimum {first:g})",
                              [d.get("id") for d in ds if round(d["offset_mm"], 2) == offs[0]],
                              f"move the first row to {first:g} mm"))
        for a, b in zip(offs, offs[1:]):
            if b - a < gap - 0.5:
                out.append(_issue("row_spacing", f"{key}: rows {a:g} and {b:g} mm are {b - a:g} mm apart "
                                  f"(minimum {gap:g})", [d.get("id") for d in ds if round(d["offset_mm"], 2) in (a, b)],
                                  f"space rows {gap:g} mm apart"))
        for i, d in enumerate(ds):
            for e in ds[i + 1:]:
                (a0, a1), (b0, b1) = _span(d), _span(e)
                if not (a0 < b1 - TOL and b0 < a1 - TOL):
                    continue
                if _close(d["offset_mm"], e["offset_mm"], 0.5):
                    out.append(_issue("row_spacing", f"{key}: {d.get('id')} and {e.get('id')} overlap in one row",
                                      [d.get("id"), e.get("id")], "put the longer one on the next row out"))
                    continue
                long_, short = None, None
                if a1 - a0 > b1 - b0 + TOL:
                    long_, short = d, e
                elif b1 - b0 > a1 - a0 + TOL:
                    long_, short = e, d
                if long_ is not None and long_["offset_mm"] < short["offset_mm"]:
                    out.append(_issue("larger_inside", f"{key}: {long_.get('id')} is longer than {short.get('id')} "
                                      "but closer to the part", [long_.get("id"), short.get("id")],
                                      "put the shorter dimension nearest the part"))
    return out


# ------------------------------------------------------------------ DM11 / DM12 / DM13: patterns, tables, ordinate
def _even(vals):
    vals = sorted(vals)
    if len(vals) < 3:
        return False
    g = [b - a for a, b in zip(vals, vals[1:])]
    return max(g) - min(g) <= TOL


def _patterns(c: _Ctx):
    out = []
    for f in c.feats.values():
        if f.get("type") != "hole" or (f.get("count") or 0) < 3 or f.get("in_table") or not f.get("axis"):
            continue
        centers = f.get("centers_mm") or []
        for axis in "xyz":
            if axis == f["axis"]:
                continue
            i = "xyz".index(axis)
            vals = sorted({round(cc[i], 4) for cc in centers})
            if not (f.get("bolt_circle") or _even(vals)):
                continue
            hits = [d for d in c.dims if d.get("axis") == axis and d.get("kind") == "linear"
                    and not d.get("levels") and (d.get("count") or 1) == 1
                    and any(_close(d.get("to_mm"), v) or _close(d.get("from_mm"), v) for v in vals)]
            member_levels = {round(v, 3) for d in hits for v in (d.get("from_mm"), d.get("to_mm"))
                             if any(_close(v, x) for x in vals)}
            pitch = any(d.get("axis") == axis and ((d.get("count") or 1) > 1 or d.get("levels")) for d in c.dims)
            bc = f.get("bolt_circle") and any("BC" in (d.get("text") or "") for d in c.dims)
            if len(member_levels) >= 3 and not pitch and not bc:
                out.append(_issue("pattern_unrolled", f"{f['id']}: {len(member_levels)} members located one by one "
                                  f"along {axis}", [d.get("id") for d in hits],
                                  "locate the pattern once and give nX pitch (or the bolt circle)"))
    return out


def table_due(holes: List[Dict], style: Dict) -> bool:
    """Same thresholds as the planner: >= min_rows holes and (>= min_sizes sizes, or >= min_holes
    holes that are not one regular grid / bolt circle)."""
    n = sum(h.get("count") or len(h.get("centers_mm") or []) for h in holes)
    sizes = len({round(h.get("dia_mm") or 0, 3) for h in holes})
    regular = False
    if len(holes) == 1:
        h = holes[0]
        if h.get("bolt_circle"):
            regular = True
        else:
            ai = "xyz".index(h["axis"])
            regular = all(len(v) < 3 or _even(v) for v in (
                sorted({round(cc[j], 4) for cc in h.get("centers_mm") or []}) for j in range(3) if j != ai))
    return n >= style["hole_table_min_rows"] and (
        sizes >= style["hole_table_min_sizes"] or (n >= style["hole_table_min_holes"] and not regular))


def _tables(c: _Ctx):
    out = []
    by = {}
    for f in c.feats.values():
        if f.get("type") == "hole" and f.get("axis"):
            by.setdefault(f["axis"], []).append(f)
    for axis, hs in by.items():
        covered = any(t.get("face_axis") == axis for t in c.tables)
        if not covered and table_due(hs, c.st):
            n = sum(h.get("count") or 0 for h in hs)
            out.append(_issue("hole_table_due", f"{n} holes in {len({h.get('dia_mm') for h in hs})} size(s) on the "
                              f"{axis} face are dimensioned one by one", [h["id"] for h in hs],
                              "tag them and use a hole table from the datum origin"))
    for t in c.tables:
        if len(t.get("rows") or []) < c.st["hole_table_min_rows"]:
            out.append(_issue("hole_table_due", f"hole table on the {t.get('face_axis')} face has only "
                              f"{len(t.get('rows') or [])} hole(s)", [], "use callouts and location dimensions"))
    return out


def _ordinate(c: _Ctx):
    out = []
    groups = {}
    for d in c.dims:
        if d.get("kind") == "ordinate" and not d.get("ordinate_base"):
            groups.setdefault((d.get("axis"), d.get("view")), []).append(d)
    turned = c.model.get("turned")
    for (axis, view), ds in groups.items():
        n = len({round(d.get("to_mm") or 0, 3) for d in ds})
        if turned and not c.st["ordinate_on_turned"]:
            out.append(_issue("ordinate_misuse", f"{view}: ordinate dimensions on a turned part",
                              [d.get("id") for d in ds],
                              "use diameters plus baseline lengths from the locating shoulder"))
        elif n < c.st["ordinate_min_locations"]:
            out.append(_issue("ordinate_misuse", f"{view}: ordinate for only {n} {axis} location(s) "
                              f"(style threshold {c.st['ordinate_min_locations']})", [d.get("id") for d in ds],
                              "use baseline linear dimensions"))
    return out


# ------------------------------------------------------------------ DM16: style (hidden)
def _style(c: _Ctx):
    out = []
    if c.st.get("text") == "horizontal":
        bad = [d.get("id") for d in c.dims if d.get("text_angle_deg") is not None
               and min(abs(d["text_angle_deg"]) % 360, 360 - abs(d["text_angle_deg"]) % 360) > 1]
        if bad:
            out.append(_issue("style_mismatch", f"{len(bad)} dimension(s) with text that is not horizontal", bad,
                              "set the text horizontal (unidirectional)"))
    if c.st.get("scheme_default") == "baseline":
        bad = [d.get("id") for d in c.dims if d.get("scheme") == "chain" and d.get("purpose") not in ("pitch", None)]
        if bad:
            out.append(_issue("style_mismatch", f"{len(bad)} location(s) chained instead of baseline", bad,
                              "locate from the datum"))
    first, gap = c.st["first_row_mm"], c.st["row_gap_mm"]
    for key, ds in _stacks(c).items():
        offs = sorted({round(d["offset_mm"], 2) for d in ds})
        off_style = [o for k, o in enumerate(offs) if abs(o - (first + k * gap)) > 2.0]
        if off_style:
            out.append(_issue("style_mismatch", f"{key}: rows at {', '.join(f'{o:g}' for o in offs)} mm; the style "
                              f"puts them at {first:g} + n x {gap:g} mm", [d.get("id") for d in ds],
                              "use the style's row spacing"))
    return out


# ------------------------------------------------------------------ entry points
def check_dimensions(dims: List[Dict], model: Dict, views: Optional[List[Dict]] = None,
                     hole_tables: Optional[List[Dict]] = None, style: Optional[Dict] = None, final: bool = False,
                     with_drawcheck: bool = False) -> Dict:
    """Run DM1-DM15 (and DM16 with final=True). Returns {"issues", "penalty", "counts", "rules_run"}."""
    c = _Ctx(dims, model, views, hole_tables, style)
    issues = []
    for fn in (_loops,):
        issues += fn(c, with_drawcheck)
    for fn in (_origins, _sizes, _overall, _views, _rows, _patterns, _tables, _ordinate):
        issues += fn(c)
    if final:
        issues += _style(c)
    counts = {}
    for i in issues:
        counts[i["kind"]] = counts.get(i["kind"], 0) + 1
    rules = sorted({v[0] for k, v in RULES.items() if (final or not v[3])
                    and not (with_drawcheck and k in COVERED_BY_DRAWCHECK)}, key=lambda r: int(r[2:]))
    return {"issues": issues, "penalty": round(sum(PENALTY[i["kind"]] for i in issues), 1), "counts": counts,
            "rules_run": rules}


def check_plan(plan: Dict, final: bool = True) -> Dict:
    """The DM rules on a dimension plan (dimplan.plan_dimensions output)."""
    return check_dimensions(list(plan.get("dimensions") or []) + list(plan.get("callouts") or []),
                            plan.get("model") or {}, views=plan.get("views"), hole_tables=plan.get("hole_tables"),
                            style=plan.get("style"), final=final)


def fix_loop_view(result: Dict) -> Dict:
    """The result without hidden rules, for a fix loop that must not optimise for them."""
    hidden = {k for k, v in RULES.items() if v[3]}
    issues = [i for i in result["issues"] if i["kind"] not in hidden]
    return {"issues": issues, "penalty": round(sum(PENALTY[i["kind"]] for i in issues), 1),
            "counts": {k: n for k, n in result["counts"].items() if k not in hidden}}


def score(base: float, result: Dict) -> float:
    """drawcheck score minus the DM penalty, floored at 0."""
    return max(0.0, round(base - result["penalty"], 1))


def describe() -> List[Dict]:
    return [{"kind": k, "rule": v[0], "catalog": v[1], "severity": v[2], "hidden": v[3]} for k, v in RULES.items()]


