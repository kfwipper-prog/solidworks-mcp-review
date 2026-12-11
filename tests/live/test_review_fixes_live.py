"""Live checks for the fixes from the outside code review (scratch parts and copies only)."""
import math

import pytest

from conftest import approx
from test_basic_features import make_block
from test_batch8 import _asm_with_block, _pos
from test_safety_review import _active_title, _call, _ok, _open_titles, _server

pytestmark = pytest.mark.live


def _prop(doc, name):
    return doc.Extension.CustomPropertyManager("").Get(name) or ""


def test_add_hole(scratch):
    s = scratch
    make_block(s)                                                  # 100 x 50 x 20, top face z = 20
    v0 = s.volume()
    s.do("add_hole", 0, 20, 20, -20, 0, 8, through_all=True, unit="mm")
    v1 = v0 - math.pi * 16 * 20
    assert approx(s.volume(), v1, rel=1e-5)
    s.do("add_hole", 0, 20, 20, 20, 0, 6, through_all=True, cbore_diameter=12, cbore_depth=5, unit="mm")
    v2 = v1 - math.pi * 36 * 5 - math.pi * 9 * 15
    assert approx(s.volume(), v2, rel=1e-5)
    # a face that is not there: one clean error, no sketch left open, nothing cut
    r = s.do("add_hole", 500, 500, 500, 0, 0, 5, unit="mm", expect=False)
    assert not r["success"], r
    assert s.doc.SketchManager.ActiveSketch is None
    assert approx(s.volume(), v2, rel=1e-5)


def test_pattern_components_two_directions(scratch):
    s = scratch
    seed = _asm_with_block(s, 0)
    p0 = _pos(s, seed)
    r = s.data("pattern_components", seed, 3, 100, "x", count2=2, spacing2=60, direction2="y", unit="mm")
    assert len(r["new_components"]) == 5, r
    off = {tuple(round(a - b) for a, b in zip(_pos(s, n), p0)) for n in r["new_components"]}
    xs, ys = sorted({o[0] for o in off}), sorted({o[1] for o in off})
    assert len(off) == 5 and {o[2] for o in off} == {0}, off
    assert xs in ([0, 100, 200], [-200, -100, 0]) and ys in ([0, 60], [-60, 0]), off


def test_create_sketch_on_face(scratch):
    s = scratch
    make_block(s)
    # with a sketch already open, the face sketch is opened (it used to close the open one instead)
    s.do("create_sketch", "Front")
    s.do("draw_circle", 0, 0, 3, unit="mm")
    s.do("create_sketch_on_face", 0, 0, 20, unit="mm")
    assert s.doc.SketchManager.ActiveSketch is not None
    s.do("draw_circle", 0, 0, 5, unit="mm")
    s.do("cut_extrude", 4, False, False, unit="mm")
    assert approx(s.volume(), 100 * 50 * 20 - math.pi * 25 * 4, rel=1e-5)
    # a cylinder wall cannot hold a sketch: an error, not a false success
    s.new_part()
    s.do("create_sketch", "Front")
    s.do("draw_circle", 0, 0, 10, unit="mm")
    s.do("extrude_sketch", 40, unit="mm")
    r = s.do("create_sketch_on_face", 10, 0, 20, unit="mm", expect=False)
    assert not r["success"] and s.doc.SketchManager.ActiveSketch is None, r


@pytest.mark.parametrize("a0, a1, length", [(0, 90, 10 * math.pi), (90, 0, 10 * math.pi),
                                            (0, 270, 30 * math.pi)])
def test_arc_direction(scratch, a0, a1, length):
    s = scratch
    s.new_part()
    s.do("create_sketch", "Front")
    s.do("draw_arc_center", 0, 0, 20, a0, a1, unit="mm")
    segs = [g for g in s.doc.SketchManager.ActiveSketch.GetSketchSegments if g.GetType == 1]
    assert len(segs) == 1 and segs[0].GetLength * 1000 == pytest.approx(length, abs=1e-3)
    s.do("close_sketch") if hasattr(s.a, "close_sketch") else s.do("exit_sketch")


def test_fully_define_origin_mid(scratch):
    s = scratch
    s.new_part()
    s.do("create_sketch", "Front")
    s.do("draw_circle", -20, 0, 4, unit="mm")
    s.do("draw_circle", 20, 0, 4, unit="mm")
    r = s.do("fully_define_sketch", smart=True)
    print("fully_define:", r["message"], r.get("data"))
    sk = s.doc.SketchManager.ActiveSketch
    if sk is None:
        sk = [f for f in s.features("ProfileFeature")][-1].GetSpecificFeature2
    segs = list(sk.GetSketchSegments)
    lines = [g for g in segs if g.GetType == 0 and g.ConstructionGeometry]
    assert len(lines) == 1, "the construction line through the origin is missing"
    assert lines[0].GetLength * 1000 == pytest.approx(40, abs=1e-3)
    assert sk.GetConstrainedStatus == 3, sk.GetConstrainedStatus             # fully defined


@pytest.mark.parametrize("owned", [True, False])
def test_title_block_on_opened_copy(scratch, owned):
    """A part the server opened gets its own fields; one the user had open is left unchanged."""
    s = scratch
    make_block(s, 50, 30, 8)
    part = s.save_as("title_part.SLDPRT")
    title = _active_title(s)
    if owned:
        s.app.CloseDoc(title)                       # this test's own saved part
    srv = _server()
    _call(srv, "list_open_documents")
    if owned:
        assert _ok(_call(srv, "open_document", filepath=part))
    r = _call(srv, "create_detailed_drawing", check=False)
    assert _ok(r), r
    s.created.add(_active_title(s))
    r = _call(srv, "set_title_block", drawn_by="KW", description="PR12 CHECK")
    assert _ok(r), r
    drw = s.app.ActiveDoc
    assert title in _open_titles(s)
    import win32com.client, pythoncom
    model = s.app.GetOpenDocumentByName(part)
    on_part, on_drw = _prop(model, "Description"), _prop(drw, "Description")
    assert _prop(drw, "DrawnBy") == "KW"
    if owned:
        assert on_part == "PR12 CHECK" and "stored in the part" in str(r), (on_part, on_drw, r)
    else:
        assert on_part != "PR12 CHECK" and on_drw == "PR12 CHECK", (on_part, on_drw, r)
        assert "left unchanged" in str(r), r
