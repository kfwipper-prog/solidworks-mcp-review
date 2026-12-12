"""
Part spec tools: plan_part and verify_against_spec.

plan_part checks a part-spec@1 (see docs/SPEC_SCHEMA.md) and returns a build order; it needs no
SolidWorks. verify_against_spec reads the active part with the read-only tools the spec needs,
compares it with the spec (solidworks_mcp/spec.py) and reports what changed since the last
verify of the same document.
"""

import json
import logging
import os
from typing import Any, Dict, List, Optional

from .. import spec as _spec
from .base import SwErrors

logger = logging.getLogger(__name__)

# feature type -> (build step, suggested tools)
_BUILD = {
    "hole": (3, ["hole_wizard", "add_custom_hole"]),
    "thread": (3, ["hole_wizard"]),
    "slot": (2, ["create_sketch_on_face", "draw_slot", "cut_extrude"]),
    "pocket": (2, ["create_sketch_on_face", "draw_rectangle", "cut_extrude", "cut_offset_pocket"]),
    "step": (1, ["create_sketch", "revolve_sketch", "cut_extrude"]),
    "fillet": (5, ["fillet_edges", "fillet_edges_by_type"]),
    "chamfer": (5, ["chamfer_edges"]),
}
_STEP_NAMES = {0: "base body", 1: "bosses and steps", 2: "pockets and slots", 3: "holes",
               4: "patterns", 5: "edge breaks (fillets, chamfers) last", 6: "material"}


def _load(spec: Any, spec_path: Optional[str]):
    if spec is None and spec_path:
        with open(spec_path, "r", encoding="utf-8") as f:
            return json.load(f)
    if isinstance(spec, str):
        s = spec.strip()
        if s.startswith("{"):
            return json.loads(s)
        if os.path.exists(s):
            with open(s, "r", encoding="utf-8") as f:
                return json.load(f)
    return spec


class SpecOperations:
    """plan_part / verify_against_spec (mixin; needs analyze_part, list_features, ...)."""

    def plan_part(self, spec: Any = None, spec_path: str = None) -> Dict:
        """Validate a part spec and return the normalized spec, a build order and the checks
        verify_against_spec will run."""
        try:
            s = _load(spec, spec_path)
        except Exception as e:
            return self._result(False, f"Could not read the spec: {e}", SwErrors.swInvalidInput)
        v = _spec.validate_spec(s)
        if not v.get("valid"):
            return {"success": False, "message": "Spec has errors: " + "; ".join(v.get("errors", [])[:8]),
                    "data": {"errors": v.get("errors", []), "warnings": v.get("warnings", [])}}
        n = v["spec"]
        steps: List[Dict] = []
        env = n.get("envelope") or {}
        steps.append({"step": 0, "what": _STEP_NAMES[0],
                      "detail": f"envelope {env.get('size')} {n['units']}" if env.get("size") else "base body",
                      "tools": ["create_new_part", "create_sketch", "draw_rectangle", "extrude_sketch",
                                "revolve_sketch"]})
        for f in n.get("features", []):
            st, tools = _BUILD.get(f.get("type"), (3, []))
            steps.append({"step": st, "what": _STEP_NAMES[st], "feature": f.get("id"),
                          "type": f.get("type"), "tools": tools})
        if n.get("material"):
            m = n["material"]
            steps.append({"step": 6, "what": _STEP_NAMES[6],
                          "detail": m if isinstance(m, str) else m.get("name"), "tools": ["set_material"]})
        steps.sort(key=lambda x: x["step"])
        self._spec_current = s
        return {"success": True,
                "message": f"Spec {n.get('name')} is valid: {len(n.get('features', []))} features, "
                           f"{len(steps)} build steps. Build, then call verify_against_spec.",
                "data": {"spec": n, "warnings": v.get("warnings", []), "build_order": steps,
                         "observations": _spec.observations_needed(n)}}

    def _spec_observe(self, need: List[str], unit: str) -> Dict:
        calls = {
            "analyze_part": lambda: self.analyze_part(unit=unit),
            "list_features": lambda: self.list_features(),
            "get_mass_properties": lambda: self.get_mass_properties(unit=unit),
            "recognize_holes": lambda: self.recognize_holes(),
            "list_faces": lambda: self.list_faces(),
        }
        obs = {}
        for name in need:
            fn = calls.get(name)
            if fn is None:
                continue
            try:
                obs[name] = fn()
            except Exception as e:
                logger.warning("verify_against_spec: %s failed: %s", name, e)
                obs[name] = {"success": False, "message": str(e)}
        return obs

    def verify_against_spec(self, spec: Any = None, spec_path: str = None) -> Dict:
        """Read the active part and check it against the spec (default: the last plan_part spec).
        Returns met / missed / unverified requirements, a score and what changed since the last
        verify of this document."""
        try:
            s = _load(spec, spec_path) if (spec is not None or spec_path) else getattr(self, "_spec_current", None)
        except Exception as e:
            return self._result(False, f"Could not read the spec: {e}", SwErrors.swInvalidInput)
        if s is None:
            return self._result(False, "No spec: pass spec or spec_path, or call plan_part first", SwErrors.swInvalidInput)
        v = _spec.validate_spec(s)
        if not v.get("valid"):
            return {"success": False, "message": "Spec has errors: " + "; ".join(v.get("errors", [])[:8]),
                    "data": {"errors": v.get("errors", [])}}
        n = v["spec"]
        doc, err = self.get_active_doc()
        if err:
            return err
        if doc.GetType != 1:
            return self._result(False, "verify_against_spec needs an active part", SwErrors.swInvalidInput)
        obs = self._spec_observe(_spec.observations_needed(n), n["units"])
        res = _spec.compare(s, obs)
        title = doc.GetTitle
        hist = getattr(self, "_spec_last_obs", None)
        if hist is None:
            hist = self._spec_last_obs = {}
        changes = None
        if title in hist:
            try:
                changes = _spec.diff_state(hist[title], obs, n["units"])
            except Exception as e:
                logger.warning("diff_state failed: %s", e)
        hist[title] = obs
        self._spec_current = s
        missed = [r for r in res.get("requirements", []) if r.get("status") == "missed"]
        msg = (f"{n.get('name')}: {res.get('met')} met, {res.get('missed')} missed, "
               f"{res.get('unverified')} unverified (score {res.get('score_pct')}%).")
        if missed:
            msg += " Missed: " + "; ".join(
                f"{r['id']} expected {r.get('expected')} got {r.get('observed')}" for r in missed[:6])
        data = dict(res)
        if changes is not None:
            data["changes_since_last_verify"] = changes
        return {"success": True, "message": msg, "data": data}
