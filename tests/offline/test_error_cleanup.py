"""Cleanup after a failed tool call: the server closes only the documents it created or opened
during that call. The user's documents, and the server's documents from earlier calls, are never
touched. Runs through server.call_tool against the recording fake in fakesw.py."""
import asyncio

import pytest

import solidworks_mcp.server as server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import documents as documents_mod
from solidworks_mcp.constants import SwErrors
from solidworks_mcp.docguard import DocGuard

from fakesw import FakeApp, Var


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(documents_mod.win32com.client, "VARIANT", Var, raising=False)
    monkeypatch.setattr(documents_mod, "find_template", lambda kind: "")
    app = FakeApp()
    a = SolidWorksAutomation()
    a._sw_app = app
    a._connected = True
    g = DocGuard()
    a._doc_guard = g
    monkeypatch.setattr(server, "sw_automation", a)
    monkeypatch.setattr(server, "doc_guard", g)
    monkeypatch.setattr(server, "_running_app", lambda: app)
    return a, app, g, tmp_path


def run(name, args=None):
    return asyncio.run(server.call_tool(name, args or {}))[0].text


def _file(tmp_path, name):
    p = tmp_path / name
    p.write_text("on disk")
    return str(p)


def _tool(a, monkeypatch, body):
    """Make the create_new_part tool run `body` instead (the server calls it with no arguments)."""
    monkeypatch.setattr(a, "create_new_part", body, raising=False)


def test_failed_call_closes_only_what_it_made(env, monkeypatch):
    a, app, g, tmp = env
    user = app.user_doc("UserBracket", _file(tmp, "UserBracket.SLDPRT"))
    assert run("create_new_part").startswith("[SUCCESS]")          # an earlier call's scratch part
    earlier = app.active
    part_path = _file(tmp, "Base.SLDPRT")

    def failing():
        part, opened, _ = a._open_existing(part_path, 1)            # opened for this call only
        assert opened
        a._new_document("", 0, 0, 0)                                # an unfinished drawing
        return a._result(False, "view placement failed", SwErrors.swFeatureError, {})
    _tool(a, monkeypatch, failing)
    out = run("create_new_part")
    assert out.startswith("[ERROR] view placement failed (closed 2 unfinished document(s)")
    # newest first: the drawing goes before the part it shows
    assert [c["title"] for c in app.ops("close", "quit")] == ["Part2", "Base"]
    assert user in app.docs and earlier in app.docs
    assert app.forbidden([user.path]) == []
    assert '"closed_after_failure"' in out


def test_exception_partway_also_cleans_up(env, monkeypatch):
    a, app, g, tmp = env
    user = app.user_doc("Mine", _file(tmp, "Mine.SLDASM"), dtype=2)

    def boom():
        a._new_document("", 0, 0, 0)
        raise RuntimeError("COM call failed")
    _tool(a, monkeypatch, boom)
    out = run("create_new_part")
    assert out.startswith("[ERROR] COM call failed (closed 1 unfinished document(s)")
    assert [c["title"] for c in app.ops("quit")] == ["Part1"]
    assert app.docs == [user] and app.forbidden() == []


def test_success_closes_nothing(env, monkeypatch):
    a, app, g, tmp = env

    def ok():
        a._new_document("", 0, 0, 0)
        return a._result(True, "made", SwErrors.swSuccess)
    _tool(a, monkeypatch, ok)
    assert run("create_new_part").startswith("[SUCCESS]")
    assert app.ops("close", "quit") == [] and len(app.docs) == 1


def test_user_document_handed_back_by_open_is_not_closed(env, monkeypatch):
    a, app, g, tmp = env
    path = _file(tmp, "Shared.SLDPRT")
    user = app.user_doc("Shared", path)

    def failing():
        doc, opened, _ = a._open_existing(path, 1)    # already open: OpenDoc6 returns the user's instance
        assert doc is user and not opened
        return a._result(False, "nope", SwErrors.swFeatureError)
    _tool(a, monkeypatch, failing)
    out = run("create_new_part")
    assert out.startswith("[ERROR] nope") and "closed" not in out.split("\n")[0]
    assert app.ops("close", "quit") == [] and user in app.docs


def test_kept_document_stays_open(env, monkeypatch):
    a, app, g, tmp = env

    def failing():
        d = a._new_document("", 0, 0, 0)
        g.keep(d)
        return a._result(False, "built but not saved; it is still open", SwErrors.swFileSaveError)
    _tool(a, monkeypatch, failing)
    assert run("create_new_part").startswith("[ERROR] built but not saved")
    assert app.ops("close", "quit") == [] and len(app.docs) == 1


def test_no_cleanup_when_open_documents_cannot_be_listed(env, monkeypatch):
    a, app, g, tmp = env
    user = app.user_doc("Mine", _file(tmp, "Mine.SLDPRT"))

    def failing():
        a._new_document("", 0, 0, 0)
        app.fail_enumeration = True                 # the title can no longer be checked
        return a._result(False, "lost track", SwErrors.swUnknownError)
    _tool(a, monkeypatch, failing)
    out = run("create_new_part")
    assert out.startswith("[ERROR] lost track") and "unfinished" not in out
    assert app.ops("close", "quit") == [] and user in app.docs


def test_a_title_clash_with_a_user_document_is_left_alone(env, monkeypatch):
    a, app, g, tmp = env

    def failing():
        a._new_document("", 0, 0, 0)                # Part1
        app.user_doc("Part1")                       # the user's document with the same title
        return a._result(False, "failed", SwErrors.swFeatureError)
    _tool(a, monkeypatch, failing)
    run("create_new_part")
    assert app.ops("close", "quit") == [] and app.forbidden() == []


def test_server_document_from_an_earlier_failed_call_is_not_reclosed(env, monkeypatch):
    a, app, g, tmp = env
    a._new_document("", 0, 0, 0)                    # made outside any call (no begin_call)
    assert g.made_this_call() == []

    def failing():
        return a._result(False, "failed", SwErrors.swFeatureError)
    _tool(a, monkeypatch, failing)
    run("create_new_part")
    assert app.ops("close", "quit") == [] and len(app.docs) == 1


# ---- the guard's bookkeeping ---------------------------------------------------------------------

def test_made_this_call_order_and_scope():
    g = DocGuard()
    old = object()
    g.register_created(old, "title:Old")
    assert g.made_this_call() == []                 # not in a call
    g.begin_call()
    a, b = object(), object()
    g.register_opened(a, "a")
    g.register_created(b, "title:B")
    assert [r.instance for r in g.made_this_call()] == [b, a]
    g.register_created(old, "title:Old")            # re-registering an older document changes nothing
    assert old not in [r.instance for r in g.made_this_call()]
    g.keep(a)
    assert [r.instance for r in g.made_this_call()] == [b]
    g.end_call()
    assert g.made_this_call() == []
    g.begin_call()
    assert g.made_this_call() == []                 # a new call starts empty


def test_assembly_drawing_keeps_the_unsaved_drawing():
    import inspect
    from solidworks_mcp.automation import asmdrawing
    src = inspect.getsource(asmdrawing)
    i = src.index("the drawing was built but not saved; it is still open")
    assert "self.doc_guard.keep(drw)" in src[i - 300:i]
