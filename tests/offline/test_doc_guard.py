"""
Document guard regressions from the external review of commit 5005684 (Dec 10).

The server must never close, quit, save in place, re-point through Save As, or overwrite a document
the user opened: on success, early return, exception, retry and cleanup. These tests drive the real
SolidWorksAutomation (and the real MCP dispatch) against the recording fake in fakesw.py, and assert
on *attempts*, not effects: the fake logs every close/quit/save/Save As before deciding whether to
honour it, so a forbidden attempt fails the test even when the fake would have rejected it.

Scenarios: no-path drawing, a drawing's referenced model, failed capture, failed enumeration, a user
opening a part during a read-only call, same-path reopen, direct MCP dispatch (force, execute_python),
and positive controls for a genuine scratch save and close.
"""

import ast
import asyncio
import inspect
import re
import textwrap
from pathlib import Path

import pytest

import solidworks_mcp.server as server
import win32com.client
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import documents as documents_mod
from solidworks_mcp.automation import viewcapture as viewcapture_mod
from solidworks_mcp.docguard import OPENED, SCRATCH, DocGuard, same_instance, write_target_problem

from fakesw import FakeApp, FakeView, Var

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def env(monkeypatch):
    """A real SolidWorksAutomation on a recording FakeApp, wired into the MCP server like a real run."""
    monkeypatch.setattr(win32com.client, "VARIANT", Var, raising=False)
    monkeypatch.setattr(documents_mod, "find_template", lambda kind: "")
    app = FakeApp()
    a = SolidWorksAutomation()
    a._sw_app, a._connected = app, True
    g = DocGuard()
    a._doc_guard = g
    monkeypatch.setattr(server, "sw_automation", a)
    monkeypatch.setattr(server, "doc_guard", g)
    monkeypatch.setattr(server, "_running_app", lambda: app)
    return a, app, g


def mcp(name, args=None):
    return asyncio.run(server.call_tool(name, args or {}))[0].text


def user_part(app, tmp_path, name="Bracket", activate=True):
    p = tmp_path / "user" / f"{name}.SLDPRT"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("the user's part")
    return app.user_doc(name, str(p), activate=activate), p


# ---------------------------------------------------------------------------- guard unit level
def test_ownership_is_by_instance_not_path_or_title():
    g = DocGuard()
    mine, theirs = object(), object()
    g.register_opened(mine, "c:/x/a.sldprt")
    assert g.can_close(mine) and not g.can_close(theirs)
    assert not g.can_save_in_place(mine, "c:/x/a.sldprt")     # opened: close yes, overwrite no
    g.prune([theirs])                                          # mine closed; a new instance remains
    assert not g.can_close(theirs) and g.record_for(mine) is None


def test_snapshots_never_grant_ownership():
    g = DocGuard()
    d = object()
    g.before_call([])
    g.after_call([d], "create_new_part")        # appeared during a call: still not ours
    assert not g.can_close(d)


def test_scratch_permissions():
    g = DocGuard()
    d = object()
    g.register_created(d, "title:Part1")
    assert g.can_close(d) and g.can_save_in_place(d, "title:Part1")
    assert not g.can_save_in_place(d, "c:/elsewhere/user.sldprt")     # not a file we wrote
    g.note_written(d, "c:/w/scratch.sldprt")
    assert g.can_save_in_place(d, "c:/w/scratch.sldprt")


def test_registration_never_upgrades_opened_to_scratch():
    g = DocGuard()
    d = object()
    g.register_opened(d, "c:/x/a.sldprt")
    g.register_created(d, "c:/x/a.sldprt")
    assert g.record_for(d).kind == OPENED


def test_unverifiable_destination_is_refused(tmp_path):
    assert "could not list" in write_target_problem(str(tmp_path / "a.step"), None, None)


def test_close_doc_refuses_borrowed_document_with_zero_attempts(env, tmp_path):
    """The original bug's last line of defence: even if a cleanup asks, nothing reaches CloseDoc."""
    a, app, g = env
    doc, _ = user_part(app, tmp_path)
    app.reject_user_ops = True
    assert a._close_doc(doc) is not None
    assert a._close_doc(doc, quit=True) is not None
    assert app.attempts == []


# ---------------------------------------------------------------------------- 1. no-path drawing
def test_acquire_model_without_path_borrows_the_active_part(env, tmp_path):
    a, app, g = env
    doc, _ = user_part(app, tmp_path)
    model, opened_here, err = a._acquire_model(None)
    assert err is None and model is doc and opened_here is False


