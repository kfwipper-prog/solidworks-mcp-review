"""
Grader cases for benchmark/identity.py on the SYNTHETIC plate fixture (tests/offline/fixtures/plate).

Each case changes one fact on a clean control, which still scores every requirement MET:
  a. display text overridden (raw 8 mm, text Ø6)         -> failed, flagged as a raw/display mismatch
  b. a second controlling Ø8 callout on the Ø6 hole      -> failed, a conflict naming both annotations
  c. a hole-table row with no visible tag                -> failed for diameter and for location
  d. one view SHORT plus one unread view, expected LONG  -> failed, the unread view listed as missing
Controls: a correctly marked REF dimension and a combined-tag hole table still pass, in mm and inch
and with the observations reordered.
"""

import pytest

import plate_obs as P
from benchmark import identity
from benchmark.scoring import FAILED, MET, NOT_MEASURED
from test_plate_benchmark import BASE, changed, ident, req, score

UNITS = ["mm", "inch"]


def _reorder(o):
    o["annotations"].reverse()
    o["views"].reverse()
    o["model"]["features"].reverse()
    for t in o["tables"]:
        t["rows"].reverse()


# ---------------------------------------------------------------- a. raw value vs display text
@pytest.mark.parametrize("units", UNITS)
def test_a_overridden_display_text_is_flagged(units):
    """Hole A is modelled 8 mm, but the callout text still says Ø6."""
    o = P.variant(P.clean("dims", units), lambda o: P.ann(o, "D-A-DIA").update(value_raw=0.008))
    base = ident(score(P.clean("dims", units)))
    ps = score(o)
    assert changed(base, ps) == {"A_dia": FAILED}
    ev = req(ps, "A_dia").evidence
    assert ev["mismatch"] == "raw_display" and ev["annotation"] == "D-A-DIA"
    assert ev["raw"] == pytest.approx(8.0 if units == "mm" else 8 / 25.4, abs=1e-4)
    assert "does not match" in req(ps, "A_dia").detail


def test_a_overridden_location_text_is_flagged():
    """A locating dimension whose text says 19.05 but whose value is 20 does not locate hole A."""
    ps = score(P.variant(P.clean(), lambda o: P.ann(o, "D-A-X").update(value_raw=0.020)))
    assert changed(BASE["dims"], ps) == {"A_x": FAILED}
    assert req(ps, "A_x").evidence["mismatch"] == "raw_display"


def test_a_raw_value_missing_keeps_the_old_reading():
    """No raw value to compare with: the display text alone decides, as before."""
    def drop(o):
        a = P.ann(o, "D-A-DIA")
        a.pop("value_raw")
        a.pop("raw_units")
    assert ident(score(P.variant(P.clean(), drop))) == BASE["dims"]


@pytest.mark.parametrize("display,raw,units,expect", [
    ("Ø6", 0.006, "mm", None),
    ("Ø6", 0.008, "mm", (6.0, 8.0)),
    ("9.53", 0.009525, "mm", None),           # rounded for display, not overridden
    (".375", 0.009525, "inch", None),
    ("1.000", 0.0254, "inch", None),
    ("1.000", 0.0262, "inch", (1.0, 0.0262 / 0.0254)),
    ("4X Ø5", 0.005, "mm", None),
    ("THRU", 0.005, "mm", None),              # no number in the text
])
def test_raw_mismatch_reader(display, raw, units, expect):
    got = identity.raw_mismatch({"display": display, "value_raw": raw, "raw_units": "m"}, units)
    if expect is None:
        assert got is None
    else:
        assert got == pytest.approx(expect)


# ---------------------------------------------------------------- b. conflicting controlling callouts
def _second_callout(display, **extra):
    def add(o):
        o["annotations"].append({"id": "D-A-DIA2", "kind": "diameter", "view": "V-FRONT", "attached": ["hole_A"],
                                 "attach_state": "ok", "display": display, **extra})
    return add


@pytest.mark.parametrize("units", UNITS)
def test_b_second_controlling_callout_is_a_conflict(units):
    shown = "Ø" + P.fmt(8.0, units)
    o = P.variant(P.clean("dims", units), _second_callout(shown, value_raw=0.008, raw_units="m"))
    base = ident(score(P.clean("dims", units)))
    ps = score(o)
    assert changed(base, ps) == {"A_dia": FAILED}
    ev = req(ps, "A_dia").evidence
    assert ev["conflict"] is True
    assert sorted(ev["annotations"]) == ["D-A-DIA", "D-A-DIA2"]
    assert "D-A-DIA" in req(ps, "A_dia").detail and "D-A-DIA2" in req(ps, "A_dia").detail


