"""
The v1 files are archived in docs/archive (issue #10, phase 1) and nothing uses them.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARCHIVED_MODULES = {"solidworks_com", "solidworks_simulation"}


def _imports(py):
    tree = ast.parse(py.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".")[0]


def test_archived_files_are_gone_from_their_old_places():
    for old in ("solidworks_com.py", "solidworks_simulation.py", "DEVELOPMENT_ROADMAP.md",
                "solidworks_mcp/tests"):
        assert not (ROOT / old).exists(), old
    assert not list((ROOT / "scripts").glob("*.vbs"))
    assert (ROOT / "docs/archive/v1/solidworks_com.py").is_file()
    assert len(list((ROOT / "docs/archive/v1/scripts").glob("*.vbs"))) == 6


def test_nothing_imports_the_archived_modules():
    for top in ("solidworks_mcp", "tests", "scripts", "benchmark", "research"):
        for py in (ROOT / top).rglob("*.py"):
            bad = ARCHIVED_MODULES & set(_imports(py))
            assert not bad, f"{py.relative_to(ROOT)} imports {bad}"
    assert not ARCHIVED_MODULES & set(_imports(ROOT / "solidworks_mcp_server.py"))
