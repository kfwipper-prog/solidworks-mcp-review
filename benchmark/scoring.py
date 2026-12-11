"""
Scoring: turns one part's drawing run (check_drawing(final=True) output plus the drawing's item
list) into requirements met, in percent, weighted Error 5 / Warning 2 / Info 0.5.

Requirements come from two places:
  rule checks   one per (rule, track) that check_drawing can raise for this part; met when the
                check raised no issue under it
  drawing facts from the part file: each expected dimension (D2 size / location, D6 for
                datum-based locations, D18 for nX counts), required notes and required view types

Every requirement is on the visible track (the fix loop may see it) or the hidden track (D3, D5,
D6, V3, G5 and the final kinds text_mismatch / unlocated_hole), and the two are reported apart.
A requirement the run had no data for is "not measured" and left out of the percentages.
"""

import copy
import math
import re
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional

from . import identity
from .registry import Part
from .rules import (CATALOG, CHECK_KINDS, HIDDEN, VISIBLE, issue_rule, issue_severity, issue_track, track_of,
                    weight)

MET, FAILED, NOT_MEASURED = "met", "failed", "not_measured"
_VIEW_WORDS = {"flat_pattern": "flat", "iso": "iso", "auxiliary": "auxiliary"}
_NAMED_VIEWS = {"section", "auxiliary", "detail"}
_NUM = re.compile(r"(?<![\w.])(\d*\.\d+|\d+)")
_COUNT = re.compile(r"(?<![\w.])(\d+)\s*[Xx×](?=\s|$|<|Ø)")


@dataclass
class Requirement:
    id: str
    rule: str
    track: str
    weight: float
    source: str                 # "check", "fact" or "identity"
    status: str = NOT_MEASURED
    detail: str = ""
    evidence: Dict = field(default_factory=dict)

    @property
    def title(self):
        return CATALOG.get(self.rule, ("",))[0]


@dataclass
class TrackScore:
    met: float = 0.0
    total: float = 0.0
    count_met: int = 0
    count: int = 0
    penalty: float = 0.0        # check_drawing-style: sum of issue weights on this track

    @property
    def percent(self) -> Optional[float]:
        return round(100.0 * self.met / self.total, 1) if self.total else None


@dataclass
class PartScore:
    part_id: str
    tier: int
    title: str
    status: str                             # ok, build_failed, draw_failed, skipped
    requirements: List[Requirement] = field(default_factory=list)
    visible: TrackScore = field(default_factory=TrackScore)
    hidden: TrackScore = field(default_factory=TrackScore)
    overall: TrackScore = field(default_factory=TrackScore)
    issues: List[Dict] = field(default_factory=list)
    reminders: List[Dict] = field(default_factory=list)
    checker_score: Optional[float] = None   # check_drawing's own number, for reference
    checker_state: str = ""                 # final, non_final, partial, malformed, missing
    error: str = ""

    def failed(self, track=None):
        return [r for r in self.requirements if r.status == FAILED and (track is None or r.track == track)]

    def not_measured(self):
        return [r for r in self.requirements if r.status == NOT_MEASURED]

    def to_dict(self):
        d = asdict(self)
        for t in ("visible", "hidden", "overall"):
            d[t]["percent"] = getattr(self, t).percent
        return d


# ---------------------------------------------------------------- input normalising
def unwrap(result):
    """Accept either an MCP tool result ({'success', 'message', 'data'}) or the bare data dict."""
    if isinstance(result, dict) and "data" in result and ("success" in result or "message" in result):
        return result.get("data") if result.get("success", True) else None
    return result


def fix_loop_view(check: Dict) -> Dict:
    """check_drawing output with the hidden track removed: what the fix loop (fix_drawing, or Claude
    while it fixes) may see. The score is recomputed from the visible issues only."""
    data = copy.deepcopy(unwrap(check) or {})
    issues = [i for i in data.get("issues", []) if issue_track(i) == VISIBLE]
    data["issues"] = issues
    data["counts"] = {}
    for i in issues:
        data["counts"][i["kind"]] = data["counts"].get(i["kind"], 0) + 1
    data["score"] = max(0.0, round(100 - sum(weight(issue_severity(i)) for i in issues), 1))
    return data


