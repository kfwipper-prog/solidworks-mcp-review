"""Install folders are configurable (environment variable or config.json) and default to the
paths that used to be hard-coded."""
import ast
import os
from pathlib import Path

import pytest

from solidworks_mcp import config as cfgmod
from solidworks_mcp import paths
from solidworks_mcp.config import SolidWorksConfig

PKG = Path(paths.__file__).resolve().parent

OLD = {   # the values that were hard-coded before
    "install_dir": r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS",
    "programdata_dir": r"C:\ProgramData\SolidWorks",
    "lang_dir": r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\lang\english",
    "weldment_profiles_dir": r"C:\ProgramData\SOLIDWORKS\SOLIDWORKS 2026\weldment profiles",
    "swconst_tlb": r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\swconst.tlb",
}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for v in list(paths.ENV.values()) + ["SOLIDWORKS_MCP_TEMPLATE_DIR"]:
        monkeypatch.delenv(v, raising=False)
    for k in list(OLD) + ["exe_path"]:
        monkeypatch.setattr(cfgmod.config, k, "auto", raising=False)


def test_defaults_are_the_old_values():
    for name, val in OLD.items():
        assert getattr(paths, name)() == val
    assert paths.exe_path() is None
    assert all(d["from"] == "default" for d in paths.describe().values())


@pytest.mark.parametrize("name", list(OLD))
def test_env_var_sets_each_folder(monkeypatch, tmp_path, name):
    monkeypatch.setenv(paths.ENV[name], str(tmp_path))
    assert getattr(paths, name)() == str(tmp_path)
    assert paths.describe()[name] == {"path": str(tmp_path), "from": "env"}


@pytest.mark.parametrize("name", list(OLD))
def test_config_sets_each_folder(monkeypatch, tmp_path, name):
    monkeypatch.setattr(cfgmod.config, name, str(tmp_path))
    assert getattr(paths, name)() == str(tmp_path)
    assert paths.describe()[name]["from"] == "config"


def test_env_wins_over_config(monkeypatch, tmp_path):
    monkeypatch.setattr(cfgmod.config, "install_dir", str(tmp_path / "cfg"))
    monkeypatch.setenv("SOLIDWORKS_MCP_INSTALL_DIR", str(tmp_path / "env"))
    assert paths.install_dir() == str(tmp_path / "env")


@pytest.mark.parametrize("blank", ["", "auto", "AUTO", "  "])
def test_auto_or_blank_means_default(monkeypatch, blank):
    monkeypatch.setattr(cfgmod.config, "install_dir", blank)
    monkeypatch.setenv("SOLIDWORKS_MCP_INSTALL_DIR", "")
    assert paths.install_dir() == OLD["install_dir"]


def test_lang_folder_and_type_library_follow_the_install_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("SOLIDWORKS_MCP_INSTALL_DIR", str(tmp_path))
    assert paths.lang_dir() == os.path.join(str(tmp_path), "lang", "english")
    assert paths.swconst_tlb() == os.path.join(str(tmp_path), "swconst.tlb")
    monkeypatch.setenv("SOLIDWORKS_MCP_LANG_DIR", str(tmp_path / "deutsch"))
    assert paths.lang_dir() == str(tmp_path / "deutsch")


def test_exe_from_env_or_config(monkeypatch, tmp_path):
    monkeypatch.setattr(cfgmod.config, "exe_path", str(tmp_path / "cfg.exe"))
    assert paths.exe_path() == str(tmp_path / "cfg.exe")
    monkeypatch.setenv("SOLIDWORKS_MCP_EXE", str(tmp_path / "env.exe"))
    assert paths.exe_path() == str(tmp_path / "env.exe")


def test_template_dirs_order(monkeypatch, tmp_path):
    inst, pdata, custom = tmp_path / "inst", tmp_path / "pdata", tmp_path / "mine"
    for d in (inst / "lang", inst / "MyTemplates", pdata / "SOLIDWORKS 2025" / "templates",
              pdata / "SOLIDWORKS 2026" / "templates", custom):
        d.mkdir(parents=True)
    monkeypatch.setenv("SOLIDWORKS_MCP_INSTALL_DIR", str(inst))
    monkeypatch.setenv("SOLIDWORKS_MCP_PROGRAMDATA_DIR", str(pdata))
    monkeypatch.setenv("SOLIDWORKS_MCP_TEMPLATE_DIR", str(custom))
    assert paths.template_dirs() == [str(custom), str(inst / "MyTemplates"),
                                     str(pdata / "SOLIDWORKS 2026" / "templates"),
                                     str(pdata / "SOLIDWORKS 2025" / "templates")]


def test_template_dirs_with_brackets_in_the_folder_name(monkeypatch, tmp_path):
    inst = tmp_path / "SW [2026]"
    (inst / "Templates").mkdir(parents=True)
    monkeypatch.setenv("SOLIDWORKS_MCP_INSTALL_DIR", str(inst))
    assert str(inst / "Templates") in paths.template_dirs()


# ---- the users of these folders ---------------------------------------------------------------------

