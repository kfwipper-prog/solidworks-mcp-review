"""
The drawing quality benchmark (benchmark/): part registry, scoring, hidden rules, runner and
report, with fake build/draw callables. No SolidWorks.
"""

import ast
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

import benchmark as bm
from benchmark import rules, scoring
from benchmark.registry import PARTS_DIR, PartError, load_registry, validate
from benchmark.runner import PartRun, Runner, load_runs, save_runs
from benchmark.scoring import FAILED, MET, NOT_MEASURED, fix_loop_view, score_part

ROOT = Path(__file__).resolve().parents[2]
PARTS = load_registry()
BY_ID = {p.id: p for p in PARTS}


# ---------------------------------------------------------------- helpers
def perfect_items(part):
    """A drawing item list that shows every expected fact of the part."""
    unit = "mm" if part.units == "mm" else "in"
    dims, notes = [], []
    for d in part.expected["dimensions"]:
        prefix = f"{d['count']}X " if d.get("count", 1) > 1 else ""
        if d.get("kind") == "diameter":
            prefix += "<MOD-DIAM>"
        dims.append({"name": d["id"], "value": f"{d['value']:.4f}{unit}", "prefix": prefix, "suffix": "",
                     "below": "", "view": "Drawing View1"})
    for c in part.expected.get("callouts", []):
        notes.append({"name": c["id"], "text": c["shows"]})
    for n in part.expected.get("notes", []):
        notes.append({"name": "note", "text": n["text"]})
    views = [{"name": f"Drawing View{i + 1}", "type": v["type"]}
             for i, v in enumerate(part.expected.get("views", {}).get("required", []))]
    views += [{"name": f"Extra{i}", "type": "iso"} for i in range(part.expected.get("views", {}).get("min", 0))]
    return {"dimensions": dims, "notes": notes, "views": views}


def clean_check(score=100.0):
    return {"score": score, "issues": [], "reminders": [], "counts": {}, "final": True}


def issue(kind, msg="x"):
    rule, sev = rules.CHECK_KINDS[kind]
    return {"kind": kind, "rule": rule, "severity": sev, "message": msg, "items": [], "where_mm": None, "fix": ""}


def ok_run(part, issues=(), items="perfect"):
    return {"status": "ok", "check": {**clean_check(), "issues": list(issues)},
            "items": perfect_items(part) if items == "perfect" else items}


# ---------------------------------------------------------------- registry
def test_registry_includes_all_spec_built_parts():
    assert len(PARTS) == 21
    assert sum(p.tier == 1 for p in PARTS) == 10
    assert sum(p.tier == 2 for p in PARTS) == 11
    assert [p.id for p in PARTS] == sorted(p.id for p in PARTS)
    assert {p.units for p in PARTS} == {"mm", "inch"}       # tier 2 includes the all-inch part


def test_file_names_match_ids_and_tiers():
    for p in PARTS:
        assert p.path.stem == p.id
        assert p.path.parent.name == f"tier{p.tier}"
        assert p.id.startswith(f"t{p.tier}_")


@pytest.mark.parametrize("part", PARTS, ids=lambda p: p.id)
def test_part_is_self_consistent(part):
    size = part.spec["envelope"]["size"]
    for d in part.expected["dimensions"]:
        assert part.feature(d["feature"]) is not None
        if d["kind"] in ("linear", "diameter", "radius", "chamfer") and d.get("view") != "flat_pattern":
            assert d["value"] <= max(size) + 1e-9, f"{d['id']} is bigger than the envelope"
    for c in part.expected.get("callouts", []):
        import re
        assert re.search(c["regex"], c["shows"], re.I), f"callout {c['id']}: 'shows' does not match its regex"
    for n in part.expected.get("notes", []):
        import re
        assert re.search(n.get("regex") or re.escape(n["text"]), n["text"], re.I)


@pytest.mark.parametrize("part", PARTS, ids=lambda p: p.id)
def test_spec_validates_against_the_part_spec_schema(part):
    spec_mod = pytest.importorskip("solidworks_mcp.spec", reason="part spec schema not merged yet")
    r = spec_mod.validate_spec(part.spec)
    assert r["valid"], r["errors"]
    assert r["warnings"] == []


def _good():
    return copy.deepcopy(BY_ID["t1_01_plate_4_holes"].raw)