def test_detailed_drawing_without_path_never_closes_active_part(env, tmp_path):
    """create_detailed_drawing(model_path=None) on the user's active part: the run fails inside the
    geometry step (the fake has no bodies), and nothing may be closed on the way out."""
    a, app, g = env
    doc, path = user_part(app, tmp_path)
    r = a.create_detailed_drawing()
    assert not r["success"]
    assert app.forbidden([path]) == [] and app.ops("close", "quit") == []
    assert doc in app.docs


def test_detailed_drawing_cleanup_is_gated_on_opened_here():
    """The only close in create_detailed_drawing sits under `if opened_here:`, and opened_here comes
    only from _acquire_model (or is cleared). Before the fix it was `model_path and not was_open`,
    where was_open was False whenever model_path was omitted."""
    from solidworks_mcp.automation.partdrawing import PartDrawingOperations
    src = textwrap.dedent(inspect.getsource(PartDrawingOperations._create_detailed_drawing))
    tree = ast.parse(src)
    closes, assigns = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and getattr(sub.func, "attr", "") in ("_close_doc", "CloseDoc", "QuitDoc"):
                    closes.append(ast.unparse(node.test))
        if isinstance(node, ast.Assign):
            names = [n.id for t in node.targets for n in ast.walk(t) if isinstance(n, ast.Name)]
            if "opened_here" in names:
                assigns.append(ast.unparse(node.value))
    assert closes and all(t == "opened_here" for t in closes), closes
    assert all(v.startswith("self._acquire_model(") or v == "False" for v in assigns), assigns
    assert "was_open" not in src


# ---------------------------------------------------------------------------- 2. referenced model
def test_referenced_model_of_a_drawing_is_borrowed(env, tmp_path):
    a, app, g = env
    part, _ = user_part(app, tmp_path, activate=False)
    drw = app.user_doc("Bracket - Sheet1", str(tmp_path / "user" / "Bracket.SLDDRW"), dtype=3)
    drw.views = [FakeView(part)]
    model, opened_here, err = a._acquire_model(None)
    assert err is None and model is part and opened_here is False
    assert not g.can_close(model)


def test_model_path_already_open_is_borrowed(env, tmp_path):
    a, app, g = env
    doc, path = user_part(app, tmp_path)
    model, opened_here, err = a._acquire_model(str(path))
    assert model is doc and opened_here is False and err is None


def test_model_path_not_open_is_opened_here(env, tmp_path):
    a, app, g = env
    f = tmp_path / "closed.SLDPRT"
    f.write_text("x")
    model, opened_here, err = a._acquire_model(str(f))
    assert opened_here is True and g.record_for(model).kind == OPENED


# ---------------------------------------------------------------------------- 3. failed capture
@pytest.mark.parametrize("lookup_fails", [False, True])
def test_failed_capture_of_an_already_open_file_closes_nothing(env, tmp_path, lookup_fails):
    """capture_view(document=<path>) where the path is spelled so _find_open_doc misses the user's
    open copy: OpenDoc6 hands back the user's instance. A non-None return is not ownership."""
    a, app, g = env
    doc, path = user_part(app, tmp_path)
    app.fail_lookup = lookup_fails            # even without GetOpenDocumentByName, the instance check holds
    app.reject_user_ops = True
    odd = str(path.parent / ".." / path.parent.name / path.name)
    r = a.capture_view(document=odd, views="nonsense")      # fails after the open
    assert not r["success"]
    assert app.forbidden([path]) == [] and app.ops("close", "quit") == []


def test_capture_exception_after_genuine_open_closes_only_that_document(env, tmp_path, monkeypatch):
    a, app, g = env
    user, upath = user_part(app, tmp_path)
    f = tmp_path / "scratch_copy.SLDPRT"
    f.write_text("x")

    def boom(*a, **k):
        raise OSError("disk full (fake)")
    monkeypatch.setattr(viewcapture_mod.os, "makedirs", boom)
    r = a.capture_view(document=str(f), views="isometric", output_path=str(tmp_path / "o" / "x.png"))
    assert not r["success"]
    closes = app.ops("close", "quit")
    assert [c["title"] for c in closes] == ["scratch_copy"]           # positive control: ours closed
    assert app.forbidden([upath]) == [] and user in app.docs


