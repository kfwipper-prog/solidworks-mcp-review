# Layout research: moving annotations one at a time vs placing a cluster together

Work package 9. An offline comparison on saved drawing snapshots; the live fix loop
(`fix_drawing` in solidworks_mcp/automation/drawcheck.py) is **not** changed by this work.

**Every drawing in this study is SYNTHETIC.** The repository has no snapshots read from real
SolidWorks drawings, so the six hand-made drawings in research/layouts/ and the 20 seeded random
ones were built for the study (research/layout_fixtures.py). The numbers below say how the search
strategies compare on these drawings, under the snapshot's text-movement model; they are not yet a
measurement of real drawings.

## What was compared

| Strategy | How it moves text |
|---|---|
| live | The real `fix_drawing` code, run on the snapshot through stand-in COM objects. Each flagged annotation is tried at about 90 nearby spots, scored on its own problems only, and the move is kept if the whole drawing did not get worse. |
| single | One annotation at a time, the same candidate spots, but each spot is scored on every problem the move changes: also this annotation's lines through other text, and dimension lines crossing. |
| cluster | Annotations that share a problem form a cluster. Each member keeps its 20 best spots; the cluster's positions are chosen together (every combination when there are 20,000 or fewer, beam search otherwise). |
| cluster+ | cluster, and clean annotations within 8 mm of the cluster may move too, to make room. |

All four keep a move only if the whole drawing's penalty did not get worse, and keep the best
layout seen. The penalty is the live loop's own (`pen` in `_fix_drawing`: issue weights, text over
the part counted double), over the issues text placement can change.

## Results

Run with `python -m research.layout -o report.md` (6 hand-made + 20 random drawings, 3 passes).

**26 of 26 drawings are SYNTHETIC** (made up for this study, not read from a real SolidWorks drawing). Text movement follows the snapshot model in research/layout.py, not SolidWorks itself.

Penalty: the live fix loop's acceptance penalty over the issues text placement can change (issue weights, text over the part counted double). Lower is better.

| Drawing | Start | live | single | cluster | cluster+ |
|---|---:|---:|---:|---:|---:|
| baseline_stack | 21 | 6 | 0 | 0 | 0 |
| corner_squeeze | 17 | 2 | 0 | 0 | 0 |
| hole_callouts | 25 | 0 | 0 | 0 | 0 |
| pair_overlap | 5 | 0 | 0 | 0 | 0 |
| text_on_part | 14 | 2 | 0 | 0 | 0 |
| two_views | 8 | 4 | 0 | 0 | 0 |
| random_01 | 13 | 0 | 0 | 0 | 0 |
| random_02 | 21 | 2 | 0 | 0 | 0 |
| random_03 | 52 | 12 | 2 | 2 | 0 |
| random_04 | 11 | 2 | 0 | 0 | 0 |
| random_05 | 29 | 10 | 0 | 0 | 0 |
| random_06 | 6 | 2 | 2 | 0 | 0 |
| random_07 | 46 | 12 | 0 | 0 | 0 |
| random_08 | 10 | 4 | 2 | 0 | 0 |
| random_09 | 23 | 2 | 0 | 0 | 0 |
| random_10 | 12 | 4 | 0 | 0 | 0 |
| random_11 | 15 | 4 | 0 | 0 | 0 |
| random_12 | 8 | 4 | 0 | 0 | 0 |
| random_13 | 36 | 2 | 0 | 0 | 0 |
| random_14 | 19 | 2 | 0 | 0 | 0 |
| random_15 | 15 | 4 | 2 | 0 | 0 |
| random_16 | 42 | 6 | 0 | 0 | 0 |
| random_17 | 34 | 4 | 0 | 0 | 0 |
| random_18 | 61 | 2 | 0 | 0 | 0 |
| random_19 | 17 | 4 | 0 | 0 | 0 |
| random_20 | 14 | 4 | 0 | 0 | 0 |

## Totals

