"""
Shared vector helpers (issue #10, phase 1). Modules import them under their old local names.
"""

import ast
import math
from pathlib import Path

from solidworks_mcp import geom_math as gm

PKG = Path(__file__).resolve().parents[2] / "solidworks_mcp"


def test_values():
    assert gm.dot([1, 2, 3], [4, 5, 6]) == 32
    assert gm.norm([3, 4, 0]) == 5
    assert gm.unit([0, 0, 2]) == [0, 0, 1.0]
    assert gm.unit([0, 0, 0]) == [0, 0, 0]
    assert gm.cross([1, 0, 0], [0, 1, 0]) == [0, 0, 1]
    # 90 deg about Z, then move (1, 2, 3) m, scale 1
    xf = [0, 1, 0, -1, 0, 0, 0, 0, 1, 1, 2, 3, 1]
    assert gm.xf_apply(xf, [1, 0, 0]) == [1, 3, 3]
    assert gm.xf_dir(xf, [1, 0, 0]) == [0, 1, 0]
    assert math.isclose(gm.norm(gm.unit([1, 2, 3])), 1.0)


def test_modules_use_the_shared_helpers():
    import solidworks_mcp.spec as spec
    from solidworks_mcp.automation import dfm, fasteners, geometry, modeltools, polish
    for mod in (spec, dfm, fasteners, geometry, modeltools, polish):
        assert mod._dot is gm.dot, mod.__name__
    for mod in (spec, dfm, fasteners, modeltools):
        assert mod._unit is gm.unit, mod.__name__
    assert spec._norm is gm.norm and modeltools._cross is gm.cross
    assert fasteners._xf_apply is gm.xf_apply and fasteners._xf_dir is gm.xf_dir


def test_only_partdrawing_keeps_its_own_vector_helpers():
    """partdrawing's _dot/_cross/_norm differ (tuples; _norm returns a unit vector) on purpose."""
    names = {"_dot", "_unit", "_cross", "_xf_apply", "_xf_dir"}
    for py in PKG.rglob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        own = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)} & names
        if py.name == "partdrawing.py":
            assert own == {"_dot", "_cross"}, own
        else:
            assert not own, f"{py.relative_to(PKG)} defines {own}"