# ---------------------------------------------------------------- checker result state
FINAL_ONLY_KINDS = frozenset({"text_mismatch", "unlocated_hole", "chain_stackup"})   # only run by check_drawing(final=True)


def checker_state(check) -> str:
    """'final' (complete final check), 'partial' (final, but some checks raised and were skipped:
    checks_skipped), 'non_final' (final is not True), 'malformed' (not a dict with an issues list,
    including {}), or 'missing' (None). Only a final check earns credit for the held-back kinds, and
    a skipped check never earns credit for its rule."""
    if check is None:
        return "missing"
    if not isinstance(check, dict) or not isinstance(check.get("issues"), list):
        return "malformed"
    if check.get("final") is not True:
        return "non_final"
    return "partial" if check.get("checks_skipped") else "final"


def _kinds_of(part: Part) -> Dict[tuple, set]:
    out = {}
    for kind, (rule, sev) in CHECK_KINDS.items():
        out.setdefault((rule, track_of(rule, kind)), set()).add(kind)
    return out


# ---------------------------------------------------------------- requirements from rule checks
def _check_requirements(part: Part) -> Dict[tuple, Requirement]:
    na = set(part.not_applicable)
    reqs = {}
    for kind, (rule, sev) in CHECK_KINDS.items():
        if rule in na or weight(sev) == 0:
            continue
        track = track_of(rule, kind)
        key = (rule, track)
        r = reqs.get(key)
        if r is None:
            reqs[key] = Requirement(id=f"check:{rule}" + (":final" if track == HIDDEN and rule == "D2" else ""),
                                    rule=rule, track=track, weight=weight(sev), source="check")
        else:
            r.weight = max(r.weight, weight(sev))
    return reqs


# ---------------------------------------------------------------- drawing facts
def _to_part_units(text: str, part_units: str) -> Optional[float]:
    """'120.0000mm' / '.5000in' / 120.0 -> a number in the part's units."""
    if isinstance(text, (int, float)):
        return float(text)
    m = _NUM.search(str(text or ""))
    if not m:
        return None
    v = float(m.group(1))
    s = str(text).lower()
    if s.endswith("in") and part_units == "mm":
        v *= 25.4
    elif s.endswith("mm") and part_units == "inch":
        v /= 25.4
    return v


def _dim_values(item: Dict, part_units: str, kind: str) -> List[float]:
    """Candidate values of a drawing dimension, in part units (degrees for angles)."""
    vals = []
    if kind == "angle":
        if item.get("value_deg") is not None:
            return [float(item["value_deg"])]
        # list_drawing_items formats an angle's radians as if it were a length
        raw = _to_part_units(item.get("value"), part_units)
        if raw is not None:
            vals.append(raw)                                                       # already degrees
            vals.append(math.degrees(raw / (1000.0 if part_units == "mm" else 1 / 0.0254)))
        return vals
    key = "value_mm" if part_units == "mm" else "value_in"
    if item.get(key) is not None:
        return [float(item[key])]
    v = _to_part_units(item.get("value"), part_units)
    return [] if v is None else [v]


def _dim_text(item: Dict) -> str:
    """All the text a dimension shows: prefix, display text(s), value, suffix, text below."""
    parts = [str(item.get(k) or "") for k in ("prefix", "text")]
    parts += [str(t) for t in (item.get("texts") or [])]
    parts += [str(item.get(k) or "") for k in ("value", "suffix", "below")]
    return " ".join(p for p in parts if p)


def _close(a: float, b: float, units: str) -> bool:
    return abs(a - b) <= (0.005 if units == "mm" else 0.0002) + 1e-9


_TYPED = ("diameter", "radius", "angle")


