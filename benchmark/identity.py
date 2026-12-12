"""
Identity-aware drawing facts: is the *right* feature dimensioned, from the *right* datum, in the
*right* configuration, and does the drawing *display* the right number in its own units?

The value-only facts in scoring.py cannot tell two identical Ø6 holes apart, or a 30 mm location
measured from the left edge from one measured from the right edge of a symmetric plate. These
requirements need *observations* (schema solidworks-mcp/drawing-observations@1) that carry the
attached entity IDs, the referenced configuration, display text and units, hole-table rows and the
model's own feature counts. A requirement with no such evidence is NOT MEASURED: a numeric match
alone never earns a pass.

Answer key: part.expected["requirements"] (see benchmark/README.md, "Identity requirements"), with
part.expected["configuration"] and part.expected["datums"] ({"B": ["edge_left"], ...}). The key is
written from the approved spec, independently of any drawing or checker output.

Observations (items["observations"]):

  drawing      {"id", "units" (model length units), "display_units" ("mm" | "inch")}
  views        [{"id", "configuration", "orientation", "scale"}]
  model        {"configuration", "units", "features": [{"id", "type", "count", "members", ...}]}
  annotations  [{"id", "kind" (diameter | linear | radius | note), "view", "attached": [entity ids],
                 "attach_state" ("ok" | "dangling" | "missing" | "unknown" | "selection_failed"),
                 "value_raw", "raw_units", "display" (text as shown, with nX / Ø prefixes),
                 "reference" (optional bool: a REF dimension; "(6)" or "6 REF" text also counts)}]
  tables       [{"id", "kind": "hole_table", "view", "units", "origin": {"x": entity, "y": entity},
                 "rows": [{"tag", "feature", "x_text", "y_text", "size_text", "tag_visible" (optional,
                           false when the tag is not shown on the view)}]}]
               A combined-tag row (one SIZE cell for several holes) lists "features": [...] in place of
               "feature"; it can show a size, never a location.

Reader-visible evidence only: a dimension whose display text disagrees with its own raw value
(overridden text) never earns a pass, two controlling callouts on one feature that disagree are a
conflict, a hole-table row with no visible tag maps to no hole, and a view that shows the wrong
configuration fails even when another view's configuration could not be read.

Pure Python; no SolidWorks.
"""

import re
from typing import Dict, List, Optional, Tuple

OBS_SCHEMA = "solidworks-mcp/drawing-observations@1"
MET, FAILED, NOT_MEASURED = "met", "failed", "not_measured"
ATTACH_STATES = {"ok", "dangling", "missing", "unknown", "selection_failed"}
REQ_KINDS = {"configuration", "size", "location", "count"}

_NUM = re.compile(r"(?<![\w.])(\d*\.\d+|\d+)")
_COUNT = re.compile(r"(?<![\w.])(\d+)\s*[Xx×](?=\s|$|<|Ø)")
_TO_MM = {"mm": 1.0, "inch": 25.4, "in": 25.4, "m": 1000.0, "cm": 10.0}


# ---------------------------------------------------------------- numbers as displayed
def to_units(value: float, src: str, dst: str) -> float:
    return value * _TO_MM[src] / _TO_MM[dst]


def displayed_number(text: str) -> Optional[Tuple[float, int]]:
    """The dimension value a display text shows (after any nX count and Ø), with its decimals.
    '4X Ø6' -> (6.0, 0); '1.000' -> (1.0, 3); '<MOD-DIAM>6.5 THRU' -> (6.5, 1)."""
    t = str(text or "").replace("<MOD-DIAM>", " ").replace("Ø", " ")
    t = _COUNT.sub(" ", t, count=1)
    m = _NUM.search(t)
    if not m:
        return None
    s = m.group(1)
    return float(s), (len(s.split(".")[1]) if "." in s else 0)


def displayed_count(text: str) -> Optional[int]:
    m = _COUNT.search(str(text or ""))
    return int(m.group(1)) if m else None


def shows(text: str, nominal: float, nominal_units: str, display_units: str) -> Optional[bool]:
    """Does `text`, read in display_units, show `nominal`? Equal within half a unit of its last
    shown decimal. None when the text holds no number."""
    got = displayed_number(text)
    if got is None:
        return None
    val, dec = got
    want = to_units(nominal, nominal_units, display_units)
    return abs(val - want) <= 0.5 * 10 ** (-dec) + 1e-9


