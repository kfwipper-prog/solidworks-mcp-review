"""
Audit log (solidworks_mcp/audit.py): one JSON line per tool call, no file contents.
"""

import asyncio
import datetime as dt
import json
from types import SimpleNamespace

import solidworks_mcp.server as server
from solidworks_mcp.audit import AuditLog, default_dir, sanitize


def _lines(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def test_record_success(tmp_path):
    log = AuditLog(directory=tmp_path)
    p = log.record("draw_line", {"x1": 0, "unit": "mm"},
                   {"success": True, "message": "Line", "data": {"big": "x" * 5000}}, 0.0123)
    rec = _lines(p)[0]
    assert rec["tool"] == "draw_line" and rec["success"] is True
    assert rec["args"] == {"x1": 0, "unit": "mm"}
    assert rec["duration_ms"] == 12.3
    assert "data" not in rec and "message" not in rec
    assert rec["ts"].endswith("Z")
    assert p.name == f"audit-{dt.datetime.now(dt.timezone.utc):%Y-%m-%d}.jsonl"


def test_record_failure_and_exception(tmp_path):
    log = AuditLog(directory=tmp_path)
    log.record("set_dimension", {"name": "D1"}, {"success": False, "message": "No dimension 'D1'",
               "error_code": 107, "error_name": "swInvalidInput"}, 0.5)
    log.record("select_edge", {}, None, 0.01, KeyError("x"))
    a, b = _lines(log.path_for())
    assert a["success"] is False and a["error_name"] == "swInvalidInput" and a["error_code"] == 107
    assert a["message"] == "No dimension 'D1'"
    assert b["success"] is False and b["error_name"] == "KeyError"


def test_no_code_or_long_text_in_log(tmp_path):
    code = "import os\n" + "print('secret')\n" * 100
    log = AuditLog(directory=tmp_path)
    log.record("execute_python", {"code": code}, {"success": True}, 0.1)
    rec = _lines(log.path_for())[0]
    assert "secret" not in json.dumps(rec)
    assert rec["args"]["code"]["chars"] == len(code)
    assert len(rec["args"]["code"]["sha256"]) == 16


def test_sanitize_limits():
    assert sanitize("x" * 1000).endswith("<1000 chars>")
    assert len(sanitize(list(range(500)))) == 51
    deep = {"a": {"b": {"c": {"d": {"e": 1}}}}}
    assert sanitize(deep)["a"]["b"]["c"]["d"] == "<dict>"
    assert sanitize(object()) == "<object>"
    assert sanitize({"pts": [[1, 2, 3]], "ok": True, "n": None}) == {"pts": [[1, 2, 3]], "ok": True, "n": None}


def test_disabled_writes_nothing(tmp_path):
    log = AuditLog(enabled=False, directory=tmp_path)
    assert log.record("draw_line", {}, {"success": True}, 0) is None
    assert not list(tmp_path.iterdir())


def test_unwritable_folder_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    log = AuditLog(directory=blocker / "sub")
    assert log.record("draw_line", {}, {"success": True}, 0) is None
    assert log.record("draw_line", {}, {"success": True}, 0) is None


def test_config_and_env(monkeypatch, tmp_path):
    monkeypatch.delenv("SOLIDWORKS_MCP_AUDIT", raising=False)
    monkeypatch.delenv("SOLIDWORKS_MCP_AUDIT_DIR", raising=False)
    cfg = SimpleNamespace(audit_log=True, audit_log_dir="auto", audit_log_keep_days=7)
    log = AuditLog.from_config(cfg)
    assert log.enabled and log.directory == default_dir() and log.keep_days == 7

    cfg.audit_log_dir = str(tmp_path)
    assert AuditLog.from_config(cfg).directory == tmp_path

    monkeypatch.setenv("SOLIDWORKS_MCP_AUDIT_DIR", str(tmp_path / "env"))
    assert AuditLog.from_config(cfg).directory == tmp_path / "env"

    monkeypatch.setenv("SOLIDWORKS_MCP_AUDIT", "off")
    assert not AuditLog.from_config(cfg).enabled
    cfg.audit_log = False
    monkeypatch.setenv("SOLIDWORKS_MCP_AUDIT", "1")
    assert AuditLog.from_config(cfg).enabled


def test_on_by_default():
    from solidworks_mcp.config import SolidWorksConfig
    c = SolidWorksConfig()
    assert c.audit_log is True and c.audit_log_dir == "auto"


def test_prune_old_files(tmp_path):
    old = tmp_path / "audit-2000-01-01.jsonl"
    old.write_text("{}\n")
    keep = tmp_path / "notes.txt"
    keep.write_text("x")
    log = AuditLog(directory=tmp_path, keep_days=30)
    log.record("draw_line", {}, {"success": True}, 0)
    assert not old.exists() and keep.exists()
    assert log.path_for().exists()


def test_call_tool_writes_one_line(monkeypatch, tmp_path):
    class Ok:
        def list_components(self, **kw):
            return {"success": True, "message": "0 component(s)", "error_code": 0,
                    "error_name": "swSuccess"}
    log = AuditLog(directory=tmp_path)
    monkeypatch.setattr(server, "audit_log", log)
    monkeypatch.setattr(server, "sw_automation", Ok())
    asyncio.run(server.call_tool("list_components", {"unit": "mm"}))
    asyncio.run(server.call_tool("insert_component", {}))   # KeyError path
    a, b = _lines(log.path_for())
    assert (a["tool"], a["success"], a["args"]) == ("list_components", True, {"unit": "mm"})
    assert (b["tool"], b["success"]) == ("insert_component", False)
