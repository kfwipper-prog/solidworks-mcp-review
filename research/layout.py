"""
Layout research: move annotations one at a time, or choose positions for a whole cluster together?
------------------------------------------------------------------------------------------------

An offline comparison on saved drawing snapshots (schema ``solidworks-mcp/layout@1``). Nothing here
talks to SolidWorks and nothing here replaces the live ``fix_drawing`` loop; it only measures how
different search strategies would do on the same drawing, scored by the live rule check.

Strategies
  live        the real ``DrawingCheckOperations.fix_drawing`` code, run against the snapshot
              through stand-in COM objects. Each flagged annotation is moved on its own, scored by
              its own problems only, and the move is kept if the whole drawing did not get worse.
  single      one annotation at a time, scored on every problem the move changes (also the lines
              of this annotation that cross other text, and dimension lines it crosses). Same
              candidates as live. Separates "better cost" from "joint search".
  cluster     annotations that share a problem (overlap, a line through text, crossing dimension
              lines) form a cluster; positions for the whole cluster are chosen together from each
              member's best few candidates (exhaustive when small, beam search otherwise).
  cluster+    cluster, and clean annotations near the cluster may move too to make room.

Every strategy keeps a move only if the whole drawing's penalty (the live loop's ``pen``: issue
weights, text over the part counted double) did not get worse, and keeps the best layout seen.

How text moves in a snapshot (an approximation of SolidWorks, the same for every strategy):
  * text boxes move with the annotation;
  * a dimension line ("dim") moves across its measured direction only (axis x: up / down);
  * an extension line ("ext") keeps its first point on the part; its second point follows the
    dimension line;
  * a leader ("leader") keeps its second point on the feature; its first point follows the text;
  * any other line moves with the text.

Snapshot format (lengths in mm, sheet origin bottom-left)::

    {"schema": "solidworks-mcp/layout@1", "id": "...", "synthetic": true, "description": "...",
     "sheet": {"size_mm": [297, 210]},
     "views": [{"name": "Drawing View1", "outline_mm": [x0, y0, x1, y1], "scale": 1}],
     "geometry": {"segments_mm": [[x1, y1, x2, y2], ...], "circles_mm": [[cx, cy, r], ...]},
     "items": [{"name": "D1@Drawing View1", "view": "Drawing View1",
                "kind": "dimension" | "note" | "title_block", "type": 2, "value_mm": 100,
                "axis": "x" | "y" | null, "text": "100", "height_mm": 3.5,
                "position_mm": [x, y], "boxes_mm": [[x0, y0, x1, y1]],
                "lines_mm": [{"role": "dim" | "ext" | "leader" | "rigid", "points": [x1, y1, x2, y2]}]}]}

``python -m research.layout [SNAPSHOT.json ...] [--random N] [-o report.md]`` runs every strategy
and writes a markdown table. With no files it runs the committed synthetic snapshots in
research/layouts/ plus N seeded random drawings.
"""

import argparse
import glob
import itertools
import math
import os
import sys
import time
from unittest import mock


def _stub_windows_modules():
    """The drawing check lives in the solidworks_mcp package, whose __init__ imports pywin32. Off
    Windows, put inert stand-ins in sys.modules first (as tests/offline/conftest.py does) so the
    pure-Python check can be imported. Nothing here calls them."""
    for name in ("pythoncom", "pywintypes", "win32api", "win32con", "win32gui", "winreg",
                 "win32com", "win32com.client"):
        try:
            __import__(name)
        except ImportError:
            sys.modules[name] = mock.MagicMock(name=name)
    if isinstance(sys.modules.get("win32com"), mock.MagicMock):
        sys.modules["win32com"].client = sys.modules["win32com.client"]


_stub_windows_modules()
from solidworks_mcp.automation import drawcheck as dc  # noqa: E402,F401
from solidworks_mcp.automation.drawcheck import _PENALTY, DrawingCheckOperations, _Hs  # noqa: E402,F401
# the snapshot model, the stand-in drawing and the scorer live in the package now (the layout planner
# uses them); the names stay importable from here
from solidworks_mcp.automation.layoutplan import (  # noqa: E402,F401
    LAYOUT_KINDS, MOVABLE, SCHEMA, LayoutError, SnapshotDrawing, _at, _kind_pen, _Scorer, candidate_offsets,
    geometry_at, layout_pen, load_snapshot, pen, validate_snapshot)