# ---------------------------------------------------------------------------- 4. failed enumeration
def test_failed_enumeration_blocks_save_as(env, tmp_path):
    a, app, g = env
    assert a.create_new_part()["success"]
    app.fail_enumeration = True
    r = a.save_document(str(tmp_path / "new.SLDPRT"))
    assert not r["success"] and "could not list" in r["message"]
    assert app.ops("save_as", "save_as_copy", "save") == []


def test_failed_enumeration_blocks_export(env, tmp_path):
    a, app, g = env
    user_part(app, tmp_path)
    app.fail_enumeration = True
    r = a.export_file(str(tmp_path / "copy.SLDPRT"))
    assert not r["success"] and "could not list" in r["message"]
    assert app.attempts == []


def test_failed_enumeration_makes_an_open_unverifiable(env, tmp_path):
    a, app, g = env
    f = tmp_path / "x.SLDPRT"
    f.write_text("x")
    app.fail_enumeration = True
    r = a.open_document(str(f))
    assert r["success"] and r["data"].get("already_open")      # could not prove it was ours
    assert not a.close_document()["success"]
    assert app.ops("close", "quit") == []


def test_no_module_falls_back_to_an_empty_open_list():
    """The pre-fix pattern `except Exception: others = []` (or a literal []) let a failed listing
    look like 'nothing is open', so any destination passed."""
    bad = []
    for f in (ROOT / "solidworks_mcp").rglob("*.py"):
        if "backup_" in str(f):
            continue
        src = f.read_text(encoding="utf-8")
        if "write_target_problem" not in src:
            continue
        for pat in (r"others\s*=\s*\[\]", r"write_target_problem\([^)]*,\s*\[\]", r"_wtp\([^)]*,\s*\[\]"):
            for m in re.finditer(pat, src):
                bad.append(f"{f.relative_to(ROOT)}: {m.group(0)}")
    assert not bad, bad


# ---------------------------------------------------------------------------- 5. user opens a part mid-call
def test_document_opened_by_user_during_a_read_only_call_is_not_ours(env, tmp_path, monkeypatch):
    a, app, g = env
    real = a.list_open_documents

    def list_and_user_opens(*args, **kw):
        app.user_doc("UsersNewPart")           # the user creates a part while the tool runs
        return real(*args, **kw)
    monkeypatch.setattr(a, "list_open_documents", list_and_user_opens)
    assert mcp("list_open_documents").startswith("[SUCCESS]")
    assert app.active.title == "UsersNewPart"
    assert mcp("close_document").startswith("[ERROR]")
    assert mcp("save_document", {"filepath": str(tmp_path / "steal.SLDPRT")}).startswith("[ERROR]")
    assert app.forbidden() == [] and app.attempts == []


# ---------------------------------------------------------------------------- 6. same-path reopen
@pytest.mark.parametrize("listing_fails_between", [False, True])
def test_same_path_reopen_does_not_inherit_ownership(env, tmp_path, listing_fails_between):
    a, app, g = env
    f = tmp_path / "shared.SLDPRT"
    f.write_text("x")
    assert mcp("open_document", {"filepath": str(f)}).startswith("[SUCCESS]")
    mine = app.active
    assert g.record_for(mine).kind == OPENED
    # between calls the user closes it and opens the same file again: a new instance, same path/title
    app.docs.remove(mine)
    app.user_doc(mine.title, str(f))
    app.fail_enumeration = listing_fails_between      # stale record cannot even be pruned
    assert mcp("close_document").startswith("[ERROR]")
    assert app.ops("close", "quit", "save", "save_as") == []


# ---------------------------------------------------------------------------- 7. direct MCP dispatch
@pytest.mark.parametrize("tool,args", [
    ("close_document", {"force": True}),
    ("close_document", {"force": True, "save": True}),
    ("save_document", {"force": True}),
    ("save_document", {"force": True, "filepath": "elsewhere.SLDPRT"}),
])
def test_force_is_not_accepted_at_dispatch(env, tmp_path, tool, args):
    a, app, g = env
    user_part(app, tmp_path)
    assert mcp(tool, args).startswith("[ERROR]")
    assert app.attempts == []


def test_schema_has_no_force_flag():
    tools = asyncio.run(server.list_tools())
    for t in tools:
        assert "force" not in t.inputSchema.get("properties", {}), t.name


def test_execute_python_is_off_by_default(env, monkeypatch):
    a, app, g = env
    monkeypatch.delenv("SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON", raising=False)
    out = mcp("execute_python", {"code": "result = doc.GetTitle"})
    assert out.startswith("[ERROR]") and "off" in out