def test_no_install_path_is_hard_coded_outside_paths_py():
    """Only paths.py (defaults) and sw_finder.py (its list of places to search) name install folders."""
    allowed = {"paths.py", "sw_finder.py"}
    bad = []
    for f in PKG.rglob("*.py"):
        if f.name in allowed:
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                v = node.value.lower()
                if ("program files" in v or "programdata" in v) and ("\\" in v or "/" in v):
                    bad.append(f"{f.relative_to(PKG)}: {node.value[:60]}")
    assert bad == []


def test_drawing_template_search_uses_the_configured_folder(monkeypatch, tmp_path):
    from solidworks_mcp.automation import SolidWorksAutomation
    inst = tmp_path / "inst"
    (inst / "Templates").mkdir(parents=True)
    (inst / "Templates" / "part A size.drwdot").write_text("x")
    monkeypatch.setenv("SOLIDWORKS_MCP_INSTALL_DIR", str(inst))
    a = SolidWorksAutomation()
    assert a._drawing_template(False) == str(inst / "Templates" / "part A size.drwdot")


def test_finder_uses_the_configured_exe_and_install_folder(monkeypatch, tmp_path):
    from solidworks_mcp.utils import sw_finder
    exe = tmp_path / "SLDWORKS.exe"
    exe.write_text("x")
    monkeypatch.setattr(sw_finder, "HAS_WINREG", False)
    monkeypatch.setenv("SOLIDWORKS_MCP_INSTALL_DIR", str(tmp_path))
    assert sw_finder.find_solidworks() == str(exe)
    other = tmp_path / "other.exe"
    other.write_text("x")
    monkeypatch.setenv("SOLIDWORKS_MCP_EXE", str(other))
    assert sw_finder.find_solidworks() == str(other)


def test_finder_templates_in_the_configured_programdata(monkeypatch, tmp_path):
    from solidworks_mcp.utils import sw_finder
    t = tmp_path / "SOLIDWORKS" / "templates"
    t.mkdir(parents=True)
    (t / "Part.prtdot").write_text("x")
    monkeypatch.setattr(sw_finder, "HAS_WINREG", False)
    monkeypatch.setenv("SOLIDWORKS_MCP_PROGRAMDATA_DIR", str(tmp_path))
    monkeypatch.setenv("SOLIDWORKS_MCP_INSTALL_DIR", str(tmp_path / "none"))
    assert sw_finder.find_template("part") == str(t / "Part.prtdot")


def test_hole_wizard_reads_the_configured_type_library(monkeypatch, tmp_path):
    from solidworks_mcp.automation import holes
    seen = []

    def load(path):
        seen.append(path)
        raise OSError("no type library here")
    monkeypatch.setattr(holes.pythoncom, "LoadTypeLib", load, raising=False)
    monkeypatch.setattr(holes, "_ENUMS", None)
    monkeypatch.setenv("SOLIDWORKS_MCP_SWCONST_TLB", str(tmp_path / "swconst.tlb"))
    with pytest.raises(OSError):
        holes._enums()
    assert seen == [str(tmp_path / "swconst.tlb")]


def test_config_json_accepts_the_new_keys(tmp_path):
    f = tmp_path / "config.json"
    f.write_text('{"install_dir": "D:\\\\SW", "lang_dir": "auto", "weldment_profiles_dir": "E:\\\\profiles"}')
    c = SolidWorksConfig.load(str(f))
    assert c.install_dir == "D:\\SW" and c.lang_dir == "auto" and c.weldment_profiles_dir == "E:\\profiles"
    assert SolidWorksConfig().programdata_dir == "auto" and SolidWorksConfig().swconst_tlb == "auto"


class _Weld:
    def __init__(self):
        from solidworks_mcp.automation.weldments import WeldmentOperations
        self.ops = type("W", (WeldmentOperations,), {})()
        self.ops._sw_app = type("App", (), {"GetConfigurationNames": staticmethod(lambda p: ["1 sch 40", "2 sch 40"])})()


def test_library_profiles_come_from_the_configured_folder(monkeypatch, tmp_path):
    lib = tmp_path / "weldment profiles"
    (lib / "ansi inch").mkdir(parents=True)
    (lib / "ansi inch" / "pipe.sldlfp").write_bytes(b"")
    monkeypatch.setenv(paths.ENV["weldment_profiles_dir"], str(lib))
    w = _Weld().ops
    got, label = w._resolve_profile("ansi inch/pipe", "1 sch 40", "in")
    assert got == os.path.join(str(lib), "ansi inch", "pipe.sldlfp") and label == "pipe 1 sch 40"
    with pytest.raises(ValueError, match="sizes"):
        w._resolve_profile("ansi inch/pipe", "9 sch 80", "in")
    # a name that climbs out of the configured folder is refused before anything is opened
    (tmp_path / "evil.sldlfp").write_bytes(b"")
    with pytest.raises(ValueError, match="inside the weldment profiles folder"):
        w._resolve_profile("../evil", "1 sch 40", "in")