LAYOUT_DIR = os.path.join(os.path.dirname(__file__), "layouts")
STRATEGIES = ("live", "single", "cluster", "cluster+")


def committed_snapshots():
    return [load_snapshot(p) for p in sorted(glob.glob(os.path.join(LAYOUT_DIR, "*.json")))]


# ----------------------------------------------------------------------------- the strategies
def _metrics(sd, start, t0, history, moved):
    score, issues, _ = sd.check()
    sd.counter["checks"] -= 1           # the measuring check is not part of the strategy's work
    end = sd.positions()
    dist = sum(math.dist(start[n], end[n]) for n in start) * 1000
    return {"start_penalty": history[0], "end_penalty": layout_pen(issues), "score": score,
            "layout_issues_left": sum(1 for i in issues if i["kind"] in LAYOUT_KINDS),
            "items_moved": sum(1 for n in start if math.dist(start[n], end[n]) > 1e-6),
            "movement_mm": round(dist, 1), "set_position_calls": sd.counter["set_position"],
            "positions_measured": sd.counter["set_position"] if sd.counter["candidates"] == 0
            else sd.counter["candidates"] + sd.counter["set_position"],
            "problem_evals": sd.counter["problems"], "rule_checks": sd.counter["checks"],
            "seconds": round(time.perf_counter() - t0, 3), "penalties": history, "moves": moved}


def run_live(snap, passes=3):
    """The real fix loop on the snapshot."""
    sd = SnapshotDrawing(snap)
    start = sd.positions()
    _, issues, _ = sd.check()
    sd.counter.update(set_position=0, problems=0, checks=0, candidates=0)
    first = layout_pen(issues)
    t0 = time.perf_counter()
    r = sd.fix_drawing(passes=passes, budget_s=None)
    if not r["success"]:
        raise RuntimeError(r["message"])
    m = _metrics(sd, start, t0, [first], len(r["data"]["moved"]))
    m["penalties"] = [first, m["end_penalty"]]
    return m


def _clusters(issues, names, join_lines_cross=True):
    """Union of the items that share a movable (or crossing-lines) problem."""
    parent = {n: n for n in names}

    def find(n):
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n
    flagged = set()
    for i in issues:
        if i["kind"] not in MOVABLE and not (join_lines_cross and i["kind"] == "lines_cross"):
            continue
        its = [n for n in i["items"] if n in parent]
        flagged.update(its)
        for a, b in zip(its, its[1:]):
            parent[find(a)] = find(b)
    groups = {}
    for n in sorted(flagged):
        groups.setdefault(find(n), []).append(n)
    return list(groups.values())


def _box_gap(a, b):
    return math.hypot(max(a[0] - b[2], 0, b[0] - a[2]), max(a[1] - b[3], 0, b[1] - a[3]))


