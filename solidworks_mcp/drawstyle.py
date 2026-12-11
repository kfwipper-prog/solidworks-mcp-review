"""
House drawing style (pure Python, no SolidWorks)
------------------------------------------------
The "house style" profile that the dimension planner (dimplan.py) uses by default, learned from
three of the maintainer's own finished part drawings (Dec 10, 2026) and checked against ASME Y14.5-2018
(dimensioning and tolerancing), Y14.1 (sheet / title block), Y14.2 (lines and lettering),
Y14.3 (views), Y14.6 (threads) and Y14.35 (revisions). Rule of the profile: where one of his
habits agrees with ASME it is adopted as-is; where it conflicts, ASME wins and HABITS says why.
The written profile is docs/HOUSE_STYLE.md; HABITS below is the same list in data form.

Only the style is recorded here: no names, part numbers, project or school text from the sample
drawings.

    from solidworks_mcp import drawstyle
    drawstyle.HOUSE_STYLE          # planner keys + title-block conventions
    drawstyle.fmt_number(6.35, "inch", 3)                    -> ".250"
    drawstyle.fmt_tolerance(28.575, -0.00762, -0.03048, "inch")["text"] -> "1.1250 -.0003/-.0012"
    drawstyle.parse_stock('1/2" x 2" x 4"')                  -> [12.7, 50.8, 101.6]  (mm)
    drawstyle.thread_text("1/4-20 UNC", None)                -> ("1/4-20 UNC-2B", "class 2B assumed ...")
"""

import re
from typing import Dict, List, Optional, Tuple

INCH = 25.4

