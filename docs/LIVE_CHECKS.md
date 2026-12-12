# Live SolidWorks checks still to do

Every PR from the review lists what could only be checked offline. This page collects those lists in
one place. Three live runs cover most of them:

```
python scripts/run_live_tests.py --preflight            # checks the machine; opens and changes nothing
python scripts/run_live_tests.py test_merged_prs_live   # the PR 11 to 33 checks marked "run" below
python scripts/run_live_tests.py test_layout_plan_live  # grouped layout on CTC-05 and CTC-04 (PR 35)
python scripts/run_live_tests.py test_nist_drawings     # the NIST benchmark scores
```

`test_merged_prs_live` records each check on its own in `test_output/live/merged_prs_live.json`, so one
failure does not hide the rest. Set `SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON=1` to include the
`execute_python` check.

**run** means one of the runs above checks it. **manual** means it needs a person or a special setup.

## Drawing grader and hole tables (PRs 11, 12)

- manual: the drawing adapter reports `value_raw` and `raw_units` for every dimension, so overridden text is caught (11).
- manual: REF dimensions come back with parentheses or a flag the adapter can set (11).
- manual: how a "combine same tags" hole table reads back, and whether a hidden tag can be told apart (11).
- manual: hole table X and Y read back from `Text(r, c)` with the headers `TAG`, `X LOC`, `Y LOC`, `SIZE`, in mm and inch templates (12).
- manual: `drw.GetViews` lists each sheet view first (12).
- manual: a view rotated on the sheet, or a datum origin on an angled edge, is not matched (12).
- manual: the 0.8 × view-span "outline circle" threshold on real turned-part end views (12).

## Datums, exports, cleanup and install folders (PRs 13 to 16)

- manual: a right-stop brief gives baseline and ordinate dimensions from the right face (13).
- manual: the side convention matches model axes whatever the view orientation (13).
- manual: datum questions reach the tool result, for example on a cube (13).
- manual: the B-sheet retry and split-sheet redraws keep the chosen datums (13).
- **run**: `export_file` refuses an existing file and replaces it with `overwrite=true` (14).
- manual: `export_pack` into a folder holding one of its files writes nothing (14).
- manual: `capture_view` with an existing `output_path` is refused (14).
- manual: `create_assembly_drawing` next to an existing PDF writes "Name (2).pdf" (14).
- manual: `create_detailed_drawing` failing partway closes only its own documents (15).
- manual: `insert_fasteners` failing after opening a component leaves the assembly intact (15).
- manual: QuitDoc on a modified document shows no save prompt (15).
- manual: `create_assembly_drawing` with a refused save target leaves the drawing open (15).
- manual: a standard install with nothing set: hole wizard, weldment profiles, tables, BOM and templates (16).
- manual: `SOLIDWORKS_MCP_INSTALL_DIR` and `SOLIDWORKS_MCP_LANG_DIR` pointed at another install (16).
- manual: `connect` with `SOLIDWORKS_MCP_EXE` launches that exe, and `run_live_tests.py` restarts from it (16).

## Document guard, sketch intent, flat DXF and layout study (PRs 17 to 20)

- manual: a user reopening a file the server saved while the server still holds its record (17).
- manual: title clashes between a scratch "Part1" and a user's "Part1" (17).
- manual: `GetDocuments` and `GetOpenDocumentByName` when the listing fails partway (17).
- manual: `fully_define_sketch` on a 3 x 4 grid and on four centred corner holes (18).
- manual: `sgSYMMETRIC` about the horizontal centreline for two points in one column (18).
- manual: a Hole Wizard position sketch with a grid of points (18).
- manual: `check_flat_dxf` on a real flat-pattern export: bend layer names, `$INSUNITS`, flipped circles, form-tool layers (19).
- **run** (PR 35's run, indirectly): the plan's predicted penalty against what SolidWorks measured after the moves, both in `layout_plan_scores.json` (20).
- manual: the snapshot model's predicted boxes and lines one by one against what SolidWorks reports after `SetPosition2` (20).

## Renamed and merged tools, refactor phase 1 (PRs 21 to 33)

- **run**: `add_custom_hole` (was `add_hole`) cuts a through hole (21, 30).
- manual: `edit_drawing_note`, `fillet_edges_by_type` (dry run) and `set_assembly_exploded`, by new and old names (21).
- manual: whether your MCP client accepts unlisted old names; if not, set `SOLIDWORKS_MCP_LIST_ALIASES=1` (21).
- **run**: `list_features` in summary and full, and `describe_features` by its old name (22).
- manual: `list_features(document=...)` on another open document, and `verify_against_spec` on the plate benchmark (22).
- **run**: `dfm_check(process="fdm")` has the printability block, and `check_printability` still answers (23).
- manual: a curved underside (horizontal cylinder boss) shows in `printability.support_faces` (23).
- **run**: `analyze_part(each_hole=true)` finds the hole, and `recognize_holes` still answers (24).
- manual: `analyze_part(each_hole=true)` on an imported STEP part, and with a drawing active (24).
- manual: `create_assembly_drawing` with a custom template and with `overwrite=true` (25).
- manual: `insert_fasteners` with `max_holes` below the hole count, and `fix_drawing` with a short `budget_s` (25).
- **run**: `create_drawing` makes plain views and points to the detailed drawing (26).
- manual: `create_drawing(insert_dimensions=true)` shows the "imported no model dimensions" note (26).
- **run**: `select_geometry(kind="edge")` then `fillet_edges`, and `select_edge` by its old name (27).
- manual: `select_geometry(kind="face", component=...)` in an assembly (27).
- **run**: `linear_pattern_features` copies a hole (28).
- manual: `circular_pattern_features`, `linear_pattern_sketch` and `linear_pattern_components` (28).
- **run**: the COM and vector helper smoke run: a part with a hole, a fillet, a detailed drawing and a PDF (30, 31).
- **run** (with `SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON=1`): `execute_python` reaches COM through the moved sandbox (32).
- **run**: `get_sketch_status`, and `close_sketch` with a sketch open and with none open (33).

## Grouped annotation layout (PR 35)

- **run**: real CTC-05 and CTC-04 penalties before and after the plan, against 187.5 and 246.5 for the fix loop.
- **run**: planning alone moves nothing, and an applied plan that measures worse is undone.
- manual: the saved snapshots replayed offline with `python -m research.plan_report --snapshots test_output/live/layout_snapshots`.
- manual: grouping on Hole Wizard callouts, leaders that end near a hole's edge, and real baseline and ordinate stacks.
- manual: time per move, and the other-sheet suggestion on a sheet that is really full.
