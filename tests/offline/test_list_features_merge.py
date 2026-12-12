"""
list_features and describe_features merged into one tool (issue #8, package 11).

list_features(detail="summary") keeps the old list_features output (every feature, name, type,
suppressed) and is now one automation method that both the MCP tool and verify_against_spec use.
detail="full" is the old describe_features. The old name describe_features still works through
tool_aliases.py.
"""

import asyncio

import solidworks_mcp.server as server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.constants import SwErrors

from tests.offline.test_base_and_server_helpers import _DummyDoc, _DummyFeat, _FastApp


class _CallableFeat(_DummyFeat):
    """A COM object is callable (its default member). Calling a feature must never happen."""

    def __call__(self, *a, **k):
        raise AssertionError("a feature object was called")


def _auto_with(doc):
    app = _FastApp()
    auto = SolidWorksAutomation()
    auto._sw_app = app
    auto._connected = True
    if doc is not None:
        app.docs.append(doc)
        app.active = doc
    return auto


def _tree():
    f3 = _CallableFeat("Fillet1", "Fillet", False, None)
    f2 = _CallableFeat("Boss-Extrude1", "Extrusion", True, f3, callable_meta=True)
    f1 = _CallableFeat("Origin", "OriginProfileFeature", False, f2)
    return _DummyDoc("Plate", first_feat=f1)


def test_summary_lists_every_feature_without_calling_feature_objects():
    r = _auto_with(_tree()).list_features()
    assert r["success"], r
    assert r["data"]["features"] == [
        {"name": "Origin", "type": "OriginProfileFeature", "suppressed": False},
        {"name": "Boss-Extrude1", "type": "Extrusion", "suppressed": True},
        {"name": "Fillet1", "type": "Fillet", "suppressed": False},
    ]
    assert r["data"]["count"] == 3


def test_summary_on_an_empty_tree_and_with_no_document():
    assert _auto_with(_DummyDoc("Empty")).list_features()["data"] == {"features": [], "count": 0}
    r = _auto_with(None).list_features()
    assert not r["success"] and r["error_code"] == int(SwErrors.swNoActiveDocument)


def test_summary_with_a_document_uses_that_document(monkeypatch):
    auto = _auto_with(None)
    asked = []
    monkeypatch.setattr(auto, "_mt_doc", lambda d: (asked.append(d), (_tree(), None))[1])
    r = auto.list_features(document="Plate")
    assert asked == ["Plate"] and r["data"]["count"] == 3


def test_full_is_describe_features(monkeypatch):
    auto = _auto_with(_tree())
    seen = []
    monkeypatch.setattr(auto, "describe_features", lambda **kw: (seen.append(kw), {"success": True})[1])
    assert auto.list_features(detail="full", document="Plate", include_sketches=True) == {"success": True}
    assert auto.list_features(detail=" FULL ") == {"success": True}
    assert seen == [{"document": "Plate", "include_sketches": True},
                    {"document": None, "include_sketches": False}]


def test_unknown_detail_is_refused():
    r = _auto_with(_tree()).list_features(detail="everything")
    assert not r["success"] and r["error_code"] == int(SwErrors.swInvalidInput)
    assert "summary" in r["message"] and "full" in r["message"]


def test_the_tool_and_the_old_name_reach_the_same_method(monkeypatch):
    auto = _auto_with(_tree())
    seen = []
    monkeypatch.setattr(auto, "describe_features", lambda **kw: (seen.append(kw), {
        "success": True, "message": "1 feature(s)", "error_code": 0, "error_name": "swSuccess", "data": None})[1])
    monkeypatch.setattr(server, "sw_automation", auto)
    text = asyncio.run(server.call_tool("describe_features", {"include_sketches": True}))[-1].text
    assert text.startswith("[SUCCESS]") and "'describe_features' is now called 'list_features'" in text
    assert seen == [{"document": None, "include_sketches": True}]
    text = asyncio.run(server.call_tool("list_features", {}))[-1].text
    assert text.startswith("[SUCCESS] 3 features found")
    text = asyncio.run(server.call_tool("describe_features", {"detail": "summary"}))[-1].text
    assert text.startswith("[ERROR]") and "always uses detail='full'" in text


def test_spec_observation_uses_the_same_summary():
    """verify_against_spec reads list_features through the automation object: same rows as the tool."""
    auto = _auto_with(_tree())
    obs = auto._spec_observe(["list_features"], "mm")
    assert obs["list_features"]["data"]["features"][1] == {"name": "Boss-Extrude1", "type": "Extrusion",
                                                            "suppressed": True}


def test_describe_features_is_no_longer_a_listed_tool():
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert "list_features" in names and "describe_features" not in names
