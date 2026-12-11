"""
SolidWorks install locations
----------------------------
Every SolidWorks folder the server uses, in one place. Each one can be set by an environment
variable or a config.json key; the defaults are the paths of a standard install, unchanged from
when they were hard-coded.

======================  ===============================  ===================================================
setting (config.json)   environment variable              default
======================  ===============================  ===================================================
install_dir             SOLIDWORKS_MCP_INSTALL_DIR        C:\\Program Files\\SOLIDWORKS Corp\\SOLIDWORKS
programdata_dir         SOLIDWORKS_MCP_PROGRAMDATA_DIR    C:\\ProgramData\\SolidWorks
lang_dir                SOLIDWORKS_MCP_LANG_DIR           <install_dir>\\lang\\english
weldment_profiles_dir   SOLIDWORKS_MCP_WELDMENT_DIR       C:\\ProgramData\\SOLIDWORKS\\SOLIDWORKS 2026\\weldment profiles
swconst_tlb             SOLIDWORKS_MCP_SWCONST_TLB        <install_dir>\\swconst.tlb
exe_path                SOLIDWORKS_MCP_EXE                auto-detect (registry, then the usual folders)
======================  ===============================  ===================================================

Order: environment variable, then config.json ("auto" or empty means not set), then the default.
Values are read on every call, so a changed environment variable or a reloaded config applies at
once. A folder that depends on install_dir follows it when install_dir is set.
"""

import os
from typing import List, Optional

DEFAULT_INSTALL_DIR = r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS"
DEFAULT_PROGRAMDATA_DIR = r"C:\ProgramData\SolidWorks"
DEFAULT_LANG_DIR = r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\lang\english"
DEFAULT_WELDMENT_DIR = r"C:\ProgramData\SOLIDWORKS\SOLIDWORKS 2026\weldment profiles"
DEFAULT_SWCONST_TLB = r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\swconst.tlb"

ENV = {
    "install_dir": "SOLIDWORKS_MCP_INSTALL_DIR",
    "programdata_dir": "SOLIDWORKS_MCP_PROGRAMDATA_DIR",
    "lang_dir": "SOLIDWORKS_MCP_LANG_DIR",
    "weldment_profiles_dir": "SOLIDWORKS_MCP_WELDMENT_DIR",
    "swconst_tlb": "SOLIDWORKS_MCP_SWCONST_TLB",
    "exe_path": "SOLIDWORKS_MCP_EXE",
}


def _setting(name: str) -> Optional[str]:
    """The value set for `name` (environment first, then config.json), or None when not set."""
    v = os.environ.get(ENV[name], "").strip()
    if v:
        return v
    try:
        from .config import get_config
        v = str(getattr(get_config(), name, "") or "").strip()
    except Exception:
        v = ""
    return v if v and v.lower() != "auto" else None


def install_dir() -> str:
    return _setting("install_dir") or DEFAULT_INSTALL_DIR


def programdata_dir() -> str:
    return _setting("programdata_dir") or DEFAULT_PROGRAMDATA_DIR


def lang_dir() -> str:
    """The language folder with SolidWorks' table templates (BOM, hole table, revision block)."""
    v = _setting("lang_dir")
    if v:
        return v
    base = _setting("install_dir")
    return os.path.join(base, "lang", "english") if base else DEFAULT_LANG_DIR


def weldment_profiles_dir() -> str:
    return _setting("weldment_profiles_dir") or DEFAULT_WELDMENT_DIR


def swconst_tlb() -> str:
    v = _setting("swconst_tlb")
    if v:
        return v
    base = _setting("install_dir")
    return os.path.join(base, "swconst.tlb") if base else DEFAULT_SWCONST_TLB


def exe_path() -> Optional[str]:
    """SLDWORKS.exe when one is set, else None (auto-detect)."""
    return _setting("exe_path")


def template_dirs() -> List[str]:
    """Folders that may hold drawing/part templates, best first: SOLIDWORKS_MCP_TEMPLATE_DIR, the
    install's *Templates* folders, then the newest ProgramData 'SOLIDWORKS 20xx\\templates'."""
    import glob
    dirs = [d for d in [os.environ.get("SOLIDWORKS_MCP_TEMPLATE_DIR")] if d]
    dirs += sorted(glob.glob(os.path.join(glob.escape(install_dir()), "*Templates*")))
    dirs += sorted(glob.glob(os.path.join(glob.escape(programdata_dir()), "SOLIDWORKS 20*", "templates")),
                   reverse=True)
    return dirs


def describe() -> dict:
    """The folders in use and where each came from (for get_solidworks_info and troubleshooting)."""
    out = {}
    for name, fn in (("install_dir", install_dir), ("programdata_dir", programdata_dir), ("lang_dir", lang_dir),
                     ("weldment_profiles_dir", weldment_profiles_dir), ("swconst_tlb", swconst_tlb)):
        src = "env" if os.environ.get(ENV[name], "").strip() else ("config" if _setting(name) else "default")
        out[name] = {"path": fn(), "from": src}
    return out