@pytest.mark.parametrize("breaker, msg", [
    (lambda d: d.pop("tier"), "missing 'tier'"),
    (lambda d: d["spec"].update(units="cm"), "units"),
    (lambda d: d["spec"].pop("material"), "material"),
    (lambda d: d["spec"]["envelope"].update(size=[1, 2]), "envelope"),
    (lambda d: d["spec"]["features"].append({"id": "K", "type": "keyway"}), "extra_features"),
    (lambda d: d["spec"]["features"].append({"id": "H1", "type": "hole"}), "duplicate"),
    (lambda d: d["expected"]["dimensions"].append({"id": "z", "value": 5, "feature": "nope"}), "not in spec"),
    (lambda d: d["expected"]["dimensions"].append({"id": "length", "value": 5, "feature": "body"}), "unique"),
    (lambda d: d["expected"]["dimensions"].append({"id": "q", "value": 5, "feature": "body", "kind": "arc"}), "kind"),
    (lambda d: d["expected"].update(notes=[{"text": "X", "rule": "Z9"}]), "catalog"),
    (lambda d: d["expected"].update(not_applicable=["Q1"]), "not_applicable"),
    (lambda d: d["expected"].update(callouts=[{"id": "c", "feature": "H1", "rule": "D20", "regex": "("}]), "regex"),
    (lambda d: d["expected"]["views"]["required"].append({"type": "sideways"}), "view type"),
])
def test_validate_rejects_broken_parts(breaker, msg):
    d = _good()
    breaker(d)
    with pytest.raises(PartError, match=msg):
        validate(d)


def test_load_registry_filters_and_rejects_duplicates(tmp_path):
    assert {p.tier for p in load_registry(tiers=[2])} == {2}
    assert [p.id for p in load_registry(ids=["t2_03_clevis"])] == ["t2_03_clevis"]
    with pytest.raises(PartError, match="unknown"):
        load_registry(ids=["nope"])
    for n in ("a", "b"):
        (tmp_path / f"{n}.json").write_text(json.dumps(_good()))
    with pytest.raises(PartError, match="used by both"):
        load_registry(tmp_path)
    (tmp_path / "b.json").write_text("{not json")
    with pytest.raises(PartError, match="not valid JSON"):
        load_registry(tmp_path)


def test_not_applicable_adds_the_other_unit_format_rule():
    assert "D11" in BY_ID["t1_01_plate_4_holes"].not_applicable
    inch = BY_ID["t2_06_inch_plate"]
    assert "D10" in inch.not_applicable and "D11" not in inch.not_applicable


# ---------------------------------------------------------------- rules
def test_check_kinds_mirror_drawcheck():
    from solidworks_mcp.automation import drawcheck
    assert rules.CHECK_KINDS == drawcheck._RULES
    assert rules.SEVERITY_WEIGHT == drawcheck._SEV_W


def test_catalog_has_56_rules_and_24_errors():
    assert len(rules.CATALOG) == 56
    errors = {r for r, (_, sev) in rules.CATALOG.items() if sev == "error"}
    # the standards report lists 24 errors (S4 is an error in the catalog, a reminder in check_drawing)
    assert errors == {"S2", "S4", "S5", "S6", "S8", "S9", "V1", "V2", "V4", "D1", "D2", "D3", "D5", "D9", "D11",
                      "D17", "D18", "D19", "D20", "G1", "G2", "G4", "G5", "G6"}


def test_hidden_set():
    assert rules.HIDDEN_RULES == {"D3", "D5", "D6", "V3", "G5"}
    assert rules.HIDDEN_KINDS == {"text_mismatch", "unlocated_hole"}
    assert rules.issue_track(issue("duplicate")) == "hidden"
    assert rules.issue_track(issue("unlocated_hole")) == "hidden"
    assert rules.issue_track(issue("missing_hole")) == "visible"      # D2, but not a final kind
    assert rules.weight("ERROR") == 5 and rules.weight("info") == 0.5 and rules.weight("odd") == 2


def test_benchmark_package_imports_no_com():
    """Static: no module in benchmark/ imports SolidWorks, COM or the server."""
    banned = ("win32com", "pythoncom", "pywintypes", "win32api", "solidworks_mcp", "solidworks_com")
    for py in (ROOT / "benchmark").glob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else []
            for n in names:
                assert not n.startswith(banned), f"{py.name} imports {n}"


