"""Flat-pattern DXF checker (solidworks_mcp/dxfcheck.py), on small hand-made DXF files. No SolidWorks.

The test blank is a 100 x 60 mm plate with two holes (Ø6 at 20,15 and Ø10 at 70,40), one
20 x 8 mm slot window, and one bend line across it at y = 30. The two holes are placed so that
mirroring or turning the blank moves them somewhere else, which is what the mirror check needs.
"""
import json

import pytest

ezdxf = pytest.importorskip("ezdxf")

import solidworks_mcp.server as server  # noqa: E402
from solidworks_mcp import dxfcheck  # noqa: E402

W, H = 100.0, 60.0
HOLES = [{"x": 20, "y": 15, "d": 6}, {"x": 70, "y": 40, "d": 10}]
EXPECT = {"width": W, "height": H, "cutouts": 3, "holes": HOLES, "bend_lines": 1}


def make(tmp_path, name="flat.dxf", *, units=4, scale=1.0, outline="lines", gap=0.0, mirror_x=False,
         turn=False, bend_layer="BEND", bend=True, extra_hole=None, drop_hole=None, ocs_flip=False,
         stray=False, slot=True, block=False):
    """Write a flat pattern. scale multiplies every coordinate (25.4 => drawn in inch numbers)."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = units
    doc.layers.add("CUT")
    if bend_layer:
        doc.layers.add(bend_layer)
    target = doc.modelspace()
    if block:
        blk = doc.blocks.new("FLAT")
        target = blk

    def T(x, y):
        if mirror_x:
            x = W - x
        if turn:
            x, y = W - x, H - y
        return (x * scale, y * scale)

    corners = [T(0, 0), T(W, 0), T(W, H), T(0, H)]
    if outline == "lines":
        for i in range(4):
            a, b = corners[i], corners[(i + 1) % 4]
            if i == 2 and gap:
                b = (b[0] + gap * scale, b[1])
            target.add_line(a, b, dxfattribs={"layer": "CUT"})
    elif outline == "polyline":
        target.add_lwpolyline(corners, close=True, dxfattribs={"layer": "CUT"})
    elif outline == "rounded":
        # 100 x 60 with 5 mm corner radii: lines + arcs
        r = 5.0
        segs = [((r, 0), (W - r, 0)), ((W, r), (W, H - r)), ((W - r, H), (r, H)), ((0, H - r), (0, r))]
        for a, b in segs:
            target.add_line(T(*a), T(*b), dxfattribs={"layer": "CUT"})
        for (cx, cy), a0 in (((W - r, r), 270), ((W - r, H - r), 0), ((r, H - r), 90), ((r, r), 180)):
            c = T(cx, cy)
            target.add_arc(c, r * scale, a0, a0 + 90, dxfattribs={"layer": "CUT"})
    holes = [h for h in HOLES if h != drop_hole] + ([extra_hole] if extra_hole else [])
    for h in holes:
        c = T(h["x"], h["y"])
        if ocs_flip:
            # SolidWorks often writes circles with extrusion (0, 0, -1): OCS x is mirrored
            target.add_circle((-c[0], c[1]), h["d"] / 2 * scale, dxfattribs={"layer": "CUT", "extrusion": (0, 0, -1)})
        else:
            target.add_circle(c, h["d"] / 2 * scale, dxfattribs={"layer": "CUT"})
    if slot:
        pts = [T(40, 10), T(60, 10), T(60, 18), T(40, 18)]
        target.add_lwpolyline(pts, close=True, dxfattribs={"layer": "CUT"})
    if bend:
        target.add_line(T(0, 30), T(W, 30), dxfattribs={"layer": bend_layer or "CUT"})
    if stray:
        target.add_circle(T(150, 30), 4 * scale, dxfattribs={"layer": "CUT"})
    if block:
        doc.modelspace().add_blockref("FLAT", (0, 0))
    p = tmp_path / name
    doc.saveas(p)
    return str(p)


def kinds(res):
    return sorted(i["kind"] for i in res["issues"])


# ---------------------------------------------------------------- a good blank

@pytest.mark.parametrize("outline", ["lines", "polyline", "rounded"])
def test_good_flat_pattern_passes(tmp_path, outline):
    res = dxfcheck.check_flat_dxf(make(tmp_path, outline=outline), EXPECT)
    assert res["ok"], res["issues"]
    assert res["issues"] == []
    assert res["outline"]["width"] == pytest.approx(W) and res["outline"]["height"] == pytest.approx(H)
    assert res["cutouts"] == 3
    assert [(h["x"], h["y"], h["d"]) for h in res["holes"]] == [pytest.approx((20, 15, 6), abs=1e-3),
                                                               pytest.approx((70, 40, 10), abs=1e-3)]
    assert res["other_cutouts"] == [pytest.approx({"x": 50, "y": 14, "width": 20, "height": 8}, abs=1e-3)]
    assert res["bend_lines"] == [{"layer": "BEND", "from": (0.0, 30.0), "to": (100.0, 30.0),
                                  "direction": "horizontal", "at": 30.0}]
    assert res["orientation"] == "as drawn"


def test_without_expectations_it_still_describes_the_blank(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path))
    assert res["ok"] and res["cutouts"] == 3 and len(res["bend_lines"]) == 1


def test_blank_inside_a_block_reference(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, block=True), EXPECT)
    assert res["ok"], res["issues"]


def test_circles_with_a_flipped_extrusion_are_read_in_world_coordinates(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, ocs_flip=True), EXPECT)
    assert res["ok"], res["issues"]
    assert res["holes"][0]["x"] == pytest.approx(20, abs=1e-3)


# ---------------------------------------------------------------- outline

def test_open_outline_is_reported_with_where_it_is_open(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, gap=0.5), EXPECT)
    assert not res["ok"]
    assert "open_outline" in kinds(res)


def test_tiny_gap_within_tolerance_still_closes(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, gap=0.005), EXPECT)
    assert res["ok"], res["issues"]


def test_shape_outside_the_outline_is_a_stray(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, stray=True), EXPECT)
    assert "stray_loop" in kinds(res) and not res["ok"]
    assert res["cutouts"] == 3


def test_empty_file_has_no_outline(tmp_path):
    doc = ezdxf.new()
    p = tmp_path / "empty.dxf"
    doc.saveas(p)
    res = dxfcheck.check_flat_dxf(str(p))
    assert kinds(res) == ["no_outline"] and not res["ok"]


# ---------------------------------------------------------------- cutouts and holes

def test_cutout_count(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, slot=False), EXPECT)
    assert kinds(res) == ["cutout_count"]


def test_missing_and_extra_hole(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, drop_hole=HOLES[1], extra_hole={"x": 85, "y": 10, "d": 4}),
                                  dict(EXPECT, cutouts=3))
    assert kinds(res) == ["hole_extra", "hole_missing"]
    assert "70" in next(i["message"] for i in res["issues"] if i["kind"] == "hole_missing")


def test_hole_in_the_wrong_place_by_more_than_tolerance(tmp_path):
    exp = dict(EXPECT, holes=[{"x": 20.5, "y": 15, "d": 6}, HOLES[1]])
    assert "hole_missing" in kinds(dxfcheck.check_flat_dxf(make(tmp_path), exp))
    assert dxfcheck.check_flat_dxf(make(tmp_path), dict(exp, tol=0.6))["ok"]


def test_wrong_hole_diameter(tmp_path):
    exp = dict(EXPECT, holes=[{"x": 20, "y": 15, "d": 6.5}, HOLES[1]])
    assert "hole_missing" in kinds(dxfcheck.check_flat_dxf(make(tmp_path), exp))


# ---------------------------------------------------------------- mirroring and turning

def test_mirrored_blank_is_an_error(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, mirror_x=True), EXPECT)
    assert kinds(res) == ["mirrored"] and not res["ok"]
    assert res["orientation"] == "mirrored left-right"


def test_turned_blank_is_only_information(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, turn=True), EXPECT)
    assert kinds(res) == ["turned"] and res["ok"]
    assert res["orientation"] == "turned 180"


# ---------------------------------------------------------------- bend lines

def test_bend_line_on_the_cut_layer_would_be_cut(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, bend_layer=None), EXPECT)
    assert sorted(kinds(res)) == ["bend_count", "bend_wrong_layer"]
    assert next(i for i in res["issues"] if i["kind"] == "bend_wrong_layer")["layer"] == "CUT"


def test_named_bend_layer(tmp_path):
    p = make(tmp_path, bend_layer="BENDLINES_UP")
    assert dxfcheck.check_flat_dxf(p, dict(EXPECT, bend_layer="BENDLINES_UP"))["ok"]
    res = dxfcheck.check_flat_dxf(p, dict(EXPECT, bend_layer="BEND"))
    assert "bend_wrong_layer" in kinds(res)


def test_bend_count(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, bend=False), EXPECT)
    assert kinds(res) == ["bend_count"]


# ---------------------------------------------------------------- unit scale

def test_inch_file_is_converted(tmp_path):
    p = make(tmp_path, units=1, scale=1 / 25.4)
    res = dxfcheck.check_flat_dxf(p, dict(EXPECT, units="inch"))
    assert res["ok"], res["issues"]
    assert res["units"] == "inch" and res["outline"]["width"] == pytest.approx(W, abs=1e-3)


def test_blank_25_4_times_too_big(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, scale=25.4), EXPECT)
    assert kinds(res) == ["unit_scale"] and not res["ok"]
    assert res["issues"][0]["factor"] == pytest.approx(25.4)


def test_blank_25_4_times_too_small(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path, scale=1 / 25.4), EXPECT)
    assert kinds(res) == ["unit_scale"]


def test_units_header_differs_from_expected(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path), dict(EXPECT, units="inch"))
    assert kinds(res) == ["units_header"] and res["ok"]


def test_unitless_file_read_as_mm_or_as_told(tmp_path):
    p = make(tmp_path, units=0)
    res = dxfcheck.check_flat_dxf(p, EXPECT)
    assert kinds(res) == ["unitless"] and res["ok"]
    res = dxfcheck.check_flat_dxf(p, EXPECT, unit="inch")
    assert "unit_scale" in kinds(res)


def test_wrong_size_that_is_not_a_unit_mix_up(tmp_path):
    res = dxfcheck.check_flat_dxf(make(tmp_path), dict(EXPECT, width=101))
    assert "size" in kinds(res)


# ---------------------------------------------------------------- a hand-written R12 file

R12 = "\n".join([
    "0", "SECTION", "2", "ENTITIES",
    "0", "LINE", "8", "0", "10", "0", "20", "0", "11", "50", "21", "0",
    "0", "LINE", "8", "0", "10", "50", "20", "0", "11", "50", "21", "30",
    "0", "LINE", "8", "0", "10", "50", "20", "30", "11", "0", "21", "30",
    "0", "LINE", "8", "0", "10", "0", "20", "30", "11", "0", "21", "0",
    "0", "CIRCLE", "8", "0", "10", "10", "20", "10", "40", "2.5",
    "0", "ENDSEC", "0", "EOF", ""])


def test_minimal_hand_written_r12_file(tmp_path):
    p = tmp_path / "plate.dxf"
    p.write_text(R12)
    res = dxfcheck.check_flat_dxf(str(p), {"width": 50, "height": 30, "cutouts": 1,
                                           "holes": [{"x": 10, "y": 10, "d": 5}], "bend_lines": 0})
    assert kinds(res) == ["unitless"] and res["ok"]


# ---------------------------------------------------------------- bad input

def test_missing_file_and_bad_expect(tmp_path):
    assert kinds(dxfcheck.check_flat_dxf(str(tmp_path / "nope.dxf"))) == ["cannot_read"]
    assert kinds(dxfcheck.check_flat_dxf(make(tmp_path), "{not json")) == ["bad_expect"]


def test_not_a_dxf(tmp_path):
    p = tmp_path / "x.dxf"
    p.write_text("hello")
    assert kinds(dxfcheck.check_flat_dxf(str(p))) == ["cannot_read"]


def test_expect_as_json_text_or_file(tmp_path):
    p = make(tmp_path)
    assert dxfcheck.check_flat_dxf(p, json.dumps(EXPECT))["ok"]
    f = tmp_path / "expect.json"
    f.write_text(json.dumps(EXPECT))
    assert dxfcheck.check_flat_dxf(p, str(f))["ok"]


# ---------------------------------------------------------------- the MCP tool

def test_tool_runs_without_solidworks(tmp_path, monkeypatch):
    import asyncio

    class NoSW:
        def __getattr__(self, name):
            raise AssertionError(f"check_flat_dxf touched SolidWorks ({name})")

    monkeypatch.setattr(server, "sw_automation", NoSW())
    out = asyncio.run(server._call_tool_inner("check_flat_dxf", {"filepath": make(tmp_path, mirror_x=True),
                                                                 "expect": EXPECT}))[0].text
    assert "mirror" in out.lower()


def test_tool_is_listed_in_the_check_group():
    import asyncio

    from solidworks_mcp import tool_catalog
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert "check_flat_dxf" in names
    assert tool_catalog.TOOL_GROUP["check_flat_dxf"] == "Check"
