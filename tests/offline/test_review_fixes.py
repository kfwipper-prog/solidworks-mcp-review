"""Regression tests for fixes taken from the outside review of the public review copy (Dec 11)."""

import math

import pytest

import solidworks_mcp.server as server
from benchmark import scoring
from benchmark.scoring import FAILED, FINAL_ONLY_KINDS
from solidworks_mcp import tool_catalog
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation.batch7 import _SKETCH_STATUS
from solidworks_mcp.constants import SwMateTypes
from solidworks_mcp.docguard import DocGuard
from solidworks_mcp.spec import _circle_center, _line_dist, _material_match, parse_thread

from fakesw import FakeApp


# ---------------------------------------------------------------- execute_python proxies
def _guarded():
    app = FakeApp()
    auto = SolidWorksAutomation()
    auto._sw_app = app
    auto._connected = True
    auto._doc_guard = DocGuard()
    app.user_doc("UserPart", r"C:\work\UserPart.SLDPRT")
    return server.GuardedCom(app, auto)


def test_guarded_proxy_hides_the_raw_object():
    g = _guarded()
    doc = g.ActiveDoc
    for name in ("_obj", "_auto", "_oleobj_"):
        with pytest.raises(AttributeError):
            getattr(doc, name)
    with pytest.raises(AttributeError):
        doc._obj = None


@pytest.mark.parametrize("method", ["SaveSilent", "SaveAsCopy2", "SaveToFile2", "CloseAndReopen2", "QuitDocs"])
def test_guarded_proxy_refuses_any_save_or_close_method(method):
    g = _guarded()
    with pytest.raises(PermissionError):
        getattr(g.ActiveDoc, method)()


def test_wrap_reaches_into_containers():
    class Raw:
        pass
    r1, r2 = Raw(), Raw()
    out = server._wrap((r1, [r2, 3], {"k": r1}), None)
    assert isinstance(out, tuple)
    assert isinstance(out[0], server.GuardedCom)
    assert isinstance(out[1][0], server.GuardedCom) and out[1][1] == 3
    assert isinstance(out[2]["k"], server.GuardedCom)
    back = server._unwrap(list(out[:2]))
    assert back[0] is r1 and back[1][0] is r2


def test_catalog_keeps_safety_text_and_true_globals():
    text = tool_catalog.DESCRIPTIONS
    assert "SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON=1" in text["execute_python"]
    assert "automation" not in text["execute_python"] and "win32com" not in text["execute_python"]
    assert "overwrite=true" in text["save_document"] and "refused" in text["save_document"]
    assert "refused" in text["close_document"]


# ---------------------------------------------------------------- enums
def test_sketch_status_and_mate_enums():
    assert _SKETCH_STATUS[2] == "under" and _SKETCH_STATUS[3] == "fully defined" and _SKETCH_STATUS[4] == "over"
    assert SwMateTypes.swMateWIDTH == 11 and SwMateTypes.swMateLOCK == 16


# ---------------------------------------------------------------- spec.py
@pytest.mark.parametrize("bad", ["1/0-20", "1 1/0-8", "M0x0", "M0"])
def test_parse_thread_rejects_zero_sizes(bad):
    assert parse_thread(bad) is None


def test_parse_thread_still_reads_normal_threads():
    assert parse_thread("1/4-20 UNC")["tpi"] == 20
    assert parse_thread("M6x1")["pitch_mm"] == 1.0


def test_material_match_is_one_way():
    assert _material_match({"name": "6061"}, "6061-T6 (SS)")
    assert not _material_match({"name": "316 Stainless Steel"}, "Steel")
    assert not _material_match({"name": "6061-T6"}, "6061")
    assert _material_match({"name": "Al", "aliases": ["6061-T6"]}, "6061-T6")


def test_circle_center_on_a_partial_arc():
    # four holes on the top quarter of a 100 mm circle about (10, 20): the centroid is well off centre
    pts = [[10 + 50 * math.cos(a), 20 + 50 * math.sin(a), 5.0] for a in (0.3, 0.7, 1.1, 1.5)]
    c = _circle_center(pts, [0, 0, 1])
    assert c[0] == pytest.approx(10, abs=1e-6) and c[1] == pytest.approx(20, abs=1e-6)
    assert all(_line_dist(c, p, [0, 0, 1]) == pytest.approx(50, abs=1e-6) for p in pts)


def test_circle_center_collinear_falls_back_to_centroid():
    c = _circle_center([[0, 0, 0], [1, 0, 0], [2, 0, 0]], [0, 0, 1])
    assert c == pytest.approx([1, 0, 0])


# ---------------------------------------------------------------- benchmark scoring
def test_chain_stackup_is_final_only():
    assert "chain_stackup" in FINAL_ONLY_KINDS


def test_typed_dimensions_only_answer_their_own_kind():
    dia = {"kind": "diameter", "value_mm": 60.0}
    lin = {"kind": "linear", "value_mm": 60.0}
    assert scoring._find([dia], 60.0, "linear", "mm") == []
    assert scoring._find([dia, lin], 60.0, "linear", "mm") == [lin]
    assert scoring._find([dia, lin], 60.0, "diameter", "mm") == [dia]
    assert scoring._find([{"value_mm": 60.0}], 60.0, "linear", "mm")      # untyped items still match


def test_missing_basic_dimension_fails_g5():
    from types import SimpleNamespace
    part = SimpleNamespace(units="mm", not_applicable=[],
                           expected={"dimensions": [{"id": "P", "value": 25.0, "role": "location",
                                                     "basic": True}]})
    reqs = scoring._fact_requirements(part, {"dimensions": [], "notes": [], "views": []})
    g5 = [r for r in reqs if r.rule == "G5"]
    assert g5 and g5[0].status == FAILED


# ---------------------------------------------------------------- drawing style / checks / planner
def test_drawstyle_fixes():
    from solidworks_mcp.drawstyle import fmt_inch, parse_stock, thread_text
    assert fmt_inch(-0.001, 2) == ".00" and fmt_inch(-0.25, 3) == "-.250"
    assert parse_stock('1/2" x 2"', "mm") == pytest.approx([12.7, 50.8])
    assert parse_stock("1/2 in. x 2 in.") == pytest.approx([12.7, 50.8])
    assert parse_stock("10 x 20 mm") == pytest.approx([10.0, 20.0])
    assert parse_stock("10 x 20", "mm") == pytest.approx([10.0, 20.0])
    assert thread_text("1/4-20", None)[0] == "1/4-20-2B"
    assert thread_text("#10-32", None)[0] == "#10-32-2B"
    assert thread_text("M5x0.8", None)[0] == "M5x0.8-6H"


def test_dimplan_unit_factors():
    from solidworks_mcp.dimplan import _mm_per
    assert _mm_per("inch") == _mm_per("in") == 25.4
    assert _mm_per("cm") == 10.0 and _mm_per("m") == 1000.0 and _mm_per("ft") == 304.8
    assert _mm_per(None) == 1.0


def test_origin_level_with_a_feature_still_starts_the_location():
    from solidworks_mcp import dimrules

    class Ctx:
        lo = hi = None
        tags = {0.0: {"datum", "P1"}, 25.0: {"H1"}}

        def level_tags(self, axis, v):
            return self.tags.get(v)
        is_feature_level = dimrules._Ctx.is_feature_level
        is_origin_level = dimrules._Ctx.is_origin_level
        is_overall = dimrules._Ctx.is_overall

    d = {"kind": "linear", "axis": "x", "from_mm": 0.0, "to_mm": 25.0}
    assert dimrules._location_origin(Ctx(), d) == 0.0
