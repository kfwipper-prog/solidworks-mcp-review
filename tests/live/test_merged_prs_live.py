"""One live run for the checks left by the merged review PRs (11 to 33): renamed and merged tools,
export overwrite, sketch tools moved to sketches.py, and the COM and vector helper smoke run.

Everything goes through the MCP server's call_tool, as a client would call it, on scratch parts
saved under the test output folder. Each check is recorded on its own, so one failure doesn't hide
the rest; the results go to test_output/merged_prs_live.json and the test fails at the end if any
check failed. docs/LIVE_CHECKS.md lists which PR each check belongs to, and what is still manual.

    python scripts/run_live_tests.py test_merged_prs_live
"""

import asyncio
import json
import math
import os
import re

import pytest

from conftest import approx
from test_safety_review import _server

pytestmark = pytest.mark.live

W, H, D = 100.0, 50.0, 20.0            # block from the Front plane: x -50..50, y -25..25, z 0..20
HOLE_D = 8.0


def parse_reply(text):
    """A server reply as {"success", "message", "data", "text"}. The server writes
    "[SUCCESS] message" or "[ERROR] message", then "Details: {json}" when there is data; an
    old-name note may come first."""
    m = re.search(r"^\[(SUCCESS|ERROR)\] ?(.*)$", text, re.M)
    out = {"success": bool(m) and m.group(1) == "SUCCESS", "message": m.group(2) if m else text[:300],
           "data": {}, "text": text}
    i = text.find("Details: ")
    if i >= 0:
        try:
            out["data"] = json.JSONDecoder().raw_decode(text[i + len("Details: "):])[0]
        except ValueError:
            pass
    return out


def _ok(r):
    return bool(r.get("success"))


class Checks:
    def __init__(self, scratch, srv):
        self.s, self.srv, self.rows = scratch, srv, []

    def call(self, name, **args):
        out = asyncio.run(self.srv.call_tool(name, args))
        self.s._note_new_docs()
        return parse_reply("\n".join(t.text for t in out))

    def check(self, name, prs, fn):
        try:
            ok, detail = fn()
        except Exception as e:                      # one broken check must not stop the others
            ok, detail = False, f"{type(e).__name__}: {e}"
        self.rows.append({"check": name, "prs": prs, "ok": bool(ok), "detail": str(detail)[:400]})
        return ok


def _data(r):
    return r.get("data") or {}


def _text(r):
    return r.get("text") or json.dumps(r, default=str)


def _feature_names(c):
    feats = _data(c.call("list_features")).get("features") or []
    return [f.get("name") for f in feats if isinstance(f, dict)]


