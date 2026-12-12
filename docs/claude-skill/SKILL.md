---
name: solidworks-cad
description: Use when building, editing, measuring, assembling, exporting or drawing SolidWorks parts through the solidworks MCP tools.
---

# Working in SolidWorks through the MCP tools

The `solidworks` MCP server drives SolidWorks on the user's Windows PC. It works from Claude Desktop (or another MCP client) on that PC with SolidWorks open.

## Before starting
- If a call fails with a connection error, call `connect_solidworks` once. If tools are missing, restart Claude Desktop (Settings → Developer should show `solidworks` running).
- Work on copies of real parts until the user confirms. Never overwrite a user's original file without asking; save results with a new name or into a test folder.
- The server enforces the next rule: `close_document`, `save_document` and every internal cleanup only touch documents this server created or opened itself in this session (tracked per document instance, so a file the user reopens is theirs again). Files it only opened from disk can be closed or saved under a new name, never saved in place. Existing files are never replaced unless `overwrite=true`: .SLDPRT/.SLDASM/.SLDDRW and exports alike (PDF, STEP, DXF, images; `export_pack` writes nothing if any of its files exists), and nothing is written when the open documents cannot be listed. When a tool fails partway, the server closes the documents it created or opened during that call (unsaved changes discarded) and says so in the error; documents from earlier calls and the user's documents are left alone. There is no `force` override. `execute_python` is off unless the user starts the server with SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON=1. To work on a user's open document, `export_file` it to a new .SLDPRT name and open the copy.
- The user may have their own work open. Never close, save or modify documents you didn't open.
- Tool descriptions start with a group tag ([Sketch], [Feature], [Drawing], [Check] ...) to help find the right tool.
- When a call fails, the reply ends with `Suggested fix:` and often `Try next: <tool>(...)`. Follow that before trying anything else, and never probe the SolidWorks API with guessed arguments.
- Units: `set_units` sets the unit the tools assume for numbers (default mm). Drawings show whatever unit the drawing template uses.

## Seeing the model
- `capture_view` saves PNGs of a part, assembly or drawing: `views` = front/top/right/isometric/... or `standard` (4 views in one labeled grid); `focus` = an assembly component to zoom in on. It frames the visible model and restores the user's view afterwards.
- Look at the returned PNG to check work after building or changing geometry, and to answer questions about a design instead of guessing.

## Editing existing parts (dimensions & equations)
- `list_dimensions` gives names like D1@Boss-Extrude1 with values in mm / deg / count and shows which are equation-controlled.
- `set_dimension` changes one dimension and rebuilds; it reports old/new value, volume before/after and rebuild errors. Equation-controlled dimensions go through `set_equation`.
- `list_equations` / `set_equation`: globals (name='Thickness', expression='8mm') and dimension equations (name='D1@Boss-Extrude1', expression='"Thickness"'). Quote names inside expressions; write units (mm, deg) because plain numbers in equations mean the document's units.
- Nothing is saved automatically. Edit copies first, check with `capture_view`/`get_mass_properties`, save only when the user says so.

## Pointing at things (selection)
- When the user says "this face", "here", "the selected hole", call `get_selection` instead of asking for coordinates. In assemblies, geometry is in the component's PART coordinates; the click point is also given in assembly coordinates.
- If nothing is selected, ask the user to click it in SolidWorks (Ctrl+click for several) and say when.

## Cleaning up models
- `snapshot_model` before a multi-step edit, then `compare_to_snapshot` and look at the BEFORE/AFTER image; report the diff.
- Parametrize: `suggest_parameters` groups equal dimensions; decide with the user which are truly the same design intent, give meaningful names, then `create_parameters` (it verifies the geometry is unchanged).
- Rename: `list_features` with `detail="full"` (+ `capture_view`), then `rename_features` with names by purpose.
- Bulk: `bulk_edit_features`; `fillet_edges_by_type` (use `dry_run=true` first on unfamiliar parts).

## Checking assemblies (read-only)
- `check_interference`: overlaps of purchased/modeled parts with their mounting part are often modeling shortcuts; say which look like real problems.
- `measure_distance`, `check_clearance(min_clearance=mm)`.

## Building parts
- For a part with stated requirements (sizes, holes, tolerances, material), write them as a part spec (docs/SPEC_SCHEMA.md) and call `plan_part` first: it catches mistakes and gives a build order. After building, `verify_against_spec` lists each requirement as met, missed or unverified and what changed since the last check. Fix the misses and verify again; say which items stay unverified.
- Flow: `create_new_part` → `create_sketch` (Front/Top/Right or a custom plane) → draw → `extrude_sketch` / `cut_extrude` / `revolve_sketch` (needs `draw_centerline`).
- `extrude_sketch`/`cut_extrude` act on the NEWEST sketch. "Both directions" depth is the TOTAL thickness.
- `create_sketch_on_face` takes any point on the face; for faces facing +Z sketch coordinates match model X/Y.
- Sketches are made fully defined automatically when they become features. Draw geometry where it belongs (e.g. centre a plate on the origin) because dimensions follow the drawn geometry. `check_fully_defined` / `fully_define_sketch` for existing parts.

