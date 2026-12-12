"""
Old tool names (solidworks_mcp/tool_aliases.py).

Every alias points at a listed tool and reaches the same automation method with the same
arguments; the reply names the new tool; aliases stay out of the tool list unless
SOLIDWORKS_MCP_LIST_ALIASES=1; merged aliases add their fixed arguments and refuse a clash.
"""

import asyncio
import inspect

import pytest

import solidworks_mcp.server as server
from solidworks_mcp import tool_aliases as ta
from solidworks_mcp import tool_catalog as cat
from solidworks_mcp.automation import SolidWorksAutomation

TOOLS = asyncio.run(server.list_tools())
NAMES = {t.name for t in TOOLS}


class Recorder:
    """Stands in for SolidWorksAutomation: records (method, args, kwargs) of every call."""

    def __init__(self):
        self.calls = []
        self._real = SolidWorksAutomation.__new__(SolidWorksAutomation)

    def _result(self, *a, **kw):
        return SolidWorksAutomation._result(self._real, *a, **kw)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        target = getattr(SolidWorksAutomation, name, None)
        if target is None or not callable(target):
            raise AttributeError(name)

        def call(*args, **kwargs):
            inspect.signature(target).bind(self, *args, **kwargs)
            self.calls.append((target.__name__, args, kwargs))
            return {"success": True, "message": "recorded", "error_code": 0,
                    "error_name": "swSuccess", "data": None}
        return call


