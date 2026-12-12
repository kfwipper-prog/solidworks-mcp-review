"""
Error-to-fix lookup.

When a tool call fails, suggest() looks at the error message (and the error_name / COM error
code inside it) and returns a short hint plus the tool call most likely to get unstuck, e.g.

    "No feature named 'Boss-Extrude9'"  ->  hint: names are case-sensitive ...
                                            next: list_features()

server.format_result() prints it under the error as "Suggested fix:" and "Try next:" lines, so
Claude sees the way forward in the same response instead of guessing (or probing the API).

Rules are checked in order; the first whose pattern matches the message wins. When no message
rule matches, a fallback by error_name is used. Every next_tool must be a real tool name
(tests/offline/test_error_help.py checks this against list_tools()).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Optional


@dataclass(frozen=True)
class Fix:
    hint: str
    next_tool: Optional[str] = None
    args: Dict = field(default_factory=dict)
    # Optional: use this next_tool instead when the failing tool is a drawing tool.
    drawing_tool: Optional[str] = None

    def for_tool(self, tool: Optional[str]) -> Dict:
        nxt = self.next_tool
        if self.drawing_tool and tool and _is_drawing_tool(tool):
            nxt = self.drawing_tool
        out = {"hint": self.hint}
        if nxt:
            out["next_tool"] = nxt
            out["args"] = dict(self.args) if nxt == self.next_tool else {}
        return out


def _is_drawing_tool(tool: str) -> bool:
    try:
        from .tool_catalog import TOOL_GROUP
    except ImportError:  # pragma: no cover
        return False
    return TOOL_GROUP.get(tool) in ("Drawing", "Check") and tool not in (
        "dfm_check", "compare_to_mesh", "check_fully_defined",
        "check_interference", "check_clearance", "measure_distance", "plan_part", "verify_against_spec")


# COM HRESULTs seen from pywin32 when driving SolidWorks.
HRESULTS = {
    -2147023174: "RPC_S_SERVER_UNAVAILABLE",
    -2147417848: "RPC_E_DISCONNECTED",
    -2147418111: "RPC_E_CALL_REJECTED",
    -2147417846: "RPC_E_SERVERCALL_RETRYLATER",
    -2147352567: "DISP_E_EXCEPTION",
    -2147352573: "DISP_E_MEMBERNOTFOUND",
    -2147352571: "DISP_E_TYPEMISMATCH",
    -2147352562: "DISP_E_BADPARAMCOUNT",
    -2147352561: "DISP_E_PARAMNOTOPTIONAL",
    -2147221005: "CO_E_CLASSSTRING",
    -2147221021: "MK_E_UNAVAILABLE",
}

_SERVER_BUG = Fix(
    "A SolidWorks API call did not match what this SolidWorks version expects. This is a "
    "server bug, not a usage mistake: do not retry with guessed arguments or probe the API. "
    "Report the tool name and this message.")

_RECONNECT = Fix(
    "SolidWorks is not reachable (closed, crashed, or blocked by an open dialog). Ask the user "
    "to close any dialog in SolidWorks, then reconnect.",
    "connect_solidworks")

_BUSY = Fix(
    "SolidWorks is busy (a dialog, rebuild or another command is running). Wait a few seconds, "
    "make sure no dialog is open, then retry the same call once.")

# (pattern, Fix). Patterns are case-insensitive regexes matched against the message.
RULES = [
    # --- connection / COM ---------------------------------------------------------------
    (r"call was rejected by callee|-2147418111|-2147417846|retrylater", _BUSY),
    (r"rpc server is unavailable|-2147023174|disconnected from its clients|-2147417848"
     r"|not connected to solidworks|connection error", _RECONNECT),
    (r"solidworks not found|-2147221005|invalid class string",
     Fix("SolidWorks was not found on this machine. Check the install, or set exe_path in "
         "solidworks_mcp/config.json.", "get_solidworks_info")),
    (r"timeout after \d+s",
     Fix("SolidWorks did not answer in time while starting. A start-up dialog (license, "
         "what's new, recovery) is usually waiting; ask the user to close it, then reconnect.",
         "connect_solidworks")),
    (r"member not found|-2147352573|type mismatch|-2147352571|invalid number of parameters"
     r"|-2147352562|parameter not optional|-2147352561", _SERVER_BUG),
    (r"out of memory|not enough memory|insufficient memory",
     Fix("SolidWorks is low on memory (it grows over many scratch parts). Ask the user to save "
         "their work and restart SolidWorks, then reconnect.", "connect_solidworks")),

    # --- tool-call shape (raised by the dispatcher) -------------------------------------
    (r"^unknown tool",
     Fix("That tool name does not exist. Pick a name from the tool list; descriptions start "
         "with a group tag such as [Sketch] or [Drawing].")),
    (r"unexpected keyword argument '([^']+)'",
     Fix("An argument the tool does not take was passed. Remove it and check the tool's input "
         "schema for the right name.")),
    (r"missing \d+ required positional argument|^keyerror|^'[a-z_0-9]+'$",
     Fix("A required argument is missing. Check the tool's input schema (required fields) and "
         "call it again with every required argument.")),
    (r"^syntax error",
     Fix("The Python code has a syntax error. Fix the code and run execute_python again.")),

    # --- document state -----------------------------------------------------------------
    (r"no document open|no active document|open or create a part first",
     Fix("No document is active. List what is open and activate or open the right one, or "
         "start a new scratch part with create_new_part.", "list_open_documents")),
    (r"not an assembly|open the assembly|works in assemblies only",
     Fix("This tool needs an assembly as the active document. Open or activate the assembly "
         "first.", "list_open_documents")),
    (r"not a part|works on parts|materials can only be set on a part|open the part"
     r"|detailed drawings (currently )?support parts",
     Fix("This tool needs a part as the active document. Open or activate the part first (for "
         "an assembly component, open its .SLDPRT).", "list_open_documents")),
    (r"no drawing(?! template)|not a drawing|open a drawing|drawing has no views",
     Fix("This tool needs a drawing with views as the active document. Create one with "
         "create_drawing or create_detailed_drawing, or activate an open drawing.",
         "list_open_documents")),
    (r"never been saved|save the (model|document|assembly) first|must be saved"
     r"|drawings need a saved file",
     Fix("The document must be saved to disk first. Save it to a scratch path, then retry.",
         "save_document", {"filepath": "<full path ending in .SLDPRT/.SLDASM>"})),

    # --- sketches -----------------------------------------------------------------------
    (r"no active sketch|ensure sketch is active|no sketch is being edited",
     Fix("No sketch is open. Start one on a plane (or a face with create_sketch_on_face), "
         "draw, then run the feature.", "create_sketch", {"plane": "Front"})),
    (r"extrusion failed|revolve failed|sweep failed|loft failed|cut sweep failed"
     r"|cut loft failed|closed profile|must be closed",
     Fix("The feature could not use the sketch. Check that the sketch holds closed outlines "
         "with no gaps, overlaps or stray segments (revolve: one centerline, profile on one "
         "side). Look at the sketch state before redrawing.", "get_sketch_status")),
    (r"no sketch segment at|no sketch corner at|no mirror line at",
     Fix("Nothing in the sketch sits at that point. Points are in sketch coordinates and must "
         "lie on the segment; re-read the sketch geometry before retrying.",
         "list_features", {"detail": "full", "include_sketches": True})),
    (r"sketch(es)? not found|no sketch |no 2d sketch|need a profile and a path"
     r"|need 2\+ existing sketches|path sketch",
     Fix("A sketch name did not match. Sketch names come from the feature tree "
         "(e.g. Sketch3).", "list_features")),

    # --- selection / geometry picks ----------------------------------------------------
    (r"no edges selected",
     Fix("Select the edges first. Find them with list_edges (or find_face for faces), then "
         "select_by_id or select_geometry (kind=edge), then call this tool again.", "list_edges")),
    (r"no face selected|nothing selected",
     Fix("Select the face(s) first. Find them with list_faces or find_face, then select_by_id "
         "or select_geometry (kind=face), then call this tool again.", "list_faces")),
    (r"no (visible )?edge within|no edge near|no straight edge near|no sheet edge",
     Fix("No edge passes within 1 mm of that point. Use an exact point on the edge: "
         "list_edges gives points for parts; in drawings use MODEL coordinates of a visible "
         "edge.", "list_edges", drawing_tool="list_drawing_items")),
    (r"no (face|vertex|neutral face|flat face)\b.*within|no face (on|at|within)"
     r"|face not found|no face matches",
     Fix("No face at that point. Points must lie on the face (within 1 mm) in model "
         "coordinates; take one from list_faces or use find_face('top' / 'largest' / ...).",
         "list_faces")),
    (r"id no longer resolves",
     Fix("That face/edge id is gone (the geometry was removed or replaced). List again and use "
         "a fresh id.", "list_faces")),
    (r"could not select",
     Fix("SolidWorks could not select the named item. Check the exact name (case and spaces "
         "matter) in the feature tree.", "list_features", drawing_tool="list_drawing_items")),

    # --- names that did not match ------------------------------------------------------
    (r"no component|component '.*' not found|no components? matching",
     Fix("No component by that name. Use the instance name exactly as listed "
         "(e.g. bracket-1).", "list_components")),
    (r"no dimension|dimension '.*' not found",
     Fix("No dimension by that name. Use the full name as listed (e.g. D1@Boss-Extrude1, or "
         "RD3@Drawing View1 on drawings).", "list_dimensions",
         drawing_tool="list_drawing_items")),
    (r"view '.*' not found|no view |unknown view",
     Fix("No drawing view by that name. View names are listed with their outlines.",
         "list_drawing_items")),
    (r"no note |no item ",
     Fix("No drawing item by that name.", "list_drawing_items")),
    (r"no configuration",
     Fix("No configuration by that name.", "list_configurations")),
    (r"no sheet ",
     Fix("No sheet by that name.", "list_sheets")),
    (r"no layer |layer '.*' not found",
     Fix("No layer by that name.", "list_layers")),
    (r"no table |row or column out of range",
     Fix("Table index or cell is out of range. Tables, rows (0 = header) and columns are "
         "listed by list_tables.", "list_tables")),
    (r"no body|needs 2\+ solid bodies|no solid body",
     Fix("The body was not found or there are too few bodies.", "list_bodies")),
    (r"no axis",
     Fix("No axis by that name. Make one where two planes meet with create_axis "
         "(Top + Right gives the Z axis).", "create_axis",
         {"plane1": "Top", "plane2": "Right"})),
    (r"plane '.*'|no plane |could not select planes?",
     Fix("Plane not found. Use Front, Top or Right, or a plane made with create_ref_plane "
         "(Plane1, Plane2 ...).", "list_features")),
    (r"no feature|feature '.*' not found|no feature named|unknown feature",
     Fix("No feature by that name. Names are case-sensitive and change when features are "
         "renamed.", "list_features")),
    (r"no snapshot",
     Fix("No snapshot to compare against. Take one before the edit.", "snapshot_model")),
    (r"no exploded view",
     Fix("The assembly has no exploded view yet.", "explode_assembly")),
    (r"no flat pattern|is this a sheet-metal part",
     Fix("This is not a sheet-metal part. Start it with create_base_flange.",
         "create_base_flange")),
    (r"no weldment cut list",
     Fix("The part is not a weldment. Build one with create_tube_frame.", "create_tube_frame")),
    (r"no hole wizard holes",
     Fix("That component has no Hole Wizard holes. Add standard holes with hole_wizard in the "
         "part first.", "hole_wizard")),

    # --- equations / dimensions -------------------------------------------------------
    (r"controlled by the equation|already has an equation",
     Fix("An equation drives this dimension. Change the equation (or its global variable) "
         "instead.", "list_equations")),
    (r"driven \(reference\)|reference \(driven\)",
     Fix("Reference (driven) dimensions follow the geometry and cannot be set. Change the "
         "driving dimension or feature instead.", "list_dimensions")),

    # --- files -------------------------------------------------------------------------
    (r"template not found|no drawing template|could not create drawing from",
     Fix("The document template was not found. Pass template= with a full path to a "
         ".DRWDOT/.PRTDOT, or check the template paths.", "get_solidworks_info")),
    (r"file not found|no such file|model not found",
     Fix("The file does not exist at that path. Use a full absolute path including the "
         "extension.")),
    (r"failed to open|could not open|import failed",
     Fix("SolidWorks could not open the file: wrong type, newer SolidWorks version, or "
         "corrupt. For STEP/IGES/Parasolid use import_step.")),
    (r"would overwrite the originals",
     Fix("The copy would overwrite the source files. Choose another folder or add a "
         "prefix/suffix.")),
    (r"export failed|image export failed",
     Fix("Export failed. Check the extension suits the document (PDF/DXF/DWG only from "
         "drawings; STEP/IGES/STL/3MF/X_T from parts and assemblies) and that the folder is "
         "writable and the file is not open elsewhere.", "get_document_info")),
    (r"save failed",
     Fix("Save failed. Check the folder is writable and the file is not open read-only "
         "elsewhere; to keep the original untouched, save a copy to a scratch path.",
         "save_document", {"filepath": "<scratch path>"})),

    # --- feature-specific failures ----------------------------------------------------
    (r"fillet (not made|failed)|radius too big",
     Fix("The fillet could not be built, usually because the radius is larger than the "
         "faces next to the edge allow. Try a smaller radius or fewer edges.")),
    (r"chamfer (failed|not made)",
     Fix("The chamfer could not be built. Check that edges are selected (list_edges, then "
         "select_by_id) and try a smaller distance.", "get_selection")),
    (r"shell failed|wall may be too thick",
     Fix("The shell failed. Try a thinner wall, or remove a different face.")),
    (r"offset failed",
     Fix("The offset failed. Try the other sign or a smaller distance/inset.")),
    (r"linear pattern failed|instances may run off",
     Fix("The pattern failed: instances may run off the part. Try a smaller spacing or count, "
         "or reverse=true.")),
    (r"mate failed",
     Fix("The mate failed. Check the two faces suit the mate type (concentric needs round "
         "faces, coincident flat ones), try align or flip, and look for conflicting mates.",
         "list_mates")),
    (r"did not accept size|hole failed|counterbore failed",
     Fix("Hole Wizard rejected the size or placement. Use a listed size format (M6, "
         "M8x1.25, 1/4-20, #10-32) and points on one flat face. For a non-standard diameter "
         "use add_custom_hole.")),
    (r"rebuild error|rebuild failed",
     Fix("The model has rebuild errors. Review what changed and undo the last edit if it "
         "caused them.", "compare_to_snapshot")),
    (r"-2147352567|exception occurred",
     Fix("SolidWorks raised an error inside the API call, usually from the current selection "
         "or document state. Check the active document and selection, then retry once.",
         "get_document_info")),
]

_COMPILED = [(re.compile(p, re.IGNORECASE), fix) for p, fix in RULES]

# Fallbacks by error_name when no message rule matches.
BY_ERROR_NAME: Dict[str, Fix] = {
    "swConnectionError": _RECONNECT,
    "swSolidWorksNotFound": Fix("SolidWorks was not found.", "get_solidworks_info"),
    "swNoActiveDocument": Fix("No suitable document is active.", "list_open_documents"),
    "swSketchError": Fix("The sketch step failed; check the sketch state.",
                         "get_sketch_status"),
    "swSelectionError": Fix("The selection is wrong or empty; read what is selected.",
                            "get_selection"),
    "swFeatureError": Fix("The feature failed. Check the feature tree for errors and the "
                          "inputs it used.", "list_features"),
    "swFileNotFoundError": Fix("The file was not found; use a full absolute path."),
    "swFileLoadError": Fix("The file could not be opened or created."),
    "swFileSaveError": Fix("Save failed; check the path is writable."),
    "swInvalidFileType": Fix("Wrong file type for this tool; check the extension."),
    "swTemplateNotFound": Fix("Template not found.", "get_solidworks_info"),
    "swInvalidInput": Fix("An argument value is not accepted. The message lists what is "
                          "allowed; fix the argument and call the same tool again."),
    "swExportError": Fix("Export failed; check the extension suits the document.",
                         "get_document_info"),
}


def suggest(message: str, error_name: Optional[str] = None,
            tool: Optional[str] = None) -> Optional[Dict]:
    """Return {"hint", "next_tool"?, "args"?} for a failed call, or None if nothing fits."""
    msg = (message or "").strip()
    for rx, fix in _COMPILED:
        if rx.search(msg):
            return fix.for_tool(tool)
    if error_name and error_name in BY_ERROR_NAME:
        return BY_ERROR_NAME[error_name].for_tool(tool)
    return None


def suggest_for_result(result: Dict, tool: Optional[str] = None) -> Optional[Dict]:
    if not result or result.get("success"):
        return None
    return suggest(str(result.get("message", "")), result.get("error_name"), tool)


def format_fix(fix: Optional[Dict]) -> str:
    """Lines to append under an error. Empty string when there is no suggestion."""
    if not fix:
        return ""
    lines = [f"Suggested fix: {fix['hint']}"]
    if fix.get("next_tool"):
        args = fix.get("args") or {}
        arg_text = ", ".join(f"{k}={v!r}" for k, v in args.items())
        lines.append(f"Try next: {fix['next_tool']}({arg_text})")
    return "\n".join(lines)
