# Refactor plan (package 11)

This is the plan for the rest of issue #10 (refactor) and the parts of issue #8 (tool merges and
renames) that were not done as code in package 11. Phase 1 and most of issue #8 are already up as
small pull requests; phases 2 to 4 are bigger, so each gets a plan here first and then a series of
small pull requests, each one passing the offline suite on its own.

Two rules hold throughout:

- **No tool disappears.** A renamed or merged tool keeps its old name as an alias in
  `solidworks_mcp/tool_aliases.py`, so `tests/live`, the skill and older prompts keep working.
- **Offline first.** Each step must be provable with `tests/offline/fakesw.py`. Anything that can
  only be checked in SolidWorks is listed under "needs a live check" in that step's pull request.

## Where things stand

Sizes are from `main` on 2026-12-12.

| Area | Today |
| --- | --- |
| `server.py` | 2,048 lines: `list_tools` 1,077, `_call_tool_inner` 303 |
| `SolidWorksAutomation` | 30 mixins in `automation/__init__.py` |
| `automation/partdrawing.py` | 2,433 lines; `_create_detailed_drawing` alone is 1,021 |
| `automation/drawcheck.py`, `spec.py`, `dimplan.py` | 1,301, 1,521 and 1,490 lines |
| COM calls | run on the asyncio loop, so the server can't answer while a tool runs |

## Phase 1: shared helpers and dead code (pull requests up)

| Step | Pull request |
| --- | --- |
| Move the v1 files, VBScript prototypes and old roadmap to `docs/archive/` | #29 |
| Shared COM helpers in `com_helpers.py` (`nothing`, `byref_int`, `com_val`) | #30 |
| Shared vector math in `geom_math.py` | #31 (stacked on #30) |
| `execute_python` sandbox moved to `exec_sandbox.py` | #32 |
| `close_sketch` and `get_sketch_status` moved to `automation/sketches.py` | #33 |
| `list_features` folded into `describe_features` (removes `_list_features_fixed`) | #22 |

Path discovery needs no further step: package 6 already put every SolidWorks folder in `paths.py`
with environment and `config.json` overrides. The one remaining overlap, `_drawing_template` in
`automation/extended.py`, is a deliberate different policy (it prefers a part or assembly drawing
template by name) and calls `find_template` as its fallback.

Left for later in phase 1, small enough to do alongside phase 2: `darr`, `iter_features`,
`doc_title` and `doc_path` in `com_helpers.py`, and the four copies of `_mm`.

## Phase 2: one declarative tool registry

**Goal:** a tool's name, group, description, schema and handler are written once, next to the
handler, so they can't drift. `server.py` shrinks to start-up, the guard and the audit log.

**Design.** A `@tool(...)` decorator in a new `solidworks_mcp/registry.py` records each tool:

```python
@tool(group="Sketching", schema={"x": num("mm"), "y": num("mm")}, required=["x", "y"])
def sketch_point(self, x, y, unit=None): ...
```

`list_tools` builds its `Tool` list from the registry, and `_call_tool_inner` becomes a lookup
plus the existing alias resolution. `tool_catalog.py`'s groups, descriptions and argument texts
move into the decorators.

**Steps, one pull request each:**

1. Add the registry and a test that compares its output with today's `list_tools` for every tool
   (names, schemas, descriptions). Nothing uses it yet.
2. Move one group at a time (about 15 groups), each pull request deleting that group's entries from
   `list_tools`, the dispatcher and `tool_catalog.py`. The comparison test proves nothing changed.
3. Remove the empty `list_tools` body, the dispatcher chain and `tool_catalog.py`.

`tests/offline/test_schema_drift.py` (#25) keeps guarding argument drift during the move.

**Needs a live check:** none beyond a short smoke run, since the schemas are compared field by field.

## Phase 3: domain services instead of 30 mixins

**Goal:** about ten domain modules (documents, sketches, features, holes, sheet metal, weldments,
assemblies, inspection, drawing) built around a small `SolidWorksSession`, in place of the
`batch5` to `batch9`, `modeling2`, `drawings2`, `extended` and `polish` files sorted by porting
date.

**Steps:**

1. Move methods between files with no behaviour change, one domain per pull request, keeping the
   mixin class so call sites don't move yet. The registry from phase 2 makes this a file move plus
   imports.
2. Replace private cross-mixin calls (for example `drawings2.py` calling eight private methods in
   `drawing.py`) with named helpers in the domain module that owns them.
3. Split the big files along the lines in issue #10: `partdrawing.py` into feature recognition,
   layout, dimensioning and the pipeline; `drawcheck.py` into observation, rules and the fixer;
   `spec.py` and `dimplan.py` into extract, plan and verify.
4. Last, swap inheritance for composition (`session.drawing.create_detailed(...)`), with the
   registry's handlers updated in the same pull request.

**Needs a live check:** step 3, above all splitting `_create_detailed_drawing`. The offline suite
covers its pieces, but only real drawings show layout and dimension placement. Each split pull
request should be checked on two or three parts from `tests/live` before the next one.

## Phase 4: one STA worker thread for COM

**Goal:** the MCP stdio loop stays responsive (pings, cancellations, progress) while a tool runs.

**Design.** SolidWorks COM is single-threaded apartment, so calls can't go to a thread pool. One
dedicated thread calls `pythoncom.CoInitialize()` once, owns the SolidWorks connection and runs
every tool call from a queue. `call_tool` awaits the result with `asyncio.wrap_future`. A cancelled
request is marked, and the worker drops it if it hasn't started.

**Steps:**

1. The worker and queue, with an offline test that calls run on one thread, in order, and that the
   loop answers while a slow fake call runs.
2. Route `call_tool` through it behind a setting, off by default.
3. Turn it on by default after a live check.

**Needs a live check:** all of it. COM threading faults don't show with the fake.

## Issue #8 items not done as code

| Item | Why it waits |
| --- | --- |
| 6. Boss and cut pairs (`extrude_sketch` and `cut_extrude`, `sweep` and `cut_sweep`, `loft` and `cut_loft`, `revolve_sketch(cut=)`) | These are the most used tools, so the naming is your call. Two options: one tool per shape with `cut: bool` (like `revolve_sketch`), or matching pairs such as `boss_extrude` and `cut_extrude`. Either way the old names stay as aliases. |
| 7b. Let `delete_drawing_item` remove views | Deleting a view also removes its dependent views and annotations, and only real SolidWorks shows what goes with it. It needs a live check before it ships. |
| 12. Units, sheet coordinates and file path arguments everywhere | It renames arguments on dozens of tools. The alias system already supports renamed arguments, so it can go one tool group at a time during phase 2, when each group's schema is rewritten anyway. |
| 5. One drawing entry point | Not merged on purpose (#26): the three tools share almost no arguments. #26 clarifies when to use each one instead. |

## Not part of this work

As the package 11 prompt says, these need real SolidWorks and are left out: sketch edit tests,
building the flat-pattern export, and STEP PMI checks.
