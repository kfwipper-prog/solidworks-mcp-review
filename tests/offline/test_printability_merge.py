"""
check_printability folded into dfm_check(process="fdm") (issue #8, package 11).

dfm_check's FDM report now carries a `printability` block for the orientation it checks: the
tessellation-based support area (flat and curved faces), bed contact, height, size and fit that
check_printability used to return. The old name runs dfm_check through tool_aliases.py with its
old defaults (+z, nothing selected in SolidWorks).
"""

import asyncio

import pytest

import solidworks_mcp.server as server
from solidworks_mcp import tool_aliases as ta
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.constants import SwErrors

M = 0.001   # dfm_check works in metres, the tessellation in mm


class _Doc:
    GetType = 1
    GetTitle = "Block"

    def __init__(self):
        self.selected = []

    def ClearSelection2(self, _all):
        self.selected.append("clear")


def _plane(normal, point, box_mm, area_mm2):
    return {"face": object(), "kind": "plane", "normal": list(normal), "point": [v * M for v in point],
            "offset": sum(n * p * M for n, p in zip(normal, point)), "box": [v * M for v in box_mm],
            "area": area_mm2 * M * M, "center": [v * M for v in point]}


def _block_faces():
    """20 x 20 x 10 mm block, corner at the origin."""
    return [
        _plane((0, 0, -1), (10, 10, 0), (0, 0, 0, 20, 20, 0), 400),
        _plane((0, 0, 1), (10, 10, 10), (0, 0, 10, 20, 20, 10), 400),
        _plane((-1, 0, 0), (0, 10, 5), (0, 0, 0, 0, 20, 10), 200),
        _plane((1, 0, 0), (20, 10, 5), (20, 0, 0, 20, 20, 10), 200),
        _plane((0, -1, 0), (10, 0, 5), (0, 0, 0, 20, 0, 10), 200),
        _plane((0, 1, 0), (10, 20, 5), (0, 20, 0, 20, 20, 10), 200),
    ]


def _block_tris(curved_overhang=False):
    """Triangles in mm: (face index, a, b, c, unit normal). The bottom sits on z=0. With
    curved_overhang, face 6 is a small facet tilted 30 deg from straight down at z=5: what a
    curved face's tessellation gives, and what the flat-face check does not count."""
    t = [
        (0, (0, 0, 0), (20, 0, 0), (20, 20, 0), [0, 0, -1]), (0, (0, 0, 0), (20, 20, 0), (0, 20, 0), [0, 0, -1]),
        (1, (0, 0, 10), (20, 0, 10), (20, 20, 10), [0, 0, 1]), (1, (0, 0, 10), (20, 20, 10), (0, 20, 10), [0, 0, 1]),
        (2, (0, 0, 0), (0, 20, 0), (0, 20, 10), [-1, 0, 0]), (2, (0, 0, 0), (0, 20, 10), (0, 0, 10), [-1, 0, 0]),
    ]
    if curved_overhang:
        n = [0.5, 0, -0.8660254]
        t.append((6, (5, 5, 5), (9, 5, 5), (5, 9, 5), n))
    return t


def _auto(curved_overhang=False):
    auto = SolidWorksAutomation()
    doc = _Doc()
    auto.get_active_doc = lambda: (doc, None)
    auto._dfm_faces = lambda d: _block_faces()
    auto._pol_triangles = lambda d: _block_tris(curved_overhang)
    return auto, doc


def test_fdm_report_has_the_printability_block_for_the_chosen_up():
    auto, _ = _auto()
    r = auto.dfm_check(process="fdm", highlight=False, build_direction="+Z")
    assert r["success"], r
    info = r["data"]["processes"]["fdm"]["info"]
    assert info["recommended_up"] == "+Z"
    pr = info["printability"]
    assert pr == auto._printability_data(_Doc(), "+z", 45.0, [256, 256, 256])
    assert pr["up"] == "+z" and pr["height_mm"] == 10 and pr["size_mm"] == [20, 20, 10]
    assert pr["bed_contact_mm2"] == 400 and pr["overhang_mm2"] == 0 and not pr["needs_support"]
    assert pr["fits_bed"] is True