def _find(dims: List[Dict], value: float, kind: str, units: str) -> List[Dict]:
    out = []
    for d in dims:
        t = d.get("kind") or d.get("type_name")
        # a diameter, radius or angle dimension only answers a requirement of its own kind (a 60 mm
        # diameter is not the 60 mm width), and those kinds are only answered by their own dimensions
        if t and (kind in _TYPED or t in _TYPED) and t != kind:
            continue
        if any(_close(v, value, units) for v in _dim_values(d, units, kind)):
            out.append(d)
    return out


def _counts_in(items: List[Dict]) -> List[int]:
    return [int(m) for d in items for m in _COUNT.findall(_dim_text(d))]


def _fact_requirements(part: Part, items: Optional[Dict]) -> List[Requirement]:
    exp, units = part.expected, part.units
    have = items is not None
    dims = (items or {}).get("dimensions", [])
    notes = (items or {}).get("notes", [])
    views = (items or {}).get("views", [])
    out = []

    def req(rid, rule, status, detail, sev=None):
        sev = sev or CATALOG[rule][1]
        out.append(Requirement(id=rid, rule=rule, track=track_of(rule), weight=weight(sev), source="fact",
                               status=status if have else NOT_MEASURED, detail=detail if have else "no item list"))

    # Each drawing dimension answers one expected value at most (a single 10 mm dimension cannot be
    # both the plate thickness and a hole location); chain alternatives (alt_values) may be shared.
    claimed = set()
    for d in exp.get("dimensions", []):
        kind, val, role = d.get("kind", "linear"), float(d["value"]), d.get("role", "size")
        free = [h for h in _find(dims, val, kind, units) if id(h) not in claimed]
        hits = free[:1]
        claimed.update(id(h) for h in hits)
        label = f"{d['id']} = {val:g} {'deg' if kind == 'angle' else units}"
        if role == "location":
            alts = [h for a in d.get("alt_values", []) for h in _find(dims, float(a), kind, units)]
            req(f"dim:{d['id']}", "D2", MET if hits or alts else FAILED,
                f"{label} located" + ("" if hits or alts else ": no dimension found"))
            if d.get("datum"):
                req(f"datum:{d['id']}", "D6", MET if hits else FAILED,
                    f"{label} from datum {d['datum']}" + ("" if hits else
                                                          (": located by a chain" if alts else ": not found")))
        else:
            hits = hits or [h for a in d.get("alt_values", []) for h in _find(dims, float(a), kind, units)]
            req(f"dim:{d['id']}", "D2", MET if hits else FAILED, label + ("" if hits else ": no dimension found"))
        if d.get("count", 1) > 1:
            n = d["count"]
            counts = _counts_in(hits)
            if not hits:
                st, why = FAILED, "dimension missing"
            elif n in counts:
                st, why = MET, ""
            else:
                st, why = FAILED, f"shown as {counts[0]}X" if counts else "no nX"
            req(f"count:{d['id']}", "D18", st, f"{label} as {n}X" + (f": {why}" if why else ""))
        if d.get("basic") is not None:
            basic = [h.get("basic") for h in (hits or [])]
            if not hits:   # the dimension itself is missing: that fails the basic rule too
                req(f"basic:{d['id']}", "G5", FAILED, f"{label}: dimension missing")
            elif all(b is None for b in basic):
                out.append(Requirement(id=f"basic:{d['id']}", rule="G5", track=track_of("G5"),
                                       weight=weight("error"), source="fact", status=NOT_MEASURED,
                                       detail=f"{label}: basic flag not reported"))
            else:
                ok = any(b == d["basic"] for b in basic)
                req(f"basic:{d['id']}", "G5", MET if ok else FAILED,
                    f"{label} {'basic' if d['basic'] else 'toleranced'}" + ("" if ok else ": wrong form"))

    texts = [_dim_text(d) for d in dims] + [str(n.get("text", "")) for n in notes]
    for c in exp.get("callouts", []):
        found = any(re.search(c["regex"], t, re.I) for t in texts)
        req(f"callout:{c['id']}", c["rule"], MET if found else FAILED,
            f"callout {c.get('shows', c['regex'])}" + ("" if found else " not found"))

    alltext = " | ".join(re.sub(r"\s+", " ", str(n.get("text", ""))).upper() for n in notes)
    for n in exp.get("notes", []):
        want = re.sub(r"\s+", " ", n["text"]).upper()
        found = re.search(n["regex"], alltext, re.I) if n.get("regex") else want in alltext
        req(f"note:{n['text'][:30]}", n["rule"], MET if found else FAILED, f"note '{n['text']}'"
            + ("" if found else " missing"))

    vexp = exp.get("views", {})
    if vexp.get("min"):
        ok = len(views) >= vexp["min"]
        req("views:min", vexp.get("min_rule", "V3"), MET if ok else FAILED,
            f"at least {vexp['min']} views" + ("" if ok else f": {len(views)} found"))
    # A view's kind comes from its 'type' / 'orientation' field when draw() reports one; SolidWorks'
    # default names only give away section, auxiliary and detail views.
    typed = [str(v.get("type") or v.get("orientation") or "").lower() for v in views]
    named = [str(v.get("name", "")).lower() for v in views]
    for v in vexp.get("required", []):
        t = v["type"]
        word = _VIEW_WORDS.get(t, t)
        why = f" ({v['why']})" if v.get("why") else ""
        if any(word in n for n in typed) or (t in _NAMED_VIEWS and any(word in n for n in named)):
            req(f"view:{t}", v.get("rule", "V3"), MET, f"{t} view{why}")
        elif have and t not in _NAMED_VIEWS and not any(typed):
            out.append(Requirement(id=f"view:{t}", rule=v.get("rule", "V3"), track=track_of(v.get("rule", "V3")),
                                   weight=weight(CATALOG[v.get("rule", "V3")][1]), source="fact",
                                   status=NOT_MEASURED, detail=f"{t} view: views carry no type"))
        else:
            req(f"view:{t}", v.get("rule", "V3"), FAILED, f"{t} view{why} missing")
    return out


