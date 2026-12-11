"""
Offline tests for the reliability/safety fixes from the Dec 10 code review:

* the scratch-document guard (docguard.py + close_document / save_document / call_tool wiring)
* never replacing existing SolidWorks files (save_document, export_file, pack_and_go)
* insert_fasteners' part builder never closing the user's document when part creation fails
* unit handling (unknown units refused, 'inch' vs 'in' spellings)
* every SwErrors name used in the code exists
* execute_python refusing calls that close documents or SolidWorks

A small fake SolidWorks (FakeApp / FakeDoc) stands in for COM. Nothing here talks to SolidWorks.
"""

import asyncio
import re
from pathlib import Path

import pytest

import solidworks_mcp.server as server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import documents as documents_mod
from solidworks_mcp.constants import SwErrors
from solidworks_mcp.docguard import DocGuard, doc_key, unique_path, write_target_problem
from solidworks_mcp.utils.units import UnitConverter

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# fake SolidWorks (shared recording fake, see fakesw.py)
# ---------------------------------------------------------------------------

from fakesw import FakeApp, Var as _Var  # noqa: E402


@pytest.fixture
def fake(monkeypatch):
    """A real SolidWorksAutomation wired to a FakeApp, with a fresh DocGuard."""
    monkeypatch.setattr(documents_mod.win32com.client, "VARIANT", _Var, raising=False)
    monkeypatch.setattr(documents_mod, "find_template", lambda kind: "")
    app = FakeApp()
    a = SolidWorksAutomation()
    a._sw_app = app
    a._connected = True
    g = DocGuard()
    a._doc_guard = g
    return a, app, g


def _call(a, g, fn, *args, tool="", **kw):
    """Run one automation call wrapped in guard snapshots, like the server does."""
    g.before_call(a._open_docs_or_none())
    try:
        return fn(*args, **kw)
    finally:
        g.after_call(a._open_docs_or_none(), tool or fn.__name__)


# ---------------------------------------------------------------------------
# DocGuard bookkeeping (instance-based since the Dec 10 external review; more in test_doc_guard.py)
# ---------------------------------------------------------------------------

def test_guard_docs_appearing_during_or_between_calls_are_not_owned():
    g = DocGuard()
    d1, d2 = object(), object()
    g.before_call([])
    g.after_call([d1], "create_new_part")      # appeared during a call, but was never registered
    g.before_call([d1, d2])                      # appeared between calls
    assert not g.can_close(d1) and not g.can_close(d2)


def test_guard_forgets_closed_docs():
    g = DocGuard()
    d = object()
    g.register_created(d, "title:Part1")
    g.before_call([])                             # closed
    assert g.record_for(d) is None and not g.can_close(d)


def test_doc_key_uses_path_then_title():
    assert doc_key("", "Part1") == "title:Part1"
    k = doc_key("/work/Bracket.SLDPRT", "Bracket")
    assert not k.startswith("title:") and k == k.lower()


# ---------------------------------------------------------------------------
# close_document / save_document through the guard
# ---------------------------------------------------------------------------

def test_close_document_refuses_users_document(fake):
    a, app, g = fake
    app.add("Bracket", r"C:\work\Bracket.SLDPRT")
    r = _call(a, g, a.close_document)
    assert not r["success"] and "Refusing to close" in r["message"]
    assert app.ops("close", "quit") == []


def test_close_document_closes_scratch_document(fake):
    a, app, g = fake
    app.add("Bracket", r"C:\work\Bracket.SLDPRT")
    assert _call(a, g, a.create_new_part)["success"]
    r = _call(a, g, a.close_document)
    assert r["success"], r
    assert [c["title"] for c in app.ops("close")] == ["Part1"]
    assert [d.title for d in app.docs] == ["Bracket"]


def test_close_document_has_no_force_override(fake):
    a, app, g = fake
    app.add("Bracket", r"C:\work\Bracket.SLDPRT")
    with pytest.raises(TypeError):
        a.close_document(False, True)
    assert app.ops("close", "quit") == []


def test_save_in_place_refused_for_users_document(fake):
    a, app, g = fake
    app.add("Bracket", r"C:\work\Bracket.SLDPRT")
    r = _call(a, g, a.save_document)
    assert not r["success"] and app.ops("save") == []


def test_save_as_refused_for_users_document(fake, tmp_path):
    a, app, g = fake
    d = app.add("Bracket", r"C:\work\Bracket.SLDPRT")
    r = _call(a, g, a.save_document, str(tmp_path / "copy.SLDPRT"))
    assert not r["success"]
    assert d.path == r"C:\work\Bracket.SLDPRT"     # still the user's file
    assert app.ops("save_as", "save_as_copy") == []


