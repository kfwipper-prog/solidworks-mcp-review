"""
Shared COM helpers (issue #10, phase 1): the automation modules import nothing / byref_int /
com_val from solidworks_mcp/com_helpers.py under their old local names instead of each defining
its own copy.
"""

import ast
from pathlib import Path

import pythoncom
import win32com.client

from solidworks_mcp import com_helpers as ch

AUTOMATION = Path(__file__).resolve().parents[2] / "solidworks_mcp" / "automation"
OLD_NAMES = {"_nothing", "_byref_int", "_v", "_val"}


class _Obj:
    Prop = 7

    def Method(self, *a):
        return ("called", a)


class _ComObj:
    """A COM object is callable (default member); com_val must hand it back, not call it."""
    _oleobj_ = object()

    def __call__(self, *a):
        raise AssertionError("COM object called")


def test_com_val_reads_properties_and_calls_methods():
    assert ch.com_val(_Obj(), "Prop") == 7
    assert ch.com_val(_Obj(), "Method", 1, 2) == ("called", (1, 2))
    holder = type("H", (), {"Child": _ComObj()})()
    assert isinstance(ch.com_val(holder, "Child"), _ComObj)


def test_variants_are_built_the_same_way(monkeypatch):
    made = []
    monkeypatch.setattr(win32com.client, "VARIANT", lambda vt, v: made.append((vt, v)) or (vt, v))
    ch.nothing()
    ch.byref_int()
    assert made == [(pythoncom.VT_DISPATCH, None), (pythoncom.VT_BYREF | pythoncom.VT_I4, 0)]


def test_no_module_defines_its_own_copy_any_more():
    for py in AUTOMATION.glob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        own = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)} & OLD_NAMES
        assert not own, f"{py.name} defines {own}; import it from com_helpers"


def test_old_local_names_still_point_at_the_shared_helpers():
    import importlib
    expect = {"_nothing": ch.nothing, "_byref_int": ch.byref_int, "_v": ch.com_val, "_val": ch.com_val}
    seen = 0
    for py in AUTOMATION.glob("*.py"):
        mod = importlib.import_module(f"solidworks_mcp.automation.{py.stem}")
        for name, fn in expect.items():
            if hasattr(mod, name):
                assert getattr(mod, name) is fn, (py.name, name)
                seen += 1
    assert seen >= 40   # 19 _nothing + 8 _byref_int + 12 _v + 1 _val
