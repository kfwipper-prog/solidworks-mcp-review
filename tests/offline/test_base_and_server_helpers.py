"""Offline tests for base.py, fastcom.py, and server.py helper functions / GuardedCom."""

import pytest

import solidworks_mcp.server as server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation.base import SolidWorksAutomation as BaseAuto
from solidworks_mcp.automation.fastcom import fast_call
from solidworks_mcp.constants import SwErrors
from solidworks_mcp.docguard import DocGuard

from fakesw import FakeApp


class _FastApp(FakeApp):
    def __init__(self, callable_rev=False):
        super().__init__()
        self.CommandInProgress = False
        self.cip_history = []
        self._callable_rev = callable_rev

    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        if name == "CommandInProgress" and "cip_history" in self.__dict__:
            self.cip_history.append(value)

    @property
    def RevisionNumber(self):
        if self._callable_rev:
            return lambda: "34.1.0"
        return "34.0.0"


class _BrokenApp:
    RevisionNumber = property(lambda self: (_ for _ in ()).throw(RuntimeError("COM dead")))


class _DummyFeat:
    def __init__(self, name, ftype, suppressed, nxt=None, callable_meta=False):
        self.Name = name
        self._ftype = ftype
        self._suppressed = suppressed
        self.GetNextFeature = nxt
        self._callable = callable_meta

    @property
    def GetTypeName2(self):
        return (lambda: self._ftype) if self._callable else self._ftype

    @property
    def IsSuppressed(self):
        return (lambda: self._suppressed) if self._callable else self._suppressed


class _DummySketchMgr:
    def __init__(self, active_sketch=None):
        self.ActiveSketch = active_sketch
        self.inserted = 0

    def InsertSketch(self, update):
        self.inserted += 1
        self.ActiveSketch = None


class _DummySketch:
    def __init__(self, name="Sketch1"):
        self.Name = name


class _DummyDoc:
    def __init__(self, title="Part1", path="", first_feat=None, active_sketch=None):
        self._title = title
        self._path = path
        self.FirstFeature = first_feat
        self.SketchManager = _DummySketchMgr(active_sketch)

    @property
    def GetTitle(self):
        return self._title

    @property
    def GetPathName(self):
        return self._path


# ---------------------------------------------------------------------------- base.py & fastcom.py
def test_fast_com_nesting_exception_restore_and_env_disable(monkeypatch):
    app = _FastApp()
    auto = BaseAuto()
    auto._sw_app = app
    auto._connected = True

    with auto.fast_com():
        assert app.CommandInProgress is True
        with auto.fast_com():
            assert app.CommandInProgress is True
        assert app.CommandInProgress is True
    assert app.CommandInProgress is False
    assert app.cip_history == [True, False]

    with pytest.raises(RuntimeError):
        with auto.fast_com():
            assert app.CommandInProgress is True
            raise RuntimeError("boom")
    assert app.CommandInProgress is False

    monkeypatch.setenv("SWMCP_NO_FAST_COM", "1")
    app.cip_history.clear()
    with auto.fast_com():
        assert app.CommandInProgress is False
    assert app.cip_history == []

    # No-op when _sw_app is None
    auto._sw_app = None
    with auto.fast_com():
        pass


def test_fast_call_decorator():
    class _Obj:
        def __init__(self, app):
            self._sw_app = app
            self.seen = []

        def fast_com(self):
            import contextlib

            @contextlib.contextmanager
            def _cm():
                self._sw_app.CommandInProgress = True
                try:
                    yield
                finally:
                    self._sw_app.CommandInProgress = False
            return _cm()

        @fast_call
        def work(self, x):
            self.seen.append(self._sw_app.CommandInProgress if self._sw_app else None)
            return x * 2

    app = _FastApp()
    o = _Obj(app)
    assert o.work(3) == 6
    assert o.seen == [True]
    assert app.CommandInProgress is False

    o2 = _Obj(None)
    assert o2.work(4) == 8
    assert o2.seen == [None]