def test_curved_overhang_shows_in_printability():
    auto, _ = _auto(curved_overhang=True)
    info = auto.dfm_check(process="fdm", highlight=False, build_direction="+Z")["data"]["processes"]["fdm"]["info"]
    pr = info["printability"]
    assert pr["needs_support"] and pr["support_faces"] == [{"face": 6, "area_mm2": 8.0}]
    assert info["orientations"]["+Z"]["support_area_mm2"] == 0    # the flat-face check misses it


def test_params_drive_both_checks():
    auto, _ = _auto(curved_overhang=True)
    r = auto.dfm_check(process="fdm", highlight=False, build_direction="+Z",
                       params={"overhang_deg": 70, "build_volume_mm": [15, 15, 15]})
    info = r["data"]["processes"]["fdm"]["info"]
    assert info["printability"]["needs_support"] is False        # 30 deg off down is within 70
    assert info["printability"]["fits_bed"] is False
    assert any(i["check"] == "too big" for i in r["data"]["processes"]["fdm"]["issues"])


def test_bad_angle_is_reported_not_raised():
    auto, _ = _auto()
    r = auto.dfm_check(process="fdm", highlight=False, build_direction="+Z", params={"overhang_deg": 95})
    info = r["data"]["processes"]["fdm"]["info"]
    assert "printability" not in info and "overhang_deg" in info["printability_error"]


@pytest.mark.parametrize("given", ["+z", " +Z ", "+Z"])
def test_build_direction_any_case(given):
    auto, _ = _auto()
    r = auto.dfm_check(process="fdm", highlight=False, build_direction=given)
    assert r["data"]["processes"]["fdm"]["info"]["recommended_up"] == "+Z"


def test_unknown_build_direction_is_refused():
    """A lowercase or wrong direction used to match no axis and fail with a TypeError."""
    auto, _ = _auto()
    r = auto.dfm_check(process="fdm", build_direction="up")
    assert not r["success"] and r["error_code"] == int(SwErrors.swInvalidInput)
    assert "+X" in r["message"]


def test_other_processes_have_no_printability():
    auto, _ = _auto()
    auto._check_mill = lambda doc, faces, P, issues: {"m": 1}
    r = auto.dfm_check(process="mill", highlight=False)
    assert "printability" not in r["data"]["processes"]["mill"]["info"]


def test_old_arguments_map_onto_dfm_check():
    assert ta._printability_args({"process": "fdm"}) == {"process": "fdm", "build_direction": "+Z",
                                                         "highlight": False}
    assert ta._printability_args({"up": "-y", "overhang_deg": 50, "bed_mm": [200, 200, 180]}) == {
        "build_direction": "-Y", "params": {"overhang_deg": 50, "build_volume_mm": [200, 200, 180]},
        "highlight": False}
    assert ta._printability_args({"up": "+x", "build_direction": "-Z", "highlight": True}) == {
        "build_direction": "-Z", "highlight": True}


def test_old_name_runs_dfm_check(monkeypatch):
    auto, doc = _auto(curved_overhang=True)
    monkeypatch.setattr(server, "sw_automation", auto)
    out = asyncio.run(server.call_tool("check_printability", {"up": "+z", "bed_mm": [100, 100, 100]}))
    text = out[-1].text
    assert text.startswith("[SUCCESS] DFM Block - fdm:"), text
    assert '"printability"' in text and '"fits_bed": true' in text and '"needs_support": true' in text
    assert "'check_printability' is now called 'dfm_check'" in text
    assert doc.selected == []                       # the old tool never selected faces
    out = asyncio.run(server.call_tool("check_printability", {"process": "mill"}))
    assert out[-1].text.startswith("[ERROR]") and "always uses process='fdm'" in out[-1].text


def test_old_method_still_works_for_the_live_tests():
    auto, _ = _auto(curved_overhang=True)
    r = auto.check_printability(up="+z", bed_mm=[10, 10, 10])
    assert r["success"] and r["message"] == "Needs support under 8.0 mm^2; 400.0 mm^2 on the bed"
    assert r["data"]["up"] == "+z" and r["data"]["fits_bed"] is False
    bad = auto.check_printability(up="sideways")
    assert not bad["success"] and bad["error_code"] == int(SwErrors.swInvalidInput)


def test_check_printability_is_no_longer_listed():
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert "dfm_check" in names and "check_printability" not in names
