"""Offline fault injection for drawing replacements and tentative annotation moves."""
from types import SimpleNamespace

import pytest

from solidworks_mcp.automation import SolidWorksAutomation, drawcheck, partdrawing
from solidworks_mcp.automation.partdrawing import PartDrawingOperations
from solidworks_mcp.automation.drawcheck import DrawingCheckOperations


@pytest.fixture(autouse=True)
def byref_standin(monkeypatch):
    monkeypatch.setattr(partdrawing, "_byref_int", lambda: SimpleNamespace(value=0))


class DrawingBuild(SolidWorksAutomation):
    def __init__(self, failure=None):
        super().__init__()
        self.failure = failure
        self.calls = []
        self.closed = []
        self.sheet_names = ["Main", "Table"]
        self.original = object()
        self.staged = SimpleNamespace(GetTitle="Rebuilt", ActivateSheet=lambda name: True,
                                      GetCurrentSheet=SimpleNamespace(GetName="Main"))
        self._sw_app = SimpleNamespace(ActivateDoc3=lambda *args: self.staged)

    def _create_detailed_drawing(self, path, **kw):
        self.calls.append((path, kw))
        if len(self.calls) == 1:
            kw["_created"].append(self.original)
            return {"success": True, "data": {"drawing": "Initial", "model_path": "part.sldprt",
                    "part_type": "prismatic", "side_orients": ["*Right", "*Top"], "main_orient": "*Front",
                    "main_fill": 0.05, "template": "Default.drwdot"}}
        if len(self.calls) == 2:
            kw["_created"].append(self.staged)
            sheet = "Main"
        else:
            assert kw["_into"] is self.staged
            sheet = kw["_main_orient"]
            self.sheet_names.append(sheet)
        if self.failure == sheet:
            return {"success": False, "message": "injected view failure"}
        return {"success": True, "data": {"drawing": "Rebuilt", "view_sheet": sheet, "scale": "1:1",
                                         "dimensions": 3, "callouts": 2, "check": {"score": 95}}}

    def _d2_sheets(self, doc):
        return self.sheet_names

    def _close_doc(self, doc, quit=False):
        assert quit
        self.closed.append(doc)


@pytest.mark.parametrize("failure", ["Main", "*Top", None])
def test_split_stages_replacement_and_preserves_original_on_failure(failure):
    app = DrawingBuild(failure)
    r = app.create_detailed_drawing()
    assert app.calls[0][0] is None
    assert all(path == "part.sldprt" for path, kw in app.calls[1:])
    if failure:
        assert not r["success"] and r["data"]["retained_drawing"] == "Initial"
        assert app.closed == [app.staged]
    else:
        assert r["success"] and app.closed == [app.original]
        data = r["data"]
        assert data["dimensions"] == 9 and data["callouts"] == 6
        assert data["check"]["sheet"] == "Main"
        assert data["unchecked_sheets"] == ["Table"]
        assert [s["sheet"] for s in data["sheets"]] == ["Main", "*Right", "*Top"]


def test_split_rejects_missing_required_sheet():
    app = DrawingBuild()
    app._d2_sheets = lambda doc: ["Main", "*Right"]
    assert not app.create_detailed_drawing()["success"]
    assert app.closed == [app.staged]


class Annotation:
    def __init__(self):
        self.GetPosition = (0.0, 0.0, 0.0)
        self.moves = []

    def SetPosition2(self, x, y, z):
        self.moves.append((x, y, z))
        self.GetPosition = (x, y, z)
        return True


@pytest.mark.parametrize("fail_at", [1, 5])
def test_failed_measurement_restores_annotation(fail_at):
    ops, ann = DrawingCheckOperations(), Annotation()
    def refresh(it):
        if len(ann.moves) == fail_at:
            raise RuntimeError("measurement failed")
    ops._dc_refresh = refresh
    ops._dc_cost = lambda *args: (1, [])
    with pytest.raises(RuntimeError, match="measurement failed"):
        ops._dc_relocate({"ann": ann, "name": "D1"}, [], (None,) * 5, float("inf"))
    assert len(ann.moves) == fail_at + 1 and ann.GetPosition == (0, 0, 0)


def test_expired_search_restores_annotation(monkeypatch):
    ops, ann = DrawingCheckOperations(), Annotation()
    ops._dc_refresh = lambda it: None
    ops._dc_cost = lambda *args: (0 if ann.moves else 1, [])
    times = iter([0, 1])
    monkeypatch.setattr(drawcheck.time, "monotonic", lambda: next(times))
    assert ops._dc_relocate({"ann": ann, "name": "D1"}, [], (None,) * 5, 1) is None
    assert len(ann.moves) == 2 and ann.GetPosition == (0, 0, 0)


def test_verified_best_move_is_committed():
    ops, ann = DrawingCheckOperations(), Annotation()
    ops._dc_refresh = lambda it: None
    ops._dc_cost = lambda *args: (0 if ann.GetPosition == (0.003, 0, 0) else 1, [])
    assert ops._dc_relocate({"ann": ann, "name": "D1"}, [], (None,) * 5, float("inf")) == (0.003, 0)
    assert ann.GetPosition == (0.003, 0, 0)