@pytest.mark.parametrize("units", UNITS)
@pytest.mark.parametrize("how", ["flag", "parens", "word"])
def test_b_control_correct_ref_dimension_still_passes(units, how):
    """A reference duplicate of the Ø6, marked as REF, is not a second controlling callout."""
    d = "Ø" + P.fmt(6.0, units)
    display, extra = {"flag": (d, {"reference": True}), "parens": (f"({d})", {}), "word": (f"{d} REF", {})}[how]
    o = P.variant(P.clean("dims", units), _second_callout(display, value_raw=0.006, raw_units="m", **extra))
    assert ident(score(o)) == ident(score(P.clean("dims", units)))
    _reorder(o)
    assert ident(score(o)) == ident(score(P.clean("dims", units)))


def test_b_duplicate_controlling_callout_with_the_same_value_is_not_a_conflict():
    o = P.variant(P.clean(), _second_callout("Ø6", value_raw=0.006, raw_units="m"))
    assert ident(score(o)) == BASE["dims"]


# ---------------------------------------------------------------- c. hole-table row with no visible tag
@pytest.mark.parametrize("units", UNITS)
@pytest.mark.parametrize("how", ["blank", "hidden"])
def test_c_untagged_row_fails_diameter_and_location(units, how):
    def untag(o):
        r = next(r for r in o["tables"][0]["rows"] if r["feature"] == "hole_A")
        if how == "blank":
            r["tag"] = ""
        else:
            r["tag_visible"] = False
    base = ident(score(P.clean("table", units)))
    ps = score(P.variant(P.clean("table", units), untag))
    assert changed(base, ps) == {"A_dia": FAILED, "A_x": FAILED, "A_y": FAILED}
    for rid in ("A_dia", "A_x", "A_y"):
        assert "no tag" in req(ps, rid).detail and "hole_A" in req(ps, rid).detail


def _combined_tags(o):
    """The pattern holes share one SIZE cell (combined tags); each keeps its own tagged location row."""
    t = o["tables"][0]
    rows = []
    for r in t["rows"]:
        if r["feature"] in ("P1", "P2", "P3", "P4"):
            rows.append(dict(r, size_text=""))
        else:
            rows.append(r)
    rows.append({"tag": "A3-A6", "features": ["P1", "P2", "P3", "P4"], "x_text": "", "y_text": "",
                 "size_text": next(r["size_text"] for r in t["rows"] if r["feature"] == "P1")})
    t["rows"] = rows


@pytest.mark.parametrize("units", UNITS)
def test_c_control_combined_tag_table_still_passes(units):
    o = P.variant(P.clean("table", units), _combined_tags)
    ps = score(o)
    assert all(v == MET for v in ident(ps).values()), [(r.id, r.detail) for r in ps.requirements if r.status != MET]
    assert req(ps, "P_dia").evidence["tag"] == "A3-A6"
    _reorder(o)
    assert ident(score(o)) == ident(ps)


def test_c_untagged_combined_row_does_not_size_the_pattern():
    def untag(o):
        _combined_tags(o)
        o["tables"][0]["rows"][-1]["tag"] = ""
    ps = score(P.variant(P.clean("table"), untag))
    assert changed(BASE["table"], ps) == {"P_dia": FAILED}


# ---------------------------------------------------------------- d. one view SHORT plus one unread view
@pytest.mark.parametrize("units", UNITS)
def test_d_short_view_and_unread_view_fail(units):
    def short(o):
        top = next(v for v in o["views"] if v["id"] == "V-TOP")
        front = next(v for v in o["views"] if v["id"] == "V-FRONT")
        top["configuration"] = "SHORT"
        front["configuration"] = None
    base = ident(score(P.clean("dims", units)))
    ps = score(P.variant(P.clean("dims", units), short))
    assert changed(base, ps) == {"cfg": FAILED}
    r = req(ps, "cfg")
    assert r.evidence["referenced"] == "SHORT" and r.evidence["view"] == "V-TOP"
    assert r.evidence["missing_evidence"] == ["V-FRONT"]
    assert "V-FRONT" in r.detail


def test_d_unread_view_alone_is_still_not_measured():
    ps = score(P.variant(P.clean(), lambda o: o["views"][1].update(configuration="")))
    assert changed(BASE["dims"], ps) == {"cfg": NOT_MEASURED}
    assert req(ps, "cfg").evidence["missing_evidence"] == ["V-FRONT"]


# ---------------------------------------------------------------- clean controls survive units and order
@pytest.mark.parametrize("scheme", ["dims", "table"])
@pytest.mark.parametrize("units", UNITS)
def test_clean_controls_survive_unit_conversion_and_reordering(scheme, units):
    o = P.clean(scheme, units)
    _reorder(o)
    ps = score(o)
    assert all(v == MET for v in ident(ps).values())
    assert ident(ps) == BASE[scheme]
