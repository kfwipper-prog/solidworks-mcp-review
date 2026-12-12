"""
Tool catalog: groups and clearer descriptions for the MCP tool list.

server.list_tools() builds the raw Tool list; apply_catalog() then

* puts a group tag in front of every description, e.g. "[Sketch] Draw a line ...", so a client
  (or Claude) can scan the 170+ tools by area;
* swaps in a rewritten description where the original was too short to use well (what the
  tool does, the key arguments, units, and what it returns);
* fills in argument descriptions that are missing, for common argument names only (unit,
  document, view, coordinates ...). An argument that already has a description keeps it.

Keeping this in its own module means server.py's schemas stay where they are; only the text the
client sees changes. Tools listed in KEEP_TEXT get the group tag and nothing else.
"""

from __future__ import annotations

import copy
from typing import Dict, Iterable, List

# ----------------------------------------------------------------------------
# Groups
# ----------------------------------------------------------------------------

GROUPS: Dict[str, List[str]] = {
    "Setup": [
        "connect_solidworks", "get_solidworks_info", "set_units", "self_test", "execute_python",
    ],
    "Document": [
        "create_new_part", "create_new_assembly", "open_document", "save_document",
        "close_document", "get_document_info", "list_open_documents", "import_step",
        "set_custom_properties", "get_custom_properties", "list_configurations",
        "add_configuration", "activate_configuration", "delete_configuration", "pack_and_go",
    ],
    "Sketch": [
        "create_sketch", "create_sketch_on_face", "close_sketch", "get_sketch_status",
        "draw_line", "draw_circle", "draw_rectangle", "draw_arc", "draw_polygon",
        "draw_centerline", "draw_spline", "draw_slot", "draw_ellipse", "sketch_point",
        "sketch_fillet", "offset_sketch", "add_sketch_text", "mirror_sketch",
        "sketch_linear_pattern", "toggle_construction", "trim_sketch", "convert_face_edges",
        "add_sketch_dimension", "add_sketch_relation", "fully_define_sketch",
    ],
    "Feature": [
        "extrude_sketch", "cut_extrude", "revolve_sketch", "sweep", "loft", "cut_sweep",
        "cut_loft", "fillet_edges", "chamfer_edges", "fillet_edges_by_type",
        "full_round_fillet", "shell", "add_rib", "add_draft", "cut_offset_pocket", "add_custom_hole",
        "hole_wizard", "linear_pattern", "circular_pattern", "mirror_features",
        "create_ref_plane", "create_axis", "create_ref_point", "create_coordinate_system",
        "create_helix", "delete_feature", "delete_face", "suppress_feature", "reorder_feature",
        "create_feature_folder", "set_rollback", "set_material", "set_appearance",
        "list_bodies", "combine_bodies", "split_body", "delete_body", "move_copy_body",
    ],
    "Sheet Metal": ["create_base_flange", "add_edge_flange", "set_flat_pattern"],
    "Weldment": ["create_tube_frame", "get_cut_list"],
    "Selection": [
        "select_edge", "select_face", "select_by_id", "find_face", "list_faces", "list_edges",
        "get_selection", "clear_selection",
    ],
    "Model Info": [
        "get_mass_properties", "list_features", "recognize_holes",
        "analyze_part", "capture_view", "snapshot_model", "compare_to_snapshot",
    ],
    "Parameters": [
        "list_dimensions", "set_dimension", "list_equations", "set_equation",
        "suggest_parameters", "create_parameters", "rename_features", "bulk_edit_features",
    ],
    "Assembly": [
        "insert_component", "list_components", "add_mate", "list_mates", "move_component",
        "suppress_component", "replace_component", "insert_fasteners", "pattern_components",
        "circular_pattern_components", "mirror_components", "explode_assembly",
        "set_assembly_exploded",
    ],
    "Drawing": [
        "create_drawing", "create_detailed_drawing", "create_assembly_drawing",
        "list_drawing_items", "add_drawing_dimension", "edit_drawing_dimension",
        "add_ordinate_dimensions", "add_drawing_note", "edit_drawing_note", "move_drawing_item",
        "delete_drawing_item", "add_centerline_circle", "add_center_marks", "add_section_view",
        "add_detail_view", "add_auxiliary_view", "add_broken_out_section",
        "add_projected_view", "crop_view", "delete_view", "set_view_scale",
        "set_view_display_mode", "set_view_exploded", "add_hole_table", "add_revision_table",
        "add_revision", "set_title_block", "list_tables", "set_table_cell", "list_sheets",
        "activate_sheet", "rename_sheet", "list_layers", "create_layer", "set_layer",
        "add_gtol", "add_datum_tag", "add_surface_finish", "add_weld_symbol",
    ],
    "Check": [
        "check_drawing", "fix_drawing", "dfm_check", "check_printability", "compare_to_mesh",
        "check_fully_defined", "check_interference", "check_clearance", "measure_distance",
        "plan_part", "verify_against_spec", "check_flat_dxf",
    ],
    "Export": ["export_file", "export_pack"],
}

