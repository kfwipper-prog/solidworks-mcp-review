"""
SolidWorks MCP Server
---------------------
Main MCP server entry point with all tools.

Version: 4.0.0 (Fixed for SolidWorks 2025)
Author: Samsaam Ali Baig

Fixes v4.0.0:
- execute_python now captures stdout/stderr
- FeatureExtrusion2 with correct 23 params for SW 2025
- list_features: property access instead of method calls
- extrude_sketch: proper sketch close + select before extrude
- cut_extrude: proper sketch handling
- NEW: close_sketch tool
- NEW: get_sketch_status tool for diagnostics
"""

import io
import os
import sys
import json
import time
import logging
import traceback
from logging.handlers import RotatingFileHandler
from typing import Dict
from pathlib import Path

# MCP imports
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

# Local imports
from .automation import SolidWorksAutomation
from .docguard import DocGuard
from .constants import SwErrors
from .config import get_config, save_config
from .utils import get_solidworks_info, set_default_unit
from .tool_catalog import apply_catalog
from .tool_aliases import resolve as resolve_alias, alias_tools, list_aliases_enabled
from .error_help import suggest, suggest_for_result, format_fix
from .audit import AuditLog, sanitize as _audit_sanitize

# Configure logging
config = get_config()
LOG_FILE = Path(__file__).parent / config.log_file

logging.basicConfig(
    level=config.get_log_level_int(),
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    # rotate: every tool call is logged (arguments sanitized, see _call_tool_inner), so a plain FileHandler
    # grew without limit over long sessions
    handlers=[RotatingFileHandler(LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding='utf-8')]
)
logger = logging.getLogger("SolidWorksMCP")

# ============================================================================
# Global Instances
# ============================================================================

sw_automation = SolidWorksAutomation()
doc_guard = DocGuard()
sw_automation._doc_guard = doc_guard
server = Server("solidworks-mcp-server")
audit_log = AuditLog.from_config(config)


# ============================================================================
# Tool Definitions
# ============================================================================

