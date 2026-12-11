"""Benchmark tier 3: drawings of the NIST PMI test parts (public domain, US government work;
https://www.nist.gov/el/systems-integration-division-73400/mbe-pmi-validation-and-conformance-testing).

Each part is copied into the test output folder and only the copy is opened. The test makes a
detailed drawing, runs the rule check including the held-back rules, and records the score in
test_output/nist_scores.json. A part fails if no drawing is made or its score drops below the floor
recorded for it (raise the floors as the drawing tool improves).

Set NIST_PARTS_DIR to the folder holding the *.SLDPRT files (default: reference-parts/nist/solidworks_native
in the repository folder, which is git-ignored; download the parts from the NIST page above)."""

import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.live

NIST = Path(os.environ.get("NIST_PARTS_DIR",
                           Path(__file__).resolve().parents[2] / "reference-parts" / "nist" / "solidworks_native"))
# benchmark set from the standards research: CTC 1, 3, 4, 5 and FTC 6, 8, 9, 11
# (FTC 7 and 10 were never validated in CAD by NIST; CTC 2 is mostly datum targets)
FLOORS = {"ctc_01": 40, "ctc_03": 25, "ctc_04": 0, "ctc_05": 0,
          "ftc_06": 0, "ftc_08": 0, "ftc_09": 0, "ftc_11": 90}
# The score is clamped at 0, so most of these parts can't show progress by it yet. The unclamped
# penalty (issue counts x rule weight: error 5, warning 2, info 0.5) is tracked too, with a ceiling
# 15% above the 2026-12-10 baseline: lower it as the drawings get better.
# hole tables (2026-12-10 pm): ctc_01 99 -> 52.5, ctc_03 113.5 -> 67.5, ftc_08 259 -> 124,
# ftc_09 543 -> 147.5, ctc_04 368.5 -> 148 (one table split into columns, one row per hole);
# ctc_05 varies run to run (195-223)
# Multi-sheet layout, measured title block, ordinates moved off shared sides (2026-12-11): parts draw at
# readable scales (CTC-04 1:4, FTC-06 3:4, FTC-08 1:2, FTC-09 1:2); total penalty 784 -> 667.
# ctc_05 varies run to run (171-223)
BASELINE_PENALTY = {"ctc_01": 53.5, "ctc_03": 73, "ctc_04": 98, "ctc_05": 222.5,
                    "ftc_06": 49, "ftc_08": 124, "ftc_09": 77, "ftc_11": 5}
CEILING = {k: round(v * 1.15 + 5, 1) for k, v in BASELINE_PENALTY.items()}


def _file(key):
    hits = sorted(NIST.glob(f"nist_{key}_*.SLDPRT"))
    return hits[0] if hits else None


@pytest.mark.parametrize("key", list(FLOORS))
def test_nist_drawing(scratch, out_dir, key):
    src = _file(key)
    if src is None:
        pytest.skip(f"{key} not found in {NIST}")
    s = scratch
    part = s.open_copy(src)
    r = s.a.create_detailed_drawing(part)
    s._note_new_docs()
    rec = {"part": key, "drawing_ok": bool(r.get("success")), "message": r.get("message", "")[:400]}
    if r.get("success"):
        from solidworks_mcp.automation.drawcheck import _PENALTY
        d = s.data("check_drawing", final=True, render=True, output_path=s.path(f"{key}.png"))
        rec["penalty"] = sum(_PENALTY.get(k, 0) * n for k, n in d["counts"].items())
        rec.update(score=d["score"], counts=d["counts"], issues=[(i["rule"], i["message"]) for i in d["issues"]],
                   reminders=len(d["reminders"]), dimensions=d["dimensions"], views=d["views"],
                   image=d.get("image"), summary={k: (r.get("data") or {}).get(k) for k in
                                                  ("part_type", "scale", "holes", "warnings", "check")})
    f = out_dir.parent / "nist_scores.json"
    allrec = json.loads(f.read_text()) if f.exists() else {}
    allrec[key] = rec
    f.write_text(json.dumps(allrec, indent=1, default=str))
    assert rec["drawing_ok"], rec["message"]
    assert rec["score"] >= FLOORS[key], rec
    assert rec["penalty"] <= CEILING[key], (rec["penalty"], CEILING[key], rec["counts"])