@pytest.mark.parametrize("code", [
    "getattr(sw, 'Close' + 'Doc')(doc.GetTitle)",
    "getattr(sw, 'Quit' + 'Doc')(doc.GetTitle)",
    "getattr(sw, 'Close' + 'AllDocuments')(True)",
    "doc.Save3(1, None, None)",
    "doc.Extension.SaveAs('elsewhere.SLDPRT', 0, 1, None, None, None)",
    "d = sw.GetFirstDocument\ngetattr(sw, 'Close' + 'Doc')(d.GetTitle)",
])
def test_execute_python_when_enabled_still_cannot_touch_user_docs(env, tmp_path, monkeypatch, code):
    a, app, g = env
    monkeypatch.setenv("SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON", "1")
    user_part(app, tmp_path)
    out = mcp("execute_python", {"code": code})
    assert out.startswith("[ERROR]"), out
    assert app.attempts == []


def test_execute_python_when_enabled_runs_ordinary_code(env, tmp_path, monkeypatch):
    a, app, g = env
    monkeypatch.setenv("SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON", "1")
    user_part(app, tmp_path)
    out = mcp("execute_python", {"code": "result = doc.GetTitle + '|' + sw.ActiveDoc.GetPathName"})
    assert out.startswith("[SUCCESS]") and "Bracket|" in out


def test_execute_python_can_close_its_own_scratch(env, monkeypatch):
    a, app, g = env
    monkeypatch.setenv("SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON", "1")
    assert mcp("create_new_part").startswith("[SUCCESS]")
    out = mcp("execute_python", {"code": "getattr(sw, 'Close' + 'Doc')(doc.GetTitle)"})
    assert out.startswith("[SUCCESS]"), out
    assert [c["title"] for c in app.ops("close")] == ["Part1"]


# ---------------------------------------------------------------------------- positive controls
def test_scratch_part_save_as_save_and_close(env, tmp_path):
    a, app, g = env
    user, upath = user_part(app, tmp_path, activate=False)
    assert mcp("create_new_part").startswith("[SUCCESS]")
    scratch = app.active
    target = tmp_path / "work" / "scratch.SLDPRT"
    assert mcp("save_document", {"filepath": str(target)}).startswith("[SUCCESS]")
    assert mcp("save_document").startswith("[SUCCESS]")
    assert mcp("close_document").startswith("[SUCCESS]")
    assert [(x["op"], x["doc"]) for x in app.attempts] == [("save_as", scratch), ("save", scratch),
                                                           ("close", scratch)]
    assert app.forbidden([upath]) == [] and user in app.docs


def test_opened_file_can_close_but_not_overwrite(env, tmp_path):
    a, app, g = env
    f = tmp_path / "orig.SLDPRT"
    f.write_text("orig")
    assert mcp("open_document", {"filepath": str(f)}).startswith("[SUCCESS]")
    assert mcp("save_document").startswith("[ERROR]")                  # overwrite refused
    assert mcp("close_document", {"save": True}).startswith("[ERROR]")
    assert f.read_text() == "orig" and app.ops("save") == []
    assert mcp("close_document").startswith("[SUCCESS]")              # close allowed
    assert [x["op"] for x in app.attempts] == ["close"]


def test_opened_file_saved_as_new_name_may_then_save_in_place(env, tmp_path):
    a, app, g = env
    f = tmp_path / "orig.SLDPRT"
    f.write_text("orig")
    mcp("open_document", {"filepath": str(f)})
    assert mcp("save_document", {"filepath": str(tmp_path / "work.SLDPRT")}).startswith("[SUCCESS]")
    assert mcp("save_document").startswith("[SUCCESS]")                # now its file is one we wrote
    assert f.read_text() == "orig"


def test_close_doc_refuses_when_title_is_ambiguous(env, tmp_path):
    a, app, g = env
    assert a.create_new_part()["success"]
    mine = app.active
    app.user_doc(mine.title)           # another document with the same title
    assert a._close_doc(mine) is not None
    assert app.ops("close", "quit") == []
    assert same_instance(mine, mine) and g.record_for(mine).kind == SCRATCH


# ---------------------------------------------------------------------------- the mutation boundary
_RAW = re.compile(r"\.(CloseDoc|QuitDoc|CloseAllDocuments|ExitApp|Save|Save2|Save3|SaveAs|SaveAs2|SaveAs3|SaveAs4"
                  r"|NewDocument|OpenDoc6|OpenDoc7)\s*\(")


