# Porting notes (Dec 2026)

Features and tests ported from other MIT-licensed SolidWorks MCP servers, what was left out, and why.
The tool count went from 82 to 173.

## 1. Live test suite (`tests/live`)

`python -m pytest tests/live -v` with SolidWorks open. Every test builds scratch parts and compares
measured volume, area, mass, bounding box, hole and feature counts, sketch status, drawing views or
interference volume with a hand calculation.

Safety built into `conftest.py`: never launches SolidWorks; records every document open at the start
and refuses any call while one of them is active; closes only its own documents (unsaved, or saved
under `test_output/live/<run>/`); fails the run if a pre-open document got closed or modified.

| File | Covers |
|---|---|
| test_basic_features.py | extrude, mid-plane extrude, cuts, revolve, polygon, fillet, chamfer, shell, linear/circular pattern, mirror, offset plane |
| test_part_tools.py | add_hole (plain, counterbore), Hole Wizard (drill count, tapped blind), set_dimension, equations, material/mass, sketch status, STEP/STL/X_T export, snapshots, detailed drawing + PDF |
| test_assembly_and_more.py | insert + mate + distance + interference volumes, tube frame cut list and volume, DFM mill check |
| test_advanced.py | sweep (round, profile), spline, loft (cone and square frustums), configurations with per-config suppression, sheet metal base flange / edge flange / flat blank |
| test_annotations.py | datum tags, flatness and position frames, surface finish on a generated drawing, PDF export |
| test_modeling2.py | cut sweep, cut loft, rib, draft, slot, sketch fillet, offset, engraved text, split/combine bodies, mate and component suppression, component replacement |
| test_drawings2.py | detail, auxiliary and broken-out views, custom properties, sheets, hole table, revision table, center marks, weld symbols, export pack |
| test_geometry.py | find faces by description, face/edge lists, ids that survive later features, hole recognition, STEP import |
| test_polish.py | self test, 3D-print overhang/bed check, mesh comparison |
| test_batch5.py | view scale, ordinate dimensions, table cells, feature reorder, component moves checked by interference volume, mates list, colours, ellipse, offset pocket |
| test_batch6.py | reference points and coordinate system positions, helix, sketch mirror/pattern/trim/construction, convert face edges, body move/copy/delete, feature folders, rollback, view display mode, sheets, delete view |
| test_batch7.py | sketch dimensions and relations driving extrude volumes, delete face (hole healed), projected view, note editing, delete configuration, pack and go (copies reference each other) |
| test_batch8.py | full-round fillet volume, linear and circular component patterns (instance positions), mirrored component position, exploded view explode/collapse positions |
| test_batch9.py | crop view, layers (create, move dimensions, hide, recolour), exploded assembly drawing view |
| test_drawing_fixes.py | `create_detailed_drawing`: long shafts horizontal, D-flat located from the centre in the end view, THRU counterbore callout, thin-plate thickness text clear of the plate |

## 2. Bugs the tests found (fixed)

- `cut_extrude(through_all=True, both_directions=True)` passed end condition 2 (Up To Next): it cut
  one side only, or failed when the sketch plane was outside the body. Now two Through All directions.
- `hole_wizard('drill', '6')` made a 0.16 mm hole: SolidWorks accepts size names not in its table and
  silently uses the first entry. The diameter made is now checked; table name tried first, then a
  custom diameter.
- `compare_to_snapshot` needed the full id; it now accepts the label given to `snapshot_model`.

## 3. Ported

Code was re-implemented in this repo's style (mixins, measured results, model points mapped into
drawing views), not copied. Every API call was checked against the SolidWorks 2026 interop
signatures and every enum value read from the installed `swconst` interop. Credits: module headers,
README "Credits", LICENSE "Third-party notices".

| Tools | Module | Source (MIT) |
|---|---|---|
| `sweep`, `loft`, `draw_spline` | advanced.py | hjbaard/SolidWorks-MCP |
| `list_configurations`, `add_configuration`, `activate_configuration`, `suppress_feature` | advanced.py | HarrierPigeon/Solidworks-MCP-Server |
| `create_base_flange`, `add_edge_flange`, `set_flat_pattern` | advanced.py | andrewbartels1/SolidworksMCP-python |
| `add_gtol`, `add_datum_tag`, `add_surface_finish` | annotations.py | andrewbartels1, zachdean/Solidworks-MCP |
| `cut_sweep`, `cut_loft`, `add_rib`, `add_draft`, `draw_slot`, `sketch_fillet`, `offset_sketch`, `add_sketch_text`, `list_bodies`, `combine_bodies`, `split_body`, `suppress_component`, `replace_component` | modeling2.py | HarrierPigeon, hjbaard |
| `add_detail_view`, `add_auxiliary_view`, `add_broken_out_section`, `activate_sheet`, `set_custom_properties`, `get_custom_properties`, `add_hole_table`, `add_revision_table`, `add_center_marks`, `add_weld_symbol`, `export_pack` | drawings2.py | zachdean |
| `list_faces`, `find_face`, `list_edges`, `select_by_id`, `recognize_holes`, `import_step` | geometry.py | HarrierPigeon, hjbaard (ideas) |
| `self_test`, `check_printability` (now part of `dfm_check(process="fdm")`), `compare_to_mesh`, `scripts/install.ps1` | polish.py | hjbaard, andrewbartels1 (ideas) |
| `set_view_scale`, `add_ordinate_dimensions`, `list_tables`, `set_table_cell`, `reorder_feature`, `list_mates`, `move_component`, `draw_ellipse`, `cut_offset_pocket`, `set_appearance` | batch5.py | hjbaard, HarrierPigeon, zachdean |
| `create_ref_point`, `create_coordinate_system`, `create_helix`, `sketch_point`, `mirror_sketch`, `linear_pattern_sketch` (was `sketch_linear_pattern`), `toggle_construction`, `trim_sketch`, `convert_face_edges`, `delete_body`, `move_copy_body`, `create_feature_folder`, `set_rollback`, `set_view_display_mode`, `list_sheets`, `rename_sheet`, `delete_view` | batch6.py | andrewbartels1, HarrierPigeon, zachdean |
| `add_sketch_dimension`, `add_sketch_relation`, `delete_face`, `add_projected_view`, `edit_drawing_note` (was `edit_note`), `delete_configuration`, `pack_and_go` | batch7.py | andrewbartels1, HarrierPigeon, zachdean |
| `full_round_fillet`, `linear_pattern_components` (was `pattern_components`), `circular_pattern_components`, `mirror_components`, `explode_assembly`, `set_assembly_exploded` (was `show_exploded`) | batch8.py | andrewbartels1, hjbaard |
| `crop_view`, `list_layers`, `create_layer`, `set_layer`, `set_view_exploded` | batch9.py | zachdean, andrewbartels1 |