def test_merged_prs_live(scratch, out_dir):
    s = scratch
    srv = _server()
    c = Checks(s, srv)

    # -- a block with a through hole, made through the server ---------------------------------
    assert _ok(c.call("create_new_part"))
    assert _ok(c.call("create_sketch", plane="Front"))
    assert _ok(c.call("draw_rectangle", x1=-W / 2, y1=-H / 2, x2=W / 2, y2=H / 2, unit="mm"))
    assert _ok(c.call("extrude_sketch", depth=D, unit="mm"))
    v0 = W * H * D
    assert approx(s.volume(), v0)
    hole_v = math.pi * (HOLE_D / 2) ** 2 * D

    c.check("add_custom_hole cuts a through hole (renamed from add_hole)", "21, 30",
            lambda: (_ok(c.call("add_custom_hole", face_x=0, face_y=20, face_z=D, center_x=-20, center_y=0,
                                diameter=HOLE_D, through_all=True, unit="mm"))
                     and approx(s.volume(), v0 - hole_v, rel=1e-5), s.volume()))

    # -- package 11 merges: new name and old name ---------------------------------------------
    def list_modes():
        a, b = c.call("list_features"), c.call("list_features", detail="full")
        return _ok(a) and _ok(b) and len(_feature_names(c)) > 0, (a.get("message"), b.get("message"))
    c.check("list_features in summary and full", "22", list_modes)
    c.check("describe_features (old name) still answers and names list_features", "22",
            lambda: (lambda r: (_ok(r) and "list_features" in _text(r), r.get("message")))(
                c.call("describe_features")))

    def holes():
        r = c.call("analyze_part", each_hole=True)
        hs = _data(r).get("holes") or []
        return _ok(r) and len(hs) == 1, _data(r).get("hole_sizes")
    c.check("analyze_part(each_hole=true) finds the one hole", "24", holes)
    c.check("recognize_holes (old name) still answers", "24",
            lambda: (lambda r: (_ok(r), r.get("message")))(c.call("recognize_holes")))

    c.check("dfm_check(process=fdm) includes the printability block", "23",
            lambda: (lambda r: (_ok(r) and "printability" in _text(r), r.get("message")))(
                c.call("dfm_check", process="fdm", build_direction="+z")))
    c.check("check_printability (old name) still answers", "23",
            lambda: (lambda r: (_ok(r), r.get("message")))(c.call("check_printability")))

    # -- select_geometry and fillet (vector and COM helpers) -----------------------------------
    v1 = s.volume()
    r_f = 2.0

    def fillet():
        a = c.call("select_geometry", kind="edge", x=0, y=-H / 2, z=D, unit="mm")
        b = c.call("fillet_edges", radius=r_f, unit="mm")
        want = v1 - (1 - math.pi / 4) * r_f ** 2 * W
        return _ok(a) and _ok(b) and approx(s.volume(), want, rel=1e-4), (s.volume(), want)
    c.check("select_geometry(kind=edge) then fillet_edges", "27, 30, 31", fillet)
    c.check("select_edge (old name) still selects", "27",
            lambda: (lambda r: (_ok(r), r.get("message")))(
                c.call("select_edge", x=0, y=H / 2, z=D, unit="mm")))

    # -- renamed pattern tool -------------------------------------------------------------------
    v2 = s.volume()

    def pattern():
        names = _feature_names(c)
        hole = next((n for n in reversed(names) if n and ("hole" in n.lower() or "cut" in n.lower())), None)
        if hole is None:
            return False, f"no hole feature in {names}"
        r = c.call("linear_pattern_features", features=hole, count=2, spacing=30,
                   edge_x=0, edge_y=H / 2, edge_z=0, unit="mm")
        return _ok(r) and approx(s.volume(), v2 - hole_v, rel=1e-4), (hole, r.get("message"), s.volume())
    c.check("linear_pattern_features copies the hole", "28", pattern)

    # -- sketch tools moved to sketches.py ------------------------------------------------------
    def sketch_tools():
        a = c.call("get_sketch_status")
        b = c.call("create_sketch", plane="Front")
        st = c.call("get_sketch_status")
        d = c.call("close_sketch")
        e = c.call("close_sketch")                   # none open: a clear answer, not a crash
        return (_ok(a) and _ok(b) and _ok(st) and _ok(d) and "Traceback" not in _text(e),
                (st.get("message"), e.get("message")))
    c.check("get_sketch_status and close_sketch (open and none open)", "33", sketch_tools)

    # -- exports never silently replace a file --------------------------------------------------
    part = s.path("merged_prs_block.SLDPRT")
    assert _ok(c.call("save_document", filepath=part))
    step = s.path("merged_prs_block.step")

    def exports():
        a = c.call("export_file", filepath=step)
        t0 = os.path.getmtime(step) if os.path.exists(step) else None
        b = c.call("export_file", filepath=step)
        untouched = t0 is not None and os.path.getmtime(step) == t0
        d = c.call("export_file", filepath=step, overwrite=True)
        return _ok(a) and not _ok(b) and untouched and _ok(d), (a.get("message"), b.get("message"))
    c.check("export_file refuses an existing file, replaces it with overwrite=true", "14", exports)

    # -- drawings: detailed drawing and PDF (COM helper smoke run), plain create_drawing --------
    def detailed():
        r = c.call("create_detailed_drawing", model_path=part, check=False)
        pdf = s.path("merged_prs_block.pdf")
        e = c.call("export_file", filepath=pdf)
        return _ok(r) and _ok(e) and os.path.exists(pdf), (r.get("message", "")[:200], e.get("message"))
    c.check("create_detailed_drawing and a PDF export", "30, 31", detailed)

    def plain():
        r = c.call("create_drawing", model_path=part)
        return _ok(r) and "create_detailed_drawing" in _text(r), r.get("message", "")[:300]
    c.check("create_drawing makes plain views and points to the detailed drawing", "26", plain)

    # -- execute_python only where the user turned it on ---------------------------------------
    if os.environ.get("SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON") == "1":
        def sandbox():
            r = c.call("execute_python", code="result = sw.GetDocumentCount")
            val = str(_data(r).get("result") or "")
            return _ok(r) and val.isdigit() and int(val) > 0, r.get("message", "")[:200]
        c.check("execute_python reaches COM through the moved sandbox", "32", sandbox)

    f = out_dir.parent / "merged_prs_live.json"
    f.write_text(json.dumps(c.rows, indent=1))
    bad = [r for r in c.rows if not r["ok"]]
    assert not bad, json.dumps(bad, indent=1)
