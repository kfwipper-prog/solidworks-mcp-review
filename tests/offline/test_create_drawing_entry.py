"""
Drawing entry points (issue #8, proposal 5).

create_drawing used to default to insert_dimensions=true, which asks SolidWorks to import the
model's dimensions; SW 2026 imports none (docs/PORTING_NOTES.md), so the reply said "0 dimensions"
with no way forward. It now makes plain views by default and points to create_detailed_drawing
(parts) or create_assembly_drawing (assemblies). The three tools stay separate: their arguments
barely overlap.
"""

import asyncio

import solidworks_mcp.server as server
from solidworks_mcp.automation import SolidWorksAutomation


class _View:
    def __init__(self, name, nxt=None):
        self.Name, self.GetNextView = name, nxt


class _Drawing:
    def __init__(self, dims=0):
        self.annotation_calls = 0
        self._dims = dims
        self.GetTitle = "Draw1"
        self.EditRebuild3 = True

    def Create3rdAngleViews2(self, path):
        return True

    @property
    def GetFirstView(self):
        return _View("Sheet1", _View("Drawing View1", _View("Drawing View2", _View("Drawing View3"))))

    def InsertModelAnnotations3(self, *a):
        self.annotation_calls += 1
        return [object()] * self._dims


def _auto(tmp_path, monkeypatch, name="plate.SLDPRT", dims=0):
    model = tmp_path / name
    model.write_text("x")
    drw = _Drawing(dims)
    auto = SolidWorksAutomation()
    auto._connected = True
    auto._sw_app = object()
    monkeypatch.setattr(auto, "_drawing_template", lambda asm: "a.drwdot")
    monkeypatch.setattr(auto, "_open_existing", lambda *a: None)
    monkeypatch.setattr(auto, "_new_document", lambda *a: drw)
    monkeypatch.setattr(auto, "_layout_views", lambda d, views, scale: 0.5)
    monkeypatch.setattr(type(auto), "is_connected", property(lambda self: True))
    return auto, drw, str(model)


def test_default_makes_plain_views_and_points_to_the_detailed_drawing(tmp_path, monkeypatch):
    auto, drw, model = _auto(tmp_path, monkeypatch)
    r = auto.create_drawing(model)
    assert r["success"], r
    assert drw.annotation_calls == 0
    assert r["data"]["views"] == ["Drawing View1", "Drawing View2", "Drawing View3"]
    assert "create_detailed_drawing" in r["message"] and "create_detailed_drawing" in r["data"]["hint"]
    assert "imported no model dimensions" not in r["message"]


def test_assembly_points_to_the_assembly_drawing(tmp_path, monkeypatch):
    auto, drw, model = _auto(tmp_path, monkeypatch, name="frame.SLDASM")
    r = auto.create_drawing(model)
    assert r["success"] and "create_assembly_drawing" in r["data"]["hint"]


def test_insert_dimensions_that_imports_none_says_so(tmp_path, monkeypatch):
    auto, drw, model = _auto(tmp_path, monkeypatch)
    r = auto.create_drawing(model, insert_dimensions=True)
    assert drw.annotation_calls == 1
    assert r["success"] and "imported no model dimensions" in r["message"]
    assert r["data"]["dimensions"] == 0


def test_insert_dimensions_that_works_gives_no_hint(tmp_path, monkeypatch):
    auto, drw, model = _auto(tmp_path, monkeypatch, dims=4)
    r = auto.create_drawing(model, insert_dimensions=True)
    assert r["success"] and r["data"]["dimensions"] == 4
    assert "hint" not in r["data"] and "4 dimensions" in r["message"]


def test_schema_default_and_description():
    t = next(t for t in asyncio.run(server.list_tools()) if t.name == "create_drawing")
    prop = t.inputSchema["properties"]["insert_dimensions"]
    assert prop["default"] is False and "SW 2026" in prop["description"]
    assert "create_detailed_drawing" in t.description and "create_assembly_drawing" in t.description
