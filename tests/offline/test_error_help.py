"""
Error-to-fix lookup (solidworks_mcp/error_help.py) and how failures are shown to the client.
"""

import asyncio

import pytest

import solidworks_mcp.server as server
from solidworks_mcp import error_help as eh

TOOL_NAMES = {t.name for t in asyncio.run(server.list_tools())}

# (message, error_name, failing tool, expected next tool or None)
CASES = [
    ("No document open. Use create_new_part first.", "swNoActiveDocument", "draw_line",
     "list_open_documents"),
    ("Not connected to SolidWorks", "swConnectionError", "list_features", "connect_solidworks"),
    ("Error: (-2147023174, 'The RPC server is unavailable.', None, None)", "swUnknownError",
     "extrude_sketch", "connect_solidworks"),
    ("Error: (-2147418111, 'Call was rejected by callee.', None, None)", "swUnknownError",
     "extrude_sketch", None),
    ("Error: (-2147352573, 'Member not found.', None, None)", "swUnknownError", "shell", None),
    ("No active sketch: call create_sketch first", "swSketchError", "draw_slot", "create_sketch"),
    ("Failed - ensure sketch is active", "swSketchError", "draw_polygon", "create_sketch"),
    ("Extrusion failed on sketch 'Sketch2'. Ensure sketch has a closed profile", "swFeatureError",
     "extrude_sketch", "get_sketch_status"),
    ("No edges selected. Use select_edge first.", "swFeatureError", "fillet_edges", "list_edges"),
    ("No face selected. Select the face(s) to remove with select_face first.", "swFeatureError",
     "shell", "list_faces"),
    ("No face within 1 mm of (1, 2, 3) mm.", "swSelectionError", "select_face", "list_faces"),
    ("No visible edge within 1 mm of the leader point", "swInvalidInput", "add_datum_tag",
     "list_drawing_items"),
    ("No visible edge within 1 mm of (1, 2, 3)", "swSelectionError", "select_edge", "list_edges"),
    ("No feature named 'Boss-Extrude9'", "swInvalidInput", "delete_feature", "list_features"),
    ("No component 'bracket-9'", "swInvalidInput", "move_component", "list_components"),
    ("No dimension 'D9@Sketch1'", "swInvalidInput", "set_dimension", "list_dimensions"),
    ("No dimension 'RD9@Drawing View1'", "swInvalidInput", "edit_drawing_dimension",
     "list_drawing_items"),
    ("View 'Drawing View9' not found", "swInvalidInput", "add_center_marks",
     "list_drawing_items"),
    ("No configuration 'Long'", "swInvalidInput", "activate_configuration",
     "list_configurations"),
    ("D1@Boss-Extrude1 is controlled by the equation \"Thickness\"", "swInvalidInput",
     "set_dimension", "list_equations"),
    ("Document has never been saved. Provide a filepath.", "swFileSaveError", "save_document",
     "save_document"),
    ("Save the model first (drawings need a saved file)", "swInvalidInput", "create_drawing",
     "save_document"),
    ("No drawing template found", "swTemplateNotFound", "create_drawing", "get_solidworks_info"),
    ("No snapshot for Part1; call snapshot_model first", "swInvalidInput", "compare_to_snapshot",
     "snapshot_model"),
    ("Active document is not an assembly", "swFeatureError", "add_mate", "list_open_documents"),
    ("Hole Wizard works on parts; open the part first", "swInvalidInput", "hole_wizard",
     "list_open_documents"),
    ("No axis 'Axis3'", "swInvalidInput", "circular_pattern_features", "create_axis"),
    ("Mate failed (code 3). The faces may not suit a concentric mate", "swFeatureError",
     "add_mate", "list_mates"),
    ("Export failed (error 2). Check the file extension", "swExportError", "export_file",
     "get_document_info"),
    ("Chamfer failed - select edges first", "swFeatureError", "chamfer_edges", "get_selection"),
    ("Something nobody has seen", "swSelectionError", "select_face", "get_selection"),
]


@pytest.mark.parametrize("msg,err,tool,expected", CASES, ids=[c[0][:40] for c in CASES])
def test_lookup(msg, err, tool, expected):
    fix = eh.suggest(msg, err, tool)
    assert fix and fix["hint"], f"no suggestion for {msg!r}"
    assert fix.get("next_tool") == expected


def test_unknown_message_and_name_gives_nothing():
    assert eh.suggest("all good?", "swSuccess", "draw_line") is None
    assert eh.suggest_for_result({"success": True, "message": "No feature named x"}) is None


def test_every_next_tool_exists():
    fixes = [f for _, f in eh.RULES] + list(eh.BY_ERROR_NAME.values())
    bad = sorted({n for f in fixes for n in (f.next_tool, f.drawing_tool) if n and n not in TOOL_NAMES})
    assert not bad, f"error_help points at tools that do not exist: {bad}"


def test_suggested_args_are_real_arguments():
    schemas = {t.name: t.inputSchema.get("properties", {}) for t in asyncio.run(server.list_tools())}
    fixes = [f for _, f in eh.RULES] + list(eh.BY_ERROR_NAME.values())
    bad = [(f.next_tool, k) for f in fixes if f.next_tool for k in f.args
           if k not in schemas[f.next_tool]]
    assert not bad, bad


def test_error_names_are_real():
    from solidworks_mcp.constants import SwErrors
    assert set(eh.BY_ERROR_NAME) <= {e.name for e in SwErrors}


def test_format_result_appends_fix():
    r = {"success": False, "message": "No feature named 'Cut9'", "error_code": 107,
         "error_name": "swInvalidInput"}
    text = server.format_result(r, "delete_feature")
    assert text.startswith("[ERROR] No feature named 'Cut9'")
    assert "Suggested fix:" in text
    assert "Try next: list_features()" in text


def test_format_result_success_has_no_fix():
    r = {"success": True, "message": "ok", "error_code": 0, "error_name": "swSuccess"}
    assert "Suggested fix" not in server.format_result(r, "draw_line")


def test_format_shows_args():
    text = eh.format_fix(eh.suggest("No active sketch: call create_sketch first"))
    assert "Try next: create_sketch(plane='Front')" in text


def test_dispatcher_exception_gets_hint(monkeypatch):
    """A KeyError (missing required argument) inside call_tool comes back with a hint."""
    class Boom:
        def insert_component(self, *a, **kw):
            raise AssertionError("not reached: arguments['filepath'] raises first")
    monkeypatch.setattr(server, "sw_automation", Boom())
    out = asyncio.run(server.call_tool("insert_component", {}))[0].text
    assert out.startswith("[ERROR]")
    assert "required argument" in out


def test_error_result_through_call_tool(monkeypatch):
    class Fails:
        def list_components(self, **kw):
            return {"success": False, "message": "Active document is not an assembly",
                    "error_code": 103, "error_name": "swFeatureError"}
    monkeypatch.setattr(server, "sw_automation", Fails())
    out = asyncio.run(server.call_tool("list_components", {}))[0].text
    assert "Try next: list_open_documents()" in out