# ------------------------------------------------------------------ the habits, one by one
# asme: "agrees" (adopted as seen), "agrees_if" (adopted, with the stated condition),
# "conflicts" (ASME followed instead). key: the HOUSE_STYLE key that implements it (None: not a
# planner decision, recorded for the drawing / title-block tools).
HABITS: List[Dict] = [
    {"id": "views", "seen": "Two orthographic views for simple parts: the plan view of the largest face, "
     "with the thin edge view directly below it (third-angle, projection symbol in the title block). "
     "No isometric, no hidden lines.",
     "asme": "agrees", "why": "Y14.3 asks for the fewest views that show the part fully; hidden lines may be "
     "left out when they add nothing.", "key": "edge_view_position"},
    {"id": "text", "seen": "All dimension and note text horizontal (unidirectional), vertical dimensions too.",
     "asme": "agrees", "why": "Unidirectional is the Y14.5 preferred reading direction.", "key": "text"},
    {"id": "units", "seen": "Inch drawings, stated in the title block; no leading zero (.375, .250).",
     "asme": "agrees", "why": "Y14.5 inch values have no zero before the decimal point.", "key": "unit"},
    {"id": "decimals", "seen": "Decimal places carry the tolerance: 2 places for overall and general sizes "
     "(3.00, 2.25), 3 places for hole sizes, hole locations and hole spacing (.375, 1.220, 1.500), with an "
     "X.X / X.XX / X.XXX / angle tolerance block.",
     "asme": "agrees", "why": "Y14.5 inch practice: the number of places selects the general tolerance.",
     "key": "inch_decimals"},
    {"id": "stock_ref", "seen": "Faces left at stock size are given as reference dimensions in parentheses "
     "((2.00), (.50), (.75)), with the stock size written in the title block; only cut faces get toleranced "
     "dimensions.",
     "asme": "agrees_if", "why": "A reference dimension controls nothing, so it is only acceptable when the stock "
     "size (and with it the mill tolerance) is stated in the title block; the planner keeps the REF only "
     "when nothing else is located from that face.", "key": "stock_ref"},
    {"id": "datums", "seen": "Features located from the face the part mounts on (bearing height from the base, "
     "hole from the bottom face), not from an arbitrary corner. No datum feature symbols or GD&T.",
     "asme": "agrees", "why": "Y14.5 wants features located from functional surfaces; GD&T is optional on simple "
     "plus/minus drawings.", "key": None},
    {"id": "hole_pairs", "seen": "Two holes: edge to the first hole, then hole to hole (.250 then 1.500).",
     "asme": "agrees", "why": "Hole-to-hole spacing is the functional dimension of a pair; it does not close a chain.",
     "key": None},
    {"id": "placement", "seen": "Dimensions outside the outline, shortest nearest the part, overall dimension "
     "outermost; horizontal dimensions below the view, vertical ones mostly on the right.",
     "asme": "agrees", "why": "Y14.5 places dimensions outside the view, smaller inside larger so extension lines do "
     "not cross dimension lines.", "key": "sides"},
    {"id": "spacing", "seen": "Dimension rows roughly 7-10 mm from the part and about 9 mm apart (measured on "
     "the prints).",
     "asme": "conflicts", "why": "The 9 mm row gap is kept, but the first row stays at 10 mm: Y14.2 recommends "
     "at least 10 mm (.38 in) from the outline, and two of the measured first rows were closer.",
     "key": "first_row_mm"},
    {"id": "count_prefix", "seen": "Repeated features as 2X / 4X with a space before the value.",
     "asme": "agrees", "why": "Same as the Y14.5 'nX' form.", "key": None},
    {"id": "leaders", "seen": "Hole callouts on straight inclined leaders with a short horizontal shoulder, "
     "arrow on the hole edge, text horizontal.",
     "asme": "agrees", "why": "Y14.2 / Y14.5 leader form.", "key": "leader_angle_deg"},
    {"id": "thru_all", "seen": "Through holes called out as THRU ALL (the SolidWorks Hole Wizard wording).",
     "asme": "conflicts", "why": "Y14.5 uses the single word THRU; THRU ALL is SolidWorks wording, not a "
     "standard term.", "key": "thru_text"},
    {"id": "thread_class", "seen": "Tapped holes called out as 1/4-20 UNC with no thread class.",
     "asme": "conflicts", "why": "Y14.6 / B1.1 thread designations include the class (1/4-20 UNC-2B); without it "
     "the gauge and fit are undefined, so the planner adds it (2B assumed when unknown, with a warning).",
     "key": "thread_class"},
    {"id": "tap_drill", "seen": "Tapped holes give thread and minimum depth only (↧ .50 MIN); no tap drill line.",
     "asme": "agrees", "why": "Y14.6 lets the tap drill be left to the shop; the MIN single limit on depth is a "
     "Y14.5 form.", "key": "tap_drill_line"},
    {"id": "depth_zero", "seen": "Thread depth written once as 0.50 MIN and once as .5 MIN.",
     "asme": "conflicts", "why": "Y14.5 inch values drop the leading zero; the planner always writes .50 (2 places, "
     "as the X.XX tolerance applies).", "key": "inch_decimals"},
    {"id": "fit_tolerance", "seen": "Press-fit bore with a deviation tolerance: Ø1.125 -.0003/-.0012.",
     "asme": "conflicts", "why": "Y14.5 inch plus/minus tolerances have the same number of places as the value, so "
     "it must read Ø1.1250 -.0003/-.0012 (fmt_tolerance does this).", "key": None},
    {"id": "fit_note", "seen": "Purchased part that fits the bore named in a leader note (bearing and fit).",
     "asme": "agrees", "why": "A local note on a leader is the Y14.5 way to state such a requirement.", "key": None},
    {"id": "center_marks", "seen": "Center marks on every hole and center lines through the bore.",
     "asme": "agrees", "why": "Y14.2 asks for center lines / marks on holes and cylinders.", "key": "center_marks"},
    {"id": "title_scale", "seen": "Title block has no SCALE field.",
     "asme": "conflicts", "why": "Y14.1 lists the scale as a required title-block entry.", "key": None},
    {"id": "title_dates", "seen": "Dates written M/D/YYYY.",
     "asme": "conflicts", "why": "Y14.1 / Y14.100 use the numeric YYYY-MM-DD form.", "key": None},
    {"id": "title_tol_wording", "seen": "Tolerance block headed TOLERANCES UNLESS NOTED.",
     "asme": "conflicts", "why": "The Y14.1 wording is UNLESS OTHERWISE SPECIFIED.", "key": None},
    {"id": "revision", "seen": "Revision table top right with INITIAL RELEASE; one drawing left the REV cell blank.",
     "asme": "conflicts", "why": "Y14.35: the first release still carries a revision letter (A, or '-'), and the "
     "title-block REV must match the table.", "key": None},
    {"id": "title_material", "seen": "Material and stock size in the title block, units stated (UNITS: INCHES).",
     "asme": "agrees", "why": "Y14.1 title-block content.", "key": None},
]