| Strategy | Penalty left | Issues left | Better than live | Worse than live | Items moved | Movement mm | Positions set | Positions measured | Item checks | Rule checks | Seconds |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| live | 100 | 50 | - | - | 95 | 708 | 8920 | 8920 | 10524 | 153 | 0.56 |
| single | 8 | 4 | 22 | 0 | 91 | 1199 | 94 | 13060 | 221029 | 124 | 5.49 |
| cluster | 2 | 1 | 23 | 0 | 126 | 776 | 130 | 14715 | 295455 | 92 | 7.86 |
| cluster+ | 0 | 0 | 23 | 0 | 126 | 788 | 139 | 16004 | 328965 | 92 | 8.85 |

Positions set: text moves made through SolidWorks (live: every trial position; the others: only the moves they keep or undo). Positions measured: what a live run would have to measure unless it trusts the snapshot model's prediction of where the boxes and lines go. Item checks: pure-Python rule checks of one annotation. Rule checks: whole-drawing checks.


## Findings

1. **Most of the gain comes from what each move is scored on, not from moving clusters together.**
   The live loop ended with a penalty of 100 over the 26 drawings; scoring each move on every
   problem it changes (single) brought that to 8, still moving one annotation at a time.
2. **The live loop does not fix crossing dimension lines, and sometimes adds them.** Of the 50
   issues it left, 48 were `lines_cross` (46 at the start, 48 after). `lines_cross` is not in its
   movable kinds and its per-item cost does not see it, so a move that clears a text overlap can
   create a crossing and still be kept when the total did not rise.
3. **Joint placement helps a little more, and moves text less.** cluster left a penalty of 2 and
   cluster+ none, against 8 for single, and cluster moved the text 776 mm in total against
   1199 mm for single. No drawing ended worse than live with any of the three.
4. **Joint placement needs a wide candidate list.** With each member's best 6 spots, cluster did
   worse than live (penalty 124); with 12, 26; with 20, 2. Spots are first ranked with the other
   cluster members ignored, so a short list drops the spot that only works once a neighbour moves.

| Best spots kept per member | cluster penalty left | cluster+ penalty left |
|---:|---:|---:|
| 6 | 124 | 114 |
| 12 | 26 | 22 |
| 20 (default) | 2 | 0 |

## Cost if run live

The live loop measures every candidate spot in SolidWorks (a SetPosition and a read-back each):
8,920 round trips here. The other strategies predict where a moved text's boxes and lines go from
the snapshot model and only set the moves they keep (94 to 139 round trips), but they look at
more spots (13,060 to 16,004). Run live, they would either have to trust that prediction or
measure every spot, which costs about as much as the live loop or more. The pure-Python search
took 5 to 9 seconds for all 26 drawings.

## Text-movement model (snapshot)

* text boxes move with the annotation;
* a dimension line moves across its measured direction only;
* an extension line keeps its first point on the part, its second follows the dimension line;
* a leader keeps its feature end, its text end follows the text;
* other lines move with the text.

SolidWorks also re-routes leaders, breaks dimension lines around text and flips arrows; none of
that is modelled.

## Suggested next steps (not done here)

The grouped planner and the sheet exporter are now built: see [LAYOUT_PLAN.md](LAYOUT_PLAN.md).

* Add `lines_cross` to the live loop's movable kinds and score a candidate on every problem it
  changes (the `single` cost). This is the larger, cheaper change.
* Capture real snapshots: a small exporter that writes `solidworks-mcp/layout@1` from
  `_dc_items` / `_dc_geometry` on the SolidWorks PC, then rerun this comparison on them.
* Before trusting predicted geometry live, compare predicted and measured boxes on real drawings.

## Needs a live SolidWorks check

* How far the snapshot model's predicted boxes and lines are from what SolidWorks reports after
  `SetPosition2` (dimension lines, extension lines, leaders, broken dimension lines).
* Whether the strategies' rankings hold on real drawings once real snapshots exist.
* Time per SetPosition and read-back round trip, to price the "positions measured" column.