TOOL_GROUP: Dict[str, str] = {name: group for group, names in GROUPS.items() for name in names}

# Tools whose text is owned elsewhere (the drawing rule checker schemas are edited on the
# live-testing branch). They get the group tag only.
KEEP_TEXT = {"check_drawing", "fix_drawing", "plan_part", "verify_against_spec"}

# ----------------------------------------------------------------------------
# Rewritten descriptions (only where the original was too thin)
# ----------------------------------------------------------------------------

U = "Lengths in `unit` (default: the server unit, mm unless set_units changed it)."

DESCRIPTIONS: Dict[str, str] = {
    # Setup
    "connect_solidworks": (
        "Attach to the running SolidWorks, or launch it and wait for it to start. Most tools "
        "connect on their own, so call this only to check the link or after SolidWorks was "
        "restarted. Returns the SolidWorks version and whether it was launched."),
    "get_solidworks_info": (
        "Find the local SolidWorks install without connecting: whether it was found, the "
        "SLDWORKS.exe path, install folder and default templates. Read-only. Use when connect_solidworks fails."),
    "set_units": (
        "Set the default length unit for every later call that takes `unit`: mm, inch (or in), "
        "m, cm or ft. Angles stay in degrees. Returns the unit now in use."),
    "execute_python": (
        "Last resort: run Python inside the server with `sw` (the SolidWorks app), `doc` (the "
        "active document), math, os and json available. print() output and a variable named "
        "`result` are returned. Off unless the server was started with "
        "SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON=1, because raw COM access is outside the document "
        "guard. When on, `sw` and `doc` refuse close/save calls on documents this server does "
        "not own. Prefer a dedicated tool when one exists."),
    # Document
    "create_new_part": (
        "Create a new, unsaved part from the default part template and make it active. "
        "Returns the new document's title. Save it with save_document(filepath=...)."),
    "create_new_assembly": (
        "Create a new, unsaved assembly from the default assembly template and make it active. "
        "Add parts with insert_component. Returns the new document's title."),
    "open_document": (
        "Open a .SLDPRT, .SLDASM or .SLDDRW file by full path and make it active (STEP/IGES: "
        "use import_step). Returns its title and type."),
    "save_document": (
        "Save the active document, only if this server created or opened it; the user's own "
        "open documents are always refused (use export_file for a copy). With filepath: Save As "
        "to that full path (folders are created); the document then points at the new file. "
        "Without filepath: save in place, only for files this server wrote. An existing "
        ".SLDPRT/.SLDASM/.SLDDRW is never replaced unless overwrite=true, and never while it is "
        "open. Returns the saved path."),
    "close_document": (
        "Close the ACTIVE document, optionally saving it first (save=false by default discards "
        "unsaved changes). Only documents this server created or opened in this session can be "
        "closed; the user's own documents are always refused. Returns what was closed."),
    "get_document_info": (
        "Title, saved path (or 'Not saved') and type (Part/Assembly/Drawing) of the active "
        "document. Read-only."),
    "list_open_documents": (
        "Every document open in SolidWorks with its title and type. Read-only."),
    "list_configurations": (
        "Configurations of the active part or assembly and which one is active. Read-only."),
    "add_configuration": (
        "Add a configuration copied from the active one, optionally make it active. Change "
        "it with set_dimension / suppress_feature. Does not save."),
    "activate_configuration": (
        "Make a configuration of the active document active (names from list_configurations). "
        "Returns volume and bounding box in that configuration."),
    "delete_configuration": (
        "Delete a configuration of the active document by name. The active configuration "
        "cannot be deleted; activate another first. Does not save."),
    "get_custom_properties": (
        "Custom properties of the active document: each name with its typed value and "
        "resolved value. configuration='' (default) reads the file-wide ones. Read-only."),
    # Sketch
    "create_sketch": (
        "Start a new sketch on a plane and leave it open for the draw_* tools. plane: Front, "
        "Top, Right (the default planes) or a plane name such as Plane1 from create_ref_plane. "
        "Sketch X/Y follow the plane. To sketch on a body face use create_sketch_on_face."),
    "create_sketch_on_face": (
        "Start a new sketch on the planar body face nearest a MODEL point (x, y, z). Get a "
        "point on the face from list_faces or find_face. Use this for cuts or bosses on an "
        "existing face. " + U),
    "close_sketch": (
        "Exit the sketch being edited (the feature tools do this themselves). Returns whether "
        "a sketch was open."),
    "get_sketch_status": (
        "Diagnose sketch trouble: whether a sketch is open, its name, all sketch names, and "
        "feature and extrusion counts. Read-only."),
    "draw_line": (
        "Line from (x1, y1) to (x2, y2) in the open sketch, in sketch coordinates. " + U +
        " Returns the line length."),
    "draw_circle": (
        "Circle with centre (x, y) and radius in the open sketch (radius, not diameter). " + U),
    "draw_rectangle": (
        "Axis-aligned rectangle between two opposite corners (x1, y1) and (x2, y2) in the open "
        "sketch. For a rectangle centred on the origin use -w/2, -h/2 to w/2, h/2. " + U +
        " Returns width x height."),
    "draw_arc": (
        "Arc with centre (cx, cy) and radius, from start_angle to end_angle in degrees "
        "(counter-clockwise from +X) in the open sketch. " + U),
    "draw_polygon": (
        "Regular polygon with 3-100 sides, centre (cx, cy), radius = centre to corner, in the "
        "open sketch. " + U),
    "draw_centerline": (
        "Construction centerline from (x1, y1) to (x2, y2) in the open sketch: the axis for "
        "revolve_sketch, or a mirror line. " + U),
    "sketch_point": "Sketch point at (x, y) in the open sketch. " + U,
    "sketch_fillet": (
        "Round the corner of the open sketch at (x, y) with a radius. " + U),
    "draw_slot": (
        "Straight slot in the open sketch: arc centres (x1, y1) and (x2, y2), total slot width. "
        + U),
    "trim_sketch": (
        "Trim the piece of the sketch segment at (x, y) back to its nearest crossings. " + U),
    "toggle_construction": (
        "Turn the sketch segment at (x, y) into construction geometry (construction=true) or "
        "back to normal. " + U),
    # Feature
    "extrude_sketch": (
        "Boss-extrude the open (or most recent) sketch by depth; both_directions=true makes a "
        "mid-plane extrude of total depth. end_condition up_to_surface / offset_from_surface / "
        "up_to_vertex (with up_to = a point [x, y, z] on that face or vertex, or a plane name) "
        "ties the end to other geometry so it follows when that moves; prefer it to a fixed depth "
        "when the design means 'up to that face'. The sketch is fully defined first (located from "
        "the face edges, centred / symmetric where it is); the result warns when it is not. "
        + U + " Returns the feature name, end condition and sketch_definition."),
    "cut_extrude": (
        "Cut-extrude the open (or most recent) sketch to remove material: depth, through_all=true "
        "(optionally both directions), or end_condition up_to_next / up_to_surface / "
        "offset_from_surface / up_to_vertex with up_to (point on the face or vertex, or a plane "
        "name). The sketch must hold closed outlines that overlap the body; it is fully defined "
        "first and the result warns when it is not. " + U),
    "fillet_edges": (
        "Constant-radius fillet on the edges selected now (select them first with "
        "select_edge, select_by_id or find_face). " + U + " Returns the radius used."),
    "chamfer_edges": (
        "Distance-angle chamfer (angle in degrees, default 45) on the edges selected now "
        "(select_edge first). " + U),
    "shell": (
        "Hollow the part to a wall thickness, removing the face(s) selected now as openings "
        "(select them first with select_face or find_face; at least one is required). "
        "outward=true adds the wall outside. " + U),
    "mirror_features": (
        "Mirror one or more features (names from list_features, comma separated) across a "
        "plane: Front, Top, Right or a plane name. Returns the new mirror feature's name. "
        "Does not save."),
    "delete_feature": (
        "Delete a feature, sketch, plane, axis, mate or component by its tree name "
        "(list_features / list_components). Children that depend on it may be deleted or "
        "fail. Does not save."),
    "suppress_feature": (
        "Suppress (or unsuppress with suppress=false) a feature or mate by name, in the active "
        "configuration, a named one, or 'all'. Does not save."),
    "list_bodies": (
        "Solid bodies of the active part: name, index, size and volume. Read-only."),
    "split_body": (
        "Split the part's solid body along a plane (Front, Top, Right or a plane name); the "
        "pieces stay as separate bodies in the part (see list_bodies)."),
    "set_material": (
        "Assign a library material to the active part, e.g. '6061 Alloy', 'AISI 304', 'ABS', "
        "'Plain Carbon Steel' (exact library name). Mass properties follow. Parts only."),
    # Selection
    "clear_selection": "Clear everything selected in the active document.",
    # Model info
    "list_features": (
        "Feature tree of the active document in order. detail='summary' (default): every "
        "feature's name, type and whether it is suppressed. detail='full': each model feature's "
        "kind (base/boss/cut extrude, fillet, hole...), its sketch contents (lines, arcs, circle "
        "diameters), dimensions and where its faces are; use it with capture_view before "
        "rename_features. Read-only."),
    # Assembly
    "list_components": (
        "Components of the active assembly: name (e.g. bracket-1), file, position and whether "
        "it is fixed. " + U),
    "list_mates": (
        "Mates of the active assembly: name, type, distance/angle value, suppressed and any "
        "error. Read-only."),
    "set_assembly_exploded": (
        "Explode (exploded=true) or collapse the active assembly's exploded view (the first one "
        "unless view is given). Make one with explode_assembly."),
    # Drawing
    "list_sheets": "Sheets of the active drawing and which one is active. Read-only.",
    "list_tables": (
        "Tables on the active drawing sheet (BOM, hole, revision, general) with every cell. "
        "Table indexes are what set_table_cell takes. Read-only."),
    "list_layers": (
        "Layers of the active drawing (name, colour, visible) and the current layer. "
        "Read-only."),
    "delete_view": "Delete a drawing view by name (list_drawing_items).",
    "set_view_display_mode": (
        "Display style of a drawing view. mode: hidden_removed, hidden_greyed, wireframe, "
        "shaded or shaded_edges. Returns the mode read back."),
    "edit_drawing_note": (
        "Replace the text of an existing drawing note (name from list_drawing_items)."),
    "rename_sheet": "Rename a drawing sheet (the active one unless sheet is given).",
    "activate_sheet": (
        "Make another sheet of the active drawing active. Returns all sheet names."),
    # Export
    "export_file": (
        "Export a COPY of the active document; the document itself is not changed. Format "
        "from the extension: .STEP/.STP, .IGS, .STL, .3MF, .X_T for parts and assemblies; "
        ".PDF, .DXF, .DWG for drawings. filepath is the full output path. Returns the path."),
}

