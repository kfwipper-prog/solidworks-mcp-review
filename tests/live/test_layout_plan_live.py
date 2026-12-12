"""Grouped annotation layout (plan_annotation_layout) on the NIST benchmark drawings.

For each part this makes the detailed drawing (as test_nist_drawings.py does), then on every sheet:

  1. plans without moving anything and saves the sheet as a layout@1 snapshot,
  2. checks that planning moved nothing,
  3. applies the plan, and records what the rule check measured before and after (the tool undoes
     every move itself if the measured drawing got worse).

Results go to test_output/live/layout_plan_scores.json and the snapshots to test_output/live/layout_snapshots/.
Replay the snapshots offline with

    python -m research.plan_report --snapshots test_output/live/layout_snapshots

Set NIST_PARTS_DIR as for test_nist_drawings.py; parts that are not found are skipped. Run only this
file with  python scripts/run_live_tests.py test_layout_plan_live
"""

import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.live

NIST = Path(os.environ.get("NIST_PARTS_DIR",
                           Path(__file__).resolve().parents[2] / "reference-parts" / "nist" / "solidworks_native"))
# CTC-05 is the main case (live fix loop 187.5 -> 246.5); CTC-04 is the second
PARTS = ("ctc_05", "ctc_04")


def _file(key):
    hits = sorted(NIST.glob(f"nist_{key}_*.SLDPRT"))
    return hits[0] if hits else None


def _penalty(check_data, accept=False):
    """The rule check's penalty from check_drawing's counts; accept=True counts text over the part
    double, as the planner and fix_drawing do when they decide whether a change made things worse."""
    from solidworks_mcp.automation.drawcheck import _PENALTY
    return sum(_PENALTY.get(k, 0) * n * (2 if accept and k == "text_over_part" else 1)
               for k, n in check_data["counts"].items())


def _positions(scratch):
    """Every annotation's position on the active sheet, by name (to show a plan-only call moved nothing)."""
    drw = scratch.doc
    _, _, items, *_ = scratch.a._dc_issues(drw)
    return {it["name"]: tuple(round(float(v), 9) for v in it["ann"].GetPosition[:2]) for it in items}


@pytest.mark.parametrize("key", PARTS)
def test_layout_plan_on_nist_drawing(scratch, out_dir, key):
    src = _file(key)
    if src is None:
        pytest.skip(f"{key} not found in {NIST}")
    s = scratch
    part = s.open_copy(src)
    r = s.a.create_detailed_drawing(part)
    s._note_new_docs()
    assert r.get("success"), r.get("message")
    snaps = out_dir.parent / "layout_snapshots"
    snaps.mkdir(exist_ok=True)
    d0 = s.data("check_drawing", final=True)
    rec = {"part": key, "whole_before": _penalty(d0), "accept_before": _penalty(d0, accept=True), "sheets": []}
    for sheet in s.data("list_sheets")["sheets"]:
        s.do("activate_sheet", sheet)
        path = str(snaps / f"{key}_{sheet.replace(' ', '_')}.json")
        start = _positions(s)
        planned = s.data("plan_annotation_layout", snapshot_path=path)
        assert _positions(s) == start, "planning alone moved an annotation"
        assert Path(path).exists()
        applied = s.data("plan_annotation_layout", apply=True)
        row = {"sheet": sheet, "snapshot": Path(path).name,
               "plan_before": planned["plan"]["before"]["penalty"],
               "plan_after": planned["plan"]["after"]["penalty"],
               "moves": len(planned["plan"]["moves"]),
               "new_sheet": planned["plan"]["new_sheet"],
               "applied": applied.get("applied"), "undone": bool(applied.get("undone")),
               "measured": applied.get("measured")}
        rec["sheets"].append(row)
        m = applied.get("measured")
        if m and not applied.get("undone"):     # the tool keeps a plan only when SolidWorks measured no worse
            assert m["after"]["accept_penalty"] <= m["before"]["accept_penalty"] + 1e-9, row
    d1 = s.data("check_drawing", final=True)
    rec.update(whole_after=_penalty(d1), accept_after=_penalty(d1, accept=True))
    f = out_dir.parent / "layout_plan_scores.json"
    allrec = json.loads(f.read_text()) if f.exists() else {}
    allrec[key] = rec
    f.write_text(json.dumps(allrec, indent=1, default=str))
    assert rec["accept_after"] <= rec["accept_before"] + 1e-9, rec
