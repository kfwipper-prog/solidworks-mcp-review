"""Exports (PDF, STEP, DXF, images, ...) never silently replace a file that already exists, the
same way the document guard treats SolidWorks files. Uses the recording fake in fakesw.py."""
import inspect

import pytest

from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import asmdrawing, modeltools
from solidworks_mcp.automation import documents as documents_mod
from solidworks_mcp.docguard import DocGuard, existing_targets, write_target_problem

from fakesw import FakeApp, FakeView, Var


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(documents_mod.win32com.client, "VARIANT", Var, raising=False)
    monkeypatch.setattr(documents_mod, "find_template", lambda kind: "")
    app = FakeApp()
    a = SolidWorksAutomation()
    a._sw_app = app
    a._connected = True
    a._doc_guard = DocGuard()
    return a, app


def _drawing(app, tmp_path):
    part = app.add("Bracket", str(tmp_path / "src" / "Bracket.SLDPRT"))
    drw = app.add("Bracket - Sheet1", str(tmp_path / "src" / "Bracket.SLDDRW"), dtype=3)
    drw.views = [FakeView(part)]
    return part, drw


# ---- the rule --------------------------------------------------------------------------------------

@pytest.mark.parametrize("ext", [".pdf", ".PDF", ".step", ".stp", ".dxf", ".dwg", ".igs", ".x_t", ".stl",
                                 ".3mf", ".png", ".SLDPRT"])
def test_existing_file_of_any_kind_is_not_replaced(tmp_path, ext):
    f = tmp_path / f"out{ext}"
    assert write_target_problem(str(f)) is None
    f.write_text("someone's file")
    assert "already exists" in write_target_problem(str(f))
    assert write_target_problem(str(f), overwrite=True) is None


def test_existing_targets(tmp_path):
    (tmp_path / "a.pdf").write_text("x")
    assert existing_targets([str(tmp_path / "a.pdf"), str(tmp_path / "b.dxf"), ""]) == [str(tmp_path / "a.pdf")]


# ---- export_file -----------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["Bracket.pdf", "Bracket.STEP", "Bracket.dxf"])
def test_export_file_keeps_an_existing_export(fake, tmp_path, name):
    a, app = fake
    app.add("Bracket", r"C:\work\Bracket.SLDPRT")
    tgt = tmp_path / name
    tgt.write_text("sent to the shop")
    r = a.export_file(str(tgt))
    assert not r["success"] and "already exists" in r["message"]
    assert tgt.read_text() == "sent to the shop"
    assert app.ops("save_as_copy") == []          # nothing was even attempted


def test_export_file_replaces_only_with_overwrite(fake, tmp_path):
    a, app = fake
    app.add("Bracket", r"C:\work\Bracket.SLDPRT")
    tgt = tmp_path / "Bracket.STEP"
    tgt.write_text("old")
    r = a.export_file(str(tgt), overwrite=True)
    assert r["success"] and tgt.read_text().startswith("written by fake")


def test_export_file_new_file_still_works(fake, tmp_path):
    a, app = fake
    app.add("Bracket", r"C:\work\Bracket.SLDPRT")
    tgt = tmp_path / "new" / "Bracket.pdf"
    r = a.export_file(str(tgt))
    assert r["success"] and tgt.exists()


# ---- export_pack -----------------------------------------------------------------------------------

def test_export_pack_writes_nothing_when_one_file_exists(fake, tmp_path):
    a, app = fake
    _drawing(app, tmp_path)
    out = tmp_path / "pack"
    out.mkdir()
    (out / "Bracket.DXF").write_text("marked up")
    r = a.export_pack(str(out))
    assert not r["success"] and r["data"]["existing"] == [str(out / "Bracket.DXF")]
    assert (out / "Bracket.DXF").read_text() == "marked up"
    assert app.ops("save_as_copy") == []
    assert sorted(p.name for p in out.iterdir()) == ["Bracket.DXF"]     # no half pack


def test_export_pack_into_a_clean_folder(fake, tmp_path):
    a, app = fake
    _drawing(app, tmp_path)
    r = a.export_pack(str(tmp_path / "pack"))
    assert r["success"], r["message"]
    assert sorted(p.name for p in (tmp_path / "pack").iterdir()) == ["Bracket.DXF", "Bracket.PDF", "Bracket.STEP"]


def test_export_pack_overwrite(fake, tmp_path):
    a, app = fake
    _drawing(app, tmp_path)
    out = tmp_path / "pack"
    out.mkdir()
    (out / "Bracket.PDF").write_text("old")
    r = a.export_pack(str(out), overwrite=True)
    assert r["success"] and (out / "Bracket.PDF").read_text().startswith("written by fake")


# ---- capture_view ----------------------------------------------------------------------------------

def test_capture_view_keeps_an_existing_image(fake, tmp_path):
    a, app = fake
    _drawing(app, tmp_path)
    png = tmp_path / "shot.png"
    png.write_text("keep")
    r = a.capture_view(output_path=str(png))
    assert not r["success"] and "already exist" in r["message"]
    assert png.read_text() == "keep" and app.ops("save_as_copy") == []
    r = a.capture_view(output_path=str(png), overwrite=True)
    assert r["success"], r["message"]
    assert png.read_text().startswith("written by fake")


def test_capture_view_new_image(fake, tmp_path):
    a, app = fake
    _drawing(app, tmp_path)
    r = a.capture_view(output_path=str(tmp_path / "new.png"))
    assert r["success"] and (tmp_path / "new.png").exists()


def test_capture_probe_never_reuses_an_existing_file():
    src = inspect.getsource(SolidWorksAutomation.capture_view)
    assert "probe = unique_path(" in src


def test_snapshot_pictures_live_in_the_servers_own_folder():
    # snapshot_model / compare_to_snapshot write into the server's snapshot folder and may refresh
    # their own picture; that is the only caller that passes overwrite=True
    assert "overwrite=True" in inspect.getsource(modeltools.ModelToolsOperations._snap_image)


# ---- assembly drawing PDF --------------------------------------------------------------------------

def test_assembly_drawing_pdf_never_replaces_an_existing_pdf():
    src = inspect.getsource(asmdrawing)
    assert "pdf_path = unique_path(pdf_path)" in src
    assert "copy=True, overwrite=pdf_over" in src
