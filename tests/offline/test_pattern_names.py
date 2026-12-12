"""
Pattern tool names (issue #8, proposal 11).

Patterns are named like the mirror tools (mirror_features, mirror_sketch, mirror_components):
<linear|circular>_pattern_<features|sketch|components>. The old names work through
tool_aliases.py (test_tool_aliases.py checks each one reaches the same method).
"""

import asyncio
import re

import solidworks_mcp.server as server
from solidworks_mcp import tool_aliases as ta

NAMES = {t.name for t in asyncio.run(server.list_tools())}


def test_pattern_tools_follow_one_scheme():
    pattern_tools = {n for n in NAMES if "pattern" in n and n != "set_flat_pattern"}
    assert pattern_tools == {"linear_pattern_features", "circular_pattern_features",
                             "linear_pattern_sketch", "linear_pattern_components",
                             "circular_pattern_components"}
    for n in pattern_tools:
        assert re.fullmatch(r"(linear|circular)_pattern_(features|sketch|components)", n), n
    for n in NAMES:
        if n.startswith("mirror_"):
            assert n.split("_", 1)[1] in ("features", "sketch", "components"), n


def test_old_pattern_names_are_aliases():
    for old, new in [("linear_pattern", "linear_pattern_features"),
                     ("circular_pattern", "circular_pattern_features"),
                     ("sketch_linear_pattern", "linear_pattern_sketch"),
                     ("pattern_components", "linear_pattern_components")]:
        assert old not in NAMES
        target, args, note = ta.resolve(old, {"count": 3})
        assert target == new and args == {"count": 3} and new in note