def test_ordinate_base_is_the_datum_coordinate_and_is_selected_first():
    ops = PartDrawingOperations()
    levels = {n: {"s": n / 1000} for n in (-8, 1, 12)}
    ops._pd_levels = lambda *args, **kw: levels
    ops._pd_plan_level = lambda levels, ax, mm: levels.get(mm)
    selected = []
    def ordinate(drw, view, lv, *args):
        selected.extend(lv)
        return ["origin", "target"]
    ops._pd_ordinate = ordinate
    view = SimpleNamespace(Name="Front", GetOutline=(0, 0, 1, 1), ScaleDecimal=1)
    dim = dict(_k=0, _side="T", _ax=0, kind="ordinate", axis="x", from_mm=12, to_mm=-8, feature="A")
    base = dict(dim, ordinate_base=True, to_mm=12)
    placed = set()
    names, miss = ops._pd_plan_place(None, view, [], [base, dim], "mm", placed)
    assert names == ["origin", "target"] and not miss
    assert selected == [levels[12], levels[-8]]
    assert ops._pd_requirement(dim) in placed
    assert ops._pd_requirement(dict(dim, feature="B")) not in placed


def test_locked_annotation_is_not_reported_as_moved():
    ops, ann = DrawingCheckOperations(), Annotation()
    ann.SetPosition2 = lambda *args: False
    ops._dc_refresh = lambda it: None
    ops._dc_cost = lambda *args: (1, [])
    assert ops._dc_relocate({"ann": ann, "name": "locked"}, [], (None,) * 5, float("inf")) is None
    assert ann.GetPosition == (0, 0, 0)


@pytest.mark.parametrize("budget", [0, 10])
def test_fix_loop_zero_budget_or_score_exception(monkeypatch, budget):
    ops, ann = SolidWorksAutomation(), Annotation()
    item = {"ann": ann, "kind": "dimension", "name": "D", "view": "Front", "boxes": [[0, 0, 1, 1]]}
    issues = [{"kind": "off_sheet", "items": ["D"]}]
    def check(drw):
        if ann.GetPosition != (0, 0, 0):
            raise RuntimeError("global recheck failed")
        return 95, issues, [item], (1, 1), None, [], ([], [])
    drw = SimpleNamespace(GraphicsRedraw2=lambda: None)
    ops._active_drawing = lambda: (drw, None)
    ops._dc_issues = check
    ops._dc_item_problems = lambda *args: True
    ops._dc_refresh = lambda it: None
    ops._dc_cost = lambda *args: (0 if ann.GetPosition == (0.003, 0, 0) else 1, [])
    monkeypatch.setattr(drawcheck.time, "monotonic", lambda: 5)
    r = ops.fix_drawing(budget_s=budget)
    if budget:
        assert not r["success"] and "global recheck failed" in r["message"]
        assert len(ann.moves) > 1
    else:
        assert r["success"] and r["data"]["out_of_time"] and not r["data"]["moved"]
        assert ann.moves == []
    assert ann.GetPosition == (0, 0, 0)


def test_rebuilt_drawing_must_be_active_before_discarding_original():
    app = DrawingBuild()
    app._sw_app.ActivateDoc3 = lambda *args: None
    result = app.create_detailed_drawing()
    assert not result["success"] and result["data"]["retained_drawing"] == "Initial"
    assert app.closed == [app.staged]


def test_failed_larger_template_retry_keeps_the_first_drawing(tmp_path):
    a_template = tmp_path / "Shop A SHEET drawing.drwdot"
    b_template = tmp_path / "Shop B SHEET drawing.drwdot"
    b_template.touch()
    app = DrawingBuild()
    build = app._create_detailed_drawing
    def draw(path, **kw):
        result = build(path, **kw)
        if len(app.calls) == 1:
            result["data"]["template"] = str(a_template)
            return result
        assert kw["template"] == str(b_template)
        return {"success": False, "message": "template load failed"}
    app._create_detailed_drawing = draw
    result = app.create_detailed_drawing()
    assert not result["success"] and result["data"]["retained_drawing"] == "Initial"
    assert app.closed == [app.staged]


@pytest.mark.parametrize("failure, kept", [(None, "Rebuilt"), ("Main", "Initial")])
def test_kept_drawing_is_activated_after_the_last_close(failure, kept):
    """Closing the replaced drawing brings the part forward; the result must end up active."""
    app = DrawingBuild(failure)
    events = []
    app._sw_app = SimpleNamespace(ActivateDoc3=lambda title, *args: events.append(("activate", title)) or app.staged)
    close = app._close_doc
    app._close_doc = lambda doc, quit=False: events.append(("close", doc)) or close(doc, quit)
    app.create_detailed_drawing()
    assert events[-2][0] == "close" and events[-1] == ("activate", kept)