# ------------------------------------------------------------------ the profile
HOUSE_STYLE: Dict = {
    # --- keys the planner had before (dimplan.STYLES)
    "scheme_default": "baseline",
    "text": "horizontal",
    "first_row_mm": 10.0,               # Y14.2 minimum (his prints: 7-10 mm)
    "row_gap_mm": 9.0,                  # his prints: about 9 mm
    "ordinate_min_locations": 6,
    "ordinate_min_locations_crowded": 9,   # non-plate parts: switch a view/axis to ordinate past this
    "ordinate_on_turned": False,
    "plate_ratio": 0.2,
    "hole_table_min_holes": 8,
    "hole_table_min_sizes": 3,
    "hole_table_min_rows": 4,
    "overall_dims": True,
    "closed_chain": "ref",
    "density": "normal",
    "leader_angle_deg": 45.0,
    "depth_symbol": True,
    "unit": None,                       # None = the part's unit (his parts are inch)
    "datum_ask_margin": 0.10,
    # --- house-style keys (this module)
    "inch_decimals": {"overall": 2, "size": 2, "location": 2, "reference": 2, "depth": 2,
                      "hole_size": 3, "hole_location": 3, "angle": 1},
    "stock_ref": True,                  # stock-size faces -> (REF) when plan_dimensions gets stock=
    "sides": {"main": {"horizontal": "bottom", "vertical": "right"},
              "above": {"horizontal": "bottom", "vertical": "right"},
              "right": {"horizontal": "bottom", "vertical": "right"}},
    "edge_view_position": "below",      # where the planner's "above" role view goes on the sheet
    "thru_text": "THRU",
    "thread_class": True,
    "default_thread_class": {"inch": "2B", "metric": "6H", "inch_external": "2A", "metric_external": "6g"},
    "tap_drill_line": False,
    "thread_depth_qualifier": "MIN",
    "center_marks": True,
    "title_block": {
        "units_note": {"inch": "UNITS: INCHES", "mm": "UNITS: MILLIMETERS"},
        "tolerance_heading": "UNLESS OTHERWISE SPECIFIED",
        "general_tolerances": {"inch": {"X.X": 0.1, "X.XX": 0.010, "X.XXX": 0.005, "ANGLES_DEG": 0.5}},
        "fields": ["MATERIAL", "STOCK SIZE", "UNITS", "TOLERANCES", "SCALE", "DRAWN BY", "DATE", "PN", "REV",
                   "SHEET"],
        "date_format": "YYYY-MM-DD",
        "projection": "third",
        "first_revision": "A",
        "revision_table": "top right",
    },
}

# the planner's earlier placeholder profile (Dec 10 report defaults), kept for comparison
REPORT_DEFAULTS: Dict = {k: v for k, v in HOUSE_STYLE.items()
                         if k not in ("inch_decimals", "stock_ref", "sides", "edge_view_position", "thru_text",
                                      "thread_class", "default_thread_class", "tap_drill_line",
                                      "thread_depth_qualifier", "center_marks", "title_block")}
REPORT_DEFAULTS["row_gap_mm"] = 6.0