def _search(scorer, members, others, k, max_joint, beam):
    """Best joint positions for `members` with `others` fixed: (positions, cost). Each member keeps
    its k best candidates scored alone (staying put always among them); the joint choice is
    exhaustive when the combinations number max_joint or fewer, a beam search of width `beam`
    otherwise."""
    cands = []
    for it in members:
        p0 = tuple(it["ann"].pos[:2])
        offs = [(0.0, 0.0)] + candidate_offsets(p0, scorer.outlines.get(it["view"]))
        scored = []
        seen = set()
        for dx, dy in offs:
            xy = (p0[0] + dx, p0[1] + dy)
            key = (round(xy[0], 7), round(xy[1], 7))
            if key in seen:
                continue
            seen.add(key)
            scorer.sd.counter["candidates"] += 1
            a = _at(it, xy)
            c = scorer.own(a) + sum(scorer.pair(a, o) for o in others)
            scored.append((c + math.dist(p0, xy), xy, a, c))
        scored.sort(key=lambda s: s[0])
        keep = scored[:k]
        if not any(s[1] == p0 for s in keep):          # staying put is always an option
            keep[-1] = next(s for s in scored if s[1] == p0)
        cands.append((p0, keep))
    pair_cache = {}

    def pair(i, ci, j, cj):
        key = (i, ci, j, cj)
        if key not in pair_cache:
            pair_cache[key] = scorer.pair(cands[i][1][ci][2], cands[j][1][cj][2])
        return pair_cache[key]

    n = len(members)
    unary = [[s[0] for s in keep] for _, keep in cands]
    sizes = [len(keep) for _, keep in cands]
    best = None
    if math.prod(sizes) <= max_joint:
        for combo in itertools.product(*[range(s) for s in sizes]):
            c = sum(unary[i][combo[i]] for i in range(n)) + \
                sum(pair(i, combo[i], j, combo[j]) for i in range(n) for j in range(i + 1, n))
            if best is None or c < best[0] - 1e-12:
                best = (c, combo)
    else:
        states = [(0.0, ())]
        for i in range(n):
            nxt = []
            for c, combo in states:
                for ci in range(sizes[i]):
                    nxt.append((c + unary[i][ci] + sum(pair(j, combo[j], i, ci) for j in range(i)),
                                combo + (ci,)))
            nxt.sort(key=lambda s: s[0])
            states = nxt[:beam]
        best = states[0]
    combo = best[1]
    return [cands[i][1][combo[i]][1] for i in range(n)], best[0]


def run_search(snap, mode="cluster", passes=3, k=20, max_joint=20000, beam=200, reach_mm=8.0):
    """single / cluster / cluster+ (see the module doc)."""
    if mode not in ("single", "cluster", "cluster+"):
        raise ValueError(f"unknown mode {mode!r}")
    sd = SnapshotDrawing(snap)
    start = sd.positions()
    _, issues, tb_box = sd.check()
    sd.counter.update(set_position=0, problems=0, checks=0, candidates=0)
    t0 = time.perf_counter()
    scorer = _Scorer(sd, tb_box)
    by_name = {it["name"]: it for it in sd.anns()}
    cur = pen(issues)
    history = [layout_pen(issues)]
    best = (cur, sd.positions())
    moved = 0
    for _ in range(max(0, int(passes))):
        if mode == "single":
            groups = [[n] for g in _clusters(issues, by_name, join_lines_cross=False) for n in g]
        else:
            groups = _clusters(issues, by_name)
        if not groups:
            break
        weight = {n: sum(1 for i in issues if n in i["items"]) for n in by_name}
        groups.sort(key=lambda g: (-sum(weight[n] for n in g), g))
        changed = 0
        for g in groups:
            members = [by_name[n] for n in g]
            if mode == "cluster+":
                extra = [o for o in sd.anns() if o["name"] not in g and o["boxes"] and
                         any(_box_gap(o["boxes"][0], m["boxes"][0]) < reach_mm / 1000 for m in members if m["boxes"])]
                members += extra
            members = [m for m in members if m["boxes"]]
            if not members:
                continue
            others = [o for o in sd.anns() if o not in members]
            new, _ = _search(scorer, members, others, k, max_joint, beam)
            before = [tuple(m["ann"].pos[:2]) for m in members]
            if all(math.dist(a, b) < 1e-9 for a, b in zip(new, before)):
                continue
            for m, xy in zip(members, new):
                if math.dist(xy, m["ann"].pos[:2]) > 1e-9:
                    sd.place(m, xy)
            _, iss2, _ = sd.check()
            if pen(iss2) > cur:              # the live loop's rule: never accept a worse drawing
                for m, xy in zip(members, before):
                    if math.dist(xy, m["ann"].pos[:2]) > 1e-9:
                        sd.place(m, xy)
                continue
            cur, issues = pen(iss2), iss2
            changed += 1
            moved += sum(1 for a, b in zip(new, before) if math.dist(a, b) > 1e-9)
        _, issues, _ = sd.check()
        cur = pen(issues)
        history.append(layout_pen(issues))
        if cur < best[0]:
            best = (cur, sd.positions())
        if not changed:
            break
    if cur > best[0]:
        for n, xy in best[1].items():
            if math.dist(xy, by_name[n]["ann"].pos[:2]) > 1e-9:
                sd.place(by_name[n], xy)
    return _metrics(sd, start, t0, history, moved)


