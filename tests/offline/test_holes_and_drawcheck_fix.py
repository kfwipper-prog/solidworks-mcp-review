"""Offline tests for pure-Python hole lookups (holes.py) and drawcheck geometry / fix_drawing."""

import time

import pytest

from solidworks_mcp.automation import drawcheck as dc
from solidworks_mcp.automation import holes as holes_mod
from solidworks_mcp.automation.base import SolidWorksAutomation as BaseAuto
from solidworks_mcp.automation.holes import HoleWizardOperations, _norm


_FAKE_ENUMS = {
    "swWzdHoleStandards_e": {
        "swStandardAnsiMetric": 0,
        "swStandardAnsiInch": 1,
        "swStandardAnsiInchPEM": 2,
    },
    "swWzdHoleStandardFastenerTypes_e": {
        "swStandardAnsiMetricTappedHole": 10,
        "swStandardAnsiMetricScrewClearances": 11,
        "swStandardAnsiMetricAllDrillSizes": 12,
        "swStandardAnsiMetricSocketHeadCapScrew": 13,
        "swStandardAnsiMetricFlatHead82": 14,
        "swStandardAnsiInchSocketHeadCapScrew": 20,
        "swStandardAnsiInchPEMStud": 99,
    },
}


class _HoleHelper(HoleWizardOperations):
    pass


# ---------------------------------------------------------------------------- holes.py
def test_holes_norm_and_sizes():
    assert _norm("ANSI-Metric / SHCS") == "ansimetricshcs"
    assert HoleWizardOperations._hw_sizes("tapped", "M6") == ["M6x1.0", "M6"]
    assert HoleWizardOperations._hw_sizes("clearance", "m8x1.25") == ["m8x1.25", "M8", "M8x1.25"]
    assert HoleWizardOperations._hw_sizes("drill", "6.8") == ["Ø6.8", "6.8"]
    assert HoleWizardOperations._drill_mm("6.8") == pytest.approx(6.8)
    assert HoleWizardOperations._drill_mm("1/4 in") == pytest.approx(6.35)
    assert HoleWizardOperations._pitch_mm("M10x1.5") == pytest.approx(1.5)
    assert HoleWizardOperations._pitch_mm("1/4-20") == pytest.approx(25.4 / 20)


def test_holes_standard_and_fastener_with_fake_enums(monkeypatch):
    monkeypatch.setattr(holes_mod, "_enums", lambda: _FAKE_ENUMS)
    hh = _HoleHelper()

    assert hh._hw_standard(None, "M6", "tapped") == ("AnsiMetric", 0)
    assert hh._hw_standard(None, "1/4-20", "tapped") == ("AnsiInch", 1)
    assert hh._hw_standard(None, "6.8", "drill") == ("AnsiMetric", 0)
    assert hh._hw_standard("ANSI Inch", "M6", "tapped") == ("AnsiInch", 1)

    with pytest.raises(ValueError, match="Unknown standard"):
        hh._hw_standard("DIN999", "M6", "tapped")

    assert hh._hw_fastener("AnsiMetric", "tapped", None) == ("TappedHole", 10)
    assert hh._hw_fastener("AnsiMetric", "clearance", None) == ("ScrewClearances", 11)
    assert hh._hw_fastener("AnsiMetric", "drill", None) == ("AllDrillSizes", 12)
    assert hh._hw_fastener("AnsiMetric", "counterbore", None) == ("SocketHeadCapScrew", 13)
    assert hh._hw_fastener("AnsiMetric", "countersink", None) == ("FlatHead82", 14)

    # Prefix collision guard: AnsiInch must NOT pick AnsiInchPEMStud
    assert hh._hw_fastener("AnsiInch", "counterbore", None) == ("SocketHeadCapScrew", 20)
    with pytest.raises(ValueError, match="No 'PEM'"):
        hh._hw_fastener("AnsiInch", "counterbore", "PEM")


# ---------------------------------------------------------------------------- drawcheck _span & _chains
def _linear_dim(view, x0, x1, y_ext0, y_ext1, y_line, text="20"):
    return {
        "name": f"D_{x0}_{x1}@{view}",
        "view": view,
        "type": 2,
        "boxes": [((x0 + x1) / 2 - 0.004, y_line - 0.0015, (x0 + x1) / 2 + 0.004, y_line + 0.0015)],
        "texts": [text],
        "lines": [
            ((x0, y_ext0), (x0, y_ext1)),
            ((x1, y_ext0), (x1, y_ext1)),
            ((x0, y_line), (x1, y_line)),
        ],
    }


def test_drawcheck_span_and_chains():
    assert dc._span({"lines": [((0, 0), (0.1, 0))], "boxes": []}) is None

    d1 = _linear_dim("V1", 0.10, 0.12, 0.05, 0.085, 0.08)
    d2 = _linear_dim("V1", 0.12, 0.15, 0.05, 0.085, 0.08)
    d3 = _linear_dim("V1", 0.15, 0.19, 0.05, 0.085, 0.08)
    d_gap = _linear_dim("V1", 0.25, 0.28, 0.05, 0.085, 0.08)

    assert dc._span(d1) == (0, 0.10, 0.12)
    chains = dc._chains([d1, d2, d3, d_gap])
    assert len(chains) == 1
    key, chain, _ = chains[0]
    assert key == ("V1", 0)
    assert [c["name"] for c in chain] == [d1["name"], d2["name"], d3["name"]]


