# SolidWorks MCP Server 🔧

> Let Claude design, inspect, detail and check SolidWorks parts and assemblies through the Model Context Protocol (MCP)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![SolidWorks](https://img.shields.io/badge/SolidWorks-2023--2026-red.svg)](https://www.solidworks.com/)
[![MCP](https://img.shields.io/badge/MCP-Compatible-green.svg)](https://modelcontextprotocol.io/)

This is an extended fork of [alisamsam/solidworks-mcp](https://github.com/alisamsam/solidworks-mcp)
by Samsaam Ali Baig. The original server (22 tools: documents, sketches, extrudes, fillets) is
the foundation; this fork adds over 100 more tools for real engineering work: production drawings,
Hole Wizard, design-for-manufacturing checks, weldment tube frames, assemblies with fasteners
and BOMs, sheet metal, sweeps and lofts, GD&T, model inspection and cleanup. **175 tools in total.**

> The additions in this fork were developed and tested on **SolidWorks 2026** (Windows 11).
> Older versions may work but haven't been tested.

---

For a walkthrough from a part specification to a checked drawing, see the [user guide](docs/USER_GUIDE.md).

## 🎯 What can it do?

Example prompts:

- *"Make a 120 × 70 × 25 mm 6061 block with a 40 × 30 pocket 10 deep, four M6 tapped holes in the corners and a counterbored M5 pair. Design it for a 3-axis mill."*
- *"Make a detailed drawing of this part."* → views, scale, ordinate dimensions, Hole Wizard callouts, radii, pocket depths, notes and title block, exported to PDF
- *"Check this part for waterjet / FDM printing."* → issues with severity, reason and fix; problem faces highlighted
- *"Build a 1.5 × .065 round 4130 tube frame from these points and give me the cut list."*
- *"Put socket head cap screws with washers and nuts in the base plate holes, then make an assembly drawing with a BOM."*
- *"What did I just select? Make that length a parameter called Plate_Width."*
- *"Is anything in this assembly interfering or closer than 1 mm?"*

---

## ✨ What this fork adds

| Area | Tools | What they do |
|---|---|---|
| **Part drawings** | `create_detailed_drawing` | Machinist-style drawing in one call. It tells real holes apart from fillets, slots, pockets, chamfers, bolt circles and turned parts. Hole Wizard holes get SolidWorks' own callouts (thread class, cbore/csk, counts). Locations use ordinate dimensions from a datum; side views are added only where they show something. Turned parts get a profile view with every diameter and length. Scale and layout are automatic. |
| | `list_drawing_items`, `add_drawing_dimension`, `edit_drawing_dimension`, `add_drawing_note`, `move_drawing_item`, `delete_drawing_item`, `add_section_view`, `add_centerline_circle`, `set_title_block`, `add_revision`, `analyze_part`, `create_drawing` | Refine any drawing: tolerances, notes, section views, title block, revisions. `create_drawing` makes plain front, top and right views with no dimensions. |
| **GD&T and symbols** | `add_gtol`, `add_datum_tag`, `add_surface_finish` | Feature control frames (on a dimension, with a leader, or free), datum feature symbols, surface finish symbols; values read back |
| **Assembly drawings** | `create_assembly_drawing` | Isometric (optionally exploded) view, BOM with material column, numbered balloons, title block, PDF |
| **Holes** | `hole_wizard`, `add_custom_hole` | Real SolidWorks Hole Wizard features (tapped, clearance, counterbore, countersink, drill sizes; ANSI inch/metric) placed at exact coordinates |
| **Manufacturability** | `dfm_check` | 3-axis mill, lathe, waterjet/laser plate and FDM rules (inside corner radii, pocket depth, hole depth, thin walls, overhangs, bridges, best print orientation...) |
| **Weldments** | `create_tube_frame`, `get_cut_list` | Tube frames from centre lines: round/square/rect tube or library profiles, mitred loops, trimmed members, cut list with lengths and angles |
| **Assemblies** | `insert_component`, `add_mate`, `list_components`, `insert_fasteners` | Build assemblies; fill Hole Wizard holes with sized screws, washers and nuts, all mated |
| **Checks** | `check_interference`, `check_clearance`, `measure_distance`, `get_mass_properties` | Interference, minimum clearance, distances, mass properties |
| **Seeing the model** | `capture_view`, `get_selection` | PNG views Claude can look at; read what the user clicked (faces, edges, holes, dimensions) |
| **Editing** | `list_dimensions`, `set_dimension`, `list_equations`, `set_equation`, `suggest_parameters`, `create_parameters` | Change dimensions, global variables and equations; turn repeated values into named parameters |
| **Cleanup** | `list_features` (detail=full), `rename_features`, `bulk_edit_features`, `fillet_edges_by_type`, `snapshot_model`, `compare_to_snapshot` | Understand and tidy a feature tree; before/after review of every change |
| **Sketches** | `fully_define_sketch`, `check_fully_defined` | Sketches made by the tools are fully defined automatically (dimensions + relations, the way an engineer would) |
| **Sweeps and lofts** | `sweep`, `loft`, `draw_spline` | Sweep a profile (or a round bar/pipe of a given diameter) along a path; loft through sketches on offset planes. Results come back measured (volume, bounding box) |
| **Sheet metal** | `create_base_flange`, `add_edge_flange`, `set_flat_pattern` | Plates and bent profiles from sketches, flanges off edges, flatten to get the blank size |
| **Configurations** | `list_configurations`, `add_configuration`, `activate_configuration`, `suppress_feature` | Variants of one part; suppress a feature in one configuration only |
| **More modeling** | `cut_sweep`, `cut_loft`, `add_rib`, `add_draft`, `draw_slot`, `sketch_fillet`, `offset_sketch`, `add_sketch_text` | Grooves and glands, tapered bores, ribs, draft for molding/casting, slots, rounded sketch corners, offset walls, engraved or embossed text |
| **Bodies and assembly edits** | `list_bodies`, `combine_bodies`, `split_body`, `suppress_component`, `replace_component` | Multi-body parts (add, subtract, intersect, split); suppress or swap components, keeping mates |
| **More drawing tools** | `add_detail_view`, `add_auxiliary_view`, `add_broken_out_section`, `add_hole_table`, `add_revision_table`, `add_center_marks`, `add_weld_symbol`, `set_custom_properties`, `get_custom_properties`, `activate_sheet`, `export_pack` | Detail/auxiliary/broken-out views, hole and revision tables, center marks, weld symbols, custom properties, PDF + DXF + STEP in one call |
| **Finding geometry** | `list_faces`, `find_face`, `list_edges`, `select_by_id`, `analyze_part` (each_hole=true), `import_step` | Pick faces by description ("top", "largest_hole", "hole:8") instead of coordinates, ids that survive later features, holes of imported STEP parts |
| **Checks** | `self_test`, `compare_to_mesh` | Verify the setup, compare a part with an STL scan or export (the 3D-print check is `dfm_check(process="fdm")`) |
| **Sketch editing** | `add_sketch_dimension`, `add_sketch_relation`, `draw_ellipse`, `sketch_point`, `mirror_sketch`, `linear_pattern_sketch`, `trim_sketch`, `toggle_construction`, `convert_face_edges` | Drive sketches with dimensions and relations, mirror/pattern/trim entities, copy face outlines |
| **Reference geometry** | `create_ref_point`, `create_coordinate_system`, `create_helix` | Points at face centres, edge midpoints and arc centres; coordinate systems; helices for springs |
| **Feature tree** | `reorder_feature`, `create_feature_folder`, `set_rollback`, `cut_offset_pocket`, `delete_face`, `full_round_fillet`, `set_appearance` | Reorder, group and roll back features; pockets that follow a face outline; remove holes/fillets by deleting faces; full-round fillets; colours |
| **Bodies, assemblies, configurations** | `delete_body`, `move_copy_body`, `list_mates`, `move_component`, `delete_configuration`, `pack_and_go` | Move/copy/delete bodies, read mates, place components by coordinates and angles, copy an assembly with all its files |
| **Assembly layout** | `linear_pattern_components`, `circular_pattern_components`, `mirror_components`, `explode_assembly`, `set_assembly_exploded` | Linear and circular component patterns, mirrored copies, exploded views with explode/collapse |
| **Drawing layout** | `plan_annotation_layout` | Places each hole's size callout and location dimensions together as one group, scored offline on a snapshot of the sheet; stacked rows shortest nearest the part; only the winning plan is sent to SolidWorks, and undone if the sheet got worse |
| **Drawing housekeeping** | `crop_view`, `list_layers`, `create_layer`, `set_layer`, `set_view_exploded` | Crop views, coloured layers for dimensions or notes, exploded assembly drawing views |
| **Drawing editing** | `set_view_scale`, `set_view_display_mode`, `add_projected_view`, `delete_view`, `add_ordinate_dimensions`, `list_tables`, `set_table_cell`, `edit_drawing_note`, `list_sheets`, `rename_sheet` | View scale and style, projected views, ordinate dimensions, edit BOM/hole/revision table cells and notes, sheets |
| **Features** | `revolve_sketch`, `shell`, `linear_pattern_features`, `circular_pattern_features`, `mirror_features`, `create_ref_plane`, `create_axis`, `select_geometry`, `set_material`, `export_file`, `delete_feature` | Everyday modeling operations; export STEP/STL/IGES/Parasolid/3MF/PDF/DXF |

The original tools (documents, sketches, extrude/cut, fillet/chamfer, units, `execute_python`) are
unchanged in behavior and still listed below.

---

## 🛠️ Original tools

| Category | Tool | Description |
|----------|------|-------------|
| **Connection** | `connect_solidworks` | Connect to running SolidWorks instance |
| **Connection** | `get_solidworks_info` | Get version and installation info |
| **Documents** | `create_new_part` | Create a new part document |
| **Documents** | `create_new_assembly` | Create a new assembly document |
| **Documents** | `open_document` | Open an existing SolidWorks file |
| **Documents** | `close_document` | Close the active document |
| **Documents** | `save_document` | Save the active document |
| **Documents** | `list_open_documents` | List all open documents |
| **Sketches** | `create_sketch` | Create a sketch on a plane (Front/Top/Right) |
| **Sketches** | `close_sketch` | Exit the active sketch |
| **Sketches** | `draw_circle` | Draw a circle by center and radius |
| **Sketches** | `draw_rectangle` | Draw a rectangle by two corners |
| **Sketches** | `draw_line` | Draw a line between two points |
| **Sketches** | `draw_arc` | Draw an arc by center and angles |
| **Sketches** | `draw_polygon` | Draw a regular polygon (triangle, hex, etc.) |
| **Features** | `extrude_sketch` | Boss-extrude the active sketch |
| **Features** | `cut_extrude` | Cut-extrude to remove material |
| **Features** | `fillet_edges` | Add fillets to selected edges |
| **Features** | `chamfer_edges` | Add chamfers to selected edges |
| **Features** | `list_features` | List all features in the model |
| **Utilities** | `set_units` | Change default unit (mm/inch/cm/m/ft) |
| **Utilities** | `execute_python` | Execute custom Python code in SW context (off unless the server is started with `SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON=1`) |

---

## 📋 Requirements

- **OS:** Windows 10 or 11
- **SolidWorks:** installed and licensed (fork additions tested on 2026)
- **Python:** 3.10 or higher
- **Claude:** Claude Desktop app (or another MCP client)

---

## ⚡ Quick Start

### 1. Clone

```bash
git clone <this repository's URL> solidworks-mcp
cd solidworks-mcp
```

### 2. Install dependencies

One step (installs the requirements and adds the server to Claude Desktop's config, with a backup;
add `-DryRun` to see the changes first):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

Or by hand:

```bash
pip install -r requirements.txt
```

### 3. Configure Claude Desktop

Add this to `claude_desktop_config.json`
(`C:\Users\YOUR_NAME\AppData\Roaming\Claude\claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "solidworks": {
      "command": "python",
      "args": ["C:\\path\\to\\solidworks-mcp\\solidworks_mcp_server.py"]
    }
  }
}
```

### 4. Launch

1. Open **SolidWorks** first
2. Restart **Claude Desktop** (Settings → Developer should show `solidworks` running)
3. Ask Claude: *"Connect to SolidWorks"*, then *"Run self_test"*

### 5. (Recommended) Add the Claude skill

[`docs/claude-skill/SKILL.md`](docs/claude-skill/SKILL.md) teaches Claude how to use these tools
well: working on copies, checking its work with pictures and mass properties, design rules for
each manufacturing process, and how to review drawings. If your Claude app supports skills, add
this file as one.

---

## 📁 Project structure

```
solidworks-mcp/
├── solidworks_mcp_server.py      # Entry point
├── solidworks_mcp/
│   ├── server.py                 # MCP server & tool definitions
│   ├── config.py / config.json   # Settings
│   ├── constants.py
│   ├── tool_catalog.py           # tool groups ([Sketch], [Drawing] ...) and descriptions
│   ├── error_help.py             # error message -> suggested fix and next tool
│   ├── audit.py                  # JSONL audit log of tool calls
│   ├── automation/               # One mixin per area
│   │   ├── base.py, documents.py, sketches.py, features.py   # original
│   │   ├── extended.py           # patterns, revolve, shell, mates, materials, export
│   │   ├── drawing.py            # drawing editing tools
│   │   ├── partdrawing.py        # automatic detailed part drawings
│   │   ├── layoutplan.py         # annotation layout planned offline, a feature at a time
│   │   ├── asmdrawing.py         # assembly drawings with BOM and balloons
│   │   ├── holes.py              # Hole Wizard
│   │   ├── dfm.py                # design-for-manufacturing checks
│   │   ├── weldments.py          # tube frames and cut lists
│   │   ├── fasteners.py          # screws, washers, nuts into holes
│   │   ├── checks.py             # dimensions, equations, interference, clearance
│   │   ├── selection.py          # what the user selected
│   │   ├── modeltools.py         # parameters, renaming, bulk edits, snapshots
│   │   ├── sketchdefine.py       # fully defined sketches
│   │   └── viewcapture.py        # PNG views of the model
│   └── utils/
├── docs/claude-skill/SKILL.md    # Claude skill for this server
├── fasteners/mcmaster/           # optional McMaster-Carr models (by part number)
└── requirements.txt
```

Folders created at runtime (`captures/`, `weldment_profiles/`, `fasteners/library/`) are git-ignored.

---

## ⚠️ Notes and limits

- Drawings follow the template in use; units, projection angle and title block come from it.
  Design-intent tolerances (fits, bores) aren't invented: add them with `edit_drawing_dimension`.
- Automatic detailing works best on machined plates, blocks and turned parts. Complex castings,
  sheet metal and freeform surfaces get basic views and dimensions that you should review.
- SolidWorks Toolbox isn't automated; fasteners are generated parts (or downloaded McMaster models).
- Always review generated geometry and drawings before manufacturing anything.

---

## 🧭 Tool groups, error help and audit log

- **Tool groups.** Every tool description starts with its group: `[Setup]`, `[Document]`,
  `[Sketch]`, `[Feature]`, `[Sheet Metal]`, `[Weldment]`, `[Selection]`, `[Model Info]`,
  `[Parameters]`, `[Assembly]`, `[Drawing]`, `[Check]` or `[Export]`. Groups and rewritten
  descriptions live in `solidworks_mcp/tool_catalog.py`; a new tool must be added to a group there
  (an offline test fails otherwise).
- **Error help.** When a tool fails, the reply ends with `Suggested fix:` and, where one fits,
  `Try next: <tool>(<args>)`, e.g. a missing feature name points to `list_features()`. The lookup
  (message patterns, SolidWorks error names and COM error codes) is in `solidworks_mcp/error_help.py`.
- **Audit log.** Each tool call adds one JSON line (time, tool, arguments, success, error name,
  duration in ms) to `audit-YYYY-MM-DD.jsonl` in `%LOCALAPPDATA%\solidworks-mcp\audit` on Windows
  (`~/.local/state/solidworks-mcp/audit` elsewhere). Results and file contents are never logged;
  long strings are cut and `execute_python` code is stored only as its length and a hash. Files
  older than 30 days are deleted. Settings in `config.json`: `audit_log` (true/false),
  `audit_log_dir` ("auto" or a folder), `audit_log_keep_days`; or set the environment variables
  `SOLIDWORKS_MCP_AUDIT=0` (off) and `SOLIDWORKS_MCP_AUDIT_DIR`.
- **Install folders.** The defaults are a standard install (`C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS`,
  `C:\ProgramData\SolidWorks`). For another drive or version set an environment variable or the
  matching `config.json` key: `SOLIDWORKS_MCP_EXE` / `exe_path`, `SOLIDWORKS_MCP_INSTALL_DIR` / `install_dir`,
  `SOLIDWORKS_MCP_PROGRAMDATA_DIR` / `programdata_dir`, `SOLIDWORKS_MCP_LANG_DIR` / `lang_dir` (BOM, hole
  table and revision templates), `SOLIDWORKS_MCP_WELDMENT_DIR` / `weldment_profiles_dir`,
  `SOLIDWORKS_MCP_SWCONST_TLB` / `swconst_tlb`, and `SOLIDWORKS_MCP_TEMPLATE_DIR` for drawing templates.
  The environment variable wins over `config.json`. All are listed in `solidworks_mcp/paths.py`.
- **Renamed tools.** Some tools have clearer names now: `edit_note` is `edit_drawing_note`,
  `fillet_internal_edges` is `fillet_edges_by_type`, `show_exploded` is `set_assembly_exploded` and
  `add_hole` is `add_custom_hole`. `describe_features` is now `list_features(detail="full")`, and `check_printability` is
  `dfm_check(process="fdm")`, which reports the same support, bed and fit numbers under
  `printability`. `recognize_holes` is `analyze_part(each_hole=true)` (`holes` and `hole_sizes`).
  `select_face` and `select_edge` are `select_geometry(kind="face")` and `select_geometry(kind="edge")`.
  Patterns are named like the mirror tools: `linear_pattern` and `circular_pattern` are
  `linear_pattern_features` and `circular_pattern_features`, `sketch_linear_pattern` is
  `linear_pattern_sketch` and `pattern_components` is `linear_pattern_components`. The old
  names still work: the call runs the new tool and the
  reply says the new name. Old names are not in the tool list unless the server is started with
  `SOLIDWORKS_MCP_LIST_ALIASES=1`. The full list is in `solidworks_mcp/tool_aliases.py`.

---

## 🧪 Live tests

`tests/live` builds scratch parts in the running SolidWorks and checks what it measures (volume, area,
mass, bounding box, hole and feature counts, sketch status, drawing views, interference volumes)
against hand calculations:

```
python -m pytest tests/live -v          # SolidWorks must already be open
python -m pytest tests/live -v -k loft  # a subset
```

The harness never starts SolidWorks, refuses to work on any document that was open before the run,
closes only the scratch documents it made (unsaved or saved under `test_output/live/`), and fails if
a document that was open before got closed or modified.

SolidWorks keeps the memory of closed documents, so the harness stops the run once SolidWorks
passes 10 GB (`SW_TEST_MAX_MEM_GB`). For a full run (81 tests, about 17 min) use
`python scripts/run_live_tests.py`: it runs one file at a time and, when the limit is hit, restarts
SolidWorks and carries on, but only if no document at all is open (otherwise it stops and says so).

---

## 🙏 Credits

Ideas, verified API call sequences and test approaches were taken from these MIT-licensed projects
and re-implemented here (no code copied verbatim):

- [hjbaard/SolidWorks-MCP](https://github.com/hjbaard/SolidWorks-MCP) (Henk Jan Baard): sweeps,
  lofts, ribs, text height, body split, component replacement, feature reorder, component transforms,
  offset pockets, appearance, returning measured results after each call, live tests checked against
  hand calculations, printability and mesh comparison ideas
- [HarrierPigeon/Solidworks-MCP-Server](https://github.com/HarrierPigeon/Solidworks-MCP-Server)
  (Joseph Robertson): configurations, cut sweep, slots, sketch offset and text, body combine codes,
  component suppression, finding faces by description, entity ids, STEP import, mate listing,
  ellipses, sketch points, coordinate systems, feature folders, sketch dimensions and relations
- [andrewbartels1/SolidworksMCP-python](https://github.com/andrewbartels1/SolidworksMCP-python)
  (ESPO Corporation): sheet metal (base flange, edge flange, flat pattern), GD&T frames and datum
  tags, self test, reference points, helices, sketch mirror/pattern/trim/convert, body move/copy/
  delete, rollback bar, delete faces, configurations, pack and go, component patterns, mirrored
  components, exploded views, full-round fillets
- [zachdean/Solidworks-MCP](https://github.com/zachdean/Solidworks-MCP) (Samsaam Ali Baig): surface
  finish argument order, detail/auxiliary/broken-out views, hole and revision tables, center marks,
  weld symbols, custom properties, view scale and display mode, projected views, ordinate dimensions,
  table cell editing, note editing, sheets, crop views, layers

What was taken, what was left out and why: [docs/PORTING_NOTES.md](docs/PORTING_NOTES.md).

---

## 🤝 Contributing

Contributions are welcome: fork, create a feature branch, commit, and open a pull request.

---

## 📄 License

MIT. See [LICENSE](LICENSE).

---

## 👤 Authors

- **Samsaam Ali Baig** ([@alisamsam](https://github.com/alisamsam)): original SolidWorks MCP Server
- **[@kfwipper-prog](https://github.com/kfwipper-prog)**: drawings, Hole Wizard, DFM, weldments, assemblies/fasteners, inspection and cleanup tools (this fork)