def test_connection_doc_helpers_and_result():
    auto = BaseAuto()
    assert auto.is_connected is False

    app = _FastApp(callable_rev=True)
    auto._sw_app = app
    auto._connected = True
    assert auto.is_connected is True

    auto._sw_app = _BrokenApp()
    assert auto.is_connected is False
    assert auto._sw_app is None and auto._connected is False

    auto._sw_app = app
    auto._connected = True
    d = auto.disconnect()
    assert d["success"] is True and auto._sw_app is None and auto._connected is False

    # get_active_doc without active doc
    auto._sw_app = app
    auto._connected = True
    doc, err = auto.get_active_doc()
    assert doc is None and err["error_code"] == int(SwErrors.swNoActiveDocument)

    app.add("Part1")
    doc, err = auto.get_active_doc()
    assert doc is app.active and err is None

    # _result data inclusion
    r_no_data = auto._result(True, "ok")
    assert "data" not in r_no_data
    r_with_data = auto._result(False, "bad", SwErrors.swInvalidInput, {"k": 1})
    assert r_with_data["data"] == {"k": 1}

    # _get_doc_title and _get_doc_path fallbacks
    class _CallableDoc:
        GetTitle = lambda self: "CalledTitle"  # noqa: E731
        GetPathName = lambda self: "C:\\CalledPath.SLDPRT"  # noqa: E731

    class _BadDoc:
        GetTitle = property(lambda self: (_ for _ in ()).throw(RuntimeError("x")))
        GetPathName = property(lambda self: (_ for _ in ()).throw(RuntimeError("x")))

    assert auto._get_doc_title(_CallableDoc()) == "CalledTitle"
    assert auto._get_doc_path(_CallableDoc()) == "C:\\CalledPath.SLDPRT"
    assert auto._get_doc_title(_BadDoc()) == "Unknown"
    assert auto._get_doc_path(_BadDoc()) == ""


# ---------------------------------------------------------------------------- server.py helpers
def test_list_features_fixed_and_sketch_handlers(monkeypatch):
    app = _FastApp()
    auto = SolidWorksAutomation()
    auto._sw_app = app
    auto._connected = True
    monkeypatch.setattr(server, "sw_automation", auto)

    # No active document -> swNoActiveDocument
    r_none = server._list_features_fixed()
    assert not r_none["success"] and r_none["error_code"] == int(SwErrors.swNoActiveDocument)

    f2 = _DummyFeat("Boss-Extrude1", "Extrusion", True, None, callable_meta=True)
    f1 = _DummyFeat("Sketch1", "ProfileFeature", False, f2, callable_meta=False)
    doc = _DummyDoc("MyPart", first_feat=f1, active_sketch=_DummySketch("Sketch1"))
    app.docs.append(doc)
    app.active = doc

    lf = server._list_features_fixed()
    assert lf["success"] is True
    assert lf["data"]["count"] == 2
    assert lf["data"]["features"] == [
        {"name": "Sketch1", "type": "ProfileFeature", "suppressed": False},
        {"name": "Boss-Extrude1", "type": "Extrusion", "suppressed": True},
    ]

    st_open = server._get_sketch_status_handler()
    assert st_open["success"] is True
    assert st_open["data"]["has_active_sketch"] is True
    assert st_open["data"]["active_sketch_name"] == "Sketch1"
    assert st_open["data"]["sketch_count"] == 1

    cl1 = server._close_sketch_handler()
    assert cl1["success"] is True and cl1["data"]["had_active_sketch"] is True
    assert doc.SketchManager.inserted == 1

    cl2 = server._close_sketch_handler()
    assert cl2["success"] is True and cl2["data"]["had_active_sketch"] is False
    assert doc.SketchManager.inserted == 1

    st_closed = server._get_sketch_status_handler()
    assert st_closed["data"]["has_active_sketch"] is False
    assert "CLOSED" in st_closed["message"]

    # Property-only extrusion feature (since _get_sketch_status_handler reads GetTypeName2 as property)
    doc.FirstFeature = _DummyFeat("Sketch1", "ProfileFeature", False,
                                  _DummyFeat("Boss-Extrude1", "Extrusion", False, None))
    st_prop = server._get_sketch_status_handler()
    assert st_prop["data"]["sketch_count"] == 1
    assert st_prop["data"]["extrusion_count"] == 1


def test_guarded_com_wrapping_unwrapping_and_refusals():
    app = FakeApp()
    auto = SolidWorksAutomation()
    auto._sw_app = app
    auto._connected = True
    auto._doc_guard = DocGuard()
    user = app.user_doc("UserPart", r"C:\work\UserPart.SLDPRT")

    g_app = server.GuardedCom(app, auto)
    g_doc = g_app.ActiveDoc
    assert isinstance(g_doc, server.GuardedCom)
    assert g_doc == user
    assert g_doc.GetTitle == "UserPart"

    with pytest.raises(PermissionError):
        g_app.CloseAllDocuments(True)
    with pytest.raises(PermissionError):
        g_app.ExitApp()
    with pytest.raises(PermissionError):
        g_doc.Save3(1, None, None)
    with pytest.raises(PermissionError):
        g_doc.Extension.SaveAs(r"C:\work\other.SLDPRT", 0, 1, None, None, None)
    assert app.attempts == []