def test_benchmark_imports_in_a_clean_interpreter():
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import benchmark; "
            "bad = [m for m in sys.modules if m.startswith(('win32', 'pythoncom', 'solidworks_mcp'))]; "
            "assert not bad, bad; print(len(benchmark.load_registry()))")
    out = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT)], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == str(len(PARTS))


# ---------------------------------------------------------------- fix loop view
def test_fix_loop_view_strips_the_hidden_track():
    check = {"score": 80.0, "counts": {}, "reminders": [],
             "issues": [issue("duplicate"), issue("text_mismatch"), issue("unlocated_hole"), issue("missing_hole"),
                        issue("lines_cross")]}
    v = fix_loop_view({"success": True, "message": "", "data": check})
    assert [i["kind"] for i in v["issues"]] == ["missing_hole", "lines_cross"]
    assert v["score"] == 100 - 5 - 2
    assert v["counts"] == {"missing_hole": 1, "lines_cross": 1}
    assert len(check["issues"]) == 5                    # the original is untouched


# ---------------------------------------------------------------- scoring
@pytest.mark.parametrize("part", PARTS, ids=lambda p: p.id)
def test_a_perfect_drawing_scores_100(part):
    s = score_part(part, ok_run(part))
    assert s.status == "ok"
    assert s.not_measured() == []
    assert s.failed() == [], [(r.id, r.detail) for r in s.failed()]
    assert s.visible.percent == s.hidden.percent == s.overall.percent == 100.0


def test_one_visible_error_costs_its_weight():
    p = BY_ID["t1_01_plate_4_holes"]
    base = score_part(p, ok_run(p))
    s = score_part(p, ok_run(p, [issue("view_overlap"), issue("view_overlap")]))   # same rule twice: one requirement
    assert s.visible.total == base.visible.total
    assert s.visible.met == base.visible.total - 5
    assert s.visible.percent == round(100 * (base.visible.total - 5) / base.visible.total, 1)
    assert s.hidden.percent == 100.0
    assert s.visible.penalty == 10 and s.hidden.penalty == 0
    assert [r.rule for r in s.failed()] == ["V2"]


def test_hidden_issue_only_moves_the_hidden_score():
    p = BY_ID["t1_07_cbore_csk_plate"]
    s = score_part(p, ok_run(p, [issue("unlocated_hole"), issue("duplicate")]))
    assert s.visible.percent == 100.0
    assert s.hidden.percent < 100.0
    assert {(r.rule, r.track) for r in s.failed()} == {("D2", "hidden"), ("D3", "hidden")}
    assert s.hidden.penalty == 10


def test_reminders_and_not_applicable_rules_are_not_scored():
    p = BY_ID["t1_01_plate_4_holes"]
    s = score_part(p, ok_run(p, [issue("empty_title_field"), issue("inch_format")]))   # D11 n/a for mm
    assert s.overall.percent == 100.0
    assert len(s.reminders) == 1
    assert all(r.rule != "D11" for r in s.requirements)


def test_unknown_rule_from_a_newer_checker_still_counts():
    p = BY_ID["t2_01_bearing_housing"]
    s = score_part(p, ok_run(p, [{"kind": "frame_symbol", "rule": "G9", "severity": "info", "message": "m"}]))
    p_na = [r for r in s.requirements if r.rule == "G9"]
    assert p_na == []                                    # G rules are n/a on the spec-built parts
    s = score_part(p, ok_run(p, [{"kind": "zone_marks", "rule": "S3", "severity": "info", "message": "m"}]))
    assert [(r.rule, r.weight, r.status) for r in s.failed()] == [("S3", 0.5, FAILED)]


def test_missing_items_leave_facts_not_measured():
    p = BY_ID["t1_01_plate_4_holes"]
    s = score_part(p, {"status": "ok", "check": clean_check(), "items": None})
    assert s.not_measured() and all(r.source == "fact" for r in s.not_measured())
    assert s.overall.percent == 100.0                    # only the rule checks were scored