# ------------------------------------------------------------------ number formats
def fmt_inch(v_in: float, places: int) -> str:
    """Y14.5 inch value: fixed places, no zero before the point (.250, 2.00)."""
    s = f"{float(v_in):.{int(places)}f}"
    if s.startswith("-0."):
        s = "-" + s[2:]
    elif s.startswith("0."):
        s = s[1:]
    if s.startswith("-") and not s.strip("-.0"):
        s = s[1:]                     # a value that rounds to zero has no sign
    if s in ("", "-", "."):
        s = "0"
    return s


def fmt_mm(v_mm: float) -> str:
    """Y14.5 metric value: no trailing zeros (6.6, 10), at most 3 places."""
    s = f"{float(v_mm):.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def decimals(style: Optional[Dict], unit: str, role: str) -> Optional[int]:
    """Decimal places for a value of this role in this unit (None: the unit's default format)."""
    if unit != "inch" or not style:
        return None
    table = style.get("inch_decimals") or {}
    return table.get(role, table.get("size"))


def fmt_number(v_mm: float, unit: str = "mm", places: Optional[int] = None) -> str:
    """A model length in mm, written for the drawing unit."""
    if unit == "inch":
        return fmt_inch(v_mm / INCH, 3 if places is None else places)
    if places is None:
        return fmt_mm(v_mm)
    return f"{float(v_mm):.{int(places)}f}"


def _places_needed(x: float, max_places: int = 4) -> int:
    for n in range(max_places + 1):
        if abs(round(x, n) - x) < 10 ** -(max_places + 1):
            return n
    return max_places


def fmt_tolerance(nominal_mm: float, upper_mm: float, lower_mm: float, unit: str = "inch",
                  places: Optional[int] = None) -> Dict:
    """A plus/minus tolerance written the Y14.5 way.
    upper_mm / lower_mm are signed deviations from nominal (e.g. -0.00762 / -0.03048).
    inch: value and both deviations get the same number of places; a zero deviation is
    +.000 / -.000 with its sign. mm: deviations share their places; a zero deviation is 0.
    Returns {"kind": equal|unilateral|bilateral, "nominal", "upper", "lower", "text"}."""
    up, lo = float(upper_mm), float(lower_mm)
    if up < lo:
        up, lo = lo, up
    k = INCH if unit == "inch" else 1.0
    n_v, u_v, l_v = nominal_mm / k, up / k, lo / k
    kind = "equal" if abs(u_v + l_v) < 1e-9 and u_v > 0 else (
        "unilateral" if abs(u_v) < 1e-9 or abs(l_v) < 1e-9 else "bilateral")
    if unit == "inch":
        n = max(places or 0, _places_needed(n_v), _places_needed(u_v), _places_needed(l_v))

        def dev(x, sign):
            return ("+" if (x > 0 or (abs(x) < 1e-12 and sign > 0)) else "-") + fmt_inch(abs(x), n)
        nominal = fmt_inch(n_v, n)
        upper, lower = dev(u_v, +1), dev(l_v, -1)
    else:
        n = max(_places_needed(u_v, 3), _places_needed(l_v, 3))
        nominal = fmt_mm(n_v)

        def dev(x):
            return "0" if abs(x) < 1e-12 else ("+" if x > 0 else "-") + f"{abs(x):.{n}f}"
        upper, lower = dev(u_v), dev(l_v)
    if kind == "equal":
        text = f"{nominal}±{upper[1:]}"
    else:
        text = f"{nominal} {upper}/{lower}"
    return {"kind": kind, "nominal": nominal, "upper": upper, "lower": lower, "text": text}


# ------------------------------------------------------------------ stock sizes
_FRAC = re.compile(r"^\s*(?:(\d+)\s+)?(\d+)\s*/\s*(\d+)\s*$")


