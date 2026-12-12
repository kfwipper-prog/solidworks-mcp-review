"""
recognize_holes folded into analyze_part(each_hole=True) (issue #8, package 11).

analyze_part already found holes from the part's faces and grouped them for a drawing; each_hole
adds the per-cylinder list (diameter, axis, centre line, depth in mm) and the count per diameter
that recognize_holes returned. The old tool name runs analyze_part through tool_aliases.py; the
recognize_holes method stays, because the spec and drawing planners read it.
"""

import asyncio

import solidworks_mcp.server as server
from solidworks_mcp.automation import SolidWorksAutomation

HOLES = [{"diameter_mm": 8.0, "axis": [0, 0, 1], "center_mm": [10, 10, 0], "depth_mm": 12.0, "faces": 1},
         {"diameter_mm": 8.0, "axis": [0, 0, 1], "center_mm": [30, 10, 0], "depth_mm": 12.0, "faces": 1}]
SIZES = [{"diameter_mm": 8.0, "count": 2}]


class _Body:
    def GetBodyBox(self):
        return [0, 0, 0, 0.04, 0.02, 0.012]

    def GetFaces(self):
        return []


class _Part:
    GetType = 1
    GetTitle = "Bracket"

    def GetBodies2(self, *_):
        return [_Body()]


def _auto():
    auto = SolidWorksAutomation()
    part = _Part()
    auto.get_active_doc = lambda: (part, None)
    seen = []
    auto._geo_holes = lambda doc: (seen.append(doc), ([dict(h) for h in HOLES], [dict(x) for x in SIZES]))[1]
    return auto, part, seen


def test_default_analyze_part_is_unchanged():
    auto, _, seen = _auto()
    r = auto.analyze_part()
    assert r["success"], r
    assert "holes" not in r["data"] and "hole_sizes" not in r["data"]
    assert r["data"]["size"] == [40.0, 20.0, 12.0]
    assert seen == []


def test_each_hole_adds_the_hole_list_in_mm():
    auto, part, seen = _auto()
    r = auto.analyze_part(unit="inch", each_hole=True)
    assert r["success"], r
    assert r["data"]["holes"] == HOLES and r["data"]["hole_sizes"] == SIZES
    assert r["data"]["unit"] == "inch" and r["data"]["size"][0] == round(40 / 25.4, 4)
    assert seen == [part]


def test_old_name_runs_analyze_part(monkeypatch):
    auto, _, _ = _auto()
    monkeypatch.setattr(server, "sw_automation", auto)
    text = asyncio.run(server.call_tool("recognize_holes", {}))[-1].text
    assert text.startswith("[SUCCESS]"), text
    assert '"hole_sizes"' in text and '"diameter_mm": 8.0' in text
    assert "'recognize_holes' is now called 'analyze_part'" in text
    text = asyncio.run(server.call_tool("recognize_holes", {"each_hole": False}))[-1].text
    assert text.startswith("[ERROR]") and "always uses each_hole=True" in text


def test_the_method_stays_for_the_planners():
    """spec.py and partdrawing.py observe holes through the method of the same name."""
    auto, part, _ = _auto()
    auto._geo_part = lambda: (part, None)
    r = auto.recognize_holes()
    assert r["data"] == {"holes": HOLES, "sizes": SIZES}
    assert auto._spec_observe(["recognize_holes"], "mm")["recognize_holes"]["data"]["sizes"] == SIZES


def test_recognize_holes_is_no_longer_listed():
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    assert "recognize_holes" not in tools
    assert tools["analyze_part"].inputSchema["properties"]["each_hole"]["default"] is False