@pytest.mark.parametrize("status", ["build_failed", "draw_failed"])
def test_failed_runs_score_zero(status):
    p = BY_ID["t1_05_bushing"]
    s = score_part(p, {"status": status, "error": "boom"})
    assert s.overall.percent == s.visible.percent == s.hidden.percent == 0.0
    assert s.error == "boom"


def test_ok_run_without_check_output_counts_as_draw_failed():
    p = BY_ID["t1_05_bushing"]
    assert score_part(p, {"status": "ok", "check": None}).status == "draw_failed"
    assert score_part(p, {"status": "ok", "check": {"success": False, "message": "x", "data": None}}).status == \
        "draw_failed"


def _fact(s, rid):
    return next(r for r in s.requirements if r.id == rid)


def test_chain_dimensioning_locates_but_fails_the_hidden_datum_rule():
    p = BY_ID["t1_01_plate_4_holes"]
    items = perfect_items(p)
    for d in items["dimensions"]:            # 110 from datum B replaced by the 100 mm hole spacing
        if d["name"] == "hole_x2":
            d["value"] = "100.0000mm"
    s = score_part(p, ok_run(p, items=items))
    assert _fact(s, "dim:hole_x2").status == MET
    assert _fact(s, "datum:hole_x2").status == FAILED and "chain" in _fact(s, "datum:hole_x2").detail
    assert _fact(s, "datum:hole_x2").track == "hidden"
    assert s.visible.percent == 100.0


def test_missing_dimension_and_wrong_count():
    p = BY_ID["t1_01_plate_4_holes"]
    items = perfect_items(p)
    items["dimensions"] = [d for d in items["dimensions"] if d["name"] != "width"]
    for d in items["dimensions"]:
        if d["name"] == "hole_dia":
            d["prefix"] = "2X <MOD-DIAM>"
    s = score_part(p, ok_run(p, items=items))
    assert _fact(s, "dim:width").status == FAILED
    c = _fact(s, "count:hole_dia")
    assert (c.rule, c.status, c.detail.endswith("shown as 2X")) == ("D18", FAILED, True)
    items["dimensions"] = [d for d in items["dimensions"] if d["name"] != "hole_dia"]
    assert _fact(score_part(p, ok_run(p, items=items)), "count:hole_dia").detail.endswith("dimension missing")


def test_one_drawing_dimension_answers_one_expected_value():
    p = BY_ID["t1_01_plate_4_holes"]          # thickness 10 and the hole's 10 from datum B
    items = perfect_items(p)
    items["dimensions"] = [d for d in items["dimensions"] if d["name"] != "thickness"]
    s = score_part(p, ok_run(p, items=items))
    assert [r.id for r in s.failed()] == ["dim:hole_x1", "datum:hole_x1"]


def test_thread_designation_is_not_read_as_a_count():
    assert scoring._counts_in([{"prefix": "M8x1.25"}]) == []
    assert scoring._counts_in([{"prefix": "4X <MOD-DIAM>"}, {"text": "2X M6x1.0"}]) == [4, 2]


def test_values_convert_between_units():
    assert scoring._to_part_units(".2570in", "inch") == pytest.approx(0.257)
    assert scoring._to_part_units("25.4000mm", "inch") == pytest.approx(1.0)
    assert scoring._to_part_units("1.0000in", "mm") == pytest.approx(25.4)
    inch = BY_ID["t2_06_inch_plate"]
    items = perfect_items(inch)
    for d in items["dimensions"]:              # the same drawing reported in mm still matches
        d["value"] = f"{float(d['value'][:-2]) * 25.4:.4f}mm"
    assert score_part(inch, ok_run(inch, items=items)).overall.percent == 100.0


def test_angles_reported_as_radians_still_match():
    p = BY_ID["t2_08_angled_face_aux"]
    items = perfect_items(p)
    for d in items["dimensions"]:
        if d["name"] == "cut_angle":
            d["value"] = "523.5988mm"           # list_drawing_items formats 30 deg as radians x 1000
    assert _fact(score_part(p, ok_run(p, items=items)), "dim:cut_angle").status == MET


def test_kind_filter_rejects_a_radius_where_a_diameter_is_expected():
    p = BY_ID["t1_04_flange_bolt_circle"]
    items = perfect_items(p)
    for d in items["dimensions"]:
        d["kind"] = "radius" if d["name"] == "bore" else None
    assert _fact(score_part(p, ok_run(p, items=items)), "dim:bore").status == FAILED


