# Grouped annotation layout (`plan_annotation_layout`)

This follows the layout study in [LAYOUT_RESEARCH.md](LAYOUT_RESEARCH.md). The study found that moving
annotations one at a time, as `fix_drawing` does, leaves crossings and clashes behind. Placing a hole's
callout together with its location dimensions removes most of them. This page describes the tool built on
that result, in `solidworks_mcp/automation/layoutplan.py`.

## What it does

1. **Group.** Each feature's size callout and its location dimensions form one cluster. A hole's Ø
   callout (a note or a diameter dimension whose leader ends on the hole) and the two linear dimensions
   with an extension line at the hole's centre belong together. A dimension from one hole to another goes
   to the hole that has fewer locations so far. Annotations that locate nothing form a cluster of their
   own. A snapshot can name clusters itself with `feature` and `role` (`size`, `location`, `other`) on an
   item, and those tags win over the geometry.
2. **Search offline.** For each cluster the planner tries every candidate placement and scores it with
   the drawing check's own penalty on a saved sheet snapshot. The candidates are: staying put, the same
   small shift for every member (the spots `fix_drawing` tries), and each side of the view (bottom or
   top, left or right) at rows 1 to 4. It keeps the lowest. A move is kept only if the whole drawing
   does not get worse. Clusters with the most penalty go first, and the search runs twice.
3. **Move as one unit.** Every candidate moves every member of the cluster, so a hole's diameter and its
   two locations stay together. On a side placement the x locations go on that side's rows, shortest
   nearest the part, and the y locations likewise. The callout goes outside the view at the matching
   corner.
4. **Untangle rows.** Dimensions stacked on one side of a view are put on the style's rows: the shortest
   nearest the part, spans that do not overlap sharing a row, and rows `first_row_mm` and then every
   `row_gap_mm` out (10 mm and 9 mm in the house style). The rows step runs before and after the cluster
   step. The last pass holds the style's spacing even where that leaves an info-level note, but never
   when it adds a warning or an error.
5. **Another sheet only when nothing fits.** A cluster fits when some placement leaves less than a
   warning on it. Only when a cluster fits nowhere does the plan's `new_sheet` name it and suggest another
   sheet or a detail view.

The result is a plan (`solidworks-mcp/layout-plan@1`): penalties before and after, each cluster and where
it went, the rows, and the moves. Only the moves are sent to SolidWorks, and only with `apply=true`.
After applying, the tool checks the real sheet again and undoes every move if the drawing got worse.

```
plan_annotation_layout()                              # plan only: nothing on the sheet moves
plan_annotation_layout(apply=true)                    # send the plan's moves, check, undo if worse
plan_annotation_layout(snapshot_path="sheet.json")    # also save the sheet as a layout@1 snapshot
plan_annotation_layout(row_gap_mm=8)                  # override the style's row spacing
```

The saved snapshot can be planned again offline with `layoutplan.plan_layout(load_snapshot(path))`. That
is how a real sheet becomes a test case without SolidWorks running.

## Results

**Every drawing here is synthetic.** The repository has no snapshot of the NIST CTC-05 or CTC-04 sheets
(the NIST parts are not committed), so `ctc05_standin` and `ctc04_standin` are stand-ins built for this
work. They have the same kind of crowding: hole patterns with a callout and two locations each, an
overall size, and a second view. They are not those parts' geometry. Their numbers cannot be compared with
the live CTC-05 score (187.5 before, 246.5 after the fix loop). `plate_dims` is the plate fixture's
drawing (from `tests/offline/fixtures/plate/brief.json`) with its dimensions placed badly on purpose.

Penalty is the rule check's sum of issue weights (error 5, warning 2, info 0.5), the number the NIST
benchmark records. Lower is better. In brackets is the part that text placement can change.

| Drawing | start | fix loop | rows only | clusters only | plan | Moves (plan) |
|---|---:|---:|---:|---:|---:|---:|
| ctc05_standin (main case) | 27 (27) | 20 (20) | 4.5 (4.5) | 2 (2) | **2 (2)** | 14 |
| ctc04_standin | 10 (10) | 4 (4) | 0 (0) | 0 (0) | **0 (0)** | 7 |
| plate_dims | 44 (39) | 23 (18) | 7.5 (2.5) | 5 (0) | **5.5 (0.5)** | 12 |

Left after the plan: ctc05_standin has 4 far-from-view notes (callouts moved out of the crowded view).
plate_dims has 1 duplicate dimension (a model problem, not placement) and 1 far-from-view note.

On the plate, clusters alone (5) are 0.5 better than the full plan (5.5). The last rows pass puts a stack
back on the style's 9 mm spacing, and that adds one info note. This is the trade the request asked for:
row spacing per the style profile.

On the layout study's 26 synthetic drawings, the plan leaves a layout penalty of 2 in total, against 574
at the start and 100 after the fix loop. It never leaves more than the fix loop. The study's cluster+
strategy reaches 0 there, because it does not hold the style's row spacing.

Run `python -m research.plan_report` to rebuild these tables. The snapshots are in
`research/layouts/plan/`, made by `python -m research.plan_fixtures`.

## Running it on the real drawings

`tests/live/test_layout_plan_live.py` does the live part in one run. For CTC-05 and CTC-04 it makes the
detailed drawing, then on every sheet it plans, saves the sheet as a snapshot, checks that planning moved
nothing, and applies the plan. It records the penalties that SolidWorks measured in
`test_output/live/layout_plan_scores.json` and saves the sheets in `test_output/live/layout_snapshots/`.

```
python scripts/run_live_tests.py test_layout_plan_live
python -m research.plan_report --snapshots test_output/live/layout_snapshots
```

The second command replays the saved sheets offline with the same columns as the table above (start, fix
loop, rows only, clusters only, plan). The saved sheets can also become offline test cases.

## Needs a live SolidWorks check

- The sheet export: text boxes, line ends and which line is a leader, extension or dimension line on
  real sheets. Offline it round-trips exactly on the stand-ins.
- Real CTC-05 and CTC-04 numbers: run `plan_annotation_layout(snapshot_path=...)` on each sheet,
  then `apply=true`, and compare with 187.5 and 246.5.
- Whether `SetPosition2` lands the text and redraws the lines where the snapshot model predicts.
- Whether the undo after a worse result puts every annotation back.
- Time per move on a real sheet (a plan sends one position per moved annotation).
- Grouping on real holes: Hole Wizard callouts and diameter dimensions (types 5 and 6) against notes,
  and leaders that end near a hole's edge rather than on it.
- The rows rule on real baseline and ordinate stacks.
- The other-sheet suggestion on a sheet that is really full.