def run_all(snap, passes=3):
    out = {"live": run_live(snap, passes)}
    for mode in ("single", "cluster", "cluster+"):
        out[mode] = run_search(snap, mode, passes)
    return out


# ---------------------------------------------------------------------------------------- report
def render(results):
    """Markdown report. results: [(snapshot, {strategy: metrics})]."""
    synthetic = sum(1 for s, _ in results if s.get("synthetic"))
    lines = ["# Layout research: one at a time vs whole clusters", ""]
    if synthetic:
        lines += [f"**{synthetic} of {len(results)} drawings are SYNTHETIC** (made up for this study, not read "
                  "from a real SolidWorks drawing). Text movement follows the snapshot model in "
                  "research/layout.py, not SolidWorks itself.", ""]
    lines += ["Penalty: the live fix loop's acceptance penalty over the issues text placement can change "
              "(issue weights, text over the part counted double). Lower is better.", "",
              "| Drawing | Start | " + " | ".join(STRATEGIES) + " |",
              "|---|---:|" + "---:|" * len(STRATEGIES)]
    for s, r in results:
        lines.append(f"| {s['id']} | {r['live']['start_penalty']:g} | " +
                     " | ".join(f"{r[k]['end_penalty']:g}" for k in STRATEGIES) + " |")
    lines += ["", "## Totals", "",
              "| Strategy | Penalty left | Issues left | Better than live | Worse than live | Items moved | "
              "Movement mm | Positions set | Positions measured | Item checks | Rule checks | Seconds |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for k in STRATEGIES:
        rows = [r[k] for _, r in results]
        better = sum(1 for _, r in results if r[k]["end_penalty"] < r["live"]["end_penalty"] - 1e-9)
        worse = sum(1 for _, r in results if r[k]["end_penalty"] > r["live"]["end_penalty"] + 1e-9)
        lines.append(f"| {k} | {sum(x['end_penalty'] for x in rows):g} | "
                     f"{sum(x['layout_issues_left'] for x in rows)} | {better if k != 'live' else '-'} | "
                     f"{worse if k != 'live' else '-'} | {sum(x['items_moved'] for x in rows)} | "
                     f"{sum(x['movement_mm'] for x in rows):.0f} | {sum(x['set_position_calls'] for x in rows)} | "
                     f"{sum(x['positions_measured'] for x in rows)} | {sum(x['problem_evals'] for x in rows)} | "
                     f"{sum(x['rule_checks'] for x in rows)} | {sum(x['seconds'] for x in rows):.2f} |")
    lines += ["", "Positions set: text moves made through SolidWorks (live: every trial position; the others: "
              "only the moves they keep or undo). Positions measured: what a live run would have to measure "
              "unless it trusts the snapshot model's prediction of where the boxes and lines go. Item checks: "
              "pure-Python rule checks of one annotation. Rule checks: whole-drawing checks.", ""]
    return "\n".join(lines)


def main(argv=None):
    from .layout_fixtures import random_snapshot
    ap = argparse.ArgumentParser(prog="python -m research.layout")
    ap.add_argument("snapshots", nargs="*", help="layout@1 JSON files (default: research/layouts/*.json)")
    ap.add_argument("--random", type=int, default=20, help="also run N seeded random drawings (default 20)")
    ap.add_argument("--passes", type=int, default=3)
    ap.add_argument("-o", "--output")
    a = ap.parse_args(argv)
    try:
        snaps = [load_snapshot(p) for p in a.snapshots] if a.snapshots else committed_snapshots()
    except (OSError, ValueError) as e:
        print(f"cannot read snapshot: {e}", file=sys.stderr)
        return 1
    snaps += [random_snapshot(seed) for seed in range(1, a.random + 1)]
    md = render([(s, run_all(s, a.passes)) for s in snaps])
    if a.output:
        with open(a.output, "w", encoding="utf-8") as f:
            f.write(md + "\n")
    else:
        print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