def expected_text(nominal: float, nominal_units: str, display_units: str) -> str:
    v = to_units(nominal, nominal_units, display_units)
    return f"{v:.3f}" if display_units in ("inch", "in") else f"{v:g}"


def raw_mismatch(ann: Dict, display_units: str) -> Optional[Tuple[float, float]]:
    """(shown, raw) in display units when an annotation's display text disagrees with its own raw
    value, i.e. the text was overridden; None when they agree or either one is missing."""
    raw, ru = ann.get("value_raw"), ann.get("raw_units")
    if not isinstance(raw, (int, float)) or isinstance(raw, bool) or ru not in _TO_MM:
        return None
    got = displayed_number(ann.get("display"))
    if got is None or display_units not in _TO_MM:
        return None
    val, dec = got
    want = to_units(float(raw), ru, display_units)
    if abs(val - want) <= 0.5 * 10 ** (-dec) + 1e-6:
        return None
    return val, want


_REF = re.compile(r"^\s*\(.*\)\s*$|(?<![A-Za-z])REF(?![A-Za-z])")


def is_reference(ann: Dict) -> bool:
    """A reference (non-controlling) dimension: flagged, in parentheses, or marked REF."""
    if ann.get("reference") is True:
        return True
    return bool(_REF.search(str(ann.get("display") or "")))