def _call(name, args, monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(server, "sw_automation", rec)
    out = asyncio.run(server.call_tool(name, dict(args)))
    return rec, out[-1].text


def _sample_args(tool_name):
    tool = next(t for t in TOOLS if t.name == tool_name)
    props = tool.inputSchema.get("properties", {})
    out = {}
    for k in tool.inputSchema.get("required", []):
        p = props[k]
        t = p.get("type", "string")
        out[k] = p["enum"][0] if p.get("enum") else {"number": 2.0, "integer": 2, "boolean": True,
                                                     "array": [], "object": {}}.get(t, "x")
    return out


def test_every_alias_targets_a_listed_tool():
    missing = {old: a.target for old, a in ta.ALIASES.items() if a.target not in NAMES}
    assert not missing, f"aliases pointing at tools that are not listed: {missing}"


def test_no_alias_shadows_a_listed_tool():
    clash = sorted(set(ta.ALIASES) & NAMES)
    assert not clash, f"an alias has the same name as a listed tool: {clash}"


def test_aliases_are_not_chained():
    chained = [old for old, a in ta.ALIASES.items() if a.target in ta.ALIASES]
    assert not chained, chained


def test_old_names_are_not_in_the_catalog():
    """The catalog describes the new names; an old name left there would be a stale entry."""
    stale = sorted(set(ta.ALIASES) & (set(cat.TOOL_GROUP) | set(cat.DESCRIPTIONS) | set(cat.TOOL_PROPS)))
    assert not stale, stale


def test_fixed_and_renamed_arguments_exist_on_the_target():
    by_name = {t.name: t for t in TOOLS}
    bad = []
    for old, a in ta.ALIASES.items():
        props = by_name[a.target].inputSchema.get("properties", {})
        bad += [f"{old}: fixed {k}" for k in a.fixed if k not in props]
        bad += [f"{old}: renamed {k}->{n}" for k, n in a.renamed_args.items() if n not in props]
    assert not bad, bad


@pytest.mark.parametrize("old", sorted(o for o, a in ta.ALIASES.items() if a.adapt is None))
def test_alias_runs_the_same_method_as_its_target(old, monkeypatch):
    """Aliases with an `adapt` step change the arguments; each has its own test."""
    a = ta.ALIASES[old]
    args = _sample_args(a.target)
    old_args = {k: v for k, v in args.items() if k not in a.fixed}
    back = {new: o for o, new in a.renamed_args.items()}
    old_args = {back.get(k, k): v for k, v in old_args.items()}
    rec_new, text_new = _call(a.target, {**args, **a.fixed}, monkeypatch)
    rec_old, text_old = _call(old, old_args, monkeypatch)
    assert text_new.startswith("[SUCCESS]"), text_new
    assert text_old.startswith("[SUCCESS]"), text_old
    assert rec_old.calls == rec_new.calls
    assert f"'{old}' is now called '{a.target}'" in text_old
    assert "is now called" not in text_new


def test_audit_log_records_the_new_name(monkeypatch):
    seen = []
    monkeypatch.setattr(server.audit_log, "record", lambda name, *a, **k: seen.append(name))
    _call("edit_note", {"name": "Note1", "text": "A"}, monkeypatch)
    assert seen == ["edit_drawing_note"]


def test_old_method_names_still_exist_for_the_live_tests():
    """tests/live call automation methods by their old names."""
    for old, a in ta.ALIASES.items():
        if not a.fixed and not a.renamed_args and hasattr(SolidWorksAutomation, a.target):
            assert getattr(SolidWorksAutomation, old) is getattr(SolidWorksAutomation, a.target), old


def test_aliases_are_not_listed_by_default(monkeypatch):
    monkeypatch.delenv("SOLIDWORKS_MCP_LIST_ALIASES", raising=False)
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert not set(ta.ALIASES) & names


def test_aliases_are_listed_when_asked(monkeypatch):
    monkeypatch.setenv("SOLIDWORKS_MCP_LIST_ALIASES", "1")
    tools = asyncio.run(server.list_tools())
    by_name = {t.name: t for t in tools}
    assert set(ta.ALIASES) <= set(by_name)
    names = [t.name for t in tools]
    assert len(names) == len(set(names))
    for old, a in ta.ALIASES.items():
        t, target = by_name[old], by_name[a.target]
        group = cat.TOOL_GROUP[a.target]
        assert t.description.startswith(f"[{group}] Old name for {a.target}"), t.description
        props = t.inputSchema.get("properties", {})
        assert not set(a.fixed) & set(props)
        back = {new: o for o, new in a.renamed_args.items()}
        want = {back.get(k, k) for k in target.inputSchema.get("properties", {})} - set(a.fixed)
        assert set(props) == want | set(a.old_props)
        assert set(t.inputSchema.get("required", [])) <= set(props)
    # the listed tools themselves are unchanged
    assert [x for x in tools if x.name not in ta.ALIASES] == TOOLS


def test_resolve_passes_other_names_through():
    assert ta.resolve("draw_line", {"x1": 1}) == ("draw_line", {"x1": 1}, None)
    assert ta.resolve("no_such_tool", None) == ("no_such_tool", {}, None)


def test_resolve_adds_fixed_arguments_and_refuses_a_clash(monkeypatch):
    monkeypatch.setitem(ta.ALIASES, "old_merged", ta.Alias("new_tool", fixed={"mode": "full"},
                                                           renamed_args={"path": "filepath"}))
    name, args, note = ta.resolve("old_merged", {"path": "a.sldprt", "unit": "mm"})
    assert name == "new_tool"
    assert args == {"filepath": "a.sldprt", "unit": "mm", "mode": "full"}
    assert "new_tool" in note
    assert ta.resolve("old_merged", {"mode": "full"})[1] == {"mode": "full"}
    with pytest.raises(ValueError, match="always uses mode='full'"):
        ta.resolve("old_merged", {"mode": "summary"})


def test_a_clashing_alias_call_is_refused_before_running(monkeypatch):
    monkeypatch.setitem(ta.ALIASES, "old_merged", ta.Alias("edit_drawing_note", fixed={"text": "X"}))
    rec, text = _call("old_merged", {"name": "Note1", "text": "Y"}, monkeypatch)
    assert text.startswith("[ERROR]") and "always uses text='X'" in text
    assert rec.calls == []


def test_force_is_still_refused_through_an_alias(monkeypatch):
    rec, text = _call("edit_note", {"name": "Note1", "text": "A", "force": True}, monkeypatch)
    assert text.startswith("[ERROR]") and "'force' is not accepted" in text
    assert rec.calls == []