# ---------------------------------------------------------------------------- fix_drawing loop
class _FakeAnn:
    def __init__(self, x, y):
        self.pos = [x, y, 0.0]

    @property
    def GetPosition(self):
        return list(self.pos)

    def SetPosition2(self, x, y, z):
        self.pos = [x, y, z]
        return True          # IAnnotation.SetPosition2 returns success, like the real call


class _FakeSheet:
    GetName = "Sheet1"


class _FakeDrw:
    def __init__(self):
        self.GetCurrentSheet = _FakeSheet()
        self.redraws = 0
        self.activated = []

    def ActivateSheet(self, name):
        self.activated.append(name)

    def GraphicsRedraw2(self):
        self.redraws += 1


class _FixHarness(dc.DrawingCheckOperations, BaseAuto):
    def __init__(self, anns, add_center_marks_missing=False, worsen_on_move=False):
        super().__init__()
        self._drw = _FakeDrw()
        self._anns = anns
        self._missing_cm = add_center_marks_missing
        self._worsen = worsen_on_move
        self.cm_calls = []

    def _active_drawing(self):
        return self._drw, None

    def add_center_marks(self, view=None):
        self.cm_calls.append(view)
        self._missing_cm = False
        return {"success": True}

    def _dc_refresh(self, it):
        x, y, _ = it["ann"].pos
        it["boxes"] = [(x - 0.005, y - 0.002, x + 0.005, y + 0.002)]

    def _dc_item_problems(self, it, others, ctx):
        bx = it["boxes"][0]
        if self._worsen and (bx[0] > 0.095 or bx[1] > 0.095):
            # Pretend the moved spot looks ok locally, while global _dc_issues reports worse penalty
            return []
        probs = []
        if bx[0] < 0.003 or bx[1] < 0.003:
            probs.append(("off_sheet", None))
        for o in others:
            if dc._box_overlap(bx, o["boxes"][0], 0.0002):
                probs.append(("text_overlap", o["name"]))
        return probs

    def _dc_issues(self, drw):
        items = []
        for name, view, kind, ann, text in self._anns:
            x, y, _ = ann.pos
            items.append({
                "name": name, "view": view, "kind": kind, "type": 0, "value": None,
                "boxes": [(x - 0.005, y - 0.002, x + 0.005, y + 0.002)],
                "texts": [text], "lines": [], "obj": ann, "ann": ann,
                "heights": [0.003], "angles": [0.0],
            })
        issues = []
        if self._missing_cm:
            issues.append(dc._issue("no_center_mark", "missing cm", ["View1"], (0, 0, 0, 0), "add"))
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if dc._box_overlap(a["boxes"][0], b["boxes"][0], 0.0002):
                    issues.append(dc._issue("text_overlap", "overlap", [a["name"], b["name"]], a["boxes"][0], "move"))
            if self._worsen and (a["ann"].pos[0] != 0.10 or a["ann"].pos[1] != 0.10) and a["name"] == "D1":
                issues.append(dc._issue("text_overlap", "worse1", [a["name"]], a["boxes"][0], "move"))
                issues.append(dc._issue("text_overlap", "worse2", [a["name"]], a["boxes"][0], "move"))
        score = max(0.0, round(100 - sum(dc._PENALTY.get(i["kind"], 2) for i in issues), 1))
        return score, issues, items, (0.297, 0.210), None, [("View1", (0.04, 0.04, 0.14, 0.14))], ([], [])


def test_fix_drawing_relocates_overlap_and_adds_center_marks():
    a1 = _FakeAnn(0.10, 0.10)
    a2 = _FakeAnn(0.10, 0.10)
    fx = _FixHarness([("D1", "View1", "dimension", a1, "10"), ("D2", "View1", "dimension", a2, "20")],
                     add_center_marks_missing=True)
    res = fx.fix_drawing(passes=2)
    assert res["success"] is True
    assert fx.cm_calls == ["View1"]
    assert res["data"]["center_marks_added"] == ["View1"]
    assert res["data"]["score"] == 100.0
    assert len(res["data"]["moved"]) >= 1
    assert res["data"]["scores"][0] < res["data"]["score"]


def test_fix_drawing_rolls_back_worsening_move_and_respects_budget(monkeypatch):
    a1 = _FakeAnn(0.10, 0.10)
    a2 = _FakeAnn(0.10, 0.10)
    fx = _FixHarness([("D1", "View1", "dimension", a1, "10"), ("D2", "View1", "dimension", a2, "20")],
                     worsen_on_move=True)
    res = fx.fix_drawing(passes=1)
    assert res["success"] is True
    assert a1.pos[:2] == [0.10, 0.10]
    assert res["data"]["moved"] == []

    # Exhausted budget stops immediately with out_of_time=True
    a3 = _FakeAnn(0.10, 0.10)
    a4 = _FakeAnn(0.10, 0.10)
    fx2 = _FixHarness([("D1", "View1", "dimension", a3, "10"), ("D2", "View1", "dimension", a4, "20")])
    # every clock read is 1000 s after the last, whichever clock fix_drawing reads
    clock = {"t": 0.0}

    def tick():
        clock["t"] += 1000.0
        return clock["t"]
    monkeypatch.setattr(time, "time", tick)
    monkeypatch.setattr(time, "monotonic", tick)
    res2 = fx2.fix_drawing(passes=2, budget_s=1.0)
    assert res2["success"] is True
    assert res2["data"]["out_of_time"] is True