def test_callouts_notes_and_views():
    p = BY_ID["t1_07_cbore_csk_plate"]
    items = perfect_items(p)
    items["notes"] = [n for n in items["notes"] if n["name"] != "csk"]
    items["dimensions"].append({"name": "hc", "value": "5.5000mm",
                                "prefix": "2X <MOD-DIAM>5.5 THRU <HOLE-CSINK> <MOD-DIAM>10.4 X 90<MOD-DEG>"})
    items["notes"] = [n for n in items["notes"] if "SHARP" not in n["text"]]
    s = score_part(p, ok_run(p, items=items))
    assert _fact(s, "callout:csk").status == MET                     # found in a hole callout's tokens
    assert _fact(s, "note:BREAK ALL SHARP EDGES").status == FAILED
    assert _fact(s, "note:BREAK ALL SHARP EDGES").weight == 0.5

    aux = BY_ID["t2_08_angled_face_aux"]
    items = perfect_items(aux)
    items["views"] = [{"name": "Drawing View1"}, {"name": "Drawing View2"}, {"name": "Auxiliary View A"}]
    s = score_part(aux, ok_run(aux, items=items))
    assert _fact(s, "view:auxiliary").status == MET                  # SolidWorks' default name gives it away
    assert _fact(s, "view:front").status == NOT_MEASURED             # untyped views: orientation unknown
    items["views"] = items["views"][:2]
    s = score_part(aux, ok_run(aux, items=items))
    assert _fact(s, "view:auxiliary").status == FAILED and _fact(s, "views:min").status == FAILED
    assert _fact(s, "view:auxiliary").track == "hidden"              # V3


def test_summary_averages_parts_and_skips_skipped():
    a, b = BY_ID["t1_01_plate_4_holes"], BY_ID["t2_03_clevis"]
    scores = bm.score_all([a, b, BY_ID["t1_05_bushing"]],
                          [ok_run(a) | {"part_id": a.id}, {"part_id": b.id, "status": "draw_failed"}])
    s = scoring.summarize(scores)
    assert s["all"] == {"parts": 3, "scored": 2, "failed_runs": 1, "visible": 50.0, "hidden": 50.0, "overall": 50.0}
    assert s["tiers"][1]["scored"] == 1 and s["tiers"][2]["overall"] == 0.0
    assert scores[2].status == "skipped"


# ---------------------------------------------------------------- runner
class Fake:
    def __init__(self, fail_build=(), fail_draw=(), raise_in=(), no_check=()):
        self.calls = []
        self.fail_build, self.fail_draw, self.raise_in, self.no_check = fail_build, fail_draw, raise_in, no_check

    def build(self, part):
        self.calls.append(("build", part.id))
        if part.id in self.raise_in:
            raise RuntimeError("COM went away")
        return {"success": part.id not in self.fail_build, "message": "rebuild error"}

    def draw(self, part):
        self.calls.append(("draw", part.id))
        if part.id in self.fail_draw:
            return {"success": False, "message": "no drawing template"}
        if part.id in self.no_check:
            return {"items": {}}
        return {"check": {"success": True, "message": "", "data": clean_check()},
                "items": {"success": True, "message": "", "data": perfect_items(part)}, "fix_scores": [70, 95]}


def test_runner_records_each_outcome():
    parts = PARTS[:5]
    f = Fake(fail_build={parts[1].id}, fail_draw={parts[2].id}, raise_in={parts[3].id}, no_check={parts[4].id})
    seen = []
    t = iter(range(100))
    runs = Runner(f.build, f.draw, on_result=seen.append, clock=lambda: next(t)).run(parts)
    assert [r.status for r in runs] == ["ok", "build_failed", "draw_failed", "build_failed", "draw_failed"]
    assert runs[0].check["score"] == 100 and runs[0].items["dimensions"]
    assert runs[0].extra == {"fix_scores": [70, 95]}
    assert runs[1].error == "rebuild error"
    assert runs[2].error == "no drawing template"
    assert runs[3].error == "RuntimeError: COM went away" and "traceback" in runs[3].extra
    assert "no check_drawing output" in runs[4].error
    assert ("draw", parts[1].id) not in f.calls
    assert seen == runs and all(r.seconds == 1 for r in runs)