def _fmt(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------- answer-key validation
def validate_key(expected: Dict, feature_ids, where="part") -> List[str]:
    """Problems with an identity answer key (empty list when it is fine)."""
    errs = []
    reqs = expected.get("requirements", [])
    ids = [r.get("id") for r in reqs]
    if not all(ids) or len(ids) != len(set(ids)):
        errs.append(f"{where}: requirement ids must be present and unique")
    datums = expected.get("datums", {})
    for r in reqs:
        w = f"{where}: requirement {r.get('id')}"
        k = r.get("kind")
        if k not in REQ_KINDS:
            errs.append(f"{w}: kind must be one of {sorted(REQ_KINDS)}")
            continue
        if k != "configuration" and r.get("feature") not in feature_ids:
            errs.append(f"{w}: feature {r.get('feature')!r} is not a spec or extra feature")
        if k in ("size", "location") and not isinstance(r.get("nominal"), (int, float)):
            errs.append(f"{w}: nominal must be a number")
        if k in ("size", "location") and r.get("units") not in _TO_MM:
            errs.append(f"{w}: units must be one of {sorted(_TO_MM)}")
        if k == "location" and (r.get("datum") not in datums or r.get("axis") not in ("x", "y", "z")):
            errs.append(f"{w}: location needs a datum letter from expected.datums and an axis x/y/z")
        if k == "count" and not (isinstance(r.get("nominal"), int) and r["nominal"] >= 1):
            errs.append(f"{w}: count nominal must be a positive integer")
        if k == "configuration" and not expected.get("configuration"):
            errs.append(f"{w}: expected.configuration is not set")
    return errs


# ---------------------------------------------------------------- scoring
class _Req:
    """What one requirement found: status, a plain-words detail, and the evidence behind it."""

    def __init__(self, status, detail, **evidence):
        self.status, self.detail, self.evidence = status, detail, evidence


def _entities(req) -> set:
    e = req.get("entity") or [req.get("feature")]
    return set(e if isinstance(e, list) else [e])


def _sorted(xs, key="id"):
    return sorted(xs, key=lambda x: str(x.get(key, "")))


def _configuration(req, expected, obs) -> _Req:
    want = expected.get("configuration")
    views = obs.get("views") or []
    if not views:
        return _Req(NOT_MEASURED, "views do not report the configuration they reference")
    unread = [str(v.get("id")) for v in _sorted(views) if v.get("configuration") in (None, "")]
    wrong = [v for v in _sorted(views) if v.get("configuration") not in (None, "") and v["configuration"] != want]
    if wrong:
        # a view that explicitly shows another configuration fails, whatever the unread views show
        v = wrong[0]
        extra = f"; the configuration of {', '.join(unread)} was not read" if unread else ""
        return _Req(FAILED, f"view {v['id']} references configuration '{v['configuration']}', expected '{want}'{extra}",
                    view=v["id"], referenced=v["configuration"], expected=want, missing_evidence=unread)
    if unread:
        return _Req(NOT_MEASURED, f"views {', '.join(unread)} do not report the configuration they reference",
                    missing_evidence=unread)
    return _Req(MET, f"every view references '{want}'")


def _ann_state(a) -> str:
    st = a.get("attach_state")
    if st in ATTACH_STATES:
        return st
    return "ok" if a.get("attached") else "unknown"


def _size(req, obs, display_units) -> _Req:
    want_ents = _entities(req)
    kind = req.get("measure", "diameter")
    nominal, units = float(req["nominal"]), req["units"]
    anns = [a for a in _sorted(obs.get("annotations") or []) if a.get("kind") == kind]
    on_value, on_entity = [], []
    for a in anns:
        ok = shows(a.get("display"), nominal, units, display_units)
        st = _ann_state(a)
        attached = set(a.get("attached") or [])
        if ok:
            on_value.append((a, st, attached))
        if st == "ok" and attached & want_ents:
            on_entity.append((a, ok))
    # overridden text: the drawing shows a number its own dimension does not hold
    for a, _ok in on_entity:
        mm = raw_mismatch(a, display_units)
        if mm:
            shown, raw = mm
            return _Req(FAILED, f"{a['id']} on {sorted(set(a['attached']) & want_ents)[0]} displays "
                        f"{a.get('display')} but its value is {_fmt(raw)} {display_units}: the display text "
                        f"does not match the dimension", annotation=a["id"], shown=a.get("display"),
                        raw=round(raw, 6), mismatch="raw_display")
    # two controlling callouts on the feature that disagree
    ctrl = [(a, displayed_number(a.get("display"))) for a, _ok in on_entity if not is_reference(a)]
    ctrl = [(a, n[0]) for a, n in ctrl if n is not None]
    if len({round(v, 6) for _a, v in ctrl}) > 1:
        ids = [a["id"] for a, _v in ctrl]
        return _Req(FAILED, f"conflicting controlling {kind} callouts on {', '.join(sorted(want_ents))}: "
                    + ", ".join(f"{a['id']} shows {a.get('display')}" for a, _v in ctrl),
                    annotations=ids, shown=[a.get("display") for a, _v in ctrl], conflict=True)
    for a, st, att in on_value:
        if st == "ok" and att & want_ents:
            return _Req(MET, f"{a['id']} shows {a.get('display')} on {sorted(att & want_ents)[0]}", annotation=a["id"])
    if kind == "diameter":
        # a hole table's size column, on a row whose tag the reader can see
        untagged = None
        for t, r in _table_rows(obs, want_ents):
            tu = t.get("units") or display_units
            ok = shows(r.get("size_text"), nominal, units, tu)
            if ok is None:
                continue
            if not _tagged(r):
                untagged = untagged or (t, r)
                continue
            if ok:
                return _Req(MET, f"hole table {t['id']} row {r.get('tag')}: {r.get('size_text')}", table=t["id"],
                            tag=r.get("tag"))
            return _Req(FAILED, f"hole table {t['id']} row {r.get('tag')} ({_row_label(r)}) shows "
                        f"{r.get('size_text')}; expected {expected_text(nominal, units, tu)} {tu}",
                        table=t["id"], tag=r.get("tag"), shown=r.get("size_text"))
        if untagged:
            t, r = untagged
            return _Req(FAILED, f"hole table {t['id']}: the row for {_row_label(r)} has no tag, so the hole its "
                        f"size belongs to cannot be identified", table=t["id"], feature=_row_label(r))
    for a, ok in on_entity:
        if ok is False:
            return _Req(FAILED, f"{a['id']} on {sorted(set(a['attached']) & want_ents)[0]} shows {a.get('display')}; "
                        f"expected {expected_text(nominal, units, display_units)} {display_units}",
                        annotation=a["id"], shown=a.get("display"),
                        expected_text=expected_text(nominal, units, display_units))
    dang = [a for a, st, att in on_value if st == "dangling" and (not att or att & want_ents)]
    if dang:
        return _Req(FAILED, f"{dang[0]['id']} is dangling", annotation=dang[0]["id"])
    gap = [(a, st) for a, st, _ in on_value if st in ("unknown", "missing", "selection_failed")]
    if gap:
        # it may be the annotation for this feature: undecidable, and a numeric match alone is not a pass
        a, st = gap[0]
        return _Req(NOT_MEASURED, f"{a['id']} shows the value but its attachment is {st}: a numeric match "
                    f"alone is not a pass", annotation=a["id"], attach_state=st)
    wrong = [(a, att) for a, st, att in on_value if st == "ok"]
    if wrong:
        a, att = wrong[0]
        return _Req(FAILED, f"{a['id']} shows the right value but is attached to {', '.join(sorted(att))}, "
                    f"not {', '.join(sorted(want_ents))}", annotation=a["id"], attached=sorted(att),
                    expected_entities=sorted(want_ents))
    return _Req(FAILED, f"no {kind} dimension shows {expected_text(nominal, units, display_units)} on "
                f"{', '.join(sorted(want_ents))}")


def _row_features(r) -> List[str]:
    """The features a hole-table row stands for: its one "feature", or a combined row's "features"."""
    fs = r.get("features")
    if isinstance(fs, list) and fs:
        return [str(f) for f in fs]
    return [r["feature"]] if r.get("feature") is not None else []


def _row_label(r) -> str:
    return ", ".join(_row_features(r)) or "?"


def _tagged(r) -> bool:
    """A tag the reader can see on the sheet ties the row to a hole on the view."""
    return bool(str(r.get("tag") or "").strip()) and r.get("tag_visible", True) is not False


def _table_rows(obs, want_ents):
    for t in _sorted(obs.get("tables") or []):
        if t.get("kind") != "hole_table":
            continue
        for r in sorted(t.get("rows") or [], key=lambda r: _row_label(r)):
            if set(_row_features(r)) & want_ents:
                yield t, r


def _datum_entities(req, expected) -> set:
    d = expected.get("datums", {}).get(req.get("datum"), [])
    return set(d if isinstance(d, list) else [d])


def _location(req, expected, obs, display_units) -> _Req:
    want_ents = _entities(req)
    datum_ents = _datum_entities(req, expected)
    nominal, units, axis = float(req["nominal"]), req["units"], req["axis"]
    evidence_gap = None
    # (a) a linear dimension between the feature and the datum
    wrong_datum = None
    for a in _sorted(obs.get("annotations") or []):
        if a.get("kind") != "linear":
            continue
        att = set(a.get("attached") or [])
        st = _ann_state(a)
        ok = shows(a.get("display"), nominal, units, display_units)
        if not ok:
            continue
        if st != "ok":
            if st == "dangling" and att & want_ents:
                return _Req(FAILED, f"{a['id']} locating {sorted(want_ents)[0]} is dangling", annotation=a["id"])
            evidence_gap = evidence_gap or (a, st)
            continue
        if att & want_ents and att & datum_ents:
            mm = raw_mismatch(a, display_units)
            if mm:
                return _Req(FAILED, f"{a['id']} locating {sorted(want_ents)[0]} displays {a.get('display')} but its "
                            f"value is {_fmt(mm[1])} {display_units}: the display text does not match the dimension",
                            annotation=a["id"], shown=a.get("display"), raw=round(mm[1], 6), mismatch="raw_display")
            return _Req(MET, f"{a['id']} = {a.get('display')} from datum {req['datum']}", annotation=a["id"])
        if att & want_ents and wrong_datum is None:
            wrong_datum = (a, sorted(att - want_ents))
    # (b) a hole-table row measured from a table origin on the datum
    table_gap = None
    for t in _sorted(obs.get("tables") or []):
        if t.get("kind") != "hole_table":
            continue
        origin = (t.get("origin") or {}).get(axis)
        # a combined-tag row (several holes, one SIZE cell) cannot locate any one of them
        rows = [r for r in t.get("rows") or [] if len(_row_features(r)) == 1 and _row_features(r)[0] in want_ents]
        if not rows:
            table_gap = table_gap or (t, None)
            continue
        r = rows[0]
        tu = t.get("units") or display_units
        if not _tagged(r):
            return _Req(FAILED, f"hole table {t['id']}: the row for {r['feature']} has no tag, so the hole it "
                        f"locates cannot be identified", table=t["id"], feature=r["feature"])
        if origin not in datum_ents:
            wrong_datum = wrong_datum or ({"id": f"{t['id']}/{r['tag']}", "display": r.get(f"{axis}_text")},
                                          [origin])
            continue
        shown = r.get(f"{axis}_text")
        ok = shows(shown, nominal, units, tu)
        if ok:
            return _Req(MET, f"hole table {t['id']} row {r['tag']}: {axis.upper()} {shown} {tu}",
                        table=t["id"], tag=r["tag"])
        if ok is False:
            return _Req(FAILED, f"hole table {t['id']} row {r['tag']} ({r['feature']}) shows {axis.upper()} {shown} in "
                        f"an {tu} table; {nominal:g} {units} is {expected_text(nominal, units, tu)} {tu}",
                        table=t["id"], tag=r["tag"], shown=shown, expected_text=expected_text(nominal, units, tu))
        evidence_gap = evidence_gap or ({"id": f"{t['id']}/{r['tag']}"}, "no number in the row")
    if evidence_gap:
        a, st = evidence_gap
        return _Req(NOT_MEASURED, f"{a['id']} matches the value but its attachment is {st}: not a pass",
                    annotation=a["id"])
    if wrong_datum:
        a, other = wrong_datum
        return _Req(FAILED, f"{a['id']} shows the right distance but measures from {', '.join(map(str, other))}, "
                    f"not datum {req['datum']} ({', '.join(sorted(datum_ents))})", annotation=a["id"],
                    measured_from=other, expected_datum=req["datum"])
    if table_gap:
        t, _ = table_gap
        return _Req(FAILED, f"{sorted(want_ents)[0]} has no location: no dimension from datum {req['datum']} and "
                    f"no row in hole table {t['id']}", table=t["id"], feature=sorted(want_ents)[0])
    return _Req(FAILED, f"{sorted(want_ents)[0]} is not located {axis.upper()} {expected_text(nominal, units, display_units)} "
                f"from datum {req['datum']}")


def _count(req, obs) -> _Req:
    want_ents = _entities(req) | {req["feature"]}
    n = int(req["nominal"])
    feats = {f.get("id"): f for f in (obs.get("model") or {}).get("features") or []}
    model_n = (feats.get(req["feature"]) or {}).get("count")
    shown = []
    for a in _sorted(obs.get("annotations") or []):
        if _ann_state(a) == "ok" and set(a.get("attached") or []) & want_ents:
            c = displayed_count(a.get("display"))
            if c is not None:
                shown.append((a, c))
    if not shown:
        rows = {f for _t, r in _table_rows(obs, want_ents) for f in _row_features(r) if f in want_ents}
        if rows:
            shown = [({"id": "hole table rows"}, len(rows))]
    if not shown:
        return _Req(FAILED, f"no nX count shown for {req['feature']}")
    a, c = shown[0]
    if model_n is None:
        return _Req(NOT_MEASURED, f"{a['id']} shows {c}X but the model's count of {req['feature']} was not observed",
                    annotation=a["id"], shown=c)
    if c != model_n:
        return _Req(FAILED, f"{a['id']} shows {c}X but the referenced model has {model_n} in {req['feature']}",
                    annotation=a["id"], shown=c, model=model_n, expected=n)
    if c != n:
        return _Req(FAILED, f"{req['feature']} has {model_n} instances and shows {c}X; the spec calls for {n}",
                    annotation=a["id"], shown=c, model=model_n, expected=n)
    return _Req(MET, f"{a['id']} shows {c}X and the model has {model_n}", annotation=a["id"])


def evaluate(expected: Dict, observations: Optional[Dict]) -> List[Tuple[Dict, _Req]]:
    """[(requirement, result)] in answer-key order. observations None -> every one NOT MEASURED."""
    out = []
    obs = observations if isinstance(observations, dict) else None
    du = ((obs or {}).get("drawing") or {}).get("display_units") or "mm"
    for r in expected.get("requirements", []):
        if obs is None:
            out.append((r, _Req(NOT_MEASURED, "no observations")))
            continue
        k = r["kind"]
        if k == "configuration":
            res = _configuration(r, expected, obs)
        elif k == "size":
            res = _size(r, obs, du)
        elif k == "location":
            res = _location(r, expected, obs, du)
        else:
            res = _count(r, obs)
        out.append((r, res))
    return out