Differences from the sources found while testing on SolidWorks 2026:
- `InsertCutBlend2` and `InsertFeatureDraft` do not exist; `cut_loft` uses `InsertCutBlend` and
  `add_draft` uses `InsertMultiFaceDraft` (neutral face on mark 1, faces to draft on mark 2).
- `EvaluateAtPoint` / `FaceInSurfaceSense` do not tell a hole from a boss; tessellation normals do.
- `ICustomPropertyManager.Get6` needs typed by-reference outputs from late binding.
- SolidWorks STL export can move the part into positive space; `compare_to_mesh` lines up bounding
  boxes first (and reports the offset).
- Many drawing templates already contain a revision table; `add_revision_table` reports it.
- `IMathUtility.CreateTransform` must be invoked through `_oleobj_` from late binding.
- Shaded-with-edges is display mode 3 plus the Edges flag (mode 7 is refused).
- Reference point "along curve" percentages are 0-100; edge midpoints use 50.
- Body selection for move/copy/delete needs mark 1; `Body2.Select2` cannot take a null SelectData.
- `SketchTrim` trims the picked piece with option 4 (entities), not 0.
- `SketchUseEdge3(.., InnerLoops=True)` converts the inner loops only, so outer and inner are two calls.
- `SelectByID2` with `SKETCHPOINT` also grabs a nearby point, so sketch points are matched by position.
- `GetPackAndGo` asks for a parameter the interop does not list; `pack_and_go` copies the saved files
  and re-points references with `ReplaceReferencedDocument` instead.
- `ShowConfiguration2` returns False for the configuration that is already active (fixed in
  `activate_configuration`).
- `create_detailed_drawing`: shafts along Y were drawn standing up; D-flats got no dimension and the
  end view looked from the wrong end; through counterbores were called out with a depth instead of
  THRU; thin-plate thickness text sat on its own arrows. All fixed.
- Local component patterns ignore the direction set on the feature data object; they need the
  components and direction pre-selected (marks 1 and 2, as the API help says). Mirror components work
  the other way round: set on the definition, no selection.
- `AddExplodeStep2` needs the exploded view shown first and the components selected with mark 1.

## 4. Skipped, and why

- **Modeled threads (hjbaard `add_thread`)**: through late-bound COM, CreateFeature returned nothing;
  a retry made SolidWorks throw a server fault and then hang until it was restarted. Not worth the
  risk; tapped Hole Wizard holes with cosmetic threads remain the way to do threads.
- **Break views (zachdean)**: `IView.InsertBreak2/3` returned nothing with sheet or view coordinates,
  with or without the view selected.
- **New sheets (zachdean `add_sheet`)**: `NewSheet4` opened the modal Sheet Format/Size dialog in a
  live test; an automated run would stall there.
- **Inserting the model's own dimensions into a drawing (andrewbartels1, zachdean)**:
  `InsertModelAnnotations3` added nothing on SW 2026 with any selection or annotation flags.
  `create_detailed_drawing` dimensions drawings itself.
- **Domes (andrewbartels1)**: `InsertDome` made no feature on flat or round faces.
- **Opposite-hand mirrored parts**: `mirror_components` makes mirrored copies of the same file; making
  new opposite-hand part files would write files next to the user's parts, so it was left out.
- **Line formats, balloon renumbering (zachdean)**: low value; balloons and the BOM come with
  `create_assembly_drawing`, and `set_table_cell` edits BOM cells.
- **Generated VBA, API doc search, macro recording (andrewbartels1)**: not CAD features. The VBA
  generators write macros as text for a person to run; here Claude drives SolidWorks directly, and
  `execute_python` covers one-off API calls.
- **Wrap, boundary features, mesh slicing, motion checks (HarrierPigeon, hjbaard)**: niche.
- **PyPI packaging (andrewbartels1)**: the installer script covers setup.
- **eyfel/mcp-server-solidworks**: AGPL, not used.
- Manufacturing/DFM was not expanded.

## 5. Notes

- Unit-less equation values follow the part template's units; give units (e.g. `12mm`).
- If the SolidWorks "Thread Profiles" file location points at an older version's folder, threaded
  features can fail to find their profiles.
- In SW 2026 late binding, `FeatureManager.CreateCustomBendAllowance` is a property.
- New tools load after restarting Claude Desktop.
