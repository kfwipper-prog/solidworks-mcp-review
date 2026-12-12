"""The live-run helpers that can be checked without SolidWorks: the read-only preflight in
scripts/run_live_tests.py, the reply parser and tool calls of tests/live/test_merged_prs_live.py, and
docs/LIVE_CHECKS.md."""

import ast
import asyncio
import importlib.util
import json
import re
from pathlib import Path

import pytest

import solidworks_mcp.server as srv
from solidworks_mcp.tool_aliases import ALIASES

ROOT = Path(__file__).resolve().parents[2]
LIVE_SMOKE = ROOT / "tests" / "live" / "test_merged_prs_live.py"
DOC = ROOT / "docs" / "LIVE_CHECKS.md"


def _runner():
    spec = importlib.util.spec_from_file_location("run_live_tests", ROOT / "scripts" / "run_live_tests.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------- preflight
def _probes(**over):
    p = {"pywin32": lambda: True, "running": lambda: True, "documents": lambda: ("34.0.0", []),
         "memory": lambda: 2.0, "dialogs": lambda: []}
    p.update(over)
    return p


def _nist(tmp_path, keys):
    d = tmp_path / "nist"
    d.mkdir()
    for k in keys:
        (d / f"nist_{k}_part.SLDPRT").write_bytes(b"")
    return str(d)


def _levels(rows):
    return {name: lvl for lvl, name, _ in rows}


def test_preflight_all_good(tmp_path):
    rt = _runner()
    rows = rt.preflight({"NIST_PARTS_DIR": _nist(tmp_path, rt.NIST_KEYS)}, _probes())
    assert {lvl for lvl, _, _ in rows} == {"ok"}, rows
    assert _levels(rows)["NIST parts"] == "ok"


def _raise(*a):
    raise OSError("no")


@pytest.mark.parametrize("over, name, level", [
    ({"pywin32": lambda: (_ for _ in ()).throw(ImportError("pythoncom"))}, "pywin32", "fail"),
    ({"running": lambda: False}, "SolidWorks", "fail"),
    ({"documents": _raise}, "SolidWorks", "fail"),
    ({"documents": lambda: ("34.0.0", ["Bracket.SLDPRT", "Sheet.SLDDRW"])}, "open documents", "warn"),
    ({"memory": lambda: 9.5}, "memory", "warn"),
    ({"dialogs": lambda: [("SOLIDWORKS", "Recover documents?")]}, "dialogs", "warn"),
])
def test_preflight_flags(tmp_path, over, name, level):
    rt = _runner()
    rows = rt.preflight({"NIST_PARTS_DIR": _nist(tmp_path, rt.NIST_KEYS)}, _probes(**over))
    assert _levels(rows)[name] == level, rows


def test_preflight_never_calls_solidworks_without_pywin32(tmp_path):
    rt = _runner()
    called = []
    rows = rt.preflight({"NIST_PARTS_DIR": str(tmp_path)}, _probes(
        pywin32=_raise, running=lambda: called.append("running") or True))
    assert called == [] and _levels(rows)["pywin32"] == "fail"


def test_preflight_memory_limit_and_parts(tmp_path):
    rt = _runner()
    rows = rt.preflight({"SW_TEST_MAX_MEM_GB": "ten", "NIST_PARTS_DIR": _nist(tmp_path, ["ctc_05"])}, _probes())
    lv = _levels(rows)
    assert lv["memory limit"] == "fail" and lv["NIST parts"] == "warn"
    assert "missing ctc_01" in next(m for _, n, m in rows if n == "NIST parts")
    rows = rt.preflight({"NIST_PARTS_DIR": str(tmp_path / "nowhere")}, _probes())
    assert _levels(rows)["NIST parts"] == "warn"


def test_preflight_cli_exit_code(monkeypatch, capsys):
    rt = _runner()
    monkeypatch.setattr(rt, "preflight", lambda: [("ok", "a", "x"), ("warn", "b", "y")])
    assert rt.main(["--preflight"]) == 0
    monkeypatch.setattr(rt, "preflight", lambda: [("fail", "a", "x")])
    assert rt.main(["--preflight"]) == 1
    assert "[FAIL] a: x" in capsys.readouterr().out


# ---------------------------------------------------------------------------- the live smoke run
def _smoke_tree():
    return ast.parse(LIVE_SMOKE.read_text(encoding="utf-8"))


def _parse_reply():
    tree = _smoke_tree()
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "parse_reply")
    ns = {"json": json, "re": re}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(LIVE_SMOKE), "exec"), ns)
    return ns["parse_reply"]


def test_reply_parser_reads_the_servers_format():
    parse = _parse_reply()
    ok = parse(srv.format_result({"success": True, "message": "3 features", "data": {"holes": [1], "n": 3}}))
    assert ok["success"] and ok["message"] == "3 features" and ok["data"] == {"holes": [1], "n": 3}
    bad = parse(srv.format_result({"success": False, "message": "No file", "error_code": 2}, "export_file"))
    assert not bad["success"] and bad["message"] == "No file" and bad["data"] == {}
    note = "Note: 'describe_features' is now called 'list_features'. The old name still works."
    aliased = parse(srv.format_result({"success": True, "message": "m", "data": {"a": 1}}) + "\n" + note)
    assert aliased["data"] == {"a": 1} and "list_features" in aliased["text"]


def _calls():
    """Every c.call("tool", key=value, ...) in the live smoke run, with its keyword names."""
    out = []
    for n in ast.walk(_smoke_tree()):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "call" \
                and n.args and isinstance(n.args[0], ast.Constant):
            out.append((n.args[0].value, {k.arg for k in n.keywords}))
    return out


def test_every_live_smoke_call_matches_a_tool_schema():
    tools = {t.name: t.inputSchema for t in asyncio.run(srv.list_tools())}
    calls = _calls()
    assert len(calls) > 20
    for name, kws in calls:
        alias = ALIASES.get(name)
        schema = tools[alias.target if alias else name]
        props = set(schema.get("properties", {})) | set(getattr(alias, "old_props", None) or {})
        fixed = set(getattr(alias, "fixed", None) or {})
        assert kws <= props - fixed, (name, kws - props)
        assert set(schema.get("required", [])) - fixed <= kws, (name, schema.get("required"))


def test_live_smoke_checks_are_listed_in_the_doc():
    names = [n.args[0].value for n in ast.walk(_smoke_tree())
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "check"]
    assert len(names) >= 14
    doc = DOC.read_text(encoding="utf-8")
    for nm in names:
        tool = re.match(r"[a-z_]+", nm).group(0)
        assert f"`{tool}" in doc, nm


# ---------------------------------------------------------------------------- the doc
def test_live_checks_doc_covers_every_review_pr_and_names_real_runs():
    doc = DOC.read_text(encoding="utf-8")
    with_lists = [11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 30, 31, 32, 33, 35]
    for n in with_lists:
        assert re.search(rf"\b{n}\b", doc), f"PR {n} missing"
    for f in set(re.findall(r"run_live_tests\.py (test_\w+)", doc)):
        assert (ROOT / "tests" / "live" / f"{f}.py").exists(), f
    assert "--preflight" in doc
    for line in doc.splitlines():
        if line.startswith("- "):
            assert line.startswith(("- **run**", "- manual:")), line