# ----------------------------------------------------------------------------
# Missing argument descriptions, by argument name
# ----------------------------------------------------------------------------

PROP_DESCRIPTIONS: Dict[str, str] = {
    "unit": "Length unit: mm, inch (in), m, cm or ft. Default: the server unit (set_units).",
    "document": "Document title or full path. Default: the active document.",
    "view": "Drawing view name from list_drawing_items. Default: the first view.",
    "x": "X coordinate, in `unit`.",
    "y": "Y coordinate, in `unit`.",
    "z": "Z coordinate, in `unit`.",
    "x1": "First point X, in `unit`.",
    "y1": "First point Y, in `unit`.",
    "z1": "First point Z, in `unit`.",
    "x2": "Second point X, in `unit`.",
    "y2": "Second point Y, in `unit`.",
    "z2": "Second point Z, in `unit`.",
    "append": "true adds to the current selection instead of replacing it.",
    "name": "Name of the item to act on (see the matching list_* tool).",
    "radius": "Radius, in `unit`.",
    "diameter": "Diameter, in `unit`.",
    "thickness": "Thickness, in `unit`.",
    "depth": "Depth, in `unit`.",
    "distance": "Distance, in `unit`.",
    "angle": "Angle in degrees.",
    "count": "Number of instances, including the original.",
    "flip": "true reverses the direction.",
    "reverse": "true reverses the direction.",
    "label": "Label text.",
    "template": "Optional template file path. Default: the configured template.",
    "filepath": "Full file path including extension.",
    "folder": "Output folder (created if missing).",
    "configuration": "Configuration name. '' or omitted: the file-wide / active one.",
}

