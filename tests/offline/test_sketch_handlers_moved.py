"""close_sketch and get_sketch_status moved from server.py into automation/sketches.py
(package 11, refactor phase 1). The server dispatches to the methods and keeps its old
_close_sketch_handler / _get_sketch_status_handler names as thin wrappers."""

import asyncio
import inspect

from solidworks_mcp import server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation.sketches import SketchOperations


def _stub(monkeypatch):
    a = SolidWorksAutomation()
    calls = []
    for name in ("close_sketch", "get_sketch_status"):
        monkeypatch.setattr(a, name, lambda name=name: calls.append(name) or
                            {"success": True, "message": f"{name} ran", "error_code": 0,
                             "error_name": "swSuccess", "data": {}})
    monkeypatch.setattr(server, "sw_automation", a)
    return calls


def test_methods_live_on_the_sketch_mixin():
    for name in ("close_sketch", "get_sketch_status"):
        assert name in vars(SketchOperations), name
        assert "sw_automation" not in inspect.getsource(getattr(SketchOperations, name))


def test_dispatcher_calls_the_methods(monkeypatch):
    calls = _stub(monkeypatch)
    for name in ("close_sketch", "get_sketch_status"):
        out = asyncio.run(server._call_tool_inner(name, {}))[0].text
        assert f"{name} ran" in out
    assert calls == ["close_sketch", "get_sketch_status"]


def test_old_server_names_still_work(monkeypatch):
    calls = _stub(monkeypatch)
    assert server._close_sketch_handler()["message"] == "close_sketch ran"
    assert server._get_sketch_status_handler()["message"] == "get_sketch_status ran"
    assert calls == ["close_sketch", "get_sketch_status"]