## Design for manufacturing (follow these when building, check with dfm_check)
- Ask (or infer) how a part will be made: 3-axis mill, lathe, waterjet/laser plate, or FDM print. Design for it from the start, then run `dfm_check(process=...)` and fix or explain every error/warning.
- Mill: inside vertical corners R >= 1.5 mm (bigger is cheaper); pocket depth <= 4x tool dia; standard drill sizes, hole depth <= 6x dia; walls >= 0.8 mm metal / 1.5 mm plastic; few setups.
- Lathe: axisymmetric, bores <= 4x dia deep, grooves >= 1.5 mm, inside corners >= R0.4, L/D <= 6 or plan a tailstock.
- Plate: constant thickness, everything straight through, holes/slots/webs >= plate thickness.
- FDM: biggest flat face on the bed, overhangs <= 45 deg, walls >= 0.8 mm, pins >= 2 mm, bridges <= 10 mm, vertical holes +0.2 mm, chamfer (not fillet) bottom edges.

## Tube frames (weldments)
- `create_tube_frame(segments=[[[x1,y1,z1],[x2,y2,z2]],...], profile, size, unit='in')`; closed planar loops are mitred automatically. Give the exact SOLIDWORKS material name.
- Report the cut list (`get_cut_list`) and capture a picture to check the joints.

## Features, measuring, export
- `hole_wizard` is the default for any standard hole (tapped, clearance, counterbore, countersink, drill sizes); locations are exact [x, y, z] model coordinates in mm on one flat face. `add_custom_hole` only for non-standard diameters.
- Verify geometry numerically with `get_mass_properties` against a hand calculation, and visually with `capture_view`, before reporting success.
- `export_file`: STEP, STL, IGS, X_T, 3MF; PDF/DXF for drawings.
- After exporting a sheet-metal flat pattern to DXF, run `check_flat_dxf` on the file with the expected blank size, hole positions and bend count: it catches an open outline, bend lines on the cut layer, a mirrored blank and inch/mm scale mix-ups before the file goes to a shop.

## Assemblies
- `insert_component` places the part's bounding-box centre at x,y,z; `add_mate` picks faces by points in each part's own coordinates.
- `insert_fasteners(component=...)` fills Hole Wizard holes with sized socket head cap screws (+ washers/nuts), all mated.
- `create_assembly_drawing` (assembly must be saved): BOM, balloons, title block, PDF. Look at the PDF.
- Layout: `linear_pattern_components` / `circular_pattern_components` (x, y, z or an axis name), `mirror_components` (copies of the same file, so exact only for symmetric parts), `explode_assembly` + `set_assembly_exploded`; `create_assembly_drawing(exploded=True)` or `set_view_exploded` draws it exploded.

## Part drawings
1. Save the part, then `create_detailed_drawing` (notes separated by |, title-block fields). It recognises holes vs fillets/slots/pockets/chamfers/bolt circles and turned parts, picks the main and side views, scale and layout, and adds dimensions in `dimension_style` (default plan: the dimension planner with the house style picks datums and one size and location per feature, inch X.XX / X.XXX, dimensions on the side nearest each feature, shortest row nearest the part, hole callouts above on short leaders; baseline, chain and ordinate are the older fixed styles; turned parts use the profile layout) (long shafts are turned horizontal; D-flats are located from the centre in the end view), Hole Wizard callouts, grouped radius/slot callouts, pocket depths, chamfers, diameters and lengths on turned parts.
2. The result's `check` holds the rule-check score (it already ran `fix_drawing`: centre marks added, overlapping or misplaced text moved). Anything left is in `check.issues` and `warnings`.
3. Then look: `check_drawing(render=True)` saves a sheet image. Answer each question yes or no from the image, don't give a 1-10 rating:
   - Is every hole, slot, pocket and step both sized and located?
   - Are the overall length, width and height shown?
   - Is each size shown once, in the view where the feature shows its true shape?
   - Is any text hard to read, crowded, or sitting on a line?
   - Do dimension lines cross each other or run across the part?
   - Are dimensions outside the part, near their feature, shorter ones closer in?
   - Does every circle seen end-on have a centre mark?
   - Is any view crowded, cut off, or overlapping the title block?
   For every "no", fix that item (`move_drawing_item`, `add_drawing_dimension`, `delete_drawing_item` ...), run `check_drawing` again, and stop after 3 rounds; keep the best version. Then export a PDF with `export_file`.
4. `check_drawing` lists empty title-block fields under `reminders`: ask the user for them or fill what you know with `set_title_block`.
5. Refine with `list_drawing_items`, `edit_drawing_dimension` (tolerances, precision, text), `add_drawing_dimension`, `add_drawing_note`, `move_drawing_item`, `delete_drawing_item`, `add_section_view`, `set_title_block`, `add_revision`. Housekeeping: `crop_view`, `create_layer` + `set_layer` (e.g. all dimensions on one coloured layer).
- Design-intent tolerances (fits, bores) must come from the user; never invent them.
- Title-block fields like material/description are stored in the PART's custom properties; filling them modifies the part.

## Reporting
- Report what was built/changed with the key numbers and where files were saved.
- If SolidWorks shows a dialog or crashes, tell the user; don't retry blindly. Never probe API calls with dummy arguments.
