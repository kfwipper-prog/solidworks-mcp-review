"""execute_python's sandbox moved from server.py to exec_sandbox.py (package 11, refactor phase 1).

The move must change nothing: server.py re-exports the same objects, the runner works against
whatever automation object it is given, and server._execute_python_fixed still passes the
server's current sw_automation (tests monkeypatch it)."""

import ast
from pathlib import Path

from solidworks_mcp import exec_sandbox, server

NAMES = ["GuardedCom", "_wrap", "_unwrap", "_guarded_call", "_is_guarded", "_BLOCKED_CALLS",
         "_GUARDED_METHODS", "_GUARDED_PREFIXES", "_execute_python_blocked", "_execute_python_enabled"]


class _Auto:
    """Just enough of SolidWorksAutomation for the runner."""
    is_connected = True
    app = None

    def _result(self, success, message, error_code=0, data=None):
        return {"success": success, "message": message, "error_code": int(error_code), "data": data}


def test_server_reexports_the_same_objects():
    for name in NAMES:
        assert getattr(server, name) is getattr(exec_sandbox, name), name


def test_server_no_longer_defines_the_sandbox():
    tree = ast.parse(Path(server.__file__).read_text(encoding="utf-8"))
    defined = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    defined |= {t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets
                if isinstance(t, ast.Name)}
    assert not defined & set(NAMES)


def test_run_uses_the_automation_it_is_given(monkeypatch):
    monkeypatch.setenv("SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON", "1")
    out = exec_sandbox.run("print('hi')\nresult = sw is None and doc is None", _Auto())
    assert out["success"], out
    assert out["data"] == {"stdout": "hi\n", "stderr": "", "result": "True"}


def test_run_refuses_before_checking_the_switch(monkeypatch):
    monkeypatch.delenv("SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON", raising=False)
    out = exec_sandbox.run("sw.CloseAllDocuments(True)", _Auto())
    assert not out["success"] and "CloseAllDocuments" in out["message"]
    out = exec_sandbox.run("result = 1", _Auto())
    assert not out["success"] and "SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON=1" in out["message"]


def test_server_wrapper_passes_the_current_automation(monkeypatch):
    monkeypatch.setenv("SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON", "1")
    monkeypatch.setattr(server, "sw_automation", _Auto())
    out = server._execute_python_fixed("result = 6 * 7")
    assert out["success"] and out["data"]["result"] == "42"