def test_only_the_guard_boundary_closes_saves_creates_or_opens():
    """Every close / save / Save As / NewDocument / OpenDoc goes through base.py's guarded helpers
    (_close_doc, _save_in_place, _save_as, _new_document, _open_existing)."""
    bad = []
    for f in (ROOT / "solidworks_mcp").rglob("*.py"):
        if "backup_" in str(f) or f.name == "base.py" and f.parent.name == "automation":
            continue
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if _RAW.search(code) and not re.search(r"[\"'].*" + _RAW.pattern + r".*[\"']", code):
                bad.append(f"{f.relative_to(ROOT)}:{i}: {line.strip()}")
    assert not bad, "\n".join(bad)


@pytest.mark.parametrize("quit_doc", [False, True])
@pytest.mark.parametrize("bad_title", ["", None, "unknown-case", "exception"])
def test_unverified_close_title_never_reaches_com(env, monkeypatch, quit_doc, bad_title):
    a, app, guard = env
    mine = app.add("Scratch")
    guard.register_created(mine)
    theirs = app.user_doc("SCRATCH" if bad_title == "unknown-case" else "User")
    def title(doc):
        if doc is mine and bad_title != "unknown-case":
            if bad_title == "exception":
                raise RuntimeError("disconnected")
            return bad_title
        return doc.title
    monkeypatch.setattr(type(mine), "GetTitle", property(title))
    assert a._close_doc(mine, quit=quit_doc) is not None
    assert app.attempts == [] and theirs in app.docs


def test_unknown_path_blocks_even_authorized_overwrite(env, tmp_path, monkeypatch):
    a, app, guard = env
    user, path = user_part(app, tmp_path)
    mine = app.add("Scratch")
    guard.register_created(mine)
    def read_path(doc):
        if doc is user:
            raise RuntimeError("unavailable")
        return doc.path
    monkeypatch.setattr(type(user), "GetPathName", property(read_path))
    assert not a.save_document(str(path), overwrite=True)["success"]
    assert not app.attempts and path.read_text() == "the user's part"


def test_incomplete_document_chain_refuses_cleanup(env, monkeypatch):
    a, app, guard = env
    mine = app.add("Scratch")
    guard.register_created(mine)
    monkeypatch.setattr(type(mine), "GetNext", property(lambda doc: doc))
    assert a._open_docs_or_none() is None
    assert a._close_doc(mine) is not None and app.attempts == []


def test_save_as_error_bits_do_not_grant_write_ownership(env, tmp_path, monkeypatch):
    a, app, guard = env
    mine = app.add("Scratch")
    guard.register_created(mine)
    def failed(path, version, options, extra, errors, warnings):
        errors.value = 1
        return True
    monkeypatch.setattr(mine.Extension, "SaveAs", failed)
    target = str(tmp_path / "failed.SLDPRT")
    assert not a.save_document(target)["success"]
    assert not guard.record_for(mine).written


def test_uncertain_save_as_is_never_retried(env, tmp_path, monkeypatch):
    a, app, guard = env
    mine = app.add("Scratch")
    guard.register_created(mine)
    def disconnected(*args):
        raise RuntimeError("lost COM reply")
    monkeypatch.setattr(mine.Extension, "SaveAs", disconnected)
    assert not a.save_document(str(tmp_path / "part.SLDPRT"))["success"]
    assert not app.attempts and not guard.record_for(mine).written


def test_hard_link_to_open_document_denied_even_with_overwrite(env, tmp_path):
    a, app, guard = env
    user, path = user_part(app, tmp_path)
    alias = tmp_path / "other.SLDPRT"
    alias.hardlink_to(path)
    mine = app.add("Scratch")
    guard.register_created(mine)
    assert not a.save_document(str(alias), overwrite=True)["success"]
    assert app.attempts == [] and path.read_text() == "the user's part"


def test_in_place_save_refused_if_user_has_an_alias_open(env, tmp_path):
    a, app, guard = env
    mine = app.add("Scratch")
    guard.register_created(mine)
    target = tmp_path / "scratch.SLDPRT"
    assert a.save_document(str(target))["success"]
    alias = tmp_path / "alias.SLDPRT"
    alias.hardlink_to(target)
    app.user_doc("Alias", str(alias), activate=False)
    assert not a.save_document()["success"]
    assert [op["op"] for op in app.attempts] == ["save_as"]
