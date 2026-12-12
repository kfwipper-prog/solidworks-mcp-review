"""docs/REFACTOR_PLAN.md: every current module it names must exist, so the plan doesn't point at
files that were renamed or removed. Files the plan proposes are listed in PLANNED."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLAN = ROOT / "docs" / "REFACTOR_PLAN.md"

# Modules the plan proposes or that open pull requests add.
PLANNED = {"solidworks_mcp/registry.py", "solidworks_mcp/com_helpers.py", "solidworks_mcp/geom_math.py",
           "solidworks_mcp/exec_sandbox.py", "solidworks_mcp/tool_aliases.py",
           "tests/offline/test_schema_drift.py"}


BASES = ("", "solidworks_mcp/", "solidworks_mcp/automation/")


def _missing(text):
    """Backticked .py names that resolve to no file under the repo, the package or automation/."""
    out = []
    for name in sorted(set(re.findall(r"`([\w/]+\.py)`", text))):
        cands = [b + name for b in BASES]
        if not any(c in PLANNED or (ROOT / c).exists() for c in cands):
            out.append(name)
    return out


def test_plan_exists_and_names_real_files():
    text = PLAN.read_text(encoding="utf-8")
    assert _missing(text) == []
    assert _missing("`automation/gone.py`") == ["automation/gone.py"]


def test_plan_keeps_the_two_rules():
    text = PLAN.read_text(encoding="utf-8")
    assert "No tool disappears" in text and "tool_aliases.py" in text
    assert "Offline first" in text and "fakesw.py" in text