def test_runner_stops_and_skips_the_rest():
    left = iter([None, None, "SolidWorks memory 10.4 GB: restart"])
    f = Fake()
    runs = Runner(f.build, f.draw, should_stop=lambda: next(left)).run(PARTS[:5])
    assert [r.status for r in runs] == ["ok", "ok", "skipped", "skipped", "skipped"]
    assert runs[4].error == "stopped: SolidWorks memory 10.4 GB: restart"
    assert len(f.calls) == 4


def test_runner_treats_falsy_build_as_failure():
    runs = Runner(lambda p: None, lambda p: {}).run(PARTS[:1])
    assert runs[0].status == "build_failed" and runs[0].error == "returned nothing"


def test_runs_round_trip_and_cli_report(tmp_path, capsys):
    f = Fake(fail_draw={"t1_02_l_bracket_slots"})
    parts = load_registry(tiers=[1])
    runs = Runner(f.build, f.draw).run(parts)
    path = save_runs(tmp_path / "runs.json", runs, meta={"machine": "test"})
    doc = load_runs(path)
    assert set(doc["runs"]) == {p.id for p in parts} and doc["meta"] == {"machine": "test"}
    assert [s.to_dict() for s in bm.score_all(parts, runs)] == [s.to_dict() for s in bm.score_all(parts, doc["runs"])]

    from benchmark.__main__ import main
    out = tmp_path / "report.md"
    assert main(["report", str(path), "-o", str(out), "--tier", "1"]) == 0
    md = out.read_text()
    assert "# Drawing quality benchmark" in md and "- machine: test" in md
    assert "90.0% of requirements met" in md         # 9 of 10 tier-1 parts perfect, one draw failure
    assert "no drawing template" in md
    assert main(["validate"]) == 0 and f"{len(PARTS)} part(s) valid" in capsys.readouterr().out
    assert main(["list", "--tier", "2"]) == 0 and capsys.readouterr().out.count("\n") == sum(p.tier == 2 for p in PARTS)

    bad = tmp_path / "old.json"
    bad.write_text(json.dumps({"format": 99, "runs": []}))
    with pytest.raises(ValueError, match="format"):
        load_runs(bad)


def test_report_can_withhold_hidden_detail():
    p = BY_ID["t1_07_cbore_csk_plate"]
    scores = [score_part(p, ok_run(p, [issue("unlocated_hole", "circle at 30,40 not located"), issue("lines_cross")]))]
    full = bm.render(scores)
    assert "circle at 30,40 not located" in full and "D2 (hidden)" in full
    short = bm.render(scores, show_hidden_detail=False)
    assert "circle at 30,40" not in short and "1 hidden requirement(s) failed" in short
    assert "D13 [2]" in short


def test_report_lists_not_measured_and_skipped():
    a, b = PARTS[0], PARTS[1]
    md = bm.render(bm.score_all([a, b], [{"part_id": a.id, "status": "ok", "check": clean_check()}]))
    assert "## Not measured" in md and "no item list" in md
    assert "## Skipped" in md and b.id in md


def test_score_all_accepts_partrun_objects():
    p = PARTS[0]
    r = PartRun(part_id=p.id, tier=p.tier, status="ok", check=clean_check(), items=perfect_items(p))
    assert bm.score_all([p], [r])[0].overall.percent == 100.0


def test_parts_dir_is_inside_the_package():
    assert PARTS_DIR == ROOT / "benchmark" / "parts"


@pytest.mark.parametrize("part,callout,wrong", [
    ("t2_10_asymmetric_channel", "bend_direction", "UP 190 degrees"),
    ("t2_11_flanged_spacer_inch", "cb_size", "CBORE Ø.6251 DEPTH .250"),
    ("t2_11_flanged_spacer_inch", "cb_size", "CBORE Ø.625 DEPTH .2509"),
    ("t2_11_flanged_spacer_inch", "bore_thru", "Ø1.375 THRU"),
])
def test_new_part_callouts_reject_wrong_values(part, callout, wrong):
    import re
    entry = next(c for c in BY_ID[part].expected["callouts"] if c["id"] == callout)
    assert re.search(entry["regex"], entry["shows"], re.I)
    assert not re.search(entry["regex"], wrong, re.I)