# ---------------------------------------------------------------- identity facts (benchmark/identity.py)
_ID_RULE = {"configuration": "D5", "size": "D2", "location": "D6", "count": "D18"}


def _identity_requirements(part: Part, items: Optional[Dict]) -> List[Requirement]:
    exp = part.expected
    if not exp.get("requirements"):
        return []
    obs = (items or {}).get("observations") if isinstance(items, dict) else None
    out = []
    for r, res in identity.evaluate(exp, obs):
        rule = r.get("rule") or (_ID_RULE[r["kind"]] if r["kind"] != "location" or r.get("datum") else "D2")
        sev = CATALOG[rule][1]
        out.append(Requirement(id=f"id:{r['id']}", rule=rule, track=track_of(rule), weight=weight(sev),
                               source="identity", status=res.status, detail=res.detail,
                               evidence=dict(res.evidence, feature=r.get("feature"))))
    return out


# ---------------------------------------------------------------- scoring one run
def _tally(reqs, track=None):
    t = TrackScore()
    for r in reqs:
        if (track and r.track != track) or r.status == NOT_MEASURED:
            continue
        t.total += r.weight
        t.count += 1
        if r.status == MET:
            t.met += r.weight
            t.count_met += 1
    t.met, t.total = round(t.met, 2), round(t.total, 2)
    return t


