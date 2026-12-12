"""
select_face and select_edge merged into select_geometry(kind=face|edge) (issue #8, proposal 10).

find_face and select_by_id stay as they are (they pick by description and by id). The old names
work through tool_aliases.py with kind fixed; the select_face and select_edge methods stay, because
other tools and tests/live call them.
"""

import asyncio

import solidworks_mcp.server as server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.constants import SwErrors


class _Spy(SolidWorksAutomation):
    def __init__(self):
        super().__init__()
        self.calls = []

    def select_face(self, x, y, z, append=False, component=None, unit=None):
        self.calls.append(("face", x, y, z, append, component, unit))
        return self._result(True, "face selected", SwErrors.swSuccess)

    def select_edge(self, x, y, z, append=False, unit=None):
        self.calls.append(("edge", x, y, z, append, unit))
        return self._result(True, "edge selected", SwErrors.swSuccess)


def test_kind_face_runs_select_face_with_every_argument():
    s = _Spy()
    r = s.select_geometry("face", 1, 2, 3, append=True, component="bracket-1", unit="inch")
    assert r["success"] and s.calls == [("face", 1, 2, 3, True, "bracket-1", "inch")]


def test_kind_edge_runs_select_edge():
    s = _Spy()
    r = s.select_geometry(" Edge ", 4, 5, 6, append=True, unit="mm")
    assert r["success"] and s.calls == [("edge", 4, 5, 6, True, "mm")]


def test_edge_with_component_is_refused_before_selecting():
    s = _Spy()
    r = s.select_geometry("edge", 0, 0, 0, component="bracket-1")
    assert not r["success"] and r["error_name"] == "swInvalidInput" and s.calls == []


def test_unknown_kind_is_refused():
    s = _Spy()
    r = s.select_geometry("vertex", 0, 0, 0)
    assert not r["success"] and r["error_name"] == "swInvalidInput" and s.calls == []


def test_tool_runs_through_call_tool(monkeypatch):
    s = _Spy()
    monkeypatch.setattr(server, "sw_automation", s)
    out = asyncio.run(server.call_tool("select_geometry", {"kind": "edge", "x": 1, "y": 2, "z": 3}))
    assert "edge selected" in out[0].text and s.calls == [("edge", 1, 2, 3, False, None)]


def test_old_names_still_work(monkeypatch):
    s = _Spy()
    monkeypatch.setattr(server, "sw_automation", s)
    out = asyncio.run(server.call_tool("select_face", {"x": 1, "y": 2, "z": 3, "component": "c-1"}))
    assert "face selected" in out[0].text and "select_geometry" in out[-1].text
    out = asyncio.run(server.call_tool("select_edge", {"x": 1, "y": 2, "z": 3, "append": True}))
    assert "edge selected" in out[0].text
    assert s.calls == [("face", 1, 2, 3, False, "c-1", None), ("edge", 1, 2, 3, True, None)]


def test_old_name_refuses_the_other_kind(monkeypatch):
    s = _Spy()
    monkeypatch.setattr(server, "sw_automation", s)
    out = asyncio.run(server.call_tool("select_edge", {"kind": "face", "x": 1, "y": 2, "z": 3}))
    assert out[0].text.startswith("[ERROR]") and s.calls == []


def test_missing_point_gets_the_required_argument_hint(monkeypatch):
    monkeypatch.setattr(server, "sw_automation", _Spy())
    out = asyncio.run(server.call_tool("select_edge", {"x": 1}))[0].text
    assert out.startswith("[ERROR]") and "required argument" in out


def test_listed_tools():
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert "select_geometry" in names and not {"select_face", "select_edge"} & names
    assert {"find_face", "select_by_id"} <= names