@server.list_tools()
async def list_tools() -> list[Tool]:
    """List all available SolidWorks tools (grouped and described by tool_catalog). Old tool names
    (tool_aliases.py) are listed too only when SOLIDWORKS_MCP_LIST_ALIASES=1."""
    tools = apply_catalog([
        # Connection Tools
        Tool(
            name="connect_solidworks",
            description="Connect to SolidWorks. Launches if not running.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="get_solidworks_info",
            description="Get SolidWorks installation information.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        
        # Document Tools
        Tool(
            name="create_new_part",
            description="Create a new part document.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="create_new_assembly",
            description="Create a new assembly document.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="open_document",
            description="Open an existing SolidWorks document.",
            inputSchema={
                "type": "object",
                "properties": {
                    "filepath": {"type": "string", "description": "Path to file"}
                },
                "required": ["filepath"]
            }
        ),
        Tool(
            name="save_document",
            description="Save the active document, only if this server created or opened it. Saving in place works "
                        "only for files this server wrote; Save As (filepath) works for documents it created or opened. "
                        "The user's own open documents are always refused (use export_file for a copy). An existing "
                        ".SLDPRT/.SLDASM/.SLDDRW is never replaced unless overwrite=true, and never while it is open.",
            inputSchema={
                "type": "object",
                "properties": {
                    "filepath": {"type": "string", "description": "Path to save (optional for Save As)"},
                    "overwrite": {"type": "boolean", "default": False, "description": "Allow replacing an existing SolidWorks file that is not open (only if the user said so)"}
                },
                "required": []
            }
        ),
        Tool(
            name="close_document",
            description="Close the active document (unsaved changes are discarded unless save=true). Only documents this "
                        "server created or opened in this session can be closed; the user's own documents are always refused.",
            inputSchema={
                "type": "object",
                "properties": {
                    "save": {"type": "boolean", "default": False, "description": "Save in place before closing (only files this server wrote)"}
                },
                "required": []
            }
        ),
        Tool(
            name="get_document_info",
            description="Get information about the active document.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="list_open_documents",
            description="List all open documents.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        
        # Sketch Tools
        Tool(
            name="create_sketch",
            description="Create a new sketch on a plane.",
            inputSchema={
                "type": "object",
                "properties": {
                    "plane": {
                        "type": "string",
                        "default": "Front",
                        "description": "Front, Top, Right, or a custom plane name like Plane1"
                    }
                },
                "required": []
            }
        ),
        Tool(
            name="create_sketch_on_face",
            description="Create a new sketch on an existing body face (by 3D coordinates). Use for cut-extrude on faces instead of reference planes.",
            inputSchema={
                "type": "object",
                "properties": {
                    "x": {"type": "number", "default": 0, "description": "X coordinate on the face"},
                    "y": {"type": "number", "default": 0, "description": "Y coordinate on the face"},
                    "z": {"type": "number", "default": 0, "description": "Z coordinate on the face"},
                    "unit": {"type": "string", "description": "Unit (mm, inch, m)"}
                },
                "required": []
            }
        ),
        Tool(
            name="draw_line",
            description="Draw a line in the active sketch.",
            inputSchema={
                "type": "object",
                "properties": {
                    "x1": {"type": "number", "default": 0, "description": "Start X"},
                    "y1": {"type": "number", "default": 0, "description": "Start Y"},
                    "x2": {"type": "number", "default": 100, "description": "End X"},
                    "y2": {"type": "number", "default": 0, "description": "End Y"},
                    "unit": {"type": "string", "description": "Unit (mm, inch, m)"}
                },
                "required": []
            }
        ),
        Tool(
            name="draw_circle",
            description="Draw a circle in the active sketch.",
            inputSchema={
                "type": "object",
                "properties": {
                    "x": {"type": "number", "default": 0, "description": "Center X"},
                    "y": {"type": "number", "default": 0, "description": "Center Y"},
                    "radius": {"type": "number", "default": 25, "description": "Radius"},
                    "unit": {"type": "string", "description": "Unit (mm, inch, m)"}
                },
                "required": []
            }
        ),
        Tool(
            name="draw_rectangle",
            description="Draw a rectangle in the active sketch.",
            inputSchema={
                "type": "object",
                "properties": {
                    "x1": {"type": "number", "default": -50, "description": "First corner X"},
                    "y1": {"type": "number", "default": -25, "description": "First corner Y"},
                    "x2": {"type": "number", "default": 50, "description": "Second corner X"},
                    "y2": {"type": "number", "default": 25, "description": "Second corner Y"},
                    "unit": {"type": "string", "description": "Unit (mm, inch, m)"}
                },
                "required": []
            }
        ),
        Tool(
            name="draw_arc",
            description="Draw an arc by center and angles.",
            inputSchema={
                "type": "object",
                "properties": {
                    "cx": {"type": "number", "default": 0, "description": "Center X"},
                    "cy": {"type": "number", "default": 0, "description": "Center Y"},
                    "radius": {"type": "number", "default": 25, "description": "Radius"},
                    "start_angle": {"type": "number", "default": 0, "description": "Start angle (degrees)"},
                    "end_angle": {"type": "number", "default": 90, "description": "End angle (degrees)"},
                    "unit": {"type": "string", "description": "Unit for radius"}
                },
                "required": []
            }
        ),
        Tool(
            name="draw_polygon",
            description="Draw a regular polygon.",
            inputSchema={
                "type": "object",
                "properties": {
                    "cx": {"type": "number", "default": 0, "description": "Center X"},
                    "cy": {"type": "number", "default": 0, "description": "Center Y"},
                    "radius": {"type": "number", "default": 25, "description": "Radius"},
                    "sides": {"type": "integer", "default": 6, "description": "Number of sides (3-100)"},
                    "unit": {"type": "string", "description": "Unit"}
                },
                "required": []
            }
        ),
        
        # Feature Tools
        Tool(
            name="extrude_sketch",
            description="Extrude the active sketch (Boss-Extrude).",
            inputSchema={
                "type": "object",
                "properties": {
                    "depth": {"type": "number", "default": 10, "description": "Extrusion depth"},
                    "both_directions": {"type": "boolean", "default": False, "description": "Extrude in both directions"},
                    "end_condition": {"type": "string", "enum": ["blind", "mid_plane", "through_all", "up_to_next", "up_to_surface", "offset_from_surface", "up_to_vertex"], "description": "How the feature ends (default blind, or mid_plane with both_directions)"},
                    "up_to": {"type": ["array", "string"], "items": {"type": "number"}, "description": "For up_to_surface / offset_from_surface / up_to_vertex: model point [x, y, z] on the face or at the vertex, or a reference plane name"},
                    "offset": {"type": "number", "description": "offset_from_surface: distance from that face"},
                    "reverse": {"type": "boolean", "default": False, "description": "Go the other way from the sketch plane"},
                    "flip_offset": {"type": "boolean", "default": False, "description": "offset_from_surface: offset to the far side of the face"},
                    "unit": {"type": "string", "description": "Unit"}
                },
                "required": []
            }
        ),
        Tool(
            name="cut_extrude",
            description="Cut extrude to remove material.",
            inputSchema={
                "type": "object",
                "properties": {
                    "depth": {"type": "number", "default": 10, "description": "Cut depth"},
                    "through_all": {"type": "boolean", "default": False, "description": "Cut through all"},
                    "both_directions": {"type": "boolean", "default": False, "description": "Cut both directions"},
                    "end_condition": {"type": "string", "enum": ["blind", "mid_plane", "through_all", "up_to_next", "up_to_surface", "offset_from_surface", "up_to_vertex"], "description": "How the feature ends (default blind, or mid_plane with both_directions)"},
                    "up_to": {"type": ["array", "string"], "items": {"type": "number"}, "description": "For up_to_surface / offset_from_surface / up_to_vertex: model point [x, y, z] on the face or at the vertex, or a reference plane name"},
                    "offset": {"type": "number", "description": "offset_from_surface: distance from that face"},
                    "reverse": {"type": "boolean", "default": False, "description": "Go the other way from the sketch plane"},
                    "flip_offset": {"type": "boolean", "default": False, "description": "offset_from_surface: offset to the far side of the face"},
                    "unit": {"type": "string", "description": "Unit"}
                },
                "required": []
            }
        ),
        Tool(
            name="fillet_edges",
            description="Add fillet to selected edges.",
            inputSchema={
                "type": "object",
                "properties": {
                    "radius": {"type": "number", "default": 2, "description": "Fillet radius"},
                    "unit": {"type": "string", "description": "Unit"}
                },
                "required": []
            }
        ),
        Tool(
            name="chamfer_edges",
            description="Add chamfer to selected edges.",
            inputSchema={
                "type": "object",
                "properties": {
                    "distance": {"type": "number", "default": 2, "description": "Chamfer distance"},
                    "angle": {"type": "number", "default": 45, "description": "Chamfer angle (degrees)"},
                    "unit": {"type": "string", "description": "Unit"}
                },
                "required": []
            }
        ),
        Tool(
            name="select_edge",
            description="Select the model edge nearest a point (x, y, z). Use before fillet_edges / chamfer_edges. Set append=true to select several edges.",
            inputSchema={
                "type": "object",
                "properties": {
                    "x": {"type": "number", "description": "X of a point on the edge"},
                    "y": {"type": "number", "description": "Y of a point on the edge"},
                    "z": {"type": "number", "description": "Z of a point on the edge"},
                    "append": {"type": "boolean", "default": False, "description": "Add to the current selection"},
                    "unit": {"type": "string", "description": "Unit"}
                },
                "required": ["x", "y", "z"]
            }
        ),
        Tool(
            name="insert_component",
            description="Insert a saved part or sub-assembly file into the active assembly. The part's bounding-box CENTER is placed at (x, y, z). The first component inserted is fixed.",
            inputSchema={
                "type": "object",
                "properties": {
                    "filepath": {"type": "string", "description": "Full path to .SLDPRT or .SLDASM"},
                    "x": {"type": "number", "default": 0},
                    "y": {"type": "number", "default": 0},
                    "z": {"type": "number", "default": 0},
                    "unit": {"type": "string", "description": "Unit"}
                },
                "required": ["filepath"]
            }
        ),
        Tool(
            name="draw_centerline",
            description="Draw a centerline in the active sketch (the axis for revolve_sketch).",
            inputSchema={'type': 'object', 'properties': {'x1': {'type': 'number', 'default': 0}, 'y1': {'type': 'number', 'default': -50}, 'x2': {'type': 'number', 'default': 0}, 'y2': {'type': 'number', 'default': 50}, 'unit': {'type': 'string', 'description': 'Unit (mm, inch, m)'}}, 'required': []}
        ),
        Tool(
            name="get_mass_properties",
            description="Volume, surface area, mass, density, center of mass, bounding box and material of the active part or assembly.",
            inputSchema={'type': 'object', 'properties': {'unit': {'type': 'string', 'description': 'Unit (mm, inch, m)'}}, 'required': []}
        ),
        Tool(
            name="set_material",
            description="Assign a material to the active part from a SOLIDWORKS library, e.g. '6061 Alloy', 'AISI 304', 'ABS', 'Plain Carbon Steel'.",
            inputSchema={'type': 'object', 'properties': {'material': {'type': 'string', 'description': 'Material name exactly as in the library'}, 'database': {'type': 'string', 'description': 'Material library', 'default': 'SOLIDWORKS Materials'}}, 'required': ['material']}
        ),
        Tool(
            name="export_file",
            description="Export a copy of the active document. Format from extension: .STEP/.STP, .IGS, .STL, .3MF, .X_T for parts/assemblies; .PDF, .DXF, .DWG for drawings. An existing file is never replaced unless overwrite=true.",
            inputSchema={'type': 'object', 'properties': {'filepath': {'type': 'string', 'description': 'Full output path including extension'}, 'overwrite': {'type': 'boolean', 'default': False, 'description': 'Allow replacing an existing file at filepath, export or SolidWorks file (only if the user said so)'}}, 'required': ['filepath']}
        ),
        Tool(
            name="select_face",
            description="Select the face nearest a point (within 1 mm). Works on hidden faces. In an assembly give the component name and a point in that part's own coordinates.",
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'z': {'type': 'number'}, 'append': {'type': 'boolean', 'default': False, 'description': 'Add to current selection'}, 'component': {'type': 'string', 'description': 'Component name in an assembly, e.g. bracket-1'}, 'unit': {'type': 'string', 'description': 'Unit (mm, inch, m)'}}, 'required': ['x', 'y', 'z']}
        ),
        Tool(
            name="clear_selection",
            description="Clear the current selection.",
            inputSchema={'type': 'object', 'properties': {}, 'required': []}
        ),
        Tool(
            name="create_ref_plane",
            description="Create a reference plane offset from Front/Top/Right or another plane. Negative offset goes the other way. Sketch on it with create_sketch(plane='Plane1').",
            inputSchema={'type': 'object', 'properties': {'reference': {'type': 'string', 'description': 'Plane to offset from', 'default': 'Top'}, 'offset': {'type': 'number', 'default': 10}, 'unit': {'type': 'string', 'description': 'Unit (mm, inch, m)'}}, 'required': []}
        ),
        Tool(
            name="create_axis",
            description="Create a reference axis where two planes intersect (for circular_pattern). Top+Right gives the Z axis (normal to Front), Front+Right gives Y, Front+Top gives X.",
            inputSchema={'type': 'object', 'properties': {'plane1': {'type': 'string', 'description': 'First plane', 'default': 'Top'}, 'plane2': {'type': 'string', 'description': 'Second plane', 'default': 'Right'}}, 'required': []}
        ),
        Tool(
            name="revolve_sketch",
            description="Revolve the latest sketch around the centerline drawn in it. cut=true removes material.",
            inputSchema={'type': 'object', 'properties': {'angle': {'type': 'number', 'default': 360, 'description': 'Degrees'}, 'cut': {'type': 'boolean', 'default': False}}, 'required': []}
        ),
        Tool(
            name="shell",
            description="Hollow the part leaving walls of the given thickness. First select the face(s) to remove with select_face.",
            inputSchema={'type': 'object', 'properties': {'thickness': {'type': 'number', 'default': 2}, 'outward': {'type': 'boolean', 'default': False}, 'unit': {'type': 'string', 'description': 'Unit (mm, inch, m)'}}, 'required': []}
        ),
        Tool(
            name="linear_pattern",
            description="Linear pattern of feature(s). Direction is a model edge picked by a point on it (edge_x/y/z). Optional second direction with count2/spacing2/edge2_*.",
            inputSchema={'type': 'object', 'properties': {'features': {'type': 'string', 'description': 'Feature name, or several separated by commas (see list_features)'}, 'count': {'type': 'integer', 'description': 'Total instances incl. original'}, 'spacing': {'type': 'number', 'description': 'Distance between instances'}, 'edge_x': {'type': 'number'}, 'edge_y': {'type': 'number'}, 'edge_z': {'type': 'number'}, 'reverse': {'type': 'boolean', 'default': False}, 'count2': {'type': 'integer', 'default': 1}, 'spacing2': {'type': 'number', 'default': 0}, 'edge2_x': {'type': 'number'}, 'edge2_y': {'type': 'number'}, 'edge2_z': {'type': 'number'}, 'reverse2': {'type': 'boolean', 'default': False}, 'unit': {'type': 'string', 'description': 'Unit (mm, inch, m)'}}, 'required': ['features', 'count', 'spacing', 'edge_x', 'edge_y', 'edge_z']}
        ),
        Tool(
            name="circular_pattern",
            description="Circular pattern of feature(s) around a reference axis (make one with create_axis).",
            inputSchema={'type': 'object', 'properties': {'features': {'type': 'string', 'description': 'Feature name, or several separated by commas (see list_features)'}, 'count': {'type': 'integer', 'description': 'Total instances incl. original'}, 'axis': {'type': 'string', 'description': 'Axis name, e.g. Axis1'}, 'total_angle': {'type': 'number', 'default': 360, 'description': 'Degrees; 360 = equal spacing all round'}, 'reverse': {'type': 'boolean', 'default': False}}, 'required': ['features', 'count', 'axis']}
        ),
        Tool(
            name="mirror_features",
            description="Mirror feature(s) across a plane.",
            inputSchema={'type': 'object', 'properties': {'features': {'type': 'string', 'description': 'Feature name, or several separated by commas (see list_features)'}, 'plane': {'type': 'string', 'description': 'Front, Top, Right or a custom plane', 'default': 'Right'}}, 'required': ['features']}
        ),
        Tool(
            name="add_custom_hole",
            description="Plain or counterbored hole. face_x/y/z: a point on the face that is NOT inside the hole or counterbore. center_x/y: hole center in that face's sketch coordinates (same as draw_circle).",
            inputSchema={'type': 'object', 'properties': {'face_x': {'type': 'number'}, 'face_y': {'type': 'number'}, 'face_z': {'type': 'number'}, 'center_x': {'type': 'number'}, 'center_y': {'type': 'number'}, 'diameter': {'type': 'number'}, 'depth': {'type': 'number', 'default': 10}, 'through_all': {'type': 'boolean', 'default': False}, 'cbore_diameter': {'type': 'number', 'default': 0, 'description': '0 = no counterbore'}, 'cbore_depth': {'type': 'number', 'default': 0}, 'unit': {'type': 'string', 'description': 'Unit (mm, inch, m)'}}, 'required': ['face_x', 'face_y', 'face_z', 'center_x', 'center_y', 'diameter']}
        ),
        Tool(
            name="delete_feature",
            description="Delete a feature, sketch, plane, axis, mate or component by name.",
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string', 'description': 'Name from list_features'}}, 'required': ['name']}
        ),
        Tool(
            name="list_components",
            description="List components in the active assembly with position and fixed state.",
            inputSchema={'type': 'object', 'properties': {'unit': {'type': 'string', 'description': 'Unit (mm, inch, m)'}}, 'required': []}
        ),
        Tool(
            name="add_mate",
            description="Mate two component faces in the active assembly. Each face is picked by a point in that PART's own coordinates. Types: coincident, concentric, parallel, perpendicular, tangent, distance (value = length), angle (value = degrees).",
            inputSchema={'type': 'object', 'properties': {'mate_type': {'type': 'string', 'description': 'coincident|concentric|parallel|perpendicular|tangent|distance|angle'}, 'component1': {'type': 'string', 'description': 'e.g. bracket-1'}, 'x1': {'type': 'number'}, 'y1': {'type': 'number'}, 'z1': {'type': 'number'}, 'component2': {'type': 'string', 'description': 'e.g. shaft-1'}, 'x2': {'type': 'number'}, 'y2': {'type': 'number'}, 'z2': {'type': 'number'}, 'value': {'type': 'number', 'default': 0}, 'flip': {'type': 'boolean', 'default': False}, 'align': {'type': 'string', 'description': 'closest|aligned|anti_aligned', 'default': 'closest'}, 'unit': {'type': 'string', 'description': 'Unit (mm, inch, m)'}}, 'required': ['mate_type', 'component1', 'x1', 'y1', 'z1', 'component2', 'x2', 'y2', 'z2']}
        ),
        Tool(
            name="create_drawing",
            description="Create a drawing with front/top/right views (3rd angle) of a saved part or assembly (defaults to the active document), optionally importing model dimensions. Export with export_file('...pdf').",
            inputSchema={'type': 'object', 'properties': {'model_path': {'type': 'string', 'description': 'Saved .SLDPRT/.SLDASM; default = active document'}, 'scale': {'type': 'number', 'description': 'View scale, e.g. 1 or 0.5'}, 'insert_dimensions': {'type': 'boolean', 'default': True}, 'template': {'type': 'string', 'description': 'Optional .DRWDOT path'}}, 'required': []}
        ),
        Tool(
            name='analyze_part',
            description='Summarize a part for drawing: overall size, outer diameter, and hole groups (count, size, thru/blind, counterbore, bolt circle, centers, ready-made callout text). Defaults to the active part.',
            inputSchema={'type': 'object', 'properties': {'model_path': {'type': 'string', 'description': 'Saved part path; default = active document'}, 'unit': {'type': 'string', 'description': 'Unit for model points (mm, inch, m)'}}, 'required': []}
        ),
        Tool(
            name='create_detailed_drawing',
            description='Create a machinist-style drawing of a part. Recognises real holes (Hole Wizard holes get SolidWorks hole callouts with thread class, counterbore/countersink and counts), slots, pockets (depth), fillets and rounds (grouped radius callouts), chamfers, bolt circles and turned parts. Prismatic parts: main view chosen by features, the side view(s) that actually show something (top/bottom/left/right), ordinate dimensions from the lower-left datum for every hole, slot centre, pocket wall and step, depth dimensions in the side view. Turned parts: profile view with every diameter and ordinate lengths from one end, end view for bores/keyways/end holes, cross holes located. Scale and layout automatic (callouts in a column next to their targets, isometric if there is room, notes lower left), title block and revision. Always export a PDF and look at it; refine with the drawing edit tools.',
            inputSchema={'type': 'object', 'properties': {'model_path': {'type': 'string', 'description': 'Saved part path; default = active document'}, 'scale': {'type': 'number', 'description': 'Force a scale, e.g. 0.5; default = largest that fits'}, 'include_isometric': {'description': "'auto' (default: added when there is room), true or false"}, 'include_side_view': {'type': 'string', 'description': 'auto (keep only side views that add information), true or false', 'default': 'auto'}, 'notes': {'type': 'string', 'description': 'Notes separated by | (numbered and wrapped automatically)'}, 'revision_description': {'type': 'string', 'description': 'Description for the revision row'}, 'template': {'type': 'string', 'description': 'Optional .DRWDOT path'}, 'drawn_by': {'type': 'string', 'description': 'DRAWN BY'}, 'drawn_date': {'type': 'string', 'description': 'DRAWN DATE'}, 'description': {'type': 'string', 'description': 'DESCRIPTION'}, 'material': {'type': 'string', 'description': 'MATERIAL'}, 'stock_size': {'type': 'string', 'description': 'STOCK SIZE'}, 'sponsor': {'type': 'string', 'description': 'SPONSOR'}, 'project': {'type': 'string', 'description': 'PROJECT'}, 'part_number': {'type': 'string', 'description': 'PN'}, 'revision': {'type': 'string', 'description': 'REV'}, 'tolerance_x': {'type': 'string', 'description': "X.X tolerance value, e.g. '.1'"}, 'check': {'type': 'boolean', 'description': 'Run fix_drawing at the end (centre marks, overlapping text) and report the rule-check score (default true)'}, 'standard_note': {'type': 'boolean', 'description': 'Add note 1 INTERPRET DIMENSIONS AND TOLERANCES PER ASME Y14.5-2018 (default true)'}, 'dimension_style': {'type': 'string', 'enum': ['plan', 'baseline', 'chain', 'ordinate'], 'description': 'plan (default): the dimension planner with the house style (datums, one size and location per feature, nearest-side rows); baseline: linear dimensions with arrows from a datum edge, stacked in rows; chain: feature to feature plus an overall reference dimension (only where tolerance stack-up does not matter); ordinate: compact ordinate rows'}, 'datums': {'description': 'plan style only: which faces are datums A, B, C, as sides of the part in model axes, e.g. {"A": "-z", "B": "+x"} (B on the +x side: a right-hand stop) or {"B": {"axis": "x", "level_mm": 12}}; also "A=-z, B=+x". Locations are measured from these faces. Default: the planner chooses, and returns its open choices in data.datum_questions'}}, 'required': []}
        ),
        Tool(
            name='list_drawing_items',
            description='List views (with outlines), dimensions and notes on the active drawing, with names, text and sheet positions in mm.',
            inputSchema={'type': 'object', 'properties': {}, 'required': []}
        ),
        Tool(
            name='add_drawing_dimension',
            description='Add a dimension in a drawing view. kind: diameter, radius, horizontal, vertical or aligned. Edges are picked nearest to MODEL points (part coordinates); text_x/text_y are sheet mm. Optional precision, tolerance (+/-) and prefix/suffix/below text.',
            inputSchema={'type': 'object', 'properties': {'kind': {'type': 'string', 'description': 'diameter|radius|horizontal|vertical|aligned'}, 'x1': {'type': 'number'}, 'y1': {'type': 'number'}, 'z1': {'type': 'number'}, 'x2': {'type': 'number'}, 'y2': {'type': 'number'}, 'z2': {'type': 'number'}, 'text_x': {'type': 'number', 'description': 'Sheet mm'}, 'text_y': {'type': 'number', 'description': 'Sheet mm'}, 'view': {'type': 'string', 'description': "View name, e.g. 'Drawing View1' (default: first view)"}, 'precision': {'type': 'integer'}, 'tol_plus': {'type': 'number'}, 'tol_minus': {'type': 'number'}, 'prefix': {'type': 'string', 'description': 'e.g. 4X '}, 'suffix': {'type': 'string', 'description': 'e.g.  THRU'}, 'below': {'type': 'string', 'description': 'Text under the value, e.g. SEE NOTE 2'}, 'unit': {'type': 'string', 'description': 'Unit for model points (mm, inch, m)'}}, 'required': ['kind', 'x1', 'y1', 'z1', 'text_x', 'text_y']}
        ),
        Tool(
            name='edit_drawing_dimension',
            description='Change an existing dimension: precision, bilateral tolerance (tol_plus/tol_minus in the model unit), prefix/suffix/above/below text, or move its text (sheet mm). Names from list_drawing_items, e.g. RD3@Drawing View1.',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string', 'description': 'Dimension name'}, 'precision': {'type': 'integer'}, 'tol_plus': {'type': 'number'}, 'tol_minus': {'type': 'number'}, 'prefix': {'type': 'string', 'description': 'Prefix'}, 'suffix': {'type': 'string', 'description': 'Suffix'}, 'above': {'type': 'string', 'description': 'Text above'}, 'below': {'type': 'string', 'description': 'Text below'}, 'text_x': {'type': 'number'}, 'text_y': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'Unit for model points (mm, inch, m)'}}, 'required': ['name']}
        ),
        Tool(
            name='add_drawing_note',
            description='Add a note at sheet x, y (mm), optionally with a leader to the edge nearest a model point in a view. Use Ø for the diameter symbol and \\n for new lines.',
            inputSchema={'type': 'object', 'properties': {'text': {'type': 'string', 'description': 'Note text'}, 'x': {'type': 'number'}, 'y': {'type': 'number'}, 'view': {'type': 'string', 'description': "View name, e.g. 'Drawing View1' (default: first view)"}, 'leader_x': {'type': 'number'}, 'leader_y': {'type': 'number'}, 'leader_z': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'Unit for model points (mm, inch, m)'}}, 'required': ['text', 'x', 'y']}
        ),
        Tool(
            name='move_drawing_item',
            description='Move a dimension or note (name from list_drawing_items) or a view (by view name, position = view center) to sheet x, y in mm.',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string', 'description': 'Item name'}, 'x': {'type': 'number'}, 'y': {'type': 'number'}}, 'required': ['name', 'x', 'y']}
        ),
        Tool(
            name='delete_drawing_item',
            description='Delete a dimension or note from the active drawing by name.',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string', 'description': 'Item name'}}, 'required': ['name']}
        ),
        Tool(
            name='add_centerline_circle',
            description='Draw a centerline-style circle (e.g. a bolt circle) in a drawing view, centered on a model point.',
            inputSchema={'type': 'object', 'properties': {'diameter': {'type': 'number'}, 'x': {'type': 'number', 'default': 0}, 'y': {'type': 'number', 'default': 0}, 'z': {'type': 'number', 'default': 0}, 'view': {'type': 'string', 'description': "View name, e.g. 'Drawing View1' (default: first view)"}, 'unit': {'type': 'string', 'description': 'Unit for model points (mm, inch, m)'}}, 'required': ['diameter']}
        ),
        Tool(
            name='add_section_view',
            description='Create a section view cut along the line between two MODEL points (the line must cross the part in that view), placed at sheet x, y (mm).',
            inputSchema={'type': 'object', 'properties': {'x1': {'type': 'number'}, 'y1': {'type': 'number'}, 'z1': {'type': 'number'}, 'x2': {'type': 'number'}, 'y2': {'type': 'number'}, 'z2': {'type': 'number'}, 'x': {'type': 'number'}, 'y': {'type': 'number'}, 'view': {'type': 'string', 'description': "View name, e.g. 'Drawing View1' (default: first view)"}, 'label': {'type': 'string', 'description': 'Section label', 'default': 'A'}, 'unit': {'type': 'string', 'description': 'Unit for model points (mm, inch, m)'}}, 'required': ['x1', 'y1', 'z1', 'x2', 'y2', 'z2', 'x', 'y']}
        ),
        Tool(
            name='set_title_block',
            description='Fill title block fields on the active drawing.',
            inputSchema={'type': 'object', 'properties': {'drawn_by': {'type': 'string', 'description': 'DRAWN BY'}, 'drawn_date': {'type': 'string', 'description': 'DRAWN DATE'}, 'description': {'type': 'string', 'description': 'DESCRIPTION'}, 'material': {'type': 'string', 'description': 'MATERIAL'}, 'stock_size': {'type': 'string', 'description': 'STOCK SIZE'}, 'sponsor': {'type': 'string', 'description': 'SPONSOR'}, 'project': {'type': 'string', 'description': 'PROJECT'}, 'part_number': {'type': 'string', 'description': 'PN'}, 'revision': {'type': 'string', 'description': 'REV'}, 'tolerance_x': {'type': 'string', 'description': "X.X tolerance value, e.g. '.1'"}}, 'required': []}
        ),
        Tool(
            name='add_revision',
            description='Add a row to the revision table (date filled automatically) and set the REV field.',
            inputSchema={'type': 'object', 'properties': {'revision': {'type': 'string', 'description': 'e.g. B'}, 'description': {'type': 'string', 'description': 'What changed', 'default': ''}}, 'required': ['revision']}
        ),
        Tool(
            name="capture_view",
            description="Save PNG image(s) of a part, assembly or drawing so Claude can look at the model: standard orientations, optionally zoomed on one assembly component, tiled into a labeled grid. The user's view angle, zoom, pan and active window are restored afterwards; nothing in the document is changed. To view the result, stage the returned PNG (grid if present) and read it.",
            inputSchema={'type': 'object', 'properties': {'document': {'type': 'string', 'description': "Title or path of the document (default: active). A saved file that isn't open is opened and closed again."}, 'views': {'type': 'string', 'default': 'isometric', 'description': "Comma list: front, back, left, right, top, bottom, isometric, trimetric, dimetric, current; or 'standard' (front, top, right, isometric). Ignored for drawings."}, 'focus': {'type': 'string', 'description': "Assembly only: component to zoom in on, e.g. 'Drill Plate-1' or 'Drill Plate'."}, 'zoom_to_fit': {'type': 'boolean', 'default': True, 'description': 'Frame the visible model (measured, ignores hidden far-away geometry).'}, 'grid': {'type': 'boolean', 'default': True, 'description': 'With several views, also tile them into one labeled image.'}, 'output_path': {'type': 'string', 'description': 'Optional .png path; default is the captures folder in the solidworks-mcp repo.'}, 'restore': {'type': 'boolean', 'default': True, 'description': "Put the user's view and active window back afterwards."}, 'overwrite': {'type': 'boolean', 'default': False, 'description': 'Allow replacing image files that already exist (only if the user said so)'}}, 'required': []}
        ),
        Tool(
            name='list_dimensions',
            description='List the dimensions driving a part or assembly (feature + sketch dimensions) with names like D1@Boss-Extrude1, values in mm/deg/count, and any equation controlling each. Use before set_dimension.',
            inputSchema={'type': 'object', 'properties': {'document': {'type': 'string', 'description': "Title or path of the document (default: active). A saved file that isn't open is opened."}, 'feature': {'type': 'string', 'description': "Only features whose name contains this text, e.g. 'Extrude' or 'Sketch1'."}}, 'required': []}
        ),
        Tool(
            name='set_dimension',
            description='Change one existing dimension and rebuild: mm for lengths, degrees for angles, plain number for pattern counts. Reports old/new value, volume change and any rebuild errors. Does not save. Dimensions controlled by an equation must be changed with set_equation.',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string', 'description': 'Dimension name from list_dimensions, e.g. D1@Boss-Extrude1 or D2@Sketch1.'}, 'value': {'type': 'number', 'description': 'New value (mm, deg or count).'}, 'document': {'type': 'string', 'description': "Title or path of the document (default: active). A saved file that isn't open is opened."}, 'all_configurations': {'type': 'boolean', 'default': False, 'description': 'Apply to every configuration instead of only the active one.'}}, 'required': ['name', 'value']}
        ),
        Tool(
            name='list_equations',
            description='List global variables and equations of a part or assembly, plus the current mm/deg value of each dimension an equation drives.',
            inputSchema={'type': 'object', 'properties': {'document': {'type': 'string', 'description': "Title or path of the document (default: active). A saved file that isn't open is opened."}}, 'required': []}
        ),
        Tool(
            name='set_equation',
            description='Add, change or remove a global variable or a dimension equation, then rebuild. Examples: name=\'Thickness\', expression=\'8mm\'; name=\'D1@Boss-Extrude1\', expression=\'"Thickness"\'; name=\'D1@Boss-Extrude2\', expression=\'"Thickness" * 2\'. Quote names of variables/dimensions inside the expression. Give units (mm, deg); a plain number for a dimension gets mm/deg added automatically. Does not save.',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string', 'description': 'Global variable name, or dimension name like D1@Boss-Extrude1.'}, 'expression': {'type': 'string', 'description': 'Right-hand side, e.g. 8mm, 30deg, "Thickness" * 2 + 1mm.'}, 'document': {'type': 'string', 'description': "Title or path of the document (default: active). A saved file that isn't open is opened."}, 'remove': {'type': 'boolean', 'default': False, 'description': 'Delete the equation/variable with this name instead.'}}, 'required': ['name']}
        ),
        Tool(
            name='measure_distance',
            description='Minimum distance (mm) between two components of an assembly; 0 means touching or overlapping. Component names can be full (Drill Plate Assembly-1/Drill Shaft-1), instance (Drill Shaft-1) or base names. Read-only.',
            inputSchema={'type': 'object', 'properties': {'component1': {'type': 'string', 'description': 'First component.'}, 'component2': {'type': 'string', 'description': 'Second component.'}, 'document': {'type': 'string', 'description': 'Assembly title or path (default: active document).'}}, 'required': ['component1', 'component2']}
        ),
        Tool(
            name='check_interference',
            description='Run SolidWorks interference detection on an assembly. Returns interfering component pairs with overlap volume (mm^3), largest first. Read-only.',
            inputSchema={'type': 'object', 'properties': {'document': {'type': 'string', 'description': 'Assembly title or path (default: active document).'}, 'component': {'type': 'string', 'description': 'Only report pairs involving components whose name contains this text.'}, 'include_coincident': {'type': 'boolean', 'default': False, 'description': 'Count face-to-face contact as interference.'}, 'subassemblies_as_components': {'type': 'boolean', 'default': False, 'description': 'Ignore interferences inside subassemblies.'}, 'max_results': {'type': 'integer', 'default': 50}}, 'required': []}
        ),
        Tool(
            name='check_clearance',
            description='Find pairs of parts in an assembly that are closer than a minimum clearance (mm) without touching, e.g. to check a moving part or a 3 mm gap rule. Also lists touching/overlapping pairs. Hidden and suppressed parts are skipped. Read-only.',
            inputSchema={'type': 'object', 'properties': {'min_clearance': {'type': 'number', 'description': 'Required clearance in mm.'}, 'document': {'type': 'string', 'description': 'Assembly title or path (default: active document).'}, 'component': {'type': 'string', 'description': 'Only check pairs involving this component (part or subassembly).'}, 'include_hidden': {'type': 'boolean', 'default': False}, 'max_pairs': {'type': 'integer', 'default': 400, 'description': 'Safety cap on pairs measured.'}}, 'required': ['min_clearance']}
        ),
        Tool(
            name="hole_wizard",
            description="Hole Wizard: standard tapped, clearance, counterbore, countersink or drill-size holes from SolidWorks' own tables, on any flat face of the active part, at one or many exact locations in one feature. Reports the resulting diameters/depths and volume removed. Does not save. For a custom diameter that isn't a standard size, use add_custom_hole instead.",
            inputSchema={'type': 'object', 'properties': {'hole_type': {'type': 'string', 'enum': ['tapped', 'clearance', 'counterbore', 'countersink', 'drill'], 'description': 'tapped = threaded (tap drill + cosmetic thread); clearance = plain hole sized for a screw; counterbore/countersink sized for a screw head; drill = a standard drill size.'}, 'size': {'type': 'string', 'description': 'Tapped: M6, M8x1.25, 1/4-20, #10-32. Clearance/counterbore/countersink: M5, 1/4, #10. Drill: 6.8 (mm), 1/4, #7, F.'}, 'locations': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}, 'minItems': 3, 'maxItems': 3}, 'description': 'Hole centers as [x, y, z] MODEL coordinates in mm, all on the same flat face (top, side, end or bottom). Placed exactly at these points.'}, 'end': {'type': 'string', 'enum': ['through', 'blind'], 'default': 'through'}, 'depth': {'type': 'number', 'description': 'Blind depth in mm. For tapped holes this is the THREAD depth; the drill goes 3 pitches deeper unless drill_depth is given.'}, 'drill_depth': {'type': 'number', 'description': 'Tapped blind holes only: tap drill depth in mm.'}, 'standard': {'type': 'string', 'description': 'Hole standard, default ANSI Metric for M sizes and mm drills, else ANSI Inch. Others: ISO, DIN, JIS, BSI, GB, AS, ...'}, 'fastener': {'type': 'string', 'description': "Counterbore/countersink screw type, e.g. 'socket head cap' (default), 'hex bolt', 'button', 'pan', 'flat socket'."}, 'fit': {'type': 'string', 'enum': ['close', 'normal', 'loose'], 'default': 'normal', 'description': 'Screw clearance fit (clearance, counterbore, countersink).'}, 'cosmetic_thread': {'type': 'boolean', 'default': True}}, 'required': ['hole_type', 'size', 'locations']}
        ),
        Tool(
            name='get_selection',
            description="Read what the user has selected in SolidWorks right now (faces, edges, vertices, features, components, dimensions, sketch points, planes) with geometry in mm: face normal/facing direction, a point on the face, hole vs boss diameter and axis, edge endpoints/length/circle centre, dimension names and values. Use when the user says 'this face', 'here', 'the selected ...'. In assemblies, face/edge geometry is in the component's own part coordinates (what part tools like hole_wizard need) and the click point is also given in assembly coordinates.",
            inputSchema={'type': 'object', 'properties': {'max_items': {'type': 'integer', 'default': 50}}, 'required': []}
        ),
        Tool(
            name='suggest_parameters',
            description='Find dimensions that share the same value (e.g. five 3 mm walls) as candidates for one named global variable. Read-only. Review the groups before linking: equal values can be coincidence. Shows which feature uses each sketch dimension.',
            inputSchema={'type': 'object', 'properties': {'document': {'type': 'string', 'description': 'Title or path of the document (default: active).'}, 'include_single': {'type': 'boolean', 'default': False, 'description': 'Also list one-off dimensions (to expose key sizes like plate width as variables).'}, 'ignore_values': {'type': 'array', 'items': {'type': 'number'}, 'description': 'Values (mm/deg) to leave out.'}}, 'required': []}
        ),
        Tool(
            name='create_parameters',
            description='Create named global variables and link dimensions to them, e.g. Wall_Thickness = 3mm driving four dimensions. Checks that the geometry is unchanged (same volume, no rebuild errors) and rolls everything back otherwise, unless allow_change=true. Change a variable later with set_equation. Does not save.',
            inputSchema={'type': 'object', 'properties': {'parameters': {'type': 'array', 'items': {'type': 'object', 'properties': {'name': {'type': 'string', 'description': 'Variable name, e.g. Wall_Thickness'}, 'dimensions': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Dimension names like D1@Boss-Extrude1, D2@Sketch3'}, 'value': {'type': 'string', 'description': 'Optional value/expression, e.g. 3mm or "Plate_Width" - 20mm. Default: the dimensions\' current value.'}}, 'required': ['name', 'dimensions']}}, 'document': {'type': 'string', 'description': 'Title or path of the document (default: active).'}, 'allow_change': {'type': 'boolean', 'default': False}}, 'required': ['parameters']}
        ),
        Tool(
            name='describe_features',
            description='Feature tree with what each feature is: type (base/boss/cut extrude, fillet, hole...), its sketch contents (lines, arcs, circle diameters), dimensions and where its faces are. Use with capture_view before renaming features.',
            inputSchema={'type': 'object', 'properties': {'document': {'type': 'string', 'description': 'Title or path of the document (default: active).'}, 'include_sketches': {'type': 'boolean', 'default': False}}, 'required': []}
        ),
        Tool(
            name='rename_features',
            description='Rename features to meaningful names, e.g. {"Boss-Extrude1": "Base Plate", "Cut-Extrude3": "Motor Mount Holes"}. Equations and dimension names follow automatically. Does not save.',
            inputSchema={'type': 'object', 'properties': {'renames': {'type': 'object', 'additionalProperties': {'type': 'string'}}, 'document': {'type': 'string', 'description': 'Title or path of the document (default: active).'}}, 'required': ['renames']}
        ),
        Tool(
            name='bulk_edit_features',
            description="Set one dimension on every feature of a type at once, e.g. all fillets to 2 mm (feature_type='fillet', value=2), all chamfers, all boss extrude depths. dimension defaults to D1 (fillet radius, chamfer size, extrude depth). Features controlled by equations are skipped. Does not save.",
            inputSchema={'type': 'object', 'properties': {'feature_type': {'type': 'string', 'description': 'fillet, chamfer, boss extrude, cut extrude, base extrude, linear pattern, ...'}, 'value': {'type': 'number', 'description': 'New value (mm, deg or count)'}, 'dimension': {'type': 'string', 'default': 'D1'}, 'name_contains': {'type': 'string', 'description': 'Only features whose name contains this text.'}, 'document': {'type': 'string', 'description': 'Title or path of the document (default: active).'}}, 'required': ['feature_type', 'value']}
        ),
        Tool(
            name='fillet_edges_by_type',
            description="Fillet every concave (internal) edge of the active part in one feature, or every convex (external) edge, or all. Optionally only edges touching one feature's faces. dry_run lists the edges first.",
            inputSchema={'type': 'object', 'properties': {'radius': {'type': 'number', 'description': 'mm'}, 'which': {'type': 'string', 'enum': ['concave', 'convex', 'all'], 'default': 'concave'}, 'feature': {'type': 'string', 'description': "Only edges on faces of this feature, e.g. 'Boss-Extrude2'."}, 'dry_run': {'type': 'boolean', 'default': False}, 'document': {'type': 'string', 'description': 'Title or path of the document (default: active).'}}, 'required': ['radius']}
        ),
        Tool(
            name='snapshot_model',
            description="Record the model's current state (features, dimensions, equations, mass properties, isometric picture) so changes can be reviewed with compare_to_snapshot. Take one before any multi-step edit.",
            inputSchema={'type': 'object', 'properties': {'label': {'type': 'string'}, 'document': {'type': 'string', 'description': 'Title or path of the document (default: active).'}, 'capture': {'type': 'boolean', 'default': True}}, 'required': []}
        ),
        Tool(
            name='compare_to_snapshot',
            description='Before/after review against a snapshot (default: the latest for this document): features added/removed/renamed/suppressed, dimensions changed, equations added/removed, volume/area/mass/centre-of-mass/bounding-box change, new rebuild errors, and a side-by-side BEFORE/AFTER image to stage and look at.',
            inputSchema={'type': 'object', 'properties': {'snapshot': {'type': 'string', 'description': 'Snapshot id from snapshot_model'}, 'document': {'type': 'string', 'description': 'Title or path of the document (default: active).'}, 'capture': {'type': 'boolean', 'default': True}}, 'required': []}
        ),
        Tool(
            name='fully_define_sketch',
            description="Fully define a sketch the way an engineer would: rectangle width/height (centred rectangles tied to the origin), one diameter per circle size with Equal relations for the rest, arc radii, merged corners, horizontal/vertical lines, tangent arc joins, then SolidWorks' Fully Define for positions. Geometry must not move (checked). Works on the sketch being edited or a named sketch (e.g. 'Sketch3') of an existing part; existing dimensions are kept. Sketches made by the tools are defined automatically when extruded/cut/revolved and Hole Wizard positions are dimensioned automatically. Does not save.",
            inputSchema={'type': 'object', 'properties': {'sketch': {'type': 'string', 'description': 'Sketch name; omit for the sketch being edited.'}, 'document': {'type': 'string', 'description': 'Part title or path (default: active).'}, 'smart': {'type': 'boolean', 'description': 'Add size dimensions before Fully Define. Default: only for sketches without dimensions.'}}, 'required': []}
        ),
        Tool(
            name='check_fully_defined',
            description='List every sketch in a part with its status (fully / under / over defined), its dimension count and the feature that uses it. Read-only. Use before handing in or sharing a part.',
            inputSchema={'type': 'object', 'properties': {'document': {'type': 'string', 'description': 'Part title or path (default: active).'}}, 'required': []}
        ),
        Tool(
            name='create_tube_frame',
            description="Tube-frame weldment from centre-line segments: builds the 3D layout, structural members of round / square / rectangular tube (or a SolidWorks library profile), mitred corners where members meet end to end (closed loops are one mitred group automatically), other members trimmed/coped against them, material, and the cut list (lengths, end angles, quantities). Creates a new part by default. Inch sizes by default (e.g. round '1.5 x 0.065', square '1 x 0.065', rect '2 x 1 x 0.083'); write 'mm' for metric. Does not save unless save_path.",
            inputSchema={'type': 'object', 'properties': {'segments': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}}}, 'description': '[[[x1,y1,z1],[x2,y2,z2]], ...] centre lines in `unit`, model coordinates (Y up).'}, 'profile': {'type': 'string', 'default': 'round', 'description': "round | square | rect | library profile like 'ansi inch/pipe' or 'ansi inch/square tube'"}, 'size': {'type': 'string', 'default': '1.5 x 0.065', 'description': "round: 'OD x wall'; square: 'side x wall'; rect: 'w x h x wall'; library: configuration name e.g. '1.0 sch 40'"}, 'unit': {'type': 'string', 'enum': ['in', 'mm'], 'default': 'in'}, 'groups': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'integer'}}, 'description': 'Optional segment-index groups (each a simple chain/loop); default is automatic.'}, 'corner': {'type': 'string', 'enum': ['miter', 'butt1', 'butt2'], 'default': 'miter'}, 'material': {'type': 'string', 'description': "Exact SOLIDWORKS name, e.g. 'AISI 4130 Steel, normalized at 870C', 'AISI 1020', '6061-T6 (SS)'"}, 'new_part': {'type': 'boolean', 'default': True}, 'save_path': {'type': 'string'}}, 'required': ['segments']}
        ),
        Tool(
            name='get_cut_list',
            description='Weldment cut list of a part: each distinct member with length (in and mm), end angles, quantity, description; plus total tube length.',
            inputSchema={'type': 'object', 'properties': {'document': {'type': 'string'}}, 'required': []}
        ),
        Tool(
            name='dfm_check',
            description="Design-for-manufacturing check of the active part for 3-axis milling (sharp inside corners, small radii vs end mills, deep pockets, hole depth/diameter, thin walls, angled faces, setups), lathe (off-axis features, deep bores, narrow grooves, slenderness), waterjet/laser plate (straight-through only, holes/slots/webs vs thickness) or FDM printing (best orientation, overhangs > 45 deg, bridges, thin walls, small/horizontal holes, build volume). Each issue has severity, why, a fix and a location; problem faces get selected in SolidWorks. Includes the process's design rules to follow when building.",
            inputSchema={'type': 'object', 'properties': {'process': {'type': 'string', 'default': 'mill', 'description': 'mill | lathe | plate | fdm | all, or a comma list'}, 'document': {'type': 'string'}, 'highlight': {'type': 'boolean', 'default': True}, 'params': {'type': 'object', 'description': "Override thresholds, e.g. {'min_inside_radius_mm': 3, 'min_wall_mm': 1.5, 'build_volume_mm': [220,220,250]}"}, 'build_direction': {'type': 'string', 'description': "FDM only: force the 'up' direction (+X,-X,+Y,-Y,+Z,-Z); default picks the best"}}, 'required': []}
        ),
        Tool(
            name='create_assembly_drawing',
            description='Assembly drawing of a saved assembly: isometric (optionally exploded) view scaled to fit, bill of materials (item, part number, description, material, qty) above the title block, numbered balloons matching the BOM, title block fields; saves .SLDDRW next to the assembly and a PDF to check (stage and read it).',
            inputSchema={'type': 'object', 'properties': {'assembly': {'type': 'string', 'description': 'Path or title (default: active)'}, 'exploded': {'type': 'boolean', 'default': False}, 'bom_type': {'type': 'string', 'enum': ['parts', 'top', 'indented'], 'default': 'parts'}, 'material_column': {'type': 'boolean', 'default': True}, 'balloons': {'type': 'boolean', 'default': True}, 'scale': {'type': 'number'}, 'save_path': {'type': 'string'}, 'pdf': {'type': 'boolean', 'default': True}, 'drawn_by': {'type': 'string'}, 'drawn_date': {'type': 'string'}, 'description': {'type': 'string'}, 'project': {'type': 'string'}, 'revision': {'type': 'string'}}, 'required': []}
        ),
        Tool(
            name='insert_fasteners',
            description="Put screws into a component's Hole Wizard holes in the active assembly, sized from each hole (M5 tapped -> M5 socket head cap screw), standard length (tapped: fits the thread; through/counterbore: passes through + washer/nut + 2 threads), optional washers and nuts on the far side, all mated (concentric + seated on the face or counterbore floor). Generated parts are cached in <repo>/fasteners/library with Description/PartNumber/Material for the BOM; mcmaster_pn uses a downloaded model from fasteners/mcmaster/<pn>.SLDPRT if present, else tags generated stand-ins with that part number. Does not save.",
            inputSchema={'type': 'object', 'properties': {'component': {'type': 'string', 'description': "Component with the holes, e.g. 'Base Plate-1'"}, 'hole_feature': {'type': 'string', 'description': 'Only this Hole Wizard feature'}, 'length': {'type': 'number', 'description': 'Screw length mm (override)'}, 'washer': {'type': 'boolean', 'default': False}, 'nut': {'type': 'boolean', 'description': 'Default: nuts for through clearance/counterbore holes'}, 'source': {'type': 'string', 'enum': ['generated', 'toolbox', 'mcmaster'], 'default': 'generated'}, 'mcmaster_pn': {'type': 'string'}}, 'required': ['component']}
        ),
        Tool(
            name='draw_spline',
            description='Draw a spline through points in the active sketch (sweep paths, free-form outlines).',
            inputSchema={'type': 'object', 'properties': {'points': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}}, 'description': '[[x, y], ...] sketch coordinates'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['points']}
        ),
        Tool(
            name='sweep',
            description='Sweep a closed profile sketch along a path sketch (open chain of lines, arcs, splines). Give diameter instead of a profile for a round bar or pipe (circle made perpendicular to the path). Defaults: path = last sketch, profile = the sketch before it. Returns volume and bounding box.',
            inputSchema={'type': 'object', 'properties': {'path_sketch': {'type': 'string'}, 'profile_sketch': {'type': 'string'}, 'diameter': {'type': 'number', 'description': 'Round profile diameter'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': []}
        ),
        Tool(
            name='loft',
            description='Loft a solid through 2+ closed sketches in order (each on its own plane, e.g. offset planes from create_ref_plane). Returns volume and bounding box.',
            inputSchema={'type': 'object', 'properties': {'sketches': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Sketch names in order'}, 'count': {'type': 'integer', 'description': 'Or: use the last N sketches'}}, 'required': []}
        ),
        Tool(
            name='list_configurations',
            description="List the active document's configurations and which is active.",
            inputSchema={'type': 'object', 'properties': {}, 'required': []}
        ),
        Tool(
            name='add_configuration',
            description='Add a configuration (copy of the active one) and make it active.',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}, 'activate': {'type': 'boolean', 'default': True}}, 'required': ['name']}
        ),
        Tool(
            name='activate_configuration',
            description='Make a configuration active; returns volume and bounding box in it.',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}}, 'required': ['name']}
        ),
        Tool(
            name='suppress_feature',
            description="Suppress or unsuppress a feature in the active configuration, a named one, or 'all'.",
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}, 'suppress': {'type': 'boolean', 'default': True}, 'configuration': {'type': 'string', 'description': "Configuration name or 'all' (default: active)"}}, 'required': ['name']}
        ),
        Tool(
            name='create_base_flange',
            description='Sheet-metal base flange from a sketch (default: the last one): a closed sketch makes a flat plate, an open profile (L, U, Z) is extruded by depth. Makes the part sheet metal. Returns volume and box.',
            inputSchema={'type': 'object', 'properties': {'thickness': {'type': 'number'}, 'bend_radius': {'type': 'number', 'description': 'Inside bend radius'}, 'k_factor': {'type': 'number', 'default': 0.5}, 'depth': {'type': 'number', 'description': 'Open profiles only'}, 'sketch': {'type': 'string'}, 'reverse': {'type': 'boolean', 'default': False}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['thickness', 'bend_radius']}
        ),
        Tool(
            name='add_edge_flange',
            description="Edge flange off the sheet-metal edge nearest (x, y, z): full edge width, length from the edge, sheet's bend radius unless given.",
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'z': {'type': 'number'}, 'length': {'type': 'number'}, 'angle': {'type': 'number', 'default': 90}, 'bend_radius': {'type': 'number'}, 'flip': {'type': 'boolean', 'default': False}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y', 'z', 'length']}
        ),
        Tool(
            name='set_flat_pattern',
            description='Flatten a sheet-metal part (flat=true) or fold it back; reports the flat blank size.',
            inputSchema={'type': 'object', 'properties': {'flat': {'type': 'boolean', 'default': True}}, 'required': []}
        ),
        Tool(
            name='add_gtol',
            description="GD&T feature control frame on the active drawing: position, flatness, perpendicularity, parallelism, profile_surface or concentricity, with tolerance, optional diameter zone, MMC/LMC and up to 3 datums. Hang it under a dimension (dimension='RD1@Drawing View1'), give it a leader to the visible edge nearest a MODEL point (view + leader_x/y/z), or place it free at sheet x, y mm. Values are read back.",
            inputSchema={'type': 'object', 'properties': {'characteristic': {'type': 'string'}, 'tolerance': {'type': 'number'}, 'x': {'type': 'number'}, 'y': {'type': 'number'}, 'datums': {'type': 'array', 'items': {'type': 'string'}}, 'diameter_zone': {'type': 'boolean', 'default': False}, 'material_condition': {'type': 'string', 'enum': ['none', 'mmc', 'lmc'], 'default': 'none'}, 'dimension': {'type': 'string'}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items)'}, 'leader_x': {'type': 'number'}, 'leader_y': {'type': 'number'}, 'leader_z': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['characteristic', 'tolerance']}
        ),
        Tool(
            name='add_datum_tag',
            description='Datum feature symbol (A, B, C...) on the visible edge nearest a MODEL point in a drawing view; symbol placed at sheet x, y mm.',
            inputSchema={'type': 'object', 'properties': {'label': {'type': 'string'}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items)'}, 'leader_x': {'type': 'number'}, 'leader_y': {'type': 'number'}, 'leader_z': {'type': 'number'}, 'x': {'type': 'number'}, 'y': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['label', 'view', 'leader_x', 'leader_y', 'leader_z']}
        ),
        Tool(
            name='add_surface_finish',
            description="Surface finish symbol with a leader to the visible edge nearest a MODEL point in a view, at sheet x, y mm. roughness text e.g. '1.6' or '63'.",
            inputSchema={'type': 'object', 'properties': {'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items)'}, 'leader_x': {'type': 'number'}, 'leader_y': {'type': 'number'}, 'leader_z': {'type': 'number'}, 'x': {'type': 'number'}, 'y': {'type': 'number'}, 'roughness': {'type': 'string'}, 'symbol': {'type': 'string', 'enum': ['basic', 'machining_required', 'machining_prohibited'], 'default': 'machining_required'}, 'lay': {'type': 'string', 'default': 'none'}, 'method': {'type': 'string'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['view', 'leader_x', 'leader_y', 'leader_z', 'x', 'y']}
        ),
        Tool(
            name='cut_sweep',
            description="Cut a closed profile sketch along a path sketch (grooves, O-ring glands, bores). Defaults: path = last sketch, profile = the one before. The path must leave the profile's plane. Returns volume.",
            inputSchema={'type': 'object', 'properties': {'path_sketch': {'type': 'string'}, 'profile_sketch': {'type': 'string'}}, 'required': []}
        ),
        Tool(
            name='cut_loft',
            description='Cut a loft through 2+ closed sketches on different planes (tapered pockets/bores). Give sketch names in order or count = the last N sketches. Returns volume.',
            inputSchema={'type': 'object', 'properties': {'sketches': {'type': 'array', 'items': {'type': 'string'}}, 'count': {'type': 'integer'}}, 'required': []}
        ),
        Tool(
            name='add_rib',
            description='Rib from an open sketch (usually one line between two walls), thickness centred (both_sides) or to one side. flip_material if it grows away from the part. Returns volume.',
            inputSchema={'type': 'object', 'properties': {'thickness': {'type': 'number'}, 'sketch': {'type': 'string'}, 'both_sides': {'type': 'boolean', 'default': True}, 'flip_material': {'type': 'boolean', 'default': False}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['thickness']}
        ),
        Tool(
            name='add_draft',
            description='Draft (degrees) on faces picked by points, about a neutral face (point) or plane name. outward flips the direction. Returns volume change.',
            inputSchema={'type': 'object', 'properties': {'angle': {'type': 'number'}, 'neutral': {'description': '[x, y, z] on the neutral face, or a plane name'}, 'faces': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}, 'description': '[x, y, z]'}}, 'outward': {'type': 'boolean', 'default': False}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['angle', 'neutral', 'faces']}
        ),
        Tool(
            name='draw_slot',
            description='Straight slot in the active sketch between two arc centres, total width.',
            inputSchema={'type': 'object', 'properties': {'x1': {'type': 'number'}, 'y1': {'type': 'number'}, 'x2': {'type': 'number'}, 'y2': {'type': 'number'}, 'width': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x1', 'y1', 'x2', 'y2', 'width']}
        ),
        Tool(
            name='sketch_fillet',
            description='Round the corner at (x, y) of the active sketch.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'radius': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y', 'radius']}
        ),
        Tool(
            name='offset_sketch',
            description='Offset the sketch segment at (x, y) and its connected chain by distance (negative = other side) in the active sketch: walls, rings, clearances.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'distance': {'type': 'number'}, 'chain': {'type': 'boolean', 'default': True}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y', 'distance']}
        ),
        Tool(
            name='add_sketch_text',
            description='Text in the active sketch, lower-left at (x, y), character height. Then extrude_sketch to emboss or cut_extrude to engrave (part numbers, labels).',
            inputSchema={'type': 'object', 'properties': {'text': {'type': 'string'}, 'x': {'type': 'number'}, 'y': {'type': 'number'}, 'height': {'type': 'number'}, 'font': {'type': 'string'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['text', 'x', 'y', 'height']}
        ),
        Tool(
            name='list_bodies',
            description='Solid bodies of the active part with size and volume.',
            inputSchema={'type': 'object', 'properties': {}, 'required': []}
        ),
        Tool(
            name='combine_bodies',
            description="Combine the part's solid bodies: add (union), subtract (others from main_body) or common (intersection).",
            inputSchema={'type': 'object', 'properties': {'operation': {'type': 'string', 'enum': ['add', 'subtract', 'common']}, 'main_body': {'type': 'string'}}, 'required': ['operation']}
        ),
        Tool(
            name='split_body',
            description="Split the part's body along a plane (Front/Top/Right or a plane name); the pieces stay as bodies in the part.",
            inputSchema={'type': 'object', 'properties': {'plane': {'type': 'string', 'default': 'Right'}}, 'required': []}
        ),
        Tool(
            name='suppress_component',
            description='Suppress or resolve an assembly component by name (list_components). Mates: use suppress_feature with the mate name.',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}, 'suppress': {'type': 'boolean', 'default': True}}, 'required': ['name']}
        ),
        Tool(
            name='replace_component',
            description='Replace an assembly component with another saved part/assembly file, re-attaching mates where SolidWorks can.',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}, 'path': {'type': 'string'}, 'reattach_mates': {'type': 'boolean', 'default': True}}, 'required': ['name', 'path']}
        ),
        Tool(
            name='add_detail_view',
            description='Detail view of a circle (radius, model units) around a MODEL point of a drawing view, placed at sheet_x, sheet_y mm at `scale` (2 = 2:1).',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'z': {'type': 'number'}, 'radius': {'type': 'number'}, 'sheet_x': {'type': 'number'}, 'sheet_y': {'type': 'number'}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}, 'scale': {'type': 'number', 'default': 2}, 'label': {'type': 'string'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y', 'z', 'radius', 'sheet_x', 'sheet_y']}
        ),
        Tool(
            name='add_auxiliary_view',
            description='Auxiliary view looking square onto the (angled) straight edge nearest a MODEL point in a view, placed at sheet_x, sheet_y mm.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'z': {'type': 'number'}, 'sheet_x': {'type': 'number'}, 'sheet_y': {'type': 'number'}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}, 'label': {'type': 'string'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y', 'z', 'sheet_x', 'sheet_y']}
        ),
        Tool(
            name='add_broken_out_section',
            description='Broken-out section: cut away a circle (radius, around a MODEL point) of a view to depth (model units from the front of the view) to show internal features.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'z': {'type': 'number'}, 'radius': {'type': 'number'}, 'depth': {'type': 'number'}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y', 'z', 'radius', 'depth']}
        ),
        Tool(
            name='activate_sheet',
            description='Switch the active drawing to another sheet; returns the sheet names.',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}}, 'required': ['name']}
        ),
        Tool(
            name='set_custom_properties',
            description='Set custom properties (text) on the active part/assembly/drawing, e.g. {"PartNo": "MCP-001", "Finish": "Anodize"}; configuration \'\' = file-wide. Values read back.',
            inputSchema={'type': 'object', 'properties': {'properties': {'type': 'object'}, 'configuration': {'type': 'string', 'default': ''}}, 'required': ['properties']}
        ),
        Tool(
            name='get_custom_properties',
            description='Custom properties of the active document (value and resolved value).',
            inputSchema={'type': 'object', 'properties': {'configuration': {'type': 'string', 'default': ''}}, 'required': []}
        ),
        Tool(
            name='add_hole_table',
            description='Hole table for the holes in a drawing view, X/Y from the straight edge nearest a MODEL datum point; table top-left at sheet x, y mm. Returns the table rows.',
            inputSchema={'type': 'object', 'properties': {'datum_x': {'type': 'number'}, 'datum_y': {'type': 'number'}, 'datum_z': {'type': 'number'}, 'x': {'type': 'number'}, 'y': {'type': 'number'}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}, 'tags': {'type': 'string', 'enum': ['letters', 'numbers'], 'default': 'letters'}, 'template': {'type': 'string'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['datum_x', 'datum_y', 'datum_z', 'x', 'y']}
        ),
        Tool(
            name='add_revision_table',
            description='Revision table on the current sheet (reports the existing one if the template has it). Then add_revision for rows.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'symbol': {'type': 'string', 'enum': ['circle', 'square', 'triangle', 'hexagon']}, 'template': {'type': 'string'}}, 'required': []}
        ),
        Tool(
            name='add_center_marks',
            description='Center marks on every circular edge (holes, bosses) visible in a drawing view.',
            inputSchema={'type': 'object', 'properties': {'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}}, 'required': []}
        ),
        Tool(
            name='add_weld_symbol',
            description='Weld symbol on the edge nearest a MODEL point in a view: fillet, plug, spot, seam, backing, butt, square_groove, v_groove, bevel_groove, u_groove, j_groove; size/length text, other side, all-around, field weld.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'z': {'type': 'number'}, 'symbol': {'type': 'string', 'default': 'fillet'}, 'size': {'type': 'string'}, 'length': {'type': 'string'}, 'other_side': {'type': 'string'}, 'all_around': {'type': 'boolean'}, 'field_weld': {'type': 'boolean'}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y', 'z']}
        ),
        Tool(
            name='export_pack',
            description='From the active drawing, export PDF + DXF of the drawing and STEP of its model into one folder (copies only). formats e.g. ["pdf", "dxf", "step"]. If any file already exists, nothing is exported unless overwrite=true.',
            inputSchema={'type': 'object', 'properties': {'folder': {'type': 'string'}, 'name': {'type': 'string'}, 'formats': {'type': 'array', 'items': {'type': 'string'}}, 'overwrite': {'type': 'boolean', 'default': False, 'description': 'Allow replacing files that already exist in the folder (only if the user said so)'}}, 'required': ['folder']}
        ),
        Tool(
            name='list_faces',
            description='Faces of the active part: kind (plane, hole, cylinder, cone, sphere, other), area, outward normal or axis and diameter, a point ON the face (use it with select_face, create_sketch_on_face, add_custom_hole...) and a stable id for select_by_id. Filter with kind.',
            inputSchema={'type': 'object', 'properties': {'kind': {'type': 'string'}, 'limit': {'type': 'integer', 'default': 200}}, 'required': []}
        ),
        Tool(
            name='find_face',
            description='Find and select one face by description instead of coordinates: top/bottom (+Y/-Y), front/back (+Z/-Z), right/left (+X/-X) or +x..-z = outermost planar face facing that way; largest, smallest, largest_hole, smallest_hole, hole:<diameter mm>. Returns its point, normal/axis and id.',
            inputSchema={'type': 'object', 'properties': {'which': {'type': 'string'}, 'select': {'type': 'boolean', 'default': True}, 'append': {'type': 'boolean', 'default': False}}, 'required': ['which']}
        ),
        Tool(
            name='list_edges',
            description='Edges of the active part: line (ends, length) or circle (centre, axis, diameter), a point on it and a stable id. Filter with kind.',
            inputSchema={'type': 'object', 'properties': {'kind': {'type': 'string', 'enum': ['line', 'circle', 'other']}, 'limit': {'type': 'integer', 'default': 300}}, 'required': []}
        ),
        Tool(
            name='select_by_id',
            description='Select a face or edge by the id from list_faces / list_edges / find_face. Ids survive rebuilds and later features. mark for features that need marked selections.',
            inputSchema={'type': 'object', 'properties': {'id': {'type': 'string'}, 'append': {'type': 'boolean', 'default': False}, 'mark': {'type': 'integer', 'default': 0}}, 'required': ['id']}
        ),
        Tool(
            name='recognize_holes',
            description='Holes of the active part, including imported featureless parts: diameter, axis, centre line and depth of each, plus a count per diameter.',
            inputSchema={'type': 'object', 'properties': {}, 'required': []}
        ),
        Tool(
            name='import_step',
            description='Open a STEP / IGES / Parasolid file as a new (unsaved) part and report volume, size, face kinds and holes by diameter.',
            inputSchema={'type': 'object', 'properties': {'filepath': {'type': 'string'}}, 'required': ['filepath']}
        ),
        Tool(
            name='self_test',
            description='Check the whole setup works: builds a 40 x 20 x 10 mm block in a throw-away part, checks the volume, closes ONLY that part and returns to the document that was active. Run after installing.',
            inputSchema={'type': 'object', 'properties': {}, 'required': []}
        ),
        Tool(
            name='check_printability',
            description='3D-print check of the active part for a build direction (+x..-z): area and faces needing support (downward faces leaning past overhang_deg from vertical), bed contact area, height, size and, with bed_mm [x, y, z], whether it fits.',
            inputSchema={'type': 'object', 'properties': {'up': {'type': 'string', 'default': '+z'}, 'overhang_deg': {'type': 'number', 'default': 45}, 'bed_mm': {'type': 'array', 'items': {'type': 'number'}}}, 'required': []}
        ),
        Tool(
            name='compare_to_mesh',
            description='Compare the active part with an STL (scan, export, supplier mesh): volume and size of each and max/mean deviation of mesh points from the part surface. align lines up bounding boxes first.',
            inputSchema={'type': 'object', 'properties': {'stl_path': {'type': 'string'}, 'stl_unit': {'type': 'string', 'default': 'mm'}, 'samples': {'type': 'integer', 'default': 400}, 'align': {'type': 'boolean', 'default': True}}, 'required': ['stl_path']}
        ),
        Tool(
            name='set_view_scale',
            description="Set a drawing view's scale (2 = 2:1, 0.5 = 1:2); read back.",
            inputSchema={'type': 'object', 'properties': {'scale': {'type': 'number'}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}}, 'required': ['scale']}
        ),
        Tool(
            name='add_ordinate_dimensions',
            description='Ordinate dimensions in a drawing view: points = MODEL points on visible edges, the first is zero; placed at sheet x, y mm; direction horizontal or vertical.',
            inputSchema={'type': 'object', 'properties': {'points': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}}}, 'x': {'type': 'number'}, 'y': {'type': 'number'}, 'direction': {'type': 'string', 'enum': ['horizontal', 'vertical'], 'default': 'horizontal'}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['points', 'x', 'y']}
        ),
        Tool(
            name='list_tables',
            description='Tables on the active drawing sheet (BOM, hole, revision, general...) with all cells.',
            inputSchema={'type': 'object', 'properties': {}, 'required': []}
        ),
        Tool(
            name='set_table_cell',
            description='Set one cell of a drawing table (index from list_tables, row 0 = header), e.g. a BOM description or part number; read back.',
            inputSchema={'type': 'object', 'properties': {'table': {'type': 'integer'}, 'row': {'type': 'integer'}, 'column': {'type': 'integer'}, 'text': {'type': 'string'}}, 'required': ['table', 'row', 'column', 'text']}
        ),
        Tool(
            name='reorder_feature',
            description='Move a feature before or after another in the feature tree (refused if it would move above something it depends on).',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}, 'target': {'type': 'string'}, 'position': {'type': 'string', 'enum': ['before', 'after'], 'default': 'after'}}, 'required': ['name', 'target']}
        ),
        Tool(
            name='list_mates',
            description='Mates of the active assembly: name, type, value of distance/angle mates, suppressed, error.',
            inputSchema={'type': 'object', 'properties': {}, 'required': []}
        ),
        Tool(
            name='move_component',
            description="Place an assembly component's origin at x, y, z with rotations rx, ry, rz (degrees, X then Y then Z). Fixed or mated components may not move (reported).",
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}, 'x': {'type': 'number'}, 'y': {'type': 'number'}, 'z': {'type': 'number'}, 'rx': {'type': 'number'}, 'ry': {'type': 'number'}, 'rz': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['name', 'x', 'y', 'z']}
        ),
        Tool(
            name='draw_ellipse',
            description='Ellipse in the active sketch: centre, major and minor half-axes, major axis at angle degrees.',
            inputSchema={'type': 'object', 'properties': {'cx': {'type': 'number'}, 'cy': {'type': 'number'}, 'major': {'type': 'number'}, 'minor': {'type': 'number'}, 'angle': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['cx', 'cy', 'major', 'minor']}
        ),
        Tool(
            name='cut_offset_pocket',
            description="Pocket that follows a planar face's outline inset by `inset` (the wall thickness left), depth deep or through. The face is the one at MODEL point x, y, z. Returns volume removed.",
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'z': {'type': 'number'}, 'inset': {'type': 'number'}, 'depth': {'type': 'number'}, 'through': {'type': 'boolean', 'default': False}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y', 'z', 'inset', 'depth']}
        ),
        Tool(
            name='set_appearance',
            description='Colour the active part, or a component of the active assembly: color [r, g, b] 0-255, transparency 0-1.',
            inputSchema={'type': 'object', 'properties': {'color': {'type': 'array', 'items': {'type': 'number'}}, 'component': {'type': 'string'}, 'transparency': {'type': 'number'}}, 'required': ['color']}
        ),
        Tool(
            name='create_ref_point',
            description='Reference point at the centre of a face (face_center), the midpoint of an edge (edge_midpoint) or the centre of an arc edge (arc_center) nearest MODEL point x, y, z; returns its position.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'z': {'type': 'number'}, 'at': {'type': 'string', 'enum': ['face_center', 'edge_midpoint', 'arc_center'], 'default': 'face_center'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y', 'z']}
        ),
        Tool(
            name='create_coordinate_system',
            description='Coordinate system at a body vertex (nearest MODEL point x, y, z) or at a named reference/sketch point; axes follow the part axes.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'z': {'type': 'number'}, 'point': {'type': 'string'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': []}
        ),
        Tool(
            name='create_helix',
            description='Helix on a sketch holding one circle (latest sketch by default): pitch and revolutions. Use as a sweep path for springs.',
            inputSchema={'type': 'object', 'properties': {'pitch': {'type': 'number'}, 'revolutions': {'type': 'number'}, 'sketch': {'type': 'string'}, 'clockwise': {'type': 'boolean'}, 'reverse': {'type': 'boolean'}, 'start_angle': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['pitch', 'revolutions']}
        ),
        Tool(
            name='sketch_point',
            description='Point in the active sketch.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y']}
        ),
        Tool(
            name='mirror_sketch',
            description='Mirror sketch entities (picked by a point on each) about the line/centreline through point `line`, in the active sketch.',
            inputSchema={'type': 'object', 'properties': {'entities': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}}, 'description': 'Points [x, y] on each sketch entity'}, 'line': {'type': 'array', 'items': {'type': 'number'}}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['entities', 'line']}
        ),
        Tool(
            name='sketch_linear_pattern',
            description='Linear pattern of sketch entities (picked by a point on each) along sketch X and Y.',
            inputSchema={'type': 'object', 'properties': {'entities': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}}, 'description': 'Points [x, y] on each sketch entity'}, 'count_x': {'type': 'integer'}, 'spacing_x': {'type': 'number'}, 'count_y': {'type': 'integer'}, 'spacing_y': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['entities', 'count_x', 'spacing_x']}
        ),
        Tool(
            name='toggle_construction',
            description='Make the sketch segment at (x, y) construction geometry, or normal again.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'construction': {'type': 'boolean', 'default': True}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y']}
        ),
        Tool(
            name='trim_sketch',
            description='Trim away the piece of the sketch segment at (x, y) up to the nearest crossings.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y']}
        ),
        Tool(
            name='convert_face_edges',
            description='Copy the edges of the face at MODEL point x, y, z into the active sketch (Convert Entities); inner_loops also copies hole outlines.',
            inputSchema={'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'}, 'z': {'type': 'number'}, 'inner_loops': {'type': 'boolean', 'default': True}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['x', 'y', 'z']}
        ),
        Tool(
            name='delete_body',
            description='Delete a solid body (name or index from list_bodies); keep=true deletes all the others.',
            inputSchema={'type': 'object', 'properties': {'body': {'type': ['string', 'integer']}, 'keep': {'type': 'boolean'}}, 'required': ['body']}
        ),
        Tool(
            name='move_copy_body',
            description='Move or copy a solid body: translate dx, dy, dz, rotate rx, ry, rz degrees about the origin; copy=true keeps the original and makes `copies` copies.',
            inputSchema={'type': 'object', 'properties': {'body': {'type': ['string', 'integer']}, 'dx': {'type': 'number'}, 'dy': {'type': 'number'}, 'dz': {'type': 'number'}, 'rx': {'type': 'number'}, 'ry': {'type': 'number'}, 'rz': {'type': 'number'}, 'copy': {'type': 'boolean'}, 'copies': {'type': 'integer'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['body']}
        ),
        Tool(
            name='create_feature_folder',
            description='Put consecutive features into a new feature-tree folder, optionally named.',
            inputSchema={'type': 'object', 'properties': {'features': {'type': 'array', 'items': {'type': 'string'}}, 'name': {'type': 'string'}}, 'required': ['features']}
        ),
        Tool(
            name='set_rollback',
            description='Move the rollback bar before/after a feature, or to the end when no feature is given; returns the volume at that state.',
            inputSchema={'type': 'object', 'properties': {'feature': {'type': 'string'}, 'position': {'type': 'string', 'enum': ['before', 'after'], 'default': 'before'}}, 'required': []}
        ),
        Tool(
            name='set_view_display_mode',
            description='Drawing view display style.',
            inputSchema={'type': 'object', 'properties': {'mode': {'type': 'string', 'enum': ['wireframe', 'hidden_greyed', 'hidden_removed', 'shaded', 'shaded_edges']}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}}, 'required': ['mode']}
        ),
        Tool(
            name='list_sheets',
            description='Sheets of the active drawing and the active one.',
            inputSchema={'type': 'object', 'properties': {}, 'required': []}
        ),
        Tool(
            name='rename_sheet',
            description='Rename a drawing sheet (the active one by default).',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}, 'sheet': {'type': 'string'}}, 'required': ['name']}
        ),
        Tool(
            name='delete_view',
            description='Delete a drawing view by name.',
            inputSchema={'type': 'object', 'properties': {'view': {'type': 'string'}}, 'required': ['view']}
        ),
        Tool(
            name='add_sketch_dimension',
            description='Dimension in the active sketch: one pick (line length, circle diameter) or two (distance, or angle between non-parallel lines), placed at x, y; value (mm or degrees) drives the geometry. Returns the dimension name and whether the sketch is fully defined.',
            inputSchema={'type': 'object', 'properties': {'entities': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}}, 'description': 'Picks [x, y]: a sketch point when on one, else the segment there'}, 'x': {'type': 'number'}, 'y': {'type': 'number'}, 'value': {'type': 'number'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['entities', 'x', 'y']}
        ),
        Tool(
            name='add_sketch_relation',
            description='Relation between sketch entities: horizontal, vertical, coincident, concentric, coradial, tangent, equal, parallel, perpendicular, collinear, midpoint, fix, symmetric (centreline last), merge.',
            inputSchema={'type': 'object', 'properties': {'relation': {'type': 'string'}, 'entities': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}}, 'description': 'Picks [x, y]: a sketch point when on one, else the segment there'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['relation', 'entities']}
        ),
        Tool(
            name='delete_face',
            description='Delete faces (MODEL points on each) and heal: patch (e.g. remove a hole, fillet or chamfer) or fill. Returns volume change.',
            inputSchema={'type': 'object', 'properties': {'faces': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}}}, 'fill': {'type': 'string', 'enum': ['patch', 'fill'], 'default': 'patch'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['faces']}
        ),
        Tool(
            name='add_projected_view',
            description='Projected view of a drawing view, placed right/left/above/below it with a gap (mm).',
            inputSchema={'type': 'object', 'properties': {'direction': {'type': 'string', 'enum': ['right', 'left', 'above', 'below'], 'default': 'right'}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}, 'gap': {'type': 'number'}}, 'required': []}
        ),
        Tool(
            name='edit_drawing_note',
            description="Replace a drawing note's text (name from list_drawing_items).",
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}, 'text': {'type': 'string'}}, 'required': ['name', 'text']}
        ),
        Tool(
            name='delete_configuration',
            description='Delete a configuration (not the active one).',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}}, 'required': ['name']}
        ),
        Tool(
            name='pack_and_go',
            description='Copy the active saved part/assembly and every file it references into a folder (optional file-name prefix/suffix), with the copies pointing at each other. Originals are not changed.',
            inputSchema={'type': 'object', 'properties': {'folder': {'type': 'string'}, 'prefix': {'type': 'string'}, 'suffix': {'type': 'string'}, 'include_drawings': {'type': 'boolean'}}, 'required': ['folder']}
        ),
        Tool(
            name='full_round_fillet',
            description='Full-round fillet: replaces a centre face with a round tangent to the two side faces (round the end of a rib or tab). MODEL points on side face 1, the centre face and side face 2. Returns volume change.',
            inputSchema={'type': 'object', 'properties': {'side1': {'type': 'array', 'items': {'type': 'number'}}, 'center': {'type': 'array', 'items': {'type': 'number'}}, 'side2': {'type': 'array', 'items': {'type': 'number'}}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['side1', 'center', 'side2']}
        ),
        Tool(
            name='pattern_components',
            description='Linear pattern of assembly components (instances of the same files): count and spacing along a direction, optional second direction.',
            inputSchema={'type': 'object', 'properties': {'components': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Component names (list_components)'}, 'count': {'type': 'number'}, 'spacing': {'type': 'number'}, 'direction': {'type': 'string', 'description': 'x, y or z (an assembly axis is made from the default planes) or an axis feature name'}, 'reverse': {'type': 'boolean'}, 'count2': {'type': 'number'}, 'spacing2': {'type': 'number'}, 'direction2': {'type': 'string', 'description': 'x, y or z (an assembly axis is made from the default planes) or an axis feature name'}, 'reverse2': {'type': 'boolean'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['components', 'count', 'spacing']}
        ),
        Tool(
            name='circular_pattern_components',
            description='Circular pattern of assembly components around an axis; count includes the seed, spread evenly over total_angle degrees.',
            inputSchema={'type': 'object', 'properties': {'components': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Component names (list_components)'}, 'count': {'type': 'number'}, 'axis': {'type': 'string', 'description': 'x, y or z (an assembly axis is made from the default planes) or an axis feature name'}, 'total_angle': {'type': 'number'}, 'reverse': {'type': 'boolean'}}, 'required': ['components', 'count']}
        ),
        Tool(
            name='mirror_components',
            description='Mirror assembly components across a plane as copies of the same parts (no new files). Exact for symmetric parts; a non-symmetric part gives a mirrored-position copy, not an opposite hand.',
            inputSchema={'type': 'object', 'properties': {'components': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Component names (list_components)'}, 'plane': {'type': 'string', 'description': 'Front, Top, Right or a plane name'}}, 'required': ['components']}
        ),
        Tool(
            name='explode_assembly',
            description='Exploded view of the active assembly configuration: steps applied in order, each moving components a distance along x, y, z, -x, -y or -z. Leaves the assembly exploded.',
            inputSchema={'type': 'object', 'properties': {'steps': {'type': 'array', 'items': {'type': 'object', 'properties': {'components': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Component names (list_components)'}, 'distance': {'type': 'number'}, 'direction': {'type': 'string'}}}}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['steps']}
        ),
        Tool(
            name='set_assembly_exploded',
            description="Explode (true) or collapse (false) the active assembly's exploded view (default the first).",
            inputSchema={'type': 'object', 'properties': {'exploded': {'type': 'boolean'}, 'view': {'type': 'string'}}, 'required': []}
        ),
        Tool(
            name='crop_view',
            description='Crop a drawing view to the rectangle between two MODEL points (projected into the view).',
            inputSchema={'type': 'object', 'properties': {'corner1': {'type': 'array', 'items': {'type': 'number'}}, 'corner2': {'type': 'array', 'items': {'type': 'number'}}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}, 'unit': {'type': 'string', 'description': 'mm or inch (default: the server unit)'}}, 'required': ['corner1', 'corner2']}
        ),
        Tool(
            name='list_layers',
            description='Layers of the active drawing (name, colour, visible) and the current layer.',
            inputSchema={'type': 'object', 'properties': {}, 'required': []}
        ),
        Tool(
            name='create_layer',
            description='Create a drawing layer with a colour; make_current puts new annotations on it.',
            inputSchema={'type': 'object', 'properties': {'name': {'type': 'string'}, 'color': {'type': 'array', 'items': {'type': 'number'}, 'description': '[r, g, b] 0-255'}, 'visible': {'type': 'boolean'}, 'printable': {'type': 'boolean'}, 'make_current': {'type': 'boolean'}}, 'required': ['name']}
        ),
        Tool(
            name='set_layer',
            description='Move annotations (kind dimensions, notes, all, or none) of one view or every view onto a layer; optionally show/hide the layer or change its colour.',
            inputSchema={'type': 'object', 'properties': {'layer': {'type': 'string'}, 'kind': {'type': 'string', 'enum': ['dimensions', 'notes', 'all', 'none']}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}, 'visible': {'type': 'boolean'}, 'color': {'type': 'array', 'items': {'type': 'number'}, 'description': '[r, g, b] 0-255'}}, 'required': ['layer']}
        ),
        Tool(
            name='set_view_exploded',
            description='Show an assembly drawing view exploded or collapsed (needs an exploded view in the assembly: explode_assembly).',
            inputSchema={'type': 'object', 'properties': {'exploded': {'type': 'boolean'}, 'view': {'type': 'string', 'description': 'Drawing view name (list_drawing_items); default the first view'}}, 'required': []}
        ),
        Tool(
            name='check_drawing',
            description='Rule-check the active drawing without images: text overlapping text, lines or the part; text off the sheet or over the title block; dimension lines running across the part; dimensions far from their view; overlapping views; duplicate dimensions; overall sizes and hole sizes with no dimension. Returns a 0-100 score and each issue with its items, location (mm) and a suggested fix. render=True also saves an image of the sheet.',
            inputSchema={'type': 'object', 'properties': {'render': {'type': 'boolean'}, 'output_path': {'type': 'string'}, 'final': {'type': 'boolean', 'description': 'Add the held-back rules (dimension text that differs from the model, holes not located) for a last check after fixing'}}, 'required': []}
        ),
        Tool(
            name='fix_drawing',
            description='Check the active drawing, then move each flagged annotation to the nearby spot with the fewest problems (each spot is tried in SolidWorks and measured; a move is kept only if the score does not drop) and check again, up to passes times. Only text positions change; missing or duplicate dimensions are left for you. Returns the score history, the moves and the issues left.',
            inputSchema={'type': 'object', 'properties': {'passes': {'type': 'integer'}, 'render': {'type': 'boolean'}, 'output_path': {'type': 'string'}}, 'required': []}
        ),
        Tool(
            name='check_flat_dxf',
            description='Check a sheet-metal flat-pattern DXF file the way a cutting shop reads it. Needs no SolidWorks. Reports whether the outline is one closed loop (and where it is open), its size, the cutouts inside it (round holes with centre and diameter, other shapes), bend lines on the bend layer and straight lines across the blank on another layer (a shop would cut them), the file units, and with expected values: wrong cutout or bend counts, missing or extra holes, a blank that is mirrored (holes only match mirrored) or turned, and a 25.4x / 10x / 1000x unit-scale mix-up. Positions are mm from the lower-left corner of the outline.',
            inputSchema={'type': 'object', 'properties': {'filepath': {'type': 'string', 'description': 'Full path of the .dxf file.'}, 'expect': {'description': 'Optional expected values in mm: an object, its JSON text, or a .json path. Keys: width, height, cutouts, holes [{x, y, d}] from the lower-left corner, bend_lines (count), bend_layer (exact layer name; default any layer whose name contains BEND), units (mm or inch, what the file header should say), tol (default 0.1).'}, 'unit': {'type': 'string', 'enum': ['mm', 'inch'], 'description': 'How to read a file that does not say its units (default mm).'}}, 'required': ['filepath']}
        ),
        Tool(
            name='plan_part',
            description='Check a part spec (solidworks-mcp/part-spec@1: units, material, envelope, features with ids and tolerances) before modeling. Returns errors or the normalized spec with defaults filled in, a build order (base body, steps, pockets, holes, edge breaks last, material) with suggested tools, and the read-only checks verify_against_spec will run. Needs no SolidWorks.',
            inputSchema={'type': 'object', 'properties': {'spec': {'description': 'A part-spec@1 object, its JSON text, or a path to a .json file (docs/SPEC_SCHEMA.md)'}, 'spec_path': {'type': 'string'}}, 'required': []}
        ),
        Tool(
            name='verify_against_spec',
            description='Check the active part against a part spec (default: the last plan_part spec). Reads the part with analyze_part, list_features, get_mass_properties and, when the spec needs them, recognize_holes and list_faces. Returns each requirement as met, missed or unverified with expected and observed values, a percent score, and what changed since the last verify of the same part. Read-only.',
            inputSchema={'type': 'object', 'properties': {'spec': {'description': 'A part-spec@1 object, its JSON text, or a path to a .json file (docs/SPEC_SCHEMA.md)'}, 'spec_path': {'type': 'string'}}, 'required': []}
        ),
        Tool(
            name="list_features",
            description="List all features in the model.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        
        # Sketch Management Tools
        Tool(
            name="close_sketch",
            description="Close/exit the active sketch. Call this before extrude if sketch is still open.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="get_sketch_status",
            description="Get diagnostic info: active sketch state, sketch count, sketch names in feature tree.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        
        # Utility Tools
        Tool(
            name="set_units",
            description="Set default unit for dimensions.",
            inputSchema={
                "type": "object",
                "properties": {
                    "unit": {
                        "type": "string",
                        "enum": ["mm", "inch", "in", "cm", "m", "ft"],
                        "description": "Default unit"
                    }
                },
                "required": ["unit"]
            }
        ),
        Tool(
            name="execute_python",
            description="Execute custom Python code with stdout capture. Access 'sw' (app), 'doc' (active document). Use print() for debug output. "
                        "Off unless the server was started with SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON=1: raw COM access is outside "
                        "the document guard. When on, 'sw' and 'doc' refuse close/save calls on documents this server does not own.",
            inputSchema={
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "Python code to execute"}
                },
                "required": ["code"]
            }
        ),
    ])
    if list_aliases_enabled():
        tools = tools + alias_tools(tools)
    return tools


# ============================================================================
# Result Formatter
# ============================================================================

def format_result(r: Dict, tool: str = None) -> str:
    """Format result dictionary as readable text; failures get a suggested next step."""
    status = "SUCCESS" if r["success"] else "ERROR"
    lines = [f"[{status}] {r['message']}"]
    
    if not r["success"]:
        lines.append(f"Error Code: {r.get('error_code')} ({r.get('error_name')})")
        fix = format_fix(suggest_for_result(r, tool))
        if fix:
            lines.append(fix)
    
    if r.get("data"):
        lines.append("Details: " + json.dumps(r["data"], indent=2))
    
    return "\n".join(lines)


# ============================================================================
# Tool Handlers
# ============================================================================

async def _call_tool_inner(name: str, arguments: dict) -> list[TextContent]:
    """Handle MCP tool calls"""
    started = time.perf_counter()
    result = None
    error = None
    try:
        # same redaction as the audit log: execute_python code is logged as its length and hash only
        logger.info(f"Tool: {name}, Args: {_audit_sanitize(arguments)}")
        
        # Connection Tools
        if name == "connect_solidworks":
            result = sw_automation.connect()
        
        elif name == "get_solidworks_info":
            info = get_solidworks_info()
            result = {
                "success": info["found"],
                "message": f"SolidWorks {'found' if info['found'] else 'not found'}",
                "error_code": 0 if info["found"] else 105,
                "error_name": "swSuccess" if info["found"] else "swSolidWorksNotFound",
                "data": info
            }
        
        # Document Tools
        elif name == "create_new_part":
            result = sw_automation.create_new_part()
        
        elif name == "create_new_assembly":
            result = sw_automation.create_new_assembly()
        
        elif name == "open_document":
            result = sw_automation.open_document(arguments.get("filepath", ""))
        
        elif name == "save_document":
            result = sw_automation.save_document(arguments.get("filepath"),
                                                 bool(arguments.get("overwrite", False)))
        
        elif name == "close_document":
            result = sw_automation.close_document(bool(arguments.get("save", False)))
        
        elif name == "get_document_info":
            result = sw_automation.get_document_info()
        
        elif name == "list_open_documents":
            result = sw_automation.list_open_documents()
        
        # Sketch Tools
        elif name == "create_sketch":
            result = sw_automation.create_sketch(arguments.get("plane", "Front"))
        
        elif name == "create_sketch_on_face":
            result = sw_automation.create_sketch_on_face(
                arguments.get("x", 0),
                arguments.get("y", 0),
                arguments.get("z", 0),
                arguments.get("unit")
            )
        
        elif name == "draw_line":
            result = sw_automation.draw_line(
                arguments.get("x1", 0),
                arguments.get("y1", 0),
                arguments.get("x2", 100),
                arguments.get("y2", 0),
                arguments.get("unit")
            )
        
        elif name == "draw_circle":
            result = sw_automation.draw_circle(
                arguments.get("x", 0),
                arguments.get("y", 0),
                arguments.get("radius", 25),
                arguments.get("unit")
            )
        
        elif name == "draw_rectangle":
            result = sw_automation.draw_rectangle(
                arguments.get("x1", -50),
                arguments.get("y1", -25),
                arguments.get("x2", 50),
                arguments.get("y2", 25),
                arguments.get("unit")
            )
        
        elif name == "draw_arc":
            result = sw_automation.draw_arc_center(
                arguments.get("cx", 0),
                arguments.get("cy", 0),
                arguments.get("radius", 25),
                arguments.get("start_angle", 0),
                arguments.get("end_angle", 90),
                arguments.get("unit")
            )
        
        elif name == "draw_polygon":
            result = sw_automation.draw_polygon(
                arguments.get("cx", 0),
                arguments.get("cy", 0),
                arguments.get("radius", 25),
                arguments.get("sides", 6),
                arguments.get("unit")
            )
        
        # Feature Tools
        elif name == "extrude_sketch":
            result = sw_automation.extrude_sketch(
                arguments.get("depth", 10),
                arguments.get("both_directions", False),
                arguments.get("unit"),
                end_condition=arguments.get("end_condition"),
                up_to=arguments.get("up_to"),
                offset=arguments.get("offset"),
                reverse=arguments.get("reverse", False),
                flip_offset=arguments.get("flip_offset", False)
            )
        
        elif name == "cut_extrude":
            result = sw_automation.cut_extrude(
                arguments.get("depth", 10),
                arguments.get("through_all", False),
                arguments.get("both_directions", False),
                arguments.get("unit"),
                end_condition=arguments.get("end_condition"),
                up_to=arguments.get("up_to"),
                offset=arguments.get("offset"),
                reverse=arguments.get("reverse", False),
                flip_offset=arguments.get("flip_offset", False)
            )
        
        elif name == "fillet_edges":
            result = sw_automation.fillet_edges(
                arguments.get("radius", 2),
                arguments.get("unit")
            )
        
        elif name == "chamfer_edges":
            result = sw_automation.chamfer_edges(
                arguments.get("distance", 2),
                arguments.get("angle", 45),
                arguments.get("unit")
            )
        
        elif name == "select_edge":
            result = sw_automation.select_edge(
                arguments["x"], arguments["y"], arguments["z"],
                arguments.get("append", False),
                arguments.get("unit")
            )

        elif name == "insert_component":
            result = sw_automation.insert_component(
                arguments["filepath"],
                arguments.get("x", 0), arguments.get("y", 0), arguments.get("z", 0),
                arguments.get("unit")
            )

        elif name in ["draw_centerline", "get_mass_properties", "set_material", "export_file", "select_face", "clear_selection", "create_ref_plane", "create_axis", "revolve_sketch", "shell", "linear_pattern", "circular_pattern", "mirror_features", "add_custom_hole", "delete_feature", "list_components", "add_mate", "create_drawing"]:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['analyze_part', 'create_detailed_drawing', 'list_drawing_items', 'add_drawing_dimension', 'edit_drawing_dimension', 'add_drawing_note', 'move_drawing_item', 'delete_drawing_item', 'add_centerline_circle', 'add_section_view', 'set_title_block', 'add_revision']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name == "capture_view":
            result = sw_automation.capture_view(**(arguments or {}))

        elif name == "hole_wizard":
            result = sw_automation.hole_wizard(**(arguments or {}))

        elif name in ['create_tube_frame', 'get_cut_list', 'dfm_check', 'create_assembly_drawing', 'insert_fasteners']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['fully_define_sketch', 'check_fully_defined']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['get_selection', 'suggest_parameters', 'create_parameters', 'describe_features', 'rename_features', 'bulk_edit_features', 'fillet_edges_by_type', 'snapshot_model', 'compare_to_snapshot']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['draw_spline', 'sweep', 'loft', 'list_configurations', 'add_configuration', 'activate_configuration', 'suppress_feature']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['create_base_flange', 'add_edge_flange', 'set_flat_pattern']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['add_gtol', 'add_datum_tag', 'add_surface_finish']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['cut_sweep', 'cut_loft', 'add_rib', 'add_draft', 'draw_slot', 'sketch_fillet', 'offset_sketch', 'add_sketch_text', 'list_bodies', 'combine_bodies', 'split_body', 'suppress_component', 'replace_component']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['add_detail_view', 'add_auxiliary_view', 'add_broken_out_section', 'activate_sheet', 'set_custom_properties', 'get_custom_properties', 'add_hole_table', 'add_revision_table', 'add_center_marks', 'add_weld_symbol', 'export_pack']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['list_faces', 'find_face', 'list_edges', 'select_by_id', 'recognize_holes', 'import_step']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['self_test', 'check_printability', 'compare_to_mesh']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['set_view_scale', 'add_ordinate_dimensions', 'list_tables', 'set_table_cell', 'reorder_feature', 'list_mates', 'move_component', 'draw_ellipse', 'cut_offset_pocket', 'set_appearance']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['create_ref_point', 'create_coordinate_system', 'create_helix', 'sketch_point', 'mirror_sketch', 'sketch_linear_pattern', 'toggle_construction', 'trim_sketch', 'convert_face_edges', 'delete_body', 'move_copy_body', 'create_feature_folder', 'set_rollback', 'set_view_display_mode', 'list_sheets', 'rename_sheet', 'delete_view']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['add_sketch_dimension', 'add_sketch_relation', 'delete_face', 'add_projected_view', 'edit_drawing_note', 'delete_configuration', 'pack_and_go']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['full_round_fillet', 'pattern_components', 'circular_pattern_components', 'mirror_components', 'explode_assembly', 'set_assembly_exploded']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['crop_view', 'list_layers', 'create_layer', 'set_layer', 'set_view_exploded']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['check_drawing', 'fix_drawing']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name == "check_flat_dxf":
            # pure file check: never touches SolidWorks
            from .dxfcheck import check_flat_dxf
            path = arguments.get("filepath", "")
            rep = check_flat_dxf(path, arguments.get("expect"), arguments.get("unit"))
            errs = [i for i in rep.get("issues", []) if i.get("severity") == "error"]
            others = [i for i in rep.get("issues", []) if i.get("severity") != "error"]
            if any(i["kind"] in ("cannot_read", "bad_expect") for i in errs):
                msg = errs[0]["message"]
                result = {"success": False, "message": msg, "error_code": int(SwErrors.swInvalidInput),
                          "error_name": SwErrors.swInvalidInput.name, "data": rep}
            else:
                msg = ("DXF OK" if rep.get("ok") else f"DXF has {len(errs)} problem(s)") + \
                    (": " + "; ".join(i["message"] for i in errs[:6]) if errs else "") + \
                    (f" ({len(others)} note(s): " + "; ".join(i["message"] for i in others[:4]) + ")" if others else "")
                result = {"success": True, "message": msg, "error_code": 0, "error_name": "swSuccess",
                          "data": rep}

        elif name in ['plan_part', 'verify_against_spec']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name in ['list_dimensions', 'set_dimension', 'list_equations', 'set_equation', 'measure_distance', 'check_interference', 'check_clearance']:
            result = getattr(sw_automation, name)(**(arguments or {}))

        elif name == "list_features":
            result = _list_features_fixed()
        
        # Sketch Management Tools
        elif name == "close_sketch":
            result = _close_sketch_handler()
        
        elif name == "get_sketch_status":
            result = _get_sketch_status_handler()
        
        # Utility Tools
        elif name == "set_units":
            unit = arguments.get("unit", "mm")
            try:
                set_default_unit(unit)
                sw_automation._units.default_unit = unit
            except ValueError as ve:
                result = sw_automation._result(False, str(ve), SwErrors.swInvalidInput)
            else:
                canon = sw_automation._units.default_unit.value
                msg = f"Default unit set to: {canon}"
                if canon != "mm":
                    msg += (". Note: only tools with a 'unit' argument follow this setting; tools whose inputs are "
                            "named in mm (hole_wizard, fillet_edges_by_type, check_clearance, dfm_check, set_dimension, "
                            "insert_fasteners, ...) still take millimetres.")
                result = {
                    "success": True,
                    "message": msg,
                    "error_code": 0,
                    "error_name": "swSuccess",
                    "data": {"unit": canon}
                }
        
        elif name == "execute_python":
            code = arguments.get("code", "")
            if not code:
                result = sw_automation._result(False, "Code is required", SwErrors.swInvalidInput)
            else:
                result = _execute_python_fixed(code)
        
        else:
            result = sw_automation._result(False, f"Unknown tool: {name}", SwErrors.swUnknownError)
        
        logger.info(f"Result: success={result['success']}")
        if isinstance(result, dict) and not result.get("success"):
            closed = _cleanup_failed_call()
            if closed:
                result["message"] = f"{result.get('message', '')}{_cleanup_note(closed)}"
                if result.get("data") is None:
                    result["data"] = {}
                if isinstance(result["data"], dict):
                    result["data"]["closed_after_failure"] = closed
        return [TextContent(type="text", text=format_result(result, name))]
        
    except Exception as e:
        error = e
        logger.error(f"Tool error: {e}\n{traceback.format_exc()}")
        fix = format_fix(suggest(f"{type(e).__name__}: {e}", None, name))
        note = _cleanup_note(_cleanup_failed_call())
        return [TextContent(type="text", text=f"[ERROR] {e}{note}" + (f"\n{fix}" if fix else ""))]

    finally:
        audit_log.record(name, arguments, result, time.perf_counter() - started, error)


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    """Handle MCP tool calls: the scratch-document guard looks at the open documents before and
    after each call (see docguard.py), so it knows which documents this server made."""
    try:
        name, arguments, alias_note = resolve_alias(name, arguments)   # old tool names (tool_aliases.py)
    except ValueError as ve:
        return [TextContent(type="text", text=f"[ERROR] {ve}")]
    if "force" in arguments:
        # the document guard has no caller-controlled override (docguard.py)
        return [TextContent(type="text", text="[ERROR] 'force' is not accepted: the document guard cannot be "
                            "switched off by a tool call. Only documents this server created or opened can be "
                            "closed or saved; export_file a copy of the user's document instead.")]
    if _guard_active():
        doc_guard.begin_call()       # documents registered from here on belong to this call
    _guard_before()
    try:
        if isinstance(sw_automation, SolidWorksAutomation) and sw_automation._sw_app is not None:
            with sw_automation.fast_com():
                out = await _call_tool_inner(name, arguments)
        else:
            out = await _call_tool_inner(name, arguments)
        if alias_note and out:
            out[-1] = TextContent(type="text", text=f"{out[-1].text}\n{alias_note}")
        return out
    finally:
        _guard_after(name)
        if _guard_active():
            doc_guard.end_call()


# ============================================================================
# Document guard wiring (see docguard.py)
# ============================================================================

def _running_app():
    """The SolidWorks application if it is running (never starts it), else None."""
    if sw_automation._connected and sw_automation._sw_app is not None:
        return sw_automation._sw_app
    try:
        import win32com.client
        return win32com.client.GetActiveObject("SldWorks.Application")
    except Exception:
        return None


def _guard_active() -> bool:
    # tests swap sw_automation for a stand-in; the guard only runs against the real class
    return isinstance(sw_automation, SolidWorksAutomation) and sw_automation._doc_guard is doc_guard


def _cleanup_failed_call() -> list:
    """A tool failed: close what this call itself created or opened (docguard.made_this_call), never
    anything else. Returns the closed titles."""
    if not _guard_active():
        return []
    try:
        return sw_automation._cleanup_failed_call()
    except Exception as e:  # cleanup must never hide the tool's own error
        logger.debug(f"cleanup after failure failed: {e}")
        return []


def _cleanup_note(closed) -> str:
    if not closed:
        return ""
    return (f" (closed {len(closed)} unfinished document(s) this call had created or opened: "
            f"{', '.join(closed)}; nothing else was touched)")


def _guard_before():
    """Drop guard records of documents that closed since the last look. Ownership is never inferred
    from a snapshot: it is registered at the verified create/open sites (docguard.py)."""
    if not _guard_active():
        return
    try:
        app = _running_app()
        if app is not None:
            doc_guard.before_call(sw_automation._open_docs_or_none(app))
    except Exception as e:  # the guard bookkeeping must never break a tool
        logger.debug(f"doc guard (before) failed: {e}")


def _guard_after(name: str):
    if not _guard_active():
        return
    try:
        app = _running_app()
        if app is not None:
            doc_guard.after_call(sw_automation._open_docs_or_none(app), name)
    except Exception as e:
        logger.debug(f"doc guard (after) failed: {e}")


# ============================================================================
# FIXED: Execute Python with stdout capture
# ============================================================================

def _execute_python_fixed(code: str) -> Dict:
    """
    Execute custom Python code with access to SolidWorks.
    FIXED: Now captures stdout, stderr, and 'result' variable.
    """
    blocked = _execute_python_blocked(code)
    if blocked:
        return sw_automation._result(False, blocked, SwErrors.swInvalidInput)
    if not _execute_python_enabled():
        return sw_automation._result(False,
            "execute_python is off: arbitrary Python with raw COM access could close or save the user's "
            "documents, which the document guard cannot stop. Use the dedicated tools. The user can turn it on "
            "by starting the server with SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON=1.", SwErrors.swInvalidInput)
    try:
        if not sw_automation.is_connected:
            r = sw_automation.connect()
            if not r["success"]:
                return r
        
        import math
        import os as os_module
        
        # Prepare execution context. sw and doc are guarded proxies: close / save / Save As calls go
        # through the document guard. This stops mistakes, not deliberate bypasses (the code can import
        # win32com itself), which is why the tool is off unless the user turned it on.
        app = sw_automation.app
        exec_globals = {
            'sw': GuardedCom(app, sw_automation) if app is not None else None,
            'doc': GuardedCom(app.ActiveDoc, sw_automation) if app is not None and app.ActiveDoc is not None else None,
            
            # Standard libraries
            'math': math,
            'os': os_module,
            'json': json,
            
            # Result placeholder
            'result': None,
        }
        
        # Capture stdout and stderr
        old_stdout = sys.stdout
        old_stderr = sys.stderr
        captured_stdout = io.StringIO()
        captured_stderr = io.StringIO()
        
        try:
            sys.stdout = captured_stdout
            sys.stderr = captured_stderr
            
            # Execute the code
            exec(code, exec_globals)
            
        finally:
            # Always restore stdout/stderr
            sys.stdout = old_stdout
            sys.stderr = old_stderr
        
        # Get captured output
        stdout_text = captured_stdout.getvalue()
        stderr_text = captured_stderr.getvalue()
        result_val = exec_globals.get('result')
        
        # Build response message
        message_parts = []
        
        if stdout_text:
            message_parts.append(f"=== Output ===\n{stdout_text.rstrip()}")
        
        if stderr_text:
            message_parts.append(f"=== Stderr ===\n{stderr_text.rstrip()}")
        
        if result_val is not None:
            message_parts.append(f"=== Result ===\n{result_val}")
        
        if not message_parts:
            message_parts.append("Code executed successfully (no output)")
        
        return {
            "success": True,
            "message": "\n\n".join(message_parts),
            "error_code": 0,
            "error_name": "swSuccess",
            "data": {
                "stdout": stdout_text,
                "stderr": stderr_text,
                "result": str(result_val) if result_val is not None else None
            }
        }
        
    except SyntaxError as e:
        return {
            "success": False,
            "message": f"Syntax error: {e}",
            "error_code": 999,
            "error_name": "swUnknownError",
            "data": {"error_type": "SyntaxError", "details": str(e)}
        }
        
    except Exception as e:
        tb = traceback.format_exc()
        return {
            "success": False,
            "message": f"Execution error: {e}\n\nTraceback:\n{tb}",
            "error_code": 999,
            "error_name": "swUnknownError",
            "data": {
                "error_type": type(e).__name__,
                "error_message": str(e),
                "traceback": tb
            }
        }


# Calls that close documents or SolidWorks itself. The user may have their own work open, and
# these discard it without asking. close_document goes through the scratch-document guard instead.
_BLOCKED_CALLS = {
    "closealldocuments": "CloseAllDocuments closes every open document, including the user's",
    "exitapp": "ExitApp quits SolidWorks with the user's documents in it",
    "closedoc": "CloseDoc can close the user's documents; use the close_document tool (it only closes scratch documents)",
    "quitdoc": "QuitDoc can close the user's documents; use the close_document tool (it only closes scratch documents)",
}


def _execute_python_enabled() -> bool:
    """execute_python is outside the document guard, so only the user can turn it on: an environment
    variable read when the tool runs, never a tool argument."""
    return os.environ.get("SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON", "").strip().lower() in ("1", "true", "yes")


# Methods that close, save or re-point documents, by name (lower case). On the guarded proxies they go
# through the same checks as the close_document / save_document tools. Any other method whose name starts
# with one of _GUARDED_PREFIXES (SaveSilent, SaveAsCopy2, CloseAndReopen2, ...) is refused outright.
_GUARDED_METHODS = {"closedoc", "quitdoc", "closealldocuments", "exitapp", "save", "save2", "save3", "saveas",
                    "saveas2", "saveas3", "saveas4", "savetofile3", "savebmp"}
_GUARDED_PREFIXES = ("save", "close", "quit")


def _is_guarded(low: str) -> bool:
    return low in _GUARDED_METHODS or low.startswith(_GUARDED_PREFIXES)


class GuardedCom:
    """A thin proxy over a SolidWorks COM object for execute_python. Reads and ordinary calls pass
    through (returned objects, including the items of returned tuples and lists, are wrapped again;
    wrapped arguments are unwrapped); close / save methods are refused unless the document guard allows
    them. Names starting with "_" (the raw object, pywin32's _oleobj_) are not handed out, so the raw
    COM object is not one attribute away. This stops mistakes, not deliberate bypasses."""

    __slots__ = ("_GuardedCom__obj", "_GuardedCom__auto")

    def __init__(self, obj, automation):
        object.__setattr__(self, "_GuardedCom__obj", obj)
        object.__setattr__(self, "_GuardedCom__auto", automation)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(f"{name} is not available on a guarded SolidWorks object")
        low = name.lower()
        auto = self.__auto
        if _is_guarded(low):
            return lambda *a, **k: _guarded_call(auto, name, low, a, k)
        val = getattr(self.__obj, name)
        if callable(val):
            return lambda *a, **k: _wrap(val(*[_unwrap(x) for x in a],
                                             **{kk: _unwrap(v) for kk, v in k.items()}), auto)
        return _wrap(val, auto)

    def __setattr__(self, name, value):
        if name.startswith("_"):
            raise AttributeError(f"{name} cannot be set on a guarded SolidWorks object")
        setattr(self.__obj, name, _unwrap(value))

    def __eq__(self, other):
        return self.__obj == _unwrap(other)

    __hash__ = None


def _unwrap(x):
    if isinstance(x, GuardedCom):
        return object.__getattribute__(x, "_GuardedCom__obj")
    if isinstance(x, (tuple, list)):
        return type(x)(_unwrap(v) for v in x)
    return x


def _wrap(val, auto):
    if val is None or isinstance(val, (str, bytes, int, float, bool)):
        return val
    if isinstance(val, (tuple, list)):
        return type(val)(_wrap(v, auto) for v in val)
    if isinstance(val, dict):
        return {k: _wrap(v, auto) for k, v in val.items()}
    return GuardedCom(val, auto)


def _guarded_call(auto, name, low, args, kwargs):
    if low in ("closealldocuments", "exitapp"):
        raise PermissionError(f"{name} refused: it closes the user's documents")
    if low in ("closedoc", "quitdoc"):
        title = args[0] if args else kwargs.get("Name")
        named = [d for d in auto._open_docs() if auto._get_doc_title(d) == title]
        if len(named) != 1:
            raise PermissionError(f"{name} refused: no single open document is titled {title!r}")
        refusal = auto._close_doc(named[0], quit=(low == "quitdoc"))
        if refusal is not None:
            raise PermissionError(refusal["message"])
        return True
    raise PermissionError(f"{name} refused in execute_python: use save_document or export_file, which go "
                          f"through the document guard")


def _execute_python_blocked(code: str):
    """Reason the code is refused, or None. A plain text check: it stops mistakes, not attackers
    (execute_python runs arbitrary Python with the server's rights by design)."""
    import re
    low = code.lower()
    for word, why in _BLOCKED_CALLS.items():
        if re.search(r"\b" + word + r"\b", low):
            return f"execute_python refused: {why}."
    return None


# ============================================================================
# FIXED: list_features
# ============================================================================

def _list_features_fixed() -> Dict:
    """
    List all features in the active document.
    FIXED v4.1: Property access for SW 2025 (FirstFeature, GetNextFeature, GetTypeName2).
    """
    try:
        doc, err = sw_automation.get_active_doc()
        if err:
            return err
        
        features = []
        
        # FIXED: FirstFeature is a property in SW 2025 COM, not a method
        try:
            feat = doc.FirstFeature
        except AttributeError:
            feat = doc.FirstFeature()
        
        while feat is not None:
            try:
                name = ""
                feat_type = ""
                suppressed = False
                
                try:
                    name = feat.Name
                except:
                    name = "<unknown>"
                
                # FIXED: GetTypeName2 is a property in SW 2025 COM
                try:
                    feat_type = feat.GetTypeName2
                    if callable(feat_type):
                        feat_type = feat_type()
                except:
                    try:
                        feat_type = feat.GetTypeName()
                    except:
                        feat_type = "<unknown>"
                
                try:
                    suppressed = feat.IsSuppressed
                    if not isinstance(suppressed, bool):
                        suppressed = feat.IsSuppressed()
                except:
                    suppressed = False
                
                features.append({
                    "name": name,
                    "type": feat_type,
                    "suppressed": bool(suppressed)
                })
                
            except Exception as e:
                features.append({
                    "name": "<error>",
                    "type": str(e),
                    "suppressed": False
                })
            
            # FIXED: GetNextFeature is a property in SW 2025 COM
            try:
                feat = feat.GetNextFeature
            except:
                break
        
        return {
            "success": True,
            "message": f"{len(features)} features found",
            "error_code": 0,
            "error_name": "swSuccess",
            "data": {"features": features, "count": len(features)}
        }
        
    except Exception as e:
        logger.error(f"List features error: {e}\n{traceback.format_exc()}")
        return {
            "success": False,
            "message": f"Error: {e}",
            "error_code": 999,
            "error_name": "swUnknownError",
            "data": {}
        }

# ============================================================================
# NEW: close_sketch handler
# ============================================================================

def _close_sketch_handler() -> Dict:
    """
    Close the active sketch if one is open.
    Returns sketch status info.
    """
    try:
        doc, err = sw_automation.get_active_doc()
        if err:
            return err
        
        # Check if sketch is active
        had_active = False
        try:
            active_sketch = doc.SketchManager.ActiveSketch
            had_active = active_sketch is not None
        except:
            pass
        
        if had_active:
            try:
                doc.SketchManager.InsertSketch(True)
            except:
                try:
                    doc.InsertSketch2(True)
                except:
                    pass
            
            return {
                "success": True,
                "message": "Sketch closed successfully",
                "error_code": 0,
                "error_name": "swSuccess",
                "data": {"had_active_sketch": True, "action": "closed"}
            }
        else:
            return {
                "success": True,
                "message": "No active sketch to close",
                "error_code": 0,
                "error_name": "swSuccess",
                "data": {"had_active_sketch": False, "action": "none"}
            }
        
    except Exception as e:
        logger.error(f"Close sketch error: {e}\n{traceback.format_exc()}")
        return {
            "success": False,
            "message": f"Error: {e}",
            "error_code": 999,
            "error_name": "swUnknownError",
            "data": {"traceback": traceback.format_exc()}
        }


# ============================================================================
# NEW: get_sketch_status handler
# ============================================================================

def _get_sketch_status_handler() -> Dict:
    """
    Get diagnostic info about the current sketch state.
    Useful for debugging sketch/extrude issues.
    """
    try:
        doc, err = sw_automation.get_active_doc()
        if err:
            return err
        
        info = {
            "has_active_sketch": False,
            "active_sketch_name": None,
            "sketch_count": 0,
            "sketch_names": [],
            "feature_count": 0,
            "extrusion_count": 0,
        }
        
        # Check active sketch
        try:
            active_sketch = doc.SketchManager.ActiveSketch
            if active_sketch is not None:
                info["has_active_sketch"] = True
                try:
                    info["active_sketch_name"] = active_sketch.Name
                except:
                    info["active_sketch_name"] = "<unknown>"
        except:
            pass
        
        # Walk feature tree (using PROPERTIES not methods)
        try:
            feat = doc.FirstFeature
            while feat is not None:
                try:
                    feat_type = feat.GetTypeName2
                    if callable(feat_type):
                        feat_type = feat_type()
                    info["feature_count"] += 1
                    
                    if feat_type == "ProfileFeature":
                        info["sketch_count"] += 1
                        info["sketch_names"].append(feat.Name)
                    elif feat_type == "Extrusion":
                        info["extrusion_count"] += 1
                except:
                    pass
                try:
                    feat = feat.GetNextFeature
                except:
                    break
        except:
            pass
        
        # Build readable message
        status = "OPEN" if info["has_active_sketch"] else "CLOSED"
        msg = (f"Sketch status: {status}. "
               f"Sketches: {info['sketch_count']} {info['sketch_names']}. "
               f"Extrusions: {info['extrusion_count']}. "
               f"Total features: {info['feature_count']}")
        
        return {
            "success": True,
            "message": msg,
            "error_code": 0,
            "error_name": "swSuccess",
            "data": info
        }
        
    except Exception as e:
        logger.error(f"Sketch status error: {e}\n{traceback.format_exc()}")
        return {
            "success": False,
            "message": f"Error: {e}",
            "error_code": 999,
            "error_name": "swUnknownError",
            "data": {"traceback": traceback.format_exc()}
        }


# ============================================================================
# Main Entry Point
# ============================================================================

async def main():
    """Main entry point for MCP server"""
    logger.info("Starting SolidWorks MCP Server v4.0.0 (Fixed)...")
    logger.info(f"Log file: {LOG_FILE}")
    
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def run():
    """Run the server"""
    import asyncio
    asyncio.run(main())


if __name__ == "__main__":
    run()
