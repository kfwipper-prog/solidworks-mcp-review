"""
Every MCP tool the server lists must reach an automation method that accepts the arguments the
tool's schema allows. The test swaps the server's automation object for a spy that checks each
call against the real method's signature (inspect.signature(...).bind), then calls every tool
twice through the real call_tool dispatcher: once with only the schema's required arguments and
once with every property in the schema.
"""

import asyncio
import inspect

import pytest

import solidworks_mcp.server as server
from solidworks_mcp.automation import SolidWorksAutomation

# Tools the server answers itself, without one automation method of the same name.
LOCAL_TOOLS = {"get_solidworks_info", "list_features", "close_sketch", "get_sketch_status",
               "set_units", "execute_python",
               "check_flat_dxf"}   # a pure file check, handled in server.py (tests/offline/test_dxfcheck.py)

SAMPLE = {"string": "x", "number": 1.0, "integer": 1, "boolean": False,
          "array": [], "object": {}}


def _tools():
    return asyncio.run(server.list_tools())


TOOLS = _tools()


def _sample(prop):
    if "enum" in prop and prop["enum"]:
        return prop["enum"][0]
    if "default" in prop:
        return prop["default"]
    t = prop.get("type", "string")
    if isinstance(t, list):
        t = t[0]
    return SAMPLE.get(t, "x")


class Spy:
    """Stands in for SolidWorksAutomation: records calls and checks them against real signatures."""

    def __init__(self):
        self.calls = []
        self.errors = []
        self._real = SolidWorksAutomation.__new__(SolidWorksAutomation)

    def _result(self, *a, **kw):
        return SolidWorksAutomation._result(self._real, *a, **kw)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        target = getattr(SolidWorksAutomation, name, None)
        if target is None or not callable(target):
            self.errors.append(f"no automation method {name}")
            raise AttributeError(name)

        def call(*args, **kwargs):
            try:
                inspect.signature(target).bind(self, *args, **kwargs)
            except TypeError as e:
                self.errors.append(f"{name}{tuple(args)} {sorted(kwargs)}: {e}")
            self.calls.append(name)
            return {"success": True, "message": "spy", "error_code": 0, "error_name": "swSuccess",
                    "data": None}
        return call


def _run(name, args, monkeypatch):
    spy = Spy()
    monkeypatch.setattr(server, "sw_automation", spy)
    out = asyncio.run(server.call_tool(name, args))
    return spy, out[0].text


def test_tool_names_unique():
    names = [t.name for t in TOOLS]
    dupes = sorted({n for n in names if names.count(n) > 1})
    assert not dupes, f"tools listed more than once: {dupes}"


def test_schemas_well_formed():
    bad = []
    for t in TOOLS:
        s = t.inputSchema
        props = s.get("properties", {})
        if s.get("type") != "object":
            bad.append(f"{t.name}: schema type is not object")
        for r in s.get("required", []):
            if r not in props:
                bad.append(f"{t.name}: required '{r}' is not a property")
        if not (t.description or "").strip():
            bad.append(f"{t.name}: no description")
    assert not bad, "\n".join(bad)


@pytest.mark.parametrize("tool", [t for t in TOOLS if t.name not in LOCAL_TOOLS], ids=lambda t: t.name)
@pytest.mark.parametrize("mode", ["required_only", "all_properties"])
def test_tool_dispatch_matches_method(tool, mode, monkeypatch):
    props = tool.inputSchema.get("properties", {})
    keys = tool.inputSchema.get("required", []) if mode == "required_only" else list(props)
    args = {k: _sample(props.get(k, {})) for k in keys}
    spy, text = _run(tool.name, args, monkeypatch)
    assert "Unknown tool" not in text, f"{tool.name} has no handler in call_tool"
    assert not spy.errors, "\n".join(spy.errors)
    assert spy.calls, f"{tool.name} reached no automation method: {text}"
    assert text.startswith("[SUCCESS]"), text


def test_local_tools_are_listed():
    names = {t.name for t in TOOLS}
    assert LOCAL_TOOLS <= names, sorted(LOCAL_TOOLS - names)


def test_unknown_tool_reports_error(monkeypatch):
    spy, text = _run("no_such_tool", {}, monkeypatch)
    assert "Unknown tool" in text


def test_every_handled_name_is_listed():
    """Names call_tool dispatches but list_tools never offers are dead code or a missing schema."""
    import ast
    src = inspect.getsource(server._call_tool_inner)   # call_tool wraps it with the document guard
    handled = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "name":
            for c in node.comparators:
                if isinstance(c, ast.Constant) and isinstance(c.value, str):
                    handled.add(c.value)
                elif isinstance(c, (ast.List, ast.Tuple, ast.Set)):
                    handled |= {e.value for e in c.elts if isinstance(e, ast.Constant)}
    listed = {t.name for t in TOOLS}
    assert not handled - listed, f"handled but not listed: {sorted(handled - listed)}"
    assert not listed - handled, f"listed but not handled: {sorted(listed - handled)}"
