# Drawing quality benchmark

Scores how well the tools turn a written part spec into a drawing that meets ASME Y14.5 / Y14.1.
Pure Python, no SolidWorks or COM imports: the live build and draw steps are supplied by the caller
(the SolidWorks PC), and everything else (scoring, reports, tests) runs anywhere.

```
benchmark/
  rules.py      56-rule catalog, check_drawing kind -> rule map, hidden rule set, weights
  registry.py   loads and validates parts/tier*/<id>.json
  scoring.py    requirements met (percent), visible and hidden tracks, fix_loop_view()
  identity.py   identity requirements: right feature, datum, configuration and displayed units
  triage.py     ordered findings and repair class (annotation repair, model defect, design decision)
  replay.py     offline replay fixtures (docs/REPLAY.md)
  runner.py     Runner(build, draw): runs parts, records results, saves / loads runs
  report.py     markdown report
  parts/        tier1 (10 basic parts), tier2 (11 medium parts)
```

## Part files

One JSON per part. `spec` is a part spec in the `solidworks-mcp/part-spec@1` schema
(docs/SPEC_SCHEMA.md), so `solidworks_mcp.spec.validate_spec` / `compare` check the model against it.
`build` gives the origin and datum convention and `extra_features`: the body shape and features the
spec schema cannot express yet (keyway, groove, rib, sheet metal, angled cut). `expected` is the
drawing's answer key:

| Key | Meaning |
|---|---|
| `dimensions` | `id`, `value` (part units, degrees for angles), `kind` (linear, diameter, radius, angle, chamfer), `role` (size / location), `feature` (a spec or extra feature id), optional `count` (nX), `datum` (location measured from a functional datum), `alt_values` (other values that also size or locate it, e.g. a chain), `basic` (true when it must be a basic dimension, for G5), `tol` (informational) |
| `callouts` | regex over each dimension's and note's text, with the rule it proves (D18 nX, D19 hole symbols, D20 threads) and `shows`, an example that must match |
| `notes` | required note text or regex with its rule (N3 break-edges note) |
| `views` | `min` view count and `required` view types (front, top, right, section, auxiliary, detail, flat_pattern, ...) with `why` |
| `not_applicable` | rules that cannot apply (G1-G9 on parts with no GD&T, V9 with no round features). D11 / D10 are added for mm / inch parts automatically |

Datums on the prismatic parts: A = bottom face, B = left face, C = front face, with the model origin
at the lower-left-front corner (spec `datum: bbox_min`). Turned parts: axis along X, origin at the
centre of the left end face.

## Scoring

Requirements, each weighted Error 5 / Warning 2 / Info 0.5:

- **Rule checks**: one per rule (and track) that `check_drawing` can raise for the part. Met when the
  check raised no issue under it. Repeating the same mistake does not cost more, so the percent
  reads as "share of requirements met". The check_drawing-style penalty (sum of issue weights) is
  reported next to it.
- **Drawing facts** from `expected`: every expected dimension is a D2 requirement (sized / located;
  a chain via `alt_values` still locates it); a location with a `datum` is also a D6 requirement that
  only the datum-based value meets; `count` > 1 is a D18 requirement (the nX shown); callouts, notes
  and views as listed. One drawing dimension answers one expected value at most.

`percent = met weight / total weight` per track. A requirement the run had no data for (no item
list, views with no type) is *not measured* and left out of the percent, and listed in the report.
A part that failed to build or draw scores 0. Summary percentages are means over parts.

### Checker result state

`score_part` only credits rule checks the checker actually ran. `checker_state(check)`:
`final` (from `check_drawing(final=True)`, which now reports `"final": true`), `partial` (final,
but `checks_skipped` lists checks that raised), `non_final`, `malformed` (not a dict with an
`issues` list; `{}` counts) or `missing`. A malformed result leaves every rule check not measured; a
non-final one leaves the final-only kinds (`text_mismatch`, `unlocated_hole`) not measured; a
skipped check leaves its rule not measured. None of these earn credit.

### Identity requirements

Value matching cannot tell two identical Ø6 holes apart. A part whose `expected` has
`requirements` (plus `configuration` and `datums`) is scored on identity, from
`items["observations"]` (schema in `benchmark/identity.py`):

| kind | Met when |
|---|---|
| `configuration` | every view references `expected.configuration` |
| `size` | an annotation (or hole-table size cell) attached to one of `entity` shows `nominal` in the drawing's display units |
| `location` | a linear dimension attached to the feature **and** the datum's entity, or a tagged hole-table row from an origin on that datum, shows `nominal` on `axis` |
| `count` | the nX shown equals the model's observed count, which equals `nominal` |

A value match without attachment evidence is *not measured*, never met. Only reader-visible
evidence counts: a dimension whose display text disagrees with its own raw value (overridden text)
fails, two controlling callouts on one feature that disagree are a conflict naming both annotations
(a REF dimension, flagged or shown in parentheses or with REF, is not controlling), a hole-table
row with no visible tag sizes and locates nothing (a combined-tag row can size the holes it lists),
and a view that shows the wrong configuration fails even when another view's configuration was
not read, with the unread views listed as missing evidence. Each requirement records
feature, configuration, datum, axis, nominal, units and tolerance. The offline plate benchmark
(`tests/offline/test_plate_benchmark.py`, SYNTHETIC) keeps its brief and answer key in
`tests/offline/fixtures/plate/`, outside production code. `triage.diagnose(score)` lists findings
in the order they should be handled: checker state, configuration mismatch (geometry repairs are
withheld while one is open), then each failure with its repair class.

### Hidden rules

D3, D5, D6, V3 and G5, plus the final check kinds `text_mismatch` and `unlocated_hole`, are the
hidden track. They are scored and reported separately, and must never reach the fix loop: give
`fix_drawing` / Claude only `scoring.fix_loop_view(check)`, which drops them and recomputes the
score. `render(..., show_hidden_detail=False)` writes a report with hidden totals but no details.

## Running it (SolidWorks PC)

```python
from benchmark import load_registry, Runner, save_runs, fix_loop_view

def build(part):            # build part.spec + part.build in a scratch part; return the tool result
    ...
def draw(part):             # make the drawing, run the fix loop on fix_loop_view(check) only, then:
    return {"check": sw.check_drawing(final=True), "items": sw.list_drawing_items()}

def should_stop():          # e.g. SolidWorks over 10 GB: stop and ask for a restart
    return "SolidWorks memory over 10 GB" if mem_gb() > 10 else None

runs = Runner(build, draw, should_stop=should_stop).run(load_registry(tiers=[1, 2]))
save_runs("runs.json", runs, meta={"commit": "...", "date": "..."})
```

then anywhere: `python -m benchmark report runs.json -o report.md`. Also `python -m benchmark list`
and `python -m benchmark validate`.

For the facts to be measured, `draw` should add to each `list_drawing_items` entry what the plain
tool does not report yet: `type` on views (front, top, section, flat_pattern ...), `kind` on
dimensions (linear, diameter, radius, angle) and `value_deg` on angles, the display text (`texts`),
and `basic` where a dimension is basic. Without them those requirements fall back to value matching
or are left not measured.
