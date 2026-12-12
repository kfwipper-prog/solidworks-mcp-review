"""
Schema drift (issue #8, items 3 and 5).

Every argument a tool's method takes should be in the tool's inputSchema, or a client can never
send it. The few that are for the server's own planners are listed in INTERNAL. The README's tool
count should match what list_tools returns.
"""

import asyncio
import inspect
import re
from pathlib import Path

import solidworks_mcp.server as server
from solidworks_mcp.automation import SolidWorksAutomation

TOOLS = asyncio.run(server.list_tools())
ROOT = Path(__file__).resolve().parents[2]

# (tool, argument) pairs the server's own code passes and a client should not.
INTERNAL = {
    ("add_hole_table", "centers"),    # partdrawing splits a long hole table by sheet centre
    ("add_hole_table", "tag_start"),  # first tag of the second part of a split table
}


def _method_args(name):
    m = getattr(SolidWorksAutomation, name, None)
    if not callable(m):
        return None
    params = inspect.signature(m).parameters
    return [p for i, (p, v) in enumerate(params.items())
            if i and v.kind not in (v.VAR_KEYWORD, v.VAR_POSITIONAL) and not p.startswith("_")]


def test_every_method_argument_is_in_the_schema():
    missing = []
    for t in TOOLS:
        args = _method_args(t.name)
        if args is None:
            continue
        props = set(t.inputSchema.get("properties", {}))
        missing += [f"{t.name}.{a}" for a in args if a not in props and (t.name, a) not in INTERNAL]
    assert not missing, f"method arguments no client can send: {missing}"


def test_internal_list_is_not_stale():
    for tool, arg in INTERNAL:
        args = _method_args(tool)
        assert args is not None and arg in args, f"{tool}.{arg} is no longer an argument"
        props = next(t for t in TOOLS if t.name == tool).inputSchema["properties"]
        assert arg not in props, f"{tool}.{arg} is in the schema now; drop it from INTERNAL"


def test_newly_exposed_arguments():
    by = {t.name: t.inputSchema["properties"] for t in TOOLS}
    assert {"template", "overwrite"} <= set(by["create_assembly_drawing"])
    assert by["create_assembly_drawing"]["overwrite"]["default"] is False
    assert by["insert_fasteners"]["max_holes"]["type"] == "integer"
    assert by["fix_drawing"]["budget_s"]["type"] == "number"


def test_readme_tool_count_matches():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    counts = re.findall(r"\*\*(\d+) tools in total\.\*\*", text)
    assert counts == [str(len(TOOLS))], (counts, len(TOOLS))
