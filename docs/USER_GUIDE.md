# From a part specification to a checked SolidWorks drawing

This walkthrough uses a local MCP client on Windows with SolidWorks 2026.

## Connect the server

From your development checkout, preview the installer with `powershell -File scripts\install.ps1 -DryRun`. Review the interpreter, server entry point and client configuration path, then run the installer without `-DryRun` to install dependencies and register the server. The manual configuration uses your Python executable as the command and the absolute path to `solidworks_mcp_server.py` as its argument. Restart the client after configuration. In an available CAD session, open SolidWorks and ask the client to call `connect_solidworks`, then `list_open_documents` to identify the working document.

## Describe a part the server can verify

Example request: “On a new scratch part, make a 100 × 60 × 8 mm plate with two Ø6 through holes. Both centers are 20 mm from the front edge, and their X positions are 15 and 75 mm from the left edge. Use 6061-T6 and show me the specification before building.”

Use `plan_part` to validate the spec. Confirm the origin, positive axes, units, material and configuration. State the functional locating faces if they affect how the drawing should be dimensioned. A hole size, count and location are three independently checkable requirements.

## Build and inspect

Start with `create_new_part` or open a separately named copy. An existing open user part can be exported to a new native copy with `export_file`. Set modeling units explicitly. Create a sketch, dimension its outline, extrude the plate, and add the holes. Inspect the feature results for rebuild warnings. Use `check_fully_defined` for sketch status and `verify_against_spec` for envelope, material and features. Read each missed or unverified item. Save the verified scratch part under a new path before requesting a drawing.

## Detail and review every sheet

Give `create_detailed_drawing` the saved model path. Specify the drawing template, title properties and revision as appropriate. The template determines displayed units. On a split drawing, compare the returned sheet summary with `list_sheets`. Activate each sheet with `activate_sheet`, inspect `list_drawing_items`, and review the render at print size. Check the feature each callout points to, hole-table tags, thread class and depth, scale, border and continuation-sheet identification.

Use `fix_drawing` for layout and center marks. On a crowded sheet, call `plan_annotation_layout` first to see a grouped placement plan, then `plan_annotation_layout(apply=true)` to move only what it plans (see [LAYOUT_PLAN.md](LAYOUT_PLAN.md)). Then call `check_drawing(final=True)` with each sheet active. Interpret local missing-feature warnings against the entire drawing, since a location or size can be specified on a different sheet. Review the PDF after exporting to a new path. For the example plate, verify that both holes are identified, their diameter is 6 mm through, and both coordinates resolve to the intended edges.

## Work offline

From the repo root in a project Python environment:

```powershell
python -m benchmark validate
python -m benchmark list --tier 2
python -m pytest tests/offline -q
python -m benchmark report RUNS.json -o report.md
```

The report command consumes an existing run file. Inspect its coverage as well as its score. To investigate a bad attachment, use the repo's replay guide and pair the faulty observation with an independently labeled control.

## Further reading

[Installation and tools](../README.md) · [Spec schema](SPEC_SCHEMA.md) · [Dimension planner](DIMENSION_PLANNER.md) · [Drawing checks](DRAWING_RULES.md) · [Offline replay](REPLAY.md) · [Live checks to do](LIVE_CHECKS.md)
