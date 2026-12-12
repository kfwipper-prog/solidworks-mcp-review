"""
Before and after penalties of the grouped layout planner (solidworks_mcp/automation/layoutplan.py).

    python -m research.plan_report [-o report.md]
    python -m research.plan_report --snapshots test_output/live/layout_snapshots [-o report.md]

Runs, on each snapshot in research/layouts/plan/ (all SYNTHETIC, see research/plan_fixtures.py):
the starting layout, the current fix loop (``fix_drawing``, run on the snapshot through stand-in COM
objects), the planner with only its row step, with only its cluster step, and the whole planner. Then
the same on the 26 synthetic drawings of the earlier layout study, next to that study's best strategy.

With --snapshots it runs the same columns on every *.json in a folder instead: sheets saved from real
drawings by plan_annotation_layout(snapshot_path=...), for example by tests/live/test_layout_plan_live.py.
"""

import argparse
import sys

from . import layout as L
from .layout_fixtures import random_snapshot
from .plan_fixtures import committed
from solidworks_mcp.automation import layoutplan as LP

COLUMNS = ("start", "fix loop", "rows only", "clusters only", "plan")


def _measure(sd):
    score, issues, _ = sd.check()
    return {"penalty": LP.rule_penalty(issues), "layout": LP.layout_pen(issues), "counts": LP._counts(issues)}


def run(snap):
    sd = LP.SnapshotDrawing(snap)
    out = {"start": _measure(sd)}
    r = sd.fix_drawing(passes=3, budget_s=None)
    if not r["success"]:
        raise RuntimeError(r["message"])
    out["fix loop"] = _measure(sd)
    for col, kw in (("rows only", {"clusters": False}), ("clusters only", {"rows": False}), ("plan", {})):
        p = LP.plan_layout(snap, **kw)
        out[col] = {"penalty": p["after"]["penalty"], "layout": p["after"]["layout_penalty"],
                    "counts": p["after"]["counts"], "moves": len(p["moves"]), "new_sheet": p["new_sheet"]}
    return out


def render(main, study):
    lines = ["# Grouped layout planner: before and after", "",
             "**Every drawing here is SYNTHETIC.** ctc05_standin and ctc04_standin stand in for the NIST CTC-05 "
             "and CTC-04 sheets, which have no snapshot in the repository; they are not those parts' geometry, "
             "and their numbers are not comparable with the live benchmark's. Text movement follows the snapshot "
             "model, not SolidWorks.", "",
             "Penalty: the rule check's penalty, every issue's weight (error 5, warning 2, info 0.5), the sum the "
             "NIST benchmark records. In brackets: the part of it that text placement can change.", "",
             "| Drawing | " + " | ".join(COLUMNS) + " | Moves (plan) |", "|---|" + "---:|" * (len(COLUMNS) + 1)]
    for snap, r in main:
        lines.append(f"| {snap['id']} | " + " | ".join(f"{r[c]['penalty']:g} ({r[c]['layout']:g})" for c in COLUMNS)
                     + f" | {r['plan']['moves']} |")
    lines += ["", "Issues left after the plan:", ""]
    for snap, r in main:
        left = ", ".join(f"{k} {n}" for k, n in r["plan"]["counts"].items()) or "none"
        lines.append(f"- {snap['id']}: {left}" + ("; another sheet suggested" if r["plan"]["new_sheet"] else ""))
    lines += ["", "## The earlier layout study's drawings", "",
              f"{len(study)} synthetic drawings (research/layouts/*.json and 20 seeded random ones), layout penalty "
              "left in total:", "", "| Start | fix loop | study's cluster+ | plan |", "|---:|---:|---:|---:|"]
    tot = [sum(x[k] for x in study) for k in ("start", "live", "cluster+", "plan")]
    lines.append("| " + " | ".join(f"{t:g}" for t in tot) + " |")
    worse = sum(1 for x in study if x["plan"] > x["live"] + 1e-9)
    lines += ["", f"The plan left more than the fix loop on {worse} of {len(study)} of them.", ""]
    return "\n".join(lines)


def render_captured(rows, folder):
    lines = ["# Grouped layout planner on saved sheets", "",
             f"Sheets read from `{folder}`. Penalty: the rule check's penalty on each saved sheet (error 5, "
             "warning 2, info 0.5); in brackets the part text placement can change. These are offline replays "
             "of the saved snapshots, so text movement follows the snapshot model; the live test records what "
             "SolidWorks measured.", "",
             "| Sheet | " + " | ".join(COLUMNS) + " | Moves (plan) |", "|---|" + "---:|" * (len(COLUMNS) + 1)]
    for name, snap, r in rows:
        tag = "" if snap.get("synthetic") is False else " (synthetic)"
        lines.append(f"| {name}{tag} | " + " | ".join(f"{r[c]['penalty']:g} ({r[c]['layout']:g})" for c in COLUMNS)
                     + f" | {r['plan']['moves']} |")
    if not rows:
        lines.append("| (no *.json snapshots found) |" + " |" * (len(COLUMNS) + 1))
    tot = {c: sum(r[c]["penalty"] for _, _, r in rows) for c in COLUMNS}
    if rows:
        lines.append("| **total** | " + " | ".join(f"{tot[c]:g}" for c in COLUMNS) + " | |")
    lines += ["", "Issues left after the plan:", ""]
    for name, _, r in rows:
        left = ", ".join(f"{k} {n}" for k, n in r["plan"]["counts"].items()) or "none"
        lines.append(f"- {name}: {left}" + ("; another sheet suggested" if r["plan"]["new_sheet"] else ""))
    return "\n".join(lines)


def captured_rows(folder):
    from pathlib import Path
    out = []
    for f in sorted(Path(folder).glob("*.json")):
        snap = LP.load_snapshot(str(f))
        out.append((f.stem, snap, run(snap)))
    return out


def study_rows():
    snaps = L.committed_snapshots() + [random_snapshot(s) for s in range(1, 21)]
    out = []
    for s in snaps:
        live = L.run_live(s)
        cplus = L.run_search(s, "cluster+")
        p = LP.plan_layout(s)
        out.append({"id": s["id"], "start": live["start_penalty"], "live": live["end_penalty"],
                    "cluster+": cplus["end_penalty"], "plan": p["after"]["layout_penalty"]})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m research.plan_report")
    ap.add_argument("-o", "--output")
    ap.add_argument("--snapshots", help="plan every *.json layout snapshot in this folder instead")
    a = ap.parse_args(argv)
    if a.snapshots:
        md = render_captured(captured_rows(a.snapshots), a.snapshots)
    else:
        md = render([(s, run(s)) for s in committed()], study_rows())
    if a.output:
        with open(a.output, "w", encoding="utf-8") as f:
            f.write(md + "\n")
    else:
        print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