def score_part(part: Part, run: Optional[Dict]) -> PartScore:
    """run: {'status': 'ok'|'build_failed'|'draw_failed'|'skipped', 'check': check_drawing(final=True)
    data, 'items': list_drawing_items data, 'error': str}. A part that was not drawn scores 0 on
    every requirement; a skipped part is reported but not scored."""
    run = run or {"status": "skipped"}
    status = run.get("status", "ok")
    ps = PartScore(part_id=part.id, tier=part.tier, title=part.title, status=status, error=run.get("error", ""))
    check, items = unwrap(run.get("check")), unwrap(run.get("items"))
    if status == "ok" and check is None:
        ps.status, ps.error = "draw_failed", ps.error or "no check_drawing output"
    reqs = _check_requirements(part)
    facts = (_fact_requirements(part, items) if part.expected.get("dimensions") else []) + \
        _identity_requirements(part, items)
    state = checker_state(check)
    ps.checker_state = state

    if ps.status == "skipped":
        ps.requirements = list(reqs.values()) + facts
        return ps
    if ps.status != "ok":
        for r in list(reqs.values()) + facts:
            r.status, r.detail = FAILED, ps.status.replace("_", " ")
        ps.requirements = list(reqs.values()) + facts
    elif state == "malformed":
        # an empty or malformed checker result proves nothing: no credit, and not a failed draw either
        for r in reqs.values():
            r.status, r.detail = NOT_MEASURED, "checker result empty or malformed"
        ps.requirements = list(reqs.values()) + facts
    else:
        issues = list(check.get("issues", []))
        ps.reminders = list(check.get("reminders", []))
        ps.checker_score = check.get("score")
        skipped = set(check.get("checks_skipped") or [])
        if state == "non_final":
            skipped |= FINAL_ONLY_KINDS
        kinds = _kinds_of(part)
        for i in issues:
            rule, sev, track = issue_rule(i), issue_severity(i), issue_track(i)
            if weight(sev) == 0:
                ps.reminders.append(i)
                continue
            ps.issues.append({**i, "rule": rule, "severity": sev, "track": track})
            if rule in part.not_applicable:
                continue
            key = (rule, track)
            if key not in reqs:        # a rule the checker learned after this catalog: count it too
                reqs[key] = Requirement(id=f"check:{rule}", rule=rule, track=track, weight=weight(sev),
                                        source="check")
            r = reqs[key]
            r.status = FAILED
            r.detail = (r.detail + "; " if r.detail else "") + (i.get("message") or i.get("kind", ""))
        for key, r in reqs.items():
            if r.status != NOT_MEASURED:
                continue
            missed = sorted(kinds.get(key, set()) & skipped)
            if missed:
                r.detail = ("not run: " + ", ".join(missed) +
                            (" (check was not final)" if state == "non_final" else " (check raised)"))
            else:
                r.status = MET
        ps.requirements = list(reqs.values()) + facts
    ps.visible = _tally(ps.requirements, VISIBLE)
    ps.hidden = _tally(ps.requirements, HIDDEN)
    ps.overall = _tally(ps.requirements)
    for t in (VISIBLE, HIDDEN):
        getattr(ps, t).penalty = round(sum(weight(i["severity"]) for i in ps.issues if i["track"] == t), 1)
    ps.overall.penalty = round(ps.visible.penalty + ps.hidden.penalty, 1)
    return ps


def summarize(scores: List[PartScore]) -> Dict:
    """Mean percentages over the scored parts, overall and per tier. Weighted means of the per-part
    percentages, so a part with many requirements does not outweigh a simple one."""
    def mean(vals):
        vals = [v for v in vals if v is not None]
        return round(sum(vals) / len(vals), 1) if vals else None

    def block(ss):
        scored = [s for s in ss if s.status != "skipped"]
        return {"parts": len(ss), "scored": len(scored),
                "failed_runs": sum(1 for s in scored if s.status != "ok"),
                "visible": mean([s.visible.percent for s in scored]),
                "hidden": mean([s.hidden.percent for s in scored]),
                "overall": mean([s.overall.percent for s in scored])}

    out = {"all": block(scores), "tiers": {}}
    for t in sorted({s.tier for s in scores}):
        out["tiers"][t] = block([s for s in scores if s.tier == t])
    rules = {}
    for s in scores:
        for r in s.failed():
            e = rules.setdefault(r.rule, {"rule": r.rule, "title": r.title, "track": r.track, "parts": set(),
                                          "weight": r.weight})
            e["parts"].add(s.part_id)
    out["failed_rules"] = sorted(({**e, "parts": sorted(e["parts"])} for e in rules.values()),
                                 key=lambda e: (-len(e["parts"]) * e["weight"], e["rule"]))
    return out