def _parse_len(tok: str) -> float:
    tok = tok.strip().rstrip('"').strip()
    m = _FRAC.match(tok)
    if m:
        whole = int(m.group(1) or 0)
        return whole + int(m.group(2)) / int(m.group(3))
    if "-" in tok and "/" in tok:                # 1-1/2
        w, fr = tok.split("-", 1)
        return float(w) + _parse_len(fr)
    return float(tok)


def parse_stock(stock, unit: Optional[str] = None) -> List[float]:
    """Stock size -> list of lengths in mm, largest last.
    Accepts '1/2" x 2" x 4"', '11x11x1/4', '1-1/2 X .75', a list of numbers, or
    {"size": [...], "unit": "inch"}. Strings are inch unless they say mm; numbers use unit
    (default mm)."""
    if stock is None:
        return []
    if isinstance(stock, dict):
        return parse_stock(stock.get("size"), stock.get("unit", unit))
    if isinstance(stock, str):
        s = stock.strip()
        # the string's own unit marks win; the unit argument only decides bare numbers
        if re.search(r"mm\b", s, re.I):
            is_mm = True
        elif re.search(r'"|\bin(ch(es)?)?\b', s, re.I):
            is_mm = False
        else:
            is_mm = unit == "mm"
        s = re.sub(r"(?i)mm|in(ch(es)?)?\b\.?", "", s)
        parts = [t for t in re.split(r"\s*[xX×]\s*", s) if t.strip()]
        vals = [_parse_len(t) for t in parts]
        return sorted(v * (1.0 if is_mm else INCH) for v in vals)
    k = INCH if unit == "inch" else 1.0
    return sorted(float(v) * k for v in stock)


def match_stock(value_mm: float, stock_mm: List[float], used: List[bool], tol_mm: float = 0.02) -> bool:
    """True (and marks it used) when value_mm equals a not-yet-used stock dimension."""
    for k, s in enumerate(stock_mm):
        if not used[k] and abs(s - value_mm) <= tol_mm:
            used[k] = True
            return True
    return False


# ------------------------------------------------------------------ threads
_INCH_THREAD = re.compile(r"\b(UNC|UNF|UNEF|UN|UNS|NPT|NPTF)\b", re.I)
# '1/4-20', '#10-32', '1 1/2-6', '.250-28': a fractional / number size and threads per inch
_INCH_SIZE_TPI = re.compile(r"^\s*(#\s*\d+|\d+\s+\d+/\d+|\d+/\d+|\d*\.\d+)\s*-\s*\d+(\.\d+)?\b")
_HAS_CLASS = re.compile(r"(-\s*\d[AB]\b|\b\d[AB]\b|-\s*\d[GH]\b|\b\d[gGhH]{1,2}\b)")


def thread_text(designation: str, thread_class: Optional[str], style: Optional[Dict] = None,
                external: bool = False) -> Tuple[str, Optional[str]]:
    """Thread designation with its class (Y14.6): '1/4-20 UNC' + '2B' -> '1/4-20 UNC-2B',
    'M5x0.8' + '6H' -> 'M5x0.8-6H'. Without a class: 2B / 6H for tapped holes, 2A / 6g for
    external threads, with a warning. Pipe threads (NPT) have no class. A style without
    thread_class leaves the designation as given. Returns (text, warning)."""
    d = (designation or "").strip()
    st = HOUSE_STYLE if style is None else style
    if not d or not st.get("thread_class", False) or re.search(r"NPT", d, re.I) or _HAS_CLASS.search(d):
        return d, None
    inch = bool(_INCH_THREAD.search(d) or _INCH_SIZE_TPI.match(d))
    cls = thread_class
    warn = None
    if not cls:
        key = ("inch" if inch else "metric") + ("_external" if external else "")
        fallback = {"inch": "2B", "metric": "6H", "inch_external": "2A", "metric_external": "6g"}
        cls = (st.get("default_thread_class") or {}).get(key, fallback[key])
        warn = f"thread {d}: no class given, {cls} assumed (Y14.6 needs the class)"
    return f"{d}-{cls}", warn