# Per-tool argument help for arguments that had none. Checked against the automation methods'
# signatures and option tables; values in [] are the accepted choices.
L = "in `unit`"
M = "MODEL coordinate " + L
TOOL_PROPS: Dict[str, Dict[str, str]] = {
    "create_ref_plane": {"offset": "Offset distance " + L + "; negative goes the other way."},
    "revolve_sketch": {"cut": "true removes material (revolved cut) instead of adding it."},
    "shell": {"outward": "true puts the wall outside the current faces."},
    "linear_pattern": {
        "edge_x": "Direction 1 edge: X of a point on it, " + L + ".",
        "edge_y": "Direction 1 edge: Y of a point on it, " + L + ".",
        "edge_z": "Direction 1 edge: Z of a point on it, " + L + ".",
        "count2": "Instances in direction 2 incl. the original (1 = no second direction).",
        "spacing2": "Spacing in direction 2, " + L + ".",
        "edge2_x": "Direction 2 edge: X of a point on it, " + L + ".",
        "edge2_y": "Direction 2 edge: Y of a point on it, " + L + ".",
        "edge2_z": "Direction 2 edge: Z of a point on it, " + L + ".",
        "reverse2": "true reverses direction 2."},
    "add_custom_hole": {
        "face_x": "X of a point on the face, outside the hole, " + L + ".",
        "face_y": "Y of a point on the face, outside the hole, " + L + ".",
        "face_z": "Z of a point on the face, outside the hole, " + L + ".",
        "center_x": "Hole centre X in the face's sketch coordinates, " + L + ".",
        "center_y": "Hole centre Y in the face's sketch coordinates, " + L + ".",
        "through_all": "true cuts through the whole part (depth is ignored).",
        "cbore_depth": "Counterbore depth " + L + " (with cbore_diameter > diameter)."},
    "add_mate": {"value": "Distance " + L + " (distance mates) or degrees (angle mates)."},
    "create_drawing": {"insert_dimensions": "true imports the model's dimensions into the views."},
    "add_drawing_dimension": {
        "precision": "Decimal places shown.",
        "tol_plus": "Upper tolerance " + L + " (with tol_minus: bilateral).",
        "tol_minus": "Lower tolerance " + L + ", as a positive number."},
    "edit_drawing_dimension": {
        "precision": "Decimal places shown.",
        "tol_plus": "Upper tolerance " + L + ".",
        "tol_minus": "Lower tolerance " + L + ", as a positive number.",
        "text_x": "New text position, sheet mm.",
        "text_y": "New text position, sheet mm."},
    "add_drawing_note": {
        "leader_x": "Leader target: " + M + " near a visible edge (optional).",
        "leader_y": "Leader target: " + M + ".",
        "leader_z": "Leader target: " + M + "."},
    "check_interference": {"max_results": "Most pairs to return."},
    "check_clearance": {"include_hidden": "true also checks hidden components."},
    "hole_wizard": {
        "end": "[through, blind]. blind needs depth.",
        "cosmetic_thread": "Tapped holes: add a cosmetic thread (shows on drawings)."},
    "get_selection": {"max_items": "Most selected items to report."},
    "create_parameters": {
        "parameters": ('[{"name": "Wall_Thickness", "dimensions": ["D1@Boss-Extrude1", ...], '
                       '"value": "3mm" (optional; default the first dimension\'s value)}]'),
        "allow_change": "true keeps the result even if the geometry changes."},
    "rename_features": {"renames": '{"old name": "new name", ...}'},
    "bulk_edit_features": {"dimension": "Which dimension of each feature, e.g. D1 (default) or D2."},
    "fillet_edges_by_type": {
        "which": "[concave, convex, all]. concave = inside corners.",
        "dry_run": "true only lists the edges that would be filleted."},
    "snapshot_model": {"capture": "true also saves an isometric image."},
    "compare_to_snapshot": {"capture": "true also makes a BEFORE/AFTER image."},
    "create_tube_frame": {
        "corner": "Corner treatment where members meet: [miter, butt1, butt2].",
        "new_part": "true builds in a new part; false adds to the active part.",
        "save_path": "Optional full .SLDPRT path to save to."},
    "dfm_check": {"highlight": "true selects problem faces in SolidWorks."},
    "create_assembly_drawing": {
        "exploded": "true shows the exploded view (needs one: explode_assembly).",
        "bom_type": "[parts, top, indented].",
        "material_column": "true adds a MATERIAL column to the BOM.",
        "balloons": "true adds numbered balloons matching the BOM.",
        "scale": "View scale, e.g. 0.5. Default: largest that fits.",
        "save_path": "Full .SLDDRW path. Default: next to the assembly.",
        "pdf": "true also exports a PDF to check.",
        "drawn_by": "Title block DRAWN BY.", "drawn_date": "Title block DRAWN DATE.",
        "description": "Title block DESCRIPTION.", "project": "Title block PROJECT.",
        "revision": "Title block REV."},
    "insert_fasteners": {
        "washer": "true adds a washer under each screw head.",
        "source": "[generated, toolbox]. Toolbox falls back to generated when its add-in is off.",
        "mcmaster_pn": "McMaster-Carr part number to use or tag the screws with."},
    "sweep": {"path_sketch": "Path sketch name. Default: the last sketch.",
              "profile_sketch": "Closed profile sketch name. Default: the sketch before the path."},
    "cut_sweep": {"path_sketch": "Path sketch name. Default: the last sketch.",
                  "profile_sketch": "Closed profile sketch name. Default: the sketch before the path."},
    "cut_loft": {"sketches": "Sketch names in loft order (or give count)."},
    "add_configuration": {"activate": "true makes the new configuration active."},
    "suppress_feature": {"suppress": "true suppresses, false unsuppresses."},
    "create_base_flange": {"k_factor": "Bend allowance K-factor (0-1).",
                           "sketch": "Sketch name. Default: the last sketch."},
    "add_edge_flange": {"length": "Flange length from the edge, " + L + ".",
                        "bend_radius": "Inside bend radius " + L + ". Default: the sheet's."},
    "set_flat_pattern": {"flat": "true flattens, false folds back."},
    "add_gtol": {
        "characteristic": "[position, flatness, perpendicularity, parallelism, profile_surface, concentricity].",
        "tolerance": "Tolerance zone size " + L + ".",
        "datums": 'Up to 3 datum letters, primary first, e.g. ["A", "B"]. None for flatness.',
        "diameter_zone": "true adds the diameter symbol (cylindrical zone).",
        "material_condition": "[none, mmc, lmc].",
        "dimension": "Dimension to attach under, e.g. RD1@Drawing View1.",
        "leader_x": "Leader target: " + M + ".", "leader_y": "Leader target: " + M + ".",
        "leader_z": "Leader target: " + M + "."},
    "add_datum_tag": {"leader_x": "Datum feature: " + M + " on a visible edge.",
                      "leader_y": "Datum feature: " + M + ".",
                      "leader_z": "Datum feature: " + M + "."},
    "add_surface_finish": {
        "leader_x": "Leader target: " + M + ".", "leader_y": "Leader target: " + M + ".",
        "leader_z": "Leader target: " + M + ".",
        "roughness": "Roughness text, e.g. '1.6' (Ra um) or '63' (uin).",
        "symbol": "[basic, machining_required, machining_prohibited].",
        "lay": "[none, circular, cross, multi_directional, parallel, perpendicular, radial, particulate].",
        "method": "Production method text, e.g. GRIND."},
    "add_rib": {"sketch": "Sketch name. Default: the last sketch.",
                "both_sides": "true centres the thickness on the sketch line.",
                "flip_material": "true if the rib grows away from the part."},
    "add_draft": {"faces": "[[x, y, z], ...] MODEL points on each face to draft.",
                  "outward": "true flips the draft direction."},
    "draw_slot": {"width": "Total slot width " + L + "."},
    "offset_sketch": {"chain": "true offsets the whole connected chain."},
    "add_sketch_text": {"text": "Text to write.", "height": "Character height " + L + ".",
                        "font": "Font name. Default: the document font."},
    "combine_bodies": {"operation": "[add, subtract, common].",
                       "main_body": "Body kept (subtract: the one cut from). Name from list_bodies."},
    "split_body": {"plane": "Front, Top, Right or a plane name."},
    "suppress_component": {"suppress": "true suppresses, false resolves."},
    "replace_component": {"path": "Full path of the replacement .SLDPRT/.SLDASM.",
                          "reattach_mates": "true re-attaches mates to the new file."},
    "add_detail_view": {"sheet_x": "Where to place the view, sheet mm.",
                        "sheet_y": "Where to place the view, sheet mm.",
                        "scale": "Detail scale, 2 = 2:1."},
    "add_auxiliary_view": {"sheet_x": "Where to place the view, sheet mm.",
                           "sheet_y": "Where to place the view, sheet mm."},
    "set_custom_properties": {"properties": '{"Name": "value", ...} text values.'},
    "add_hole_table": {"datum_x": "Datum corner/edge: " + M + ".",
                       "datum_y": "Datum corner/edge: " + M + ".",
                       "datum_z": "Datum corner/edge: " + M + ".",
                       "tags": "[letters, numbers] hole tags."},
    "add_revision_table": {"symbol": "Revision symbol shape: [circle, square, triangle, hexagon]."},
    "add_weld_symbol": {
        "symbol": "[fillet, plug, spot, seam, backing, butt, square_groove, v_groove, bevel_groove, u_groove, j_groove].",
        "size": "Weld size text, e.g. 6 or 1/4.", "length": "Weld length text.",
        "other_side": "Weld type on the other side (same choices as symbol).",
        "all_around": "true adds the weld-all-around circle.",
        "field_weld": "true adds the field-weld flag."},
    "export_pack": {"formats": '["pdf", "dxf", "step"] (default all three).'},
    "list_faces": {"kind": "[plane, hole, cylinder, cone, sphere, other]. Default: all.",
                   "limit": "Most faces to return."},
    "find_face": {"which": "top, bottom, front, back, left, right, +x..-z, largest, smallest, largest_hole, smallest_hole or hole:<diameter mm>.",
                  "select": "true selects the face."},
    "list_edges": {"kind": "[line, circle, other]. Default: all.", "limit": "Most edges to return."},
    "select_by_id": {"id": "Id from list_faces, list_edges or find_face.",
                     "mark": "Selection mark for features that need marked selections (0 = none)."},
    "check_printability": {"up": "Build direction: [+x, -x, +y, -y, +z, -z].",
                           "overhang_deg": "Overhang limit in degrees from vertical.",
                           "bed_mm": "Build volume [x, y, z] in mm (optional)."},
    "compare_to_mesh": {"stl_path": "Full path of the .STL file.",
                        "stl_unit": "Unit the STL was written in: mm, inch or m.",
                        "samples": "Mesh points sampled for the deviation.",
                        "align": "true lines up bounding boxes first."},
    "set_view_scale": {"scale": "View scale, 2 = 2:1, 0.5 = 1:2."},
    "add_ordinate_dimensions": {"points": "[[x, y, z], ...] " + M + "s on visible edges; the first is zero.",
                                "direction": "[horizontal, vertical]."},
    "set_table_cell": {"table": "Table index from list_tables.", "row": "Row (0 = header).",
                       "column": "Column index from 0.", "text": "New cell text."},
    "reorder_feature": {"target": "Feature to move next to.", "position": "[before, after]."},
    "move_component": {"rx": "Rotation about X, degrees.", "ry": "Rotation about Y, degrees.",
                       "rz": "Rotation about Z, degrees."},
    "draw_ellipse": {"cx": "Centre X " + L + ".", "cy": "Centre Y " + L + ".",
                     "major": "Major half-axis " + L + ".", "minor": "Minor half-axis " + L + "."},
    "cut_offset_pocket": {"inset": "Wall left around the pocket " + L + ".",
                          "through": "true cuts through the part (depth ignored)."},
    "set_appearance": {"color": "[r, g, b], 0-255.", "component": "Assembly component name (list_components).",
                       "transparency": "0 (opaque) to 1 (clear)."},
    "create_ref_point": {"at": "[face_center, edge_midpoint, arc_center]."},
    "create_coordinate_system": {"point": "Name of a reference or sketch point (instead of x, y, z)."},
    "create_helix": {"pitch": "Pitch " + L + ".", "revolutions": "Number of turns.",
                     "sketch": "Sketch holding one circle. Default: the last sketch.",
                     "clockwise": "true for a clockwise (left-hand) helix.",
                     "start_angle": "Start angle, degrees."},
    "mirror_sketch": {"line": "[x, y] point on the mirror line or centreline."},
    "sketch_linear_pattern": {"count_x": "Instances along X incl. the original.",
                              "spacing_x": "Spacing along X " + L + ".",
                              "count_y": "Instances along Y incl. the original (1 = none).",
                              "spacing_y": "Spacing along Y " + L + "."},
    "toggle_construction": {"construction": "true makes it construction, false normal."},
    "convert_face_edges": {"inner_loops": "true also copies hole outlines."},
    "delete_body": {"body": "Body name or index from list_bodies.",
                    "keep": "true keeps this body and deletes all the others."},
    "move_copy_body": {"body": "Body name or index from list_bodies.",
                       "dx": "Move along X " + L + ".", "dy": "Move along Y " + L + ".",
                       "dz": "Move along Z " + L + ".", "rx": "Rotate about X, degrees.",
                       "ry": "Rotate about Y, degrees.", "rz": "Rotate about Z, degrees.",
                       "copy": "true keeps the original and makes copies.",
                       "copies": "Number of copies (copy=true)."},
    "create_feature_folder": {"features": "Names of consecutive features to put in the folder."},
    "set_rollback": {"feature": "Feature to roll back to. Omit to roll forward to the end.",
                     "position": "[before, after] the feature."},
    "set_view_display_mode": {"mode": "[hidden_removed, hidden_greyed, wireframe, shaded, shaded_edges]."},
    "rename_sheet": {"sheet": "Sheet to rename. Default: the active sheet."},
    "add_sketch_dimension": {"value": "Value to drive the geometry to (mm or degrees). Omit to keep the current size."},
    "add_sketch_relation": {"relation": "[horizontal, vertical, coincident, concentric, coradial, tangent, equal, parallel, perpendicular, collinear, midpoint, fix, symmetric, merge]."},
    "delete_face": {"faces": "[[x, y, z], ...] MODEL points on each face to delete.",
                    "fill": "[patch, fill]. patch heals by extending the faces around."},
    "add_projected_view": {"direction": "[right, left, above, below].",
                           "gap": "Gap from the parent view, sheet mm."},
    "edit_drawing_note": {"text": "New note text."},
    "pack_and_go": {"prefix": "Added before each copied file name.",
                    "suffix": "Added after each copied file name.",
                    "include_drawings": "true also copies drawings of the files."},
    "full_round_fillet": {"side1": "[x, y, z] MODEL point on side face 1.",
                          "center": "[x, y, z] MODEL point on the centre face (replaced by the round).",
                          "side2": "[x, y, z] MODEL point on side face 2."},
    "pattern_components": {"spacing": "Spacing " + L + ".",
                           "count2": "Instances in direction 2 (1 = none).",
                           "spacing2": "Spacing in direction 2 " + L + ".",
                           "reverse2": "true reverses direction 2."},
    "circular_pattern_components": {"total_angle": "Degrees the instances spread over (360 = all round)."},
    "explode_assembly": {"steps": '[{"components": ["part-1", ...], "distance": d, "direction": "x|y|z|-x|-y|-z"}, ...] in order.'},
    "set_assembly_exploded": {"exploded": "true explodes, false collapses."},
    "crop_view": {"corner1": "[x, y, z] MODEL point at one corner.",
                  "corner2": "[x, y, z] MODEL point at the opposite corner."},
    "create_layer": {"visible": "true shows the layer.", "printable": "true prints the layer.",
                     "make_current": "true puts new annotations on this layer."},
    "set_layer": {"layer": "Layer name (list_layers).", "kind": "[dimensions, notes, all, none].",
                  "visible": "true shows, false hides the layer."},
    "set_view_exploded": {"exploded": "true shows exploded, false collapsed."},
}