def test_save_as_then_in_place_for_scratch(fake, tmp_path):
    a, app, g = fake
    _call(a, g, a.create_new_part)
    target = tmp_path / "scratch.SLDPRT"
    r = _call(a, g, a.save_document, str(target))
    assert r["success"], r
    r2 = _call(a, g, a.save_document)
    assert r2["success"], r2
    assert len(app.ops("save")) == 1


def test_save_as_never_replaces_existing_native_file(fake, tmp_path):
    a, app, g = fake
    _call(a, g, a.create_new_part)
    target = tmp_path / "original.SLDPRT"
    target.write_text("user's part")
    r = _call(a, g, a.save_document, str(target))
    assert not r["success"] and "already exists" in r["message"]
    assert target.read_text() == "user's part"
    assert _call(a, g, a.save_document, str(target), True)["success"]   # overwrite=True


def test_opened_file_can_be_saved_as_copy_but_not_in_place(fake, tmp_path):
    a, app, g = fake
    src = tmp_path / "orig.SLDPRT"
    src.write_text("orig")
    r = _call(a, g, a.open_document, str(src))
    assert r["success"], r
    assert not _call(a, g, a.save_document)["success"]
    assert _call(a, g, a.save_document, str(tmp_path / "work.SLDPRT"))["success"]
    assert src.read_text() == "orig"


def test_open_document_flags_a_file_the_user_already_has_open(fake, tmp_path):
    a, app, g = fake
    src = tmp_path / "mine.SLDPRT"
    src.write_text("x")
    app.add("mine", str(src))
    r = _call(a, g, a.open_document, str(src))
    assert r["success"] and r["data"].get("already_open")
    assert not _call(a, g, a.close_document)["success"]


def test_export_file_never_replaces_native_file(fake, tmp_path):
    a, app, g = fake
    app.add("Bracket", r"C:\work\Bracket.SLDPRT")
    tgt = tmp_path / "Bracket.SLDPRT"
    tgt.write_text("keep")
    r = a.export_file(str(tgt))
    assert not r["success"] and tgt.read_text() == "keep"


def test_server_wires_guard_into_call_tool(fake, monkeypatch):
    a, app, g = fake
    app.add("Bracket", r"C:\work\Bracket.SLDPRT")
    monkeypatch.setattr(server, "sw_automation", a)
    monkeypatch.setattr(server, "doc_guard", g)
    monkeypatch.setattr(server, "_running_app", lambda: app)

    def run(name, args=None):
        return asyncio.run(server.call_tool(name, args or {}))[0].text

    assert run("close_document").startswith("[ERROR]")
    assert app.ops("close") == []
    assert run("create_new_part").startswith("[SUCCESS]")
    assert run("close_document").startswith("[SUCCESS]")
    assert [c["title"] for c in app.ops("close")] == ["Part1"]


# ---------------------------------------------------------------------------
# write-target helpers
# ---------------------------------------------------------------------------

def test_write_target_problem(tmp_path):
    f = tmp_path / "a.SLDPRT"
    assert write_target_problem(str(f)) is None
    f.write_text("x")
    assert "already exists" in write_target_problem(str(f))
    assert write_target_problem(str(f), overwrite=True) is None
    assert write_target_problem(str(f), own_path=str(f)) is None
    step = tmp_path / "a.step"
    step.write_text("x")
    assert "already exists" in write_target_problem(str(step))   # exports are not replaced silently either
    assert write_target_problem(str(step), overwrite=True) is None
    assert "open in SolidWorks" in write_target_problem(str(step), open_paths=[str(step)])


def test_unique_path(tmp_path):
    p = tmp_path / "Asm.SLDDRW"
    assert unique_path(str(p)) == str(p)
    p.write_text("x")
    (tmp_path / "Asm (2).SLDDRW").write_text("x")
    assert unique_path(str(p)) == str(tmp_path / "Asm (3).SLDDRW")


def test_pack_and_go_refuses_existing_targets(fake, tmp_path):
    a, app, g = fake
    src_dir = tmp_path / "src"
    dst = tmp_path / "dst"
    src_dir.mkdir()
    dst.mkdir()
    asm = src_dir / "Top.SLDASM"
    asm.write_text("asm")
    (dst / "Top.SLDASM").write_text("someone else's")
    app.add("Top", str(asm), 2)
    app.GetDocumentDependencies2 = lambda *a: []
    r = a.pack_and_go(str(dst))
    assert not r["success"] and "already exist" in r["message"]
    assert (dst / "Top.SLDASM").read_text() == "someone else's"


