"""
Old tool names, kept as aliases after a rename or a merge.

When a tool is renamed, or folded into another tool, its old name goes in ALIASES. call_tool then
maps a call to the old name onto the tool it now points at (adding any fixed arguments a merge
needs and renaming arguments that changed), runs it, and ends the reply with one line naming the
new tool. Saved scripts, replays and prompts that still use the old name keep working.

Aliases are not in list_tools by default, so the list a client sees stays as short as it can be.
A client that only calls tools it has seen listed can set SOLIDWORKS_MCP_LIST_ALIASES=1: each
alias is then listed too, with its target's schema and a description that names the target.

tests/offline/test_tool_aliases.py checks every alias points at a listed tool, that no alias
shadows a listed tool, and that each alias reaches the same automation method as its target.
"""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class Alias:
    target: str                                               # the tool the old name now calls
    fixed: Dict[str, Any] = field(default_factory=dict)       # arguments a merge sets for the old name
    renamed_args: Dict[str, str] = field(default_factory=dict)  # old argument name -> new name


ALIASES: Dict[str, Alias] = {
    # plain renames (tool merges/renames, issue #8)
    "edit_note": Alias("edit_drawing_note"),                    # matches add_drawing_note, edit_drawing_dimension
    "fillet_internal_edges": Alias("fillet_edges_by_type"),     # `which` takes concave, convex or all
    "show_exploded": Alias("set_assembly_exploded"),            # vs the drawing-level set_view_exploded
    "add_hole": Alias("add_custom_hole"),                       # vs hole_wizard's standard holes
    # merges (issue #8)
    "describe_features": Alias("list_features", fixed={"detail": "full"}),
}


def resolve(name: str, arguments: Optional[dict]) -> Tuple[str, dict, Optional[str]]:
    """(tool to run, its arguments, note for the reply). A name that is not an alias comes back
    unchanged with no note."""
    args = dict(arguments or {})
    a = ALIASES.get(name)
    if a is None:
        return name, args, None
    out = {a.renamed_args.get(k, k): v for k, v in args.items()}
    clash = [k for k, v in a.fixed.items() if k in out and out[k] != v]
    if clash:
        raise ValueError(f"'{name}' always uses {', '.join(f'{k}={a.fixed[k]!r}' for k in clash)}; "
                         f"call '{a.target}' to choose {', '.join(clash)}.")
    out.update(a.fixed)
    note = f"Note: '{name}' is now called '{a.target}'. The old name still works."
    return a.target, out, note


def list_aliases_enabled() -> bool:
    return os.environ.get("SOLIDWORKS_MCP_LIST_ALIASES", "").strip().lower() in ("1", "true", "yes", "on")


def alias_tools(tools: List[Any]) -> List[Any]:
    """Tool entries for the aliases whose target is in `tools` (already catalogued), for clients
    that need every callable name listed. Fixed arguments are left out of the schema and renamed
    arguments keep their old names, so the listed schema is what the old name accepts."""
    by_name = {t.name: t for t in tools}
    out = []
    for old, a in ALIASES.items():
        t = by_name.get(a.target)
        if t is None:
            continue
        schema = copy.deepcopy(t.inputSchema)
        back = {new: o for o, new in a.renamed_args.items()}
        props = {back.get(k, k): v for k, v in schema.get("properties", {}).items() if k not in a.fixed}
        schema["properties"] = props
        if "required" in schema:
            schema["required"] = [back.get(r, r) for r in schema["required"] if r not in a.fixed]
        desc = t.description or ""
        tag = desc[:desc.index("]") + 1] if desc.startswith("[") and "]" in desc else ""
        fixed = (" with " + ", ".join(f"{k}={v!r}" for k, v in a.fixed.items())) if a.fixed else ""
        text = f"Old name for {a.target}{fixed}, kept so existing scripts work. Use {a.target} instead."
        out.append(t.model_copy(update={"name": old, "description": f"{tag} {text}".strip(),
                                        "inputSchema": schema}))
    return out