# Vague unit help in the original schemas; replaced by PROP_DESCRIPTIONS["unit"].
_GENERIC_UNIT_TEXT = {"", "Unit", "Unit (mm, inch, m)", "Unit for radius",
                      "mm or inch (default: the server unit)"}

# Arguments that are sheet coordinates rather than model coordinates on drawing tools.
_SHEET_XY = {"x": "Sheet X in mm from the lower-left corner.",
             "y": "Sheet Y in mm from the lower-left corner."}


def _prop_text(tool: str, group: str, key: str, props: dict) -> str | None:
    if key in TOOL_PROPS.get(tool, {}):
        return TOOL_PROPS[tool][key]
    if group == "Drawing" and key in _SHEET_XY and "z" not in props:
        return _SHEET_XY[key]
    return PROP_DESCRIPTIONS.get(key)


def describe(name: str, description: str) -> str:
    """Return the client-facing description for one tool: group tag + best text."""
    group = TOOL_GROUP.get(name, "Other")
    text = description if name in KEEP_TEXT else DESCRIPTIONS.get(name, description)
    text = (text or "").strip()
    tag = f"[{group}]"
    if text.startswith(tag):
        return text
    return f"{tag} {text}"


def apply_catalog(tools: Iterable) -> list:
    """Copy each Tool with a grouped, clearer description and filled-in argument help."""
    out = []
    for t in tools:
        update = {"description": describe(t.name, t.description)}
        if t.name not in KEEP_TEXT:
            schema = copy.deepcopy(t.inputSchema)
            props = schema.get("properties", {})
            group = TOOL_GROUP.get(t.name, "Other")
            for key, prop in props.items():
                if not isinstance(prop, dict):
                    continue
                if (key == "unit" and "enum" not in prop and "default" not in prop
                        and (prop.get("description") or "").strip() in _GENERIC_UNIT_TEXT):
                    prop["description"] = PROP_DESCRIPTIONS["unit"]
                    continue
                if not (prop.get("description") or "").strip():
                    text = _prop_text(t.name, group, key, props)
                    if text:
                        prop["description"] = text
            update["inputSchema"] = schema
        out.append(t.model_copy(update=update))
    return out