# ---------------------------------------------------------------------------
# insert_fasteners part builder
# ---------------------------------------------------------------------------

def test_fastener_builder_never_closes_users_doc(fake, monkeypatch, tmp_path):
    a, app, g = fake
    import solidworks_mcp.automation.fasteners as fm
    monkeypatch.setattr(fm, "_DIR", str(tmp_path))
    app.add("Bracket", r"C:\work\Bracket.SLDPRT")
    app.fail_new = True
    key = next(iter(fm.METRIC))
    with pytest.raises(RuntimeError):
        a._gen_part("nut", "metric", key)
    assert app.ops("close", "quit") == []
    assert app.active.title == "Bracket"


# ---------------------------------------------------------------------------
# units
# ---------------------------------------------------------------------------

def test_unknown_unit_is_an_error_not_mm():
    c = UnitConverter("mm")
    with pytest.raises(ValueError):
        c.to_meters(1, "mils")
    assert c.to_meters(1, "in") == pytest.approx(0.0254)


def test_unit_str_is_canonical(fake):
    a, app, g = fake
    assert a._unit_str("in") == "inch"
    assert a._unit_str("MM") == "mm"
    assert a._unit_str(None) == "mm"


def test_tube_frame_units_accept_inch_spelling(fake):
    a, app, g = fake
    from solidworks_mcp.automation.weldments import _norm_unit
    assert _norm_unit("inch") == "in" and _norm_unit("in") == "in" and _norm_unit("mm") == "mm"
    with pytest.raises(ValueError):
        _norm_unit("cm")
    dims, u = a._parse_size("1.5 x 0.065", "inch")
    assert u == "in" and dims[0] == pytest.approx(1.5 * 0.0254)
    r = a.create_tube_frame([[[0, 0, 0], [10, 0, 0]]], unit="furlong")
    assert not r["success"] and "Unknown unit" in r["message"]


def test_set_units_rejects_unknown_unit(monkeypatch):
    monkeypatch.setattr(server, "_running_app", lambda: None)   # no SolidWorks here
    out = asyncio.run(server.call_tool("set_units", {"unit": "parsecs"}))[0].text
    assert out.startswith("[ERROR]")


# ---------------------------------------------------------------------------
# static checks
# ---------------------------------------------------------------------------

def test_every_swerrors_name_exists():
    names = set(SwErrors.__members__)
    bad = []
    for f in list((ROOT / "solidworks_mcp").rglob("*.py")):
        if "backup_" in str(f):
            continue
        for m in re.finditer(r"SwErrors\.(\w+)", f.read_text(encoding="utf-8")):
            if m.group(1) not in names:
                bad.append(f"{f.relative_to(ROOT)}: SwErrors.{m.group(1)}")
    assert not bad, "\n".join(bad)


@pytest.mark.parametrize("code", [
    "sw.CloseAllDocuments(True)",
    "sw.ExitApp()",
    "sw.CloseDoc(doc.GetTitle)",
    "getattr(sw, 'QuitDoc')(t)",
])
def test_execute_python_refuses_closing_calls(code):
    r = server._execute_python_fixed(code)
    assert not r["success"] and "refused" in r["message"]


def test_execute_python_allows_normal_code():
    assert server._execute_python_blocked("result = doc.GetTitle  # close_document later") is None


# ---------------------------------------------------------------------------
# create_sketch toggle
# ---------------------------------------------------------------------------

class _SketchDoc:
    """InsertSketch2 toggles an open sketch, like SolidWorks."""

    def __init__(self, open_sketch=False):
        self.SketchManager = type("SM", (), {})()
        self.SketchManager.ActiveSketch = object() if open_sketch else None
        self.Extension = type("Ext", (), {"SelectByID2": lambda *a: True})()
        self.toggles = 0

    def InsertSketch2(self, rebuild):
        self.toggles += 1
        sm = self.SketchManager
        sm.ActiveSketch = None if sm.ActiveSketch is not None else object()


@pytest.mark.parametrize("already_open", [False, True])
def test_create_sketch_always_ends_with_a_sketch_open(fake, already_open):
    a, app, g = fake
    d = _SketchDoc(already_open)
    app.active = d
    r = a.create_sketch("Front")
    assert r["success"], r
    assert d.SketchManager.ActiveSketch is not None
    assert d.toggles == (2 if already_open else 1)
