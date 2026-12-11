"""
Part specs: what a finished part must be, and a check of a model against it.

Pure Python, no COM. The schema is documented in docs/SPEC_SCHEMA.md.

- validate_spec(spec)          -> errors, warnings, normalized spec
- observations_needed(spec)    -> read-only tools to run before compare
- compare(spec, observed)      -> each requirement met / missed / unverified, score, per-feature diffs
- diff_state(before, after)    -> what a modeling call changed
- parse_thread(designation)    -> major diameter and pitch in mm

`observed` is a dict keyed by tool name (analyze_part, recognize_holes, list_features,
get_mass_properties, list_faces, import_step); each value is the tool's result or its "data".
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_ID = "solidworks-mcp/part-spec@1"
FEATURE_TYPES = ("hole", "slot", "pocket", "step", "chamfer", "fillet", "thread")
OBSERVED_SOURCES = ("analyze_part", "recognize_holes", "list_features", "get_mass_properties",
                    "list_faces", "import_step")

_TO_MM = {"mm": 1.0, "millimeter": 1.0, "millimeters": 1.0, "m": 1000.0, "meter": 1000.0, "cm": 10.0,
          "inch": 25.4, "in": 25.4, "inches": 25.4, "ft": 304.8, "foot": 304.8}
_SPEC_UNITS = {"mm": "mm", "millimeter": "mm", "millimeters": "mm", "inch": "inch", "in": "inch",
               "inches": "inch"}
_DEFAULT_LINEAR = {"mm": 0.1, "inch": 0.005}
_EPS = 1e-6
_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_PRINCIPAL = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}
# in-plane coordinates for 2D positions, per principal axis
_PLANE = {"z": (0, 1), "y": (0, 2), "x": (1, 2)}

# ----------------------------------------------------------------------------------------------
# JSON Schema (shape only; validate_spec adds the cross-field rules)
# ----------------------------------------------------------------------------------------------
_NUM_POS = {"type": "number", "exclusiveMinimum": 0}
_TOL = {"oneOf": [{"type": "number", "minimum": 0},
                  {"type": "object", "properties": {"plus": {"type": "number", "minimum": 0},
                                                    "minus": {"type": "number", "minimum": 0}},
                   "required": ["plus", "minus"], "additionalProperties": False}]}
_DEPTH = {"oneOf": [_NUM_POS, {"const": "thru"}]}
_AXIS = {"oneOf": [{"enum": ["x", "y", "z", "+x", "+y", "+z", "-x", "-y", "-z"]},
                   {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}]}
_POSITIONS = {"type": "array", "items": {"type": "array", "items": {"type": "number"},
                                         "minItems": 2, "maxItems": 3}}
_COMMON = {"id": {"type": "string", "pattern": _ID_RE.pattern}, "count": {"type": "integer", "minimum": 1},
           "positions": _POSITIONS, "axis": _AXIS, "tol": _TOL, "position_tol": _NUM_POS,
           "note": {"type": "string"}}


def _feat_schema(type_name: str, props: Dict, required: List[str]) -> Dict:
    p = dict(_COMMON)
    p.update(props)
    p["type"] = {"const": type_name}
    return {"type": "object", "properties": p, "required": ["id", "type"] + required,
            "additionalProperties": False}


SPEC_JSON_SCHEMA: Dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": SCHEMA_ID,
    "title": "SolidWorks MCP part spec",
    "type": "object",
    "required": ["name", "units", "features"],
    "additionalProperties": False,
    "properties": {
        "schema": {"const": SCHEMA_ID},
        "name": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "units": {"enum": ["mm", "inch"]},
        "datum": {"enum": ["origin", "bbox_min", "bbox_center"]},
        "tolerance": {"type": "object", "additionalProperties": False,
                      "properties": {"linear": {"type": "number", "minimum": 0}, "position": _NUM_POS,
                                     "angular": {"type": "number", "minimum": 0}}},
        "material": {"oneOf": [{"type": "string", "minLength": 1},
                               {"type": "object", "required": ["name"], "additionalProperties": False,
                                "properties": {"name": {"type": "string", "minLength": 1},
                                               "aliases": {"type": "array", "items": {"type": "string"}}}}]},
        "envelope": {"type": "object", "additionalProperties": False,
                     "properties": {"size": {"type": "array", "items": _NUM_POS, "minItems": 3, "maxItems": 3},
                                    "tol": _TOL, "any_orientation": {"type": "boolean"},
                                    "outer_diameter": _NUM_POS}},
        "mass": {"type": "object", "required": ["value_g"], "additionalProperties": False,
                 "properties": {"value_g": _NUM_POS, "tol_pct": _NUM_POS}},
        "volume": {"type": "object", "required": ["value"], "additionalProperties": False,
                   "properties": {"value": _NUM_POS, "tol_pct": _NUM_POS}},
        "strict": {"type": "boolean"},
        "features": {"type": "array", "items": {"oneOf": [
            _feat_schema("hole", {"diameter": _NUM_POS, "depth": _DEPTH,
                                  "cbore": {"type": "object", "required": ["diameter", "depth"],
                                            "properties": {"diameter": _NUM_POS, "depth": _NUM_POS},
                                            "additionalProperties": False},
                                  "csink": {"type": "object", "required": ["diameter"],
                                            "properties": {"diameter": _NUM_POS, "angle": _NUM_POS},
                                            "additionalProperties": False},
                                  "bolt_circle": {"type": "object", "required": ["diameter"],
                                                  "properties": {"diameter": _NUM_POS},
                                                  "additionalProperties": False}},
                         ["diameter", "depth"]),
            _feat_schema("slot", {"width": _NUM_POS, "length": _NUM_POS, "depth": _DEPTH},
                         ["width", "length", "depth"]),
            _feat_schema("pocket", {"length": _NUM_POS, "width": _NUM_POS, "depth": _DEPTH,
                                    "corner_radius": {"type": "number", "minimum": 0}, "top": {"type": "number"}},
                         ["length", "width", "depth"]),
            _feat_schema("step", {"diameter": _NUM_POS, "length": _NUM_POS}, ["diameter", "length"]),
            _feat_schema("chamfer", {"size": _NUM_POS, "angle": _NUM_POS}, ["size"]),
            _feat_schema("fillet", {"radius": _NUM_POS}, ["radius"]),
            _feat_schema("thread", {"designation": {"type": "string", "minLength": 1}, "depth": _DEPTH,
                                    "internal": {"type": "boolean"}, "on": {"type": "string"},
                                    "class": {"type": "string"}},
                         ["designation", "depth"]),
        ]}},
    },
}

_TOP_KEYS = set(SPEC_JSON_SCHEMA["properties"])
_FEAT_KEYS = {f["properties"]["type"]["const"]: (set(f["properties"]), set(f["required"]))
              for f in SPEC_JSON_SCHEMA["properties"]["features"]["items"]["oneOf"]}

# ----------------------------------------------------------------------------------------------
# Threads
# ----------------------------------------------------------------------------------------------
_METRIC_COARSE = {1.6: 0.35, 2: 0.4, 2.5: 0.45, 3: 0.5, 3.5: 0.6, 4: 0.7, 5: 0.8, 6: 1.0, 7: 1.0, 8: 1.25,
                  10: 1.5, 12: 1.75, 14: 2.0, 16: 2.0, 18: 2.5, 20: 2.5, 22: 2.5, 24: 3.0, 27: 3.0, 30: 3.5,
                  33: 3.5, 36: 4.0, 42: 4.5, 48: 5.0}
_METRIC_RE = re.compile(r"^M\s*(\d+(?:\.\d+)?)(?:\s*[xX×]\s*(\d+(?:\.\d+)?))?(?:\s*[-\s].*)?$", re.I)
_UNIFIED_RE = re.compile(r"^(#\s*\d+|\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)"
                         r"(?:\s*(UNC|UNF|UNEF|UNS|UN)\b)?(?:\s*-?\s*\w+)?$", re.I)


def parse_thread(designation: str) -> Optional[Dict[str, Any]]:
    """'M6x1', 'M8', '1/4-20 UNC', '#10-32', '1 1/2-6 UNC' -> {system, major_mm, pitch_mm, tpi}.
    None when the designation is not understood (pipe threads, ACME, ...)."""
    if not isinstance(designation, str):
        return None
    s = designation.strip()
    m = _METRIC_RE.match(s)
    if m:
        d = float(m.group(1))
        if m.group(2):
            p = float(m.group(2))
        else:
            p = _METRIC_COARSE.get(int(d) if d == int(d) else d)
            if p is None:
                return None
        if d <= 0 or p <= 0:
            return None
        return {"system": "metric", "major_mm": d, "pitch_mm": p, "tpi": None, "designation": s}
    m = _UNIFIED_RE.match(s)
    if m:
        size, tpi = m.group(1).strip(), float(m.group(2))
        if size.startswith("#"):
            n = int(size[1:].strip())
            inch = 0.060 + 0.013 * n
        elif " " in size:
            whole, frac = size.split()
            a, b = frac.split("/")
            if int(b) == 0:
                return None
            inch = int(whole) + int(a) / int(b)
        elif "/" in size:
            a, b = size.split("/")
            if int(b) == 0:
                return None
            inch = int(a) / int(b)
        else:
            inch = float(size)
        if inch <= 0 or tpi <= 0:
            return None
        return {"system": "unified", "major_mm": round(inch * 25.4, 4), "pitch_mm": round(25.4 / tpi, 5),
                "tpi": tpi, "series": (m.group(3) or "").upper() or None, "designation": s}
    return None


# ----------------------------------------------------------------------------------------------
# Small math helpers
# ----------------------------------------------------------------------------------------------
def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def _sub(a, b) -> List[float]:
    return [x - y for x, y in zip(a, b)]


def _add(a, b) -> List[float]:
    return [x + y for x, y in zip(a, b)]


def _scale(a, k) -> List[float]:
    return [x * k for x in a]


def _norm(a) -> float:
    return math.sqrt(_dot(a, a))


def _unit(a) -> List[float]:
    n = _norm(a) or 1.0
    return [x / n for x in a]


def _parallel(a, b, tol_deg: float = 0.5) -> bool:
    return abs(abs(_dot(_unit(a), _unit(b))) - 1.0) <= 1.0 - math.cos(math.radians(max(tol_deg, 0.01)))


def _circle_center(points, axis) -> List[float]:
    """Centre of the circle through points (least squares, in the plane normal to axis). Unlike the
    centroid this is right for holes on part of a circle. Falls back to the centroid when the fit is
    degenerate (collinear points)."""
    n = len(points)
    cen = _scale([sum(p[i] for p in points) for i in range(3)], 1.0 / n)
    a = _unit(axis)
    ref = [1.0, 0.0, 0.0] if abs(a[0]) < 0.9 else [0.0, 1.0, 0.0]
    u = _unit(_sub(ref, _scale(a, _dot(ref, a))))
    v = [a[1] * u[2] - a[2] * u[1], a[2] * u[0] - a[0] * u[2], a[0] * u[1] - a[1] * u[0]]
    xy = [(_dot(_sub(p, cen), u), _dot(_sub(p, cen), v)) for p in points]
    # Kasa fit: x^2 + y^2 = 2 cx x + 2 cy y + k, solved by the 3x3 normal equations
    rows = [(2 * x, 2 * y, 1.0, x * x + y * y) for x, y in xy]
    m = [[sum(r[i] * r[j] for r in rows) for j in range(3)] for i in range(3)]
    b = [sum(r[i] * r[3] for r in rows) for i in range(3)]

    def det(q):
        return (q[0][0] * (q[1][1] * q[2][2] - q[1][2] * q[2][1]) - q[0][1] * (q[1][0] * q[2][2] - q[1][2] * q[2][0])
                + q[0][2] * (q[1][0] * q[2][1] - q[1][1] * q[2][0]))
    d = det(m)
    scale = max(1e-30, max(abs(x) for row in m for x in row)) ** 3
    if abs(d) < 1e-12 * scale:
        return cen
    sol = []
    for k in range(2):
        q = [row[:] for row in m]
        for i in range(3):
            q[i][k] = b[i]
        sol.append(det(q) / d)
    return _add(cen, _add(_scale(u, sol[0]), _scale(v, sol[1])))


def _line_dist(p, q, axis) -> float:
    """Distance from point p to the line through q along axis."""
    a = _unit(axis)
    v = _sub(p, q)
    return _norm(_sub(v, _scale(a, _dot(v, a))))


def _r(x, n=4):
    return None if x is None else round(float(x), n)


def _axis_vec(axis) -> Optional[List[float]]:
    if axis is None:
        return None
    if isinstance(axis, str):
        s = axis.strip().lower()
        sign = -1.0 if s.startswith("-") else 1.0
        base = _PRINCIPAL.get(s.lstrip("+-"))
        return None if base is None else [sign * c for c in base]
    if isinstance(axis, (list, tuple)) and len(axis) == 3 and all(isinstance(c, (int, float)) for c in axis):
        return _unit(axis) if _norm(axis) > 0 else None
    return None


def _axis_letter(axis) -> Optional[str]:
    if isinstance(axis, str) and axis.strip().lower().lstrip("+-") in _PRINCIPAL:
        return axis.strip().lower().lstrip("+-")
    v = _axis_vec(axis)
    if v:
        for k, b in _PRINCIPAL.items():
            if abs(abs(_dot(v, b)) - 1) < 1e-9:
                return k
    return None


# ----------------------------------------------------------------------------------------------
# Tolerances
# ----------------------------------------------------------------------------------------------
def _tol_pair(t, default: Tuple[float, float]) -> Tuple[float, float]:
    """(minus, plus) as positive numbers."""
    if t is None:
        return default
    if isinstance(t, (int, float)):
        return (abs(float(t)), abs(float(t)))
    return (abs(float(t.get("minus", 0))), abs(float(t.get("plus", 0))))


def _check_dim(observed, nominal, tol: Tuple[float, float]) -> Tuple[bool, float]:
    dev = observed - nominal
    return (-tol[0] - _EPS <= dev <= tol[1] + _EPS), dev


def _band(tol: Tuple[float, float]) -> List[float]:
    return [-tol[0], tol[1]]


# ----------------------------------------------------------------------------------------------
# validate_spec
# ----------------------------------------------------------------------------------------------
def _is_num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def validate_spec(spec: Any) -> Dict[str, Any]:
    """Check a spec. Returns {"valid", "errors", "warnings", "spec"}; "spec" is a normalized copy with
    units, tolerances, counts and axes filled in (None when invalid)."""
    errors: List[str] = []
    warnings: List[str] = []
    if not isinstance(spec, dict):
        return {"valid": False, "errors": ["spec must be a JSON object"], "warnings": [], "spec": None}
    s = copy.deepcopy(spec)

    for k in s:
        if k not in _TOP_KEYS:
            warnings.append(f"unknown top-level key '{k}' (ignored)")
    if s.get("schema") not in (None, SCHEMA_ID):
        warnings.append(f"schema is '{s.get('schema')}', expected '{SCHEMA_ID}'")
    if not isinstance(s.get("name"), str) or not s.get("name", "").strip():
        errors.append("name: required, a non-empty string")

    units = _SPEC_UNITS.get(str(s.get("units", "")).strip().lower()) if s.get("units") is not None else None
    if units is None:
        errors.append("units: required, 'mm' or 'inch'")
        units = "mm"
    s["units"] = units

    datum = s.get("datum", "origin")
    if datum not in ("origin", "bbox_min", "bbox_center"):
        errors.append("datum: 'origin', 'bbox_min' or 'bbox_center'")
    s["datum"] = datum

    tol = s.get("tolerance") or {}
    if not isinstance(tol, dict):
        errors.append("tolerance: must be an object")
        tol = {}
    lin = tol.get("linear", _DEFAULT_LINEAR[units])
    if not _is_num(lin) or lin < 0:
        errors.append("tolerance.linear: a number >= 0")
        lin = _DEFAULT_LINEAR[units]
    pos = tol.get("position", 2 * lin if lin > 0 else 2 * _DEFAULT_LINEAR[units])
    if not _is_num(pos) or pos <= 0:
        errors.append("tolerance.position: a number > 0 (diameter of the position zone)")
        pos = 2 * _DEFAULT_LINEAR[units]
    ang = tol.get("angular", 0.5)
    if not _is_num(ang) or ang < 0:
        errors.append("tolerance.angular: a number >= 0 (degrees)")
        ang = 0.5
    s["tolerance"] = {"linear": lin, "position": pos, "angular": ang}

    mat = s.get("material")
    if mat is not None:
        if isinstance(mat, str) and mat.strip():
            s["material"] = {"name": mat.strip(), "aliases": []}
        elif isinstance(mat, dict) and isinstance(mat.get("name"), str) and mat["name"].strip():
            al = mat.get("aliases", [])
            if not isinstance(al, list) or not all(isinstance(a, str) for a in al):
                errors.append("material.aliases: a list of strings")
                al = []
            s["material"] = {"name": mat["name"].strip(), "aliases": al}
        else:
            errors.append("material: a non-empty string or {name, aliases}")
            s["material"] = None

    env = s.get("envelope")
    if env is None:
        warnings.append("no envelope: overall size will not be checked")
    elif not isinstance(env, dict):
        errors.append("envelope: must be an object")
        s["envelope"] = None
    else:
        size = env.get("size")
        if size is not None and not (isinstance(size, list) and len(size) == 3 and all(_is_num(v) and v > 0 for v in size)):
            errors.append("envelope.size: [x, y, z], three positive numbers")
        if size is None and env.get("outer_diameter") is None:
            errors.append("envelope: give size and/or outer_diameter")
        if env.get("outer_diameter") is not None and not (_is_num(env["outer_diameter"]) and env["outer_diameter"] > 0):
            errors.append("envelope.outer_diameter: a positive number")
        errors += _tol_errors(env.get("tol"), "envelope.tol")
        env["any_orientation"] = bool(env.get("any_orientation", False))
        for k in env:
            if k not in ("size", "tol", "any_orientation", "outer_diameter"):
                warnings.append(f"envelope: unknown key '{k}' (ignored)")

    for key, field, dflt in (("mass", "value_g", 5.0), ("volume", "value", 2.0)):
        v = s.get(key)
        if v is None:
            continue
        if not isinstance(v, dict) or not (_is_num(v.get(field)) and v[field] > 0):
            errors.append(f"{key}: {{{field}: positive number, tol_pct}}")
            continue
        v.setdefault("tol_pct", dflt)
        if not (_is_num(v["tol_pct"]) and v["tol_pct"] > 0):
            errors.append(f"{key}.tol_pct: a positive number")
    if s.get("mass") is not None and s.get("material") is None:
        warnings.append("mass given without material: the mass depends on the material's density")
    s["strict"] = bool(s.get("strict", False))

    feats = s.get("features")
    if not isinstance(feats, list):
        errors.append("features: required, a list (may be empty)")
        feats = []
    ids: Dict[str, str] = {}
    for i, f in enumerate(feats):
        where = f"features[{i}]"
        if not isinstance(f, dict):
            errors.append(f"{where}: must be an object")
            continue
        fid = f.get("id")
        if not isinstance(fid, str) or not _ID_RE.match(fid):
            errors.append(f"{where}.id: required, letters/digits/_.- only")
        elif fid in ids:
            errors.append(f"{where}.id: duplicate id '{fid}'")
        else:
            ids[fid] = f.get("type")
            where = f"feature {fid}"
        ftype = f.get("type")
        if ftype not in FEATURE_TYPES:
            errors.append(f"{where}.type: one of {', '.join(FEATURE_TYPES)}")
            continue
        allowed, required = _FEAT_KEYS[ftype]
        for k in required:
            if k not in f:
                errors.append(f"{where}: '{k}' is required for a {ftype}")
        for k in f:
            if k not in allowed:
                warnings.append(f"{where}: unknown key '{k}' for a {ftype} (ignored)")
        errors += _feature_errors(f, ftype, where, units)
        # normalize
        f["tol"] = list(_tol_pair(f.get("tol"), (lin, lin))) if not _tol_errors(f.get("tol"), "") else [lin, lin]
        if not (_is_num(f.get("position_tol")) and f["position_tol"] > 0):
            f["position_tol"] = pos
        positions = f.get("positions")
        if isinstance(positions, list) and positions:
            if "count" in f and f["count"] != len(positions):
                errors.append(f"{where}: count {f['count']} but {len(positions)} positions")
            f["count"] = len(positions)
        else:
            f["positions"] = None
            f.setdefault("count", 1)
        if ftype == "pocket":
            f.setdefault("axis", "+z")
            f.setdefault("corner_radius", 0)
        if ftype == "thread":
            f.setdefault("internal", True)
            f["thread"] = parse_thread(f.get("designation"))
            if f["thread"] is None:
                warnings.append(f"{where}: designation '{f.get('designation')}' not understood; "
                                "diameter fit will be unverified")
        if ftype == "chamfer":
            f.setdefault("angle", 45)
    by_id = {f.get("id"): f for f in feats if isinstance(f, dict)}
    for i, f in enumerate(feats):
        if isinstance(f, dict) and f.get("type") == "thread" and f.get("on") is not None:
            target = ids.get(f["on"])
            if target is not None and "count" not in spec["features"][i] and not f.get("positions"):
                f["count"] = by_id[f["on"]].get("count", 1)   # threaded in every instance of its hole
            want = "hole" if f.get("internal", True) else "step"
            if target is None:
                errors.append(f"feature {f.get('id')}: on '{f['on']}' is not a feature id")
            elif target != want:
                errors.append(f"feature {f.get('id')}: an {'internal' if want == 'hole' else 'external'} thread "
                              f"must be on a {want}, '{f['on']}' is a {target}")
    s["features"] = feats
    valid = not errors
    return {"valid": valid, "errors": errors, "warnings": warnings, "spec": s if valid else None}


def _tol_errors(t, where) -> List[str]:
    if t is None:
        return []
    if _is_num(t) and t >= 0:
        return []
    if isinstance(t, dict) and set(t) <= {"plus", "minus"} and all(_is_num(t.get(k, 0)) and t.get(k, 0) >= 0
                                                                  for k in ("plus", "minus")):
        return []
    return [f"{where}: a number >= 0 or {{plus, minus}}"]


def _feature_errors(f: Dict, ftype: str, where: str, units: str) -> List[str]:
    e: List[str] = []

    def pos_num(k):
        if k in f and not (_is_num(f[k]) and f[k] > 0):
            e.append(f"{where}.{k}: a positive number")

    def depth(k="depth"):
        if k in f and f[k] != "thru" and not (_is_num(f[k]) and f[k] > 0):
            e.append(f"{where}.{k}: a positive number or \"thru\"")

    e += _tol_errors(f.get("tol"), f"{where}.tol")
    if "position_tol" in f:
        pos_num("position_tol")
    if "count" in f and not (isinstance(f["count"], int) and not isinstance(f["count"], bool) and f["count"] >= 1):
        e.append(f"{where}.count: an integer >= 1")
    if "axis" in f and _axis_vec(f["axis"]) is None:
        e.append(f"{where}.axis: x, y, z, +x ... -z, or [vx, vy, vz]")
    positions = f.get("positions")
    if positions is not None:
        if not isinstance(positions, list) or not positions or not all(
                isinstance(p, list) and len(p) in (2, 3) and all(_is_num(c) for c in p) for p in positions):
            e.append(f"{where}.positions: a non-empty list of [a, b] or [x, y, z]")
        elif any(len(p) == 2 for p in positions) and _axis_letter(f.get("axis")) is None:
            e.append(f"{where}.positions: 2D positions need axis x, y or z")
        elif ftype in ("chamfer", "fillet", "step"):
            e.append(f"{where}.positions: not supported for a {ftype}")
    if ftype == "hole":
        pos_num("diameter")
        depth()
        for k in ("cbore", "csink", "bolt_circle"):
            v = f.get(k)
            if v is None:
                continue
            if not isinstance(v, dict) or not (_is_num(v.get("diameter")) and v["diameter"] > 0):
                e.append(f"{where}.{k}: needs a positive diameter")
            elif _is_num(f.get("diameter")) and k in ("cbore", "csink") and v["diameter"] <= f["diameter"]:
                e.append(f"{where}.{k}.diameter must be bigger than the hole diameter")
        cb = f.get("cbore")
        if isinstance(cb, dict) and not (_is_num(cb.get("depth")) and cb["depth"] > 0):
            e.append(f"{where}.cbore.depth: a positive number")
        bc = f.get("bolt_circle")
        n = len(positions) if isinstance(positions, list) and positions else f.get("count", 1)
        if isinstance(bc, dict) and isinstance(n, int) and n < 3:
            e.append(f"{where}.bolt_circle: needs count >= 3")
    elif ftype == "slot":
        pos_num("width")
        pos_num("length")
        depth()
        if _is_num(f.get("width")) and _is_num(f.get("length")) and f["length"] <= f["width"]:
            e.append(f"{where}: length (end to end) must be greater than width")
    elif ftype == "pocket":
        pos_num("length")
        pos_num("width")
        depth()
        cr = f.get("corner_radius", 0)
        if not (_is_num(cr) and cr >= 0):
            e.append(f"{where}.corner_radius: a number >= 0")
        elif _is_num(f.get("width")) and _is_num(f.get("length")) and 2 * cr > min(f["width"], f["length"]) + _EPS:
            e.append(f"{where}.corner_radius: more than half the width")
        if "top" in f and not _is_num(f["top"]):
            e.append(f"{where}.top: a number")
    elif ftype == "step":
        pos_num("diameter")
        pos_num("length")
    elif ftype == "chamfer":
        pos_num("size")
        if "angle" in f and not (_is_num(f["angle"]) and 0 < f["angle"] < 90):
            e.append(f"{where}.angle: between 0 and 90 degrees")
    elif ftype == "fillet":
        pos_num("radius")
    elif ftype == "thread":
        if "designation" in f and not (isinstance(f["designation"], str) and f["designation"].strip()):
            e.append(f"{where}.designation: a non-empty string")
        depth()
        if "internal" in f and not isinstance(f["internal"], bool):
            e.append(f"{where}.internal: true or false")
    return e


def observations_needed(spec: Dict) -> List[str]:
    """Read-only tools whose results compare() can use for this spec, most useful first."""
    need = ["analyze_part", "list_features", "get_mass_properties"]
    feats = spec.get("features") or []
    types = {f.get("type") for f in feats if isinstance(f, dict)}
    if types & {"slot", "pocket"}:
        need.append("recognize_holes")
    if types & {"pocket", "step", "fillet", "chamfer"} or any(
            isinstance(f, dict) and f.get("type") == "thread" and f.get("internal") is False for f in feats):
        need.append("list_faces")
    return need


# ----------------------------------------------------------------------------------------------
# Observed data, normalized to spec units
# ----------------------------------------------------------------------------------------------
def _data(observed: Dict, name: str) -> Optional[Dict]:
    v = (observed or {}).get(name)
    if not isinstance(v, dict):
        return None
    if "success" in v:
        if not v.get("success"):
            return None
        return v.get("data") if isinstance(v.get("data"), dict) else None
    return v


class _Obs:
    """Observed facts in spec units (k = mm -> spec unit)."""

    def __init__(self, observed: Dict, units: str):
        self.units = units
        self.k = 1.0 / _TO_MM[units]
        self.sources = {n for n in OBSERVED_SOURCES if _data(observed, n) is not None}
        ap = _data(observed, "analyze_part")
        rh = _data(observed, "recognize_holes")
        mp = _data(observed, "get_mass_properties")
        imp = _data(observed, "import_step")
        lf = _data(observed, "list_faces")
        feats = _data(observed, "list_features")

        self.size = self.bmin = self.bmax = None
        self.size_src = None
        self.od = None
        if ap and isinstance(ap.get("size"), list):
            f = self._f(ap.get("unit"))
            self.size = [v * f for v in ap["size"]]
            if isinstance(ap.get("bbox_min"), list) and isinstance(ap.get("bbox_max"), list):
                self.bmin = [v * f for v in ap["bbox_min"]]
                self.bmax = [v * f for v in ap["bbox_max"]]
            if ap.get("outer_diameter") is not None:
                self.od = ap["outer_diameter"] * f
            self.size_src = "analyze_part"
        if mp and isinstance(mp.get("bounding_box"), dict):
            f = self._f(mp.get("unit"))
            bb = mp["bounding_box"]
            if self.size is None and isinstance(bb.get("size"), list):
                self.size, self.size_src = [v * f for v in bb["size"]], "get_mass_properties"
            if self.bmin is None and isinstance(bb.get("min"), list) and isinstance(bb.get("max"), list):
                self.bmin, self.bmax = [v * f for v in bb["min"]], [v * f for v in bb["max"]]
        if self.size is None and imp and isinstance(imp.get("size_mm"), list):
            self.size, self.size_src = [v * self.k for v in imp["size_mm"]], "import_step"

        self.material = mp.get("material") if mp else None
        self.mass_g = mp.get("mass_g") if mp else None
        self.volume = None
        if mp and mp.get("volume") is not None:
            self.volume = mp["volume"] * self._f(mp.get("unit")) ** 3
        elif imp and imp.get("volume_mm3") is not None:
            self.volume = imp["volume_mm3"] * self.k ** 3

        # holes: one entry per axis line
        self.holes: List[Dict] = []
        self.holes_src = None
        if ap and isinstance(ap.get("hole_groups"), list):
            f = self._f(ap.get("unit"))
            for gi, g in enumerate(ap["hole_groups"]):
                for c in g.get("centers") or []:
                    self.holes.append({
                        "dia": g["diameter"] * f, "axis": _unit(g.get("axis") or [0, 0, 1]),
                        "point": [v * f for v in c], "depth": (g.get("depth") or 0) * f,
                        "thru": g.get("thru"),
                        "cbore_dia": g["cbore_diameter"] * f if g.get("cbore_diameter") else None,
                        "cbore_depth": g["cbore_depth"] * f if g.get("cbore_depth") else None,
                        "group": gi, "bolt_circle": (g["bolt_circle_diameter"] * f
                                                     if g.get("bolt_circle_diameter") else None),
                        "used": None})
            self.holes_src = "analyze_part"
        hole_list = (rh or {}).get("holes") if rh else (imp or {}).get("holes") if imp else None
        if self.holes_src is None and isinstance(hole_list, list):
            self.holes = self._merge_coaxial([{
                "dia": h["diameter_mm"] * self.k, "axis": _unit(h.get("axis") or [0, 0, 1]),
                "point": [v * self.k for v in h.get("center_mm", [0, 0, 0])],
                "depth": (h.get("depth_mm") or 0) * self.k} for h in hole_list])
            self.holes_src = "recognize_holes" if rh else "import_step"

        # faces from list_faces (mm)
        self.faces: Optional[List[Dict]] = None
        if lf and isinstance(lf.get("faces"), list):
            self.faces = []
            for fc in lf["faces"]:
                d = {"kind": fc.get("kind"), "used": None,
                     "area": (fc.get("area_mm2") or 0) * self.k ** 2,
                     "point": [v * self.k for v in fc.get("point_mm", [0, 0, 0])]}
                if fc.get("normal") is not None:
                    d["normal"] = _unit(fc["normal"])
                if fc.get("diameter_mm") is not None:
                    d.update(dia=fc["diameter_mm"] * self.k, axis=_unit(fc.get("axis") or [0, 0, 1]),
                             center=[v * self.k for v in fc.get("center_mm", [0, 0, 0])],
                             length=(fc.get("length_mm") or 0) * self.k)
                self.faces.append(d)
        self.features: Optional[List[Dict]] = None
        if feats and isinstance(feats.get("features"), list):
            self.features = [{"name": str(x.get("name")), "type": str(x.get("type"))}
                             for x in feats["features"] if isinstance(x, dict)]

    def _f(self, unit) -> float:
        """factor from a tool's unit to spec units"""
        return _TO_MM.get(str(unit or "mm").lower(), 1.0) * self.k

    @staticmethod
    def _merge_coaxial(entries: List[Dict]) -> List[Dict]:
        lines: List[Dict] = []
        for e in sorted(entries, key=lambda e: e["dia"]):
            for ln in lines:
                if _parallel(ln["axis"], e["axis"], 0.1) and _line_dist(e["point"], ln["point"], ln["axis"]) < 1e-3:
                    ln["parts"].append(e)
                    break
            else:
                lines.append({"axis": e["axis"], "point": e["point"], "parts": [e]})
        out = []
        for ln in lines:
            ps = sorted(ln["parts"], key=lambda e: e["dia"])
            main = ps[0]
            cb = ps[-1] if len(ps) > 1 else None
            out.append({"dia": main["dia"], "axis": main["axis"], "point": main["point"],
                        "depth": sum(p["depth"] for p in ps), "thru": None,
                        "cbore_dia": cb["dia"] if cb else None, "cbore_depth": cb["depth"] if cb else None,
                        "group": None, "bolt_circle": None, "used": None})
        return out

    # ------------------------------------------------------------------
    def extent(self, axis) -> Optional[float]:
        """Part length along a direction (bounding box)."""
        a = _unit(axis)
        if self.bmin is not None:
            cs = [[x, y, z] for x in (self.bmin[0], self.bmax[0]) for y in (self.bmin[1], self.bmax[1])
                  for z in (self.bmin[2], self.bmax[2])]
            ps = [_dot(c, a) for c in cs]
            return max(ps) - min(ps)
        if self.size is not None:
            return sum(abs(a[i]) * self.size[i] for i in range(3)) if _axis_letter(a) else None
        return None

    def top(self, axis) -> Optional[float]:
        if self.bmin is None:
            return None
        a = _unit(axis)
        cs = [[x, y, z] for x in (self.bmin[0], self.bmax[0]) for y in (self.bmin[1], self.bmax[1])
              for z in (self.bmin[2], self.bmax[2])]
        return max(_dot(c, a) for c in cs)

    def datum_offset(self, datum: str) -> Optional[List[float]]:
        if datum == "origin":
            return [0.0, 0.0, 0.0]
        if self.bmin is None:
            return None
        if datum == "bbox_min":
            return list(self.bmin)
        return [(a + b) / 2 for a, b in zip(self.bmin, self.bmax)]

    def thru(self, h: Dict, tol: float) -> Optional[bool]:
        if h.get("thru") is not None:
            return bool(h["thru"])
        ext = self.extent(h["axis"])
        if ext is None:
            return None
        return True if h["depth"] >= ext - tol - _EPS else None


# ----------------------------------------------------------------------------------------------
# compare
# ----------------------------------------------------------------------------------------------
class _Report:
    def __init__(self):
        self.reqs: List[Dict] = []
        self.missing: set = set()

    def add(self, fid: str, check: str, status: str, expected=None, observed=None, deviation=None,
            tol=None, source=None, note=None, need=None):
        r = {"id": f"{fid}.{check}", "feature": fid, "check": check, "status": status}
        for k, v in (("expected", expected), ("observed", observed), ("deviation", deviation), ("tol", tol),
                     ("source", source), ("note", note)):
            if v is not None:
                r[k] = _round_any(v)
        self.reqs.append(r)
        if status == "unverified" and need:
            self.missing.update([need] if isinstance(need, str) else need)
        return r

    def dim(self, fid, check, observed, nominal, tol, source, note=None):
        ok, dev = _check_dim(observed, nominal, tol)
        return self.add(fid, check, "met" if ok else "missed", nominal, observed, dev, _band(tol), source, note)


def _round_any(v):
    if isinstance(v, float):
        return round(v, 5)
    if isinstance(v, list):
        return [_round_any(x) for x in v]
    if isinstance(v, dict):
        return {k: _round_any(x) for k, x in v.items()}
    return v


def _spec_points(f: Dict, offset: List[float]) -> List[List[float]]:
    """Spec positions as 3D model points."""
    letter = _axis_letter(f.get("axis"))
    out = []
    for p in f["positions"]:
        if len(p) == 3:
            q = list(p)
        else:
            q = [0.0, 0.0, 0.0]
            i, j = _PLANE[letter]
            q[i], q[j] = p[0], p[1]
        out.append(_add(q, offset))
    return out


def _assign(points: List[List[float]], cands: List[Dict], axis_of, point_of) -> List[Tuple[int, Optional[int], float]]:
    """Greedy nearest assignment of spec points to candidates (by distance to the candidate axis line).
    Returns [(point index, candidate index or None, distance)]."""
    pairs = sorted((_line_dist(p, point_of(c), axis_of(c)), i, j)
                   for i, p in enumerate(points) for j, c in enumerate(cands))
    done_p, done_c, out = set(), set(), {}
    for d, i, j in pairs:
        if i in done_p or j in done_c:
            continue
        done_p.add(i)
        done_c.add(j)
        out[i] = (i, j, d)
    return [out.get(i, (i, None, math.inf)) for i in range(len(points))]


def _material_match(spec_mat: Dict, observed: Optional[str]) -> bool:
    if not observed or observed.strip().lower() in ("<not specified>", "not specified", ""):
        return False

    def n(s):
        return re.sub(r"[^a-z0-9]", "", s.lower())

    o = n(observed)
    for name in [spec_mat["name"]] + list(spec_mat.get("aliases") or []):
        m = n(name)
        # the observed name may be more specific than the spec ("6061-T6" for "6061"), never less:
        # "Steel" must not pass for "316 Stainless Steel"
        if m and (m == o or m in o):
            return True
    return False


def compare(spec: Dict, observed: Dict) -> Dict[str, Any]:
    """Check observed tool output against a spec. See docs/SPEC_SCHEMA.md for the result shape."""
    v = validate_spec(spec)
    if not v["valid"]:
        return {"valid": False, "errors": v["errors"], "warnings": v["warnings"], "score_pct": None,
                "requirements": [], "features": {}}
    s = v["spec"]
    obs = _Obs(observed or {}, s["units"])
    rep = _Report()
    lin = s["tolerance"]["linear"]
    ang = s["tolerance"]["angular"]
    offset = obs.datum_offset(s["datum"])

    _check_part(s, obs, rep)
    feats = s["features"]
    by_id = {f["id"]: f for f in feats}
    matched: Dict[str, List[Dict]] = {}

    # holes with positions first, so they claim their own holes before count-only features
    for f in sorted([f for f in feats if f["type"] == "hole"], key=lambda f: f["positions"] is None):
        matched[f["id"]] = _check_hole(f, obs, rep, offset, ang)
    for f in feats:
        if f["type"] == "slot":
            _check_slot(f, obs, rep, offset, ang)
    for f in feats:
        if f["type"] == "pocket":
            _check_pocket(f, obs, rep, offset, ang)
    for f in feats:
        if f["type"] == "step":
            matched[f["id"]] = _check_step(f, obs, rep, ang)
    for f in feats:
        if f["type"] == "thread":
            _check_thread(f, obs, rep, offset, ang, matched, by_id)
    for f in feats:
        if f["type"] == "fillet":
            _check_fillet(f, obs, rep)
        elif f["type"] == "chamfer":
            _check_chamfer(f, obs, rep)

    # holes nothing accounts for
    extras = []
    fillet_dias = [2 * f["radius"] for f in feats if f["type"] == "fillet"]
    for h in obs.holes:
        if h["used"] is None and not any(abs(h["dia"] - d) <= lin + _EPS for d in fillet_dias):
            extras.append({"diameter": _r(h["dia"]), "axis": [_r(a) for a in h["axis"]],
                           "point": [_r(c) for c in h["point"]], "depth": _r(h["depth"])})
    if s["strict"]:
        if obs.holes_src is None:
            rep.add("part", "no_extra_holes", "unverified", need="analyze_part")
        else:
            rep.add("part", "no_extra_holes", "met" if not extras else "missed", 0, len(extras),
                    source=obs.holes_src, note="holes not in the spec" if extras else None)

    met = sum(r["status"] == "met" for r in rep.reqs)
    missed = sum(r["status"] == "missed" for r in rep.reqs)
    unv = sum(r["status"] == "unverified" for r in rep.reqs)
    total = len(rep.reqs)
    feat_out: Dict[str, Dict] = {}
    for fid in ["part", "envelope"] + [f["id"] for f in feats]:
        rs = [r for r in rep.reqs if r["feature"] == fid]
        if not rs:
            continue
        m = sum(r["status"] == "met" for r in rs)
        x = sum(r["status"] == "missed" for r in rs)
        u = len(rs) - m - x
        st = "unverified" if m + x == 0 else "met" if x == 0 and u == 0 else "missed" if m == 0 \
            else "partial" if x else "met"
        if st == "met" and u:
            st = "partial"
        feat_out[fid] = {"type": by_id[fid]["type"] if fid in by_id else fid, "status": st,
                         "met": m, "missed": x, "unverified": u,
                         "diffs": [r for r in rs if r["status"] != "met"]}
    decided = met + missed
    return {
        "valid": True,
        "name": s["name"], "units": s["units"],
        "score_pct": round(100.0 * met / decided, 1) if decided else None,
        "coverage_pct": round(100.0 * decided / total, 1) if total else None,
        # nothing verified is not a pass (an empty observation used to report passed=True)
        "passed": missed == 0 and (decided > 0 or total == 0), "complete": missed == 0 and unv == 0,
        "met": met, "missed": missed, "unverified": unv, "total": total,
        "requirements": rep.reqs,
        "features": feat_out,
        "unexpected_holes": extras,
        "missing_observations": [n for n in OBSERVED_SOURCES if n in rep.missing and n not in obs.sources],
        "sources": sorted(obs.sources),
        "errors": [], "warnings": v["warnings"],
    }


def _check_part(s: Dict, obs: _Obs, rep: _Report) -> None:
    env = s.get("envelope")
    lin = s["tolerance"]["linear"]
    if env:
        tol = _tol_pair(env.get("tol"), (lin, lin))
        if env.get("size"):
            if obs.size is None:
                rep.add("envelope", "size", "unverified", env["size"], need="analyze_part")
            elif env.get("any_orientation"):
                for i, (o, n) in enumerate(zip(sorted(obs.size), sorted(env["size"]))):
                    rep.dim("envelope", f"size[{i}]", o, n, tol, obs.size_src, "sorted sizes")
            else:
                for i, ax in enumerate("xyz"):
                    rep.dim("envelope", ax, obs.size[i], env["size"][i], tol, obs.size_src)
        if env.get("outer_diameter"):
            od = obs.od
            src = "analyze_part"
            if od is None and obs.faces is not None:
                cyl = [f["dia"] for f in obs.faces if f["kind"] == "cylinder"]
                od, src = (max(cyl) if cyl else None), "list_faces"
            if od is None:
                rep.add("envelope", "outer_diameter", "unverified", env["outer_diameter"],
                        need=["analyze_part", "list_faces"])
            else:
                rep.dim("envelope", "outer_diameter", od, env["outer_diameter"], tol, src)
    mat = s.get("material")
    if mat:
        if "get_mass_properties" not in obs.sources:
            rep.add("part", "material", "unverified", mat["name"], need="get_mass_properties")
        else:
            rep.add("part", "material", "met" if _material_match(mat, obs.material) else "missed",
                    mat["name"], obs.material, source="get_mass_properties")
    for key, field, have, src in (("mass", "value_g", obs.mass_g, "get_mass_properties"),
                                  ("volume", "value", obs.volume, "get_mass_properties")):
        m = s.get(key)
        if not m:
            continue
        if have is None:
            rep.add("part", key, "unverified", m[field], need="get_mass_properties")
            continue
        t = m[field] * m["tol_pct"] / 100.0
        rep.dim("part", key, have, m[field], (t, t), src, f"±{m['tol_pct']}%")


def _need_holes(obs: _Obs) -> List[str]:
    return ["analyze_part", "recognize_holes"]


def _check_hole(f: Dict, obs: _Obs, rep: _Report, offset, ang) -> List[Dict]:
    fid, tol = f["id"], tuple(f["tol"])
    src = obs.holes_src
    if src is None:
        rep.add(fid, "diameter", "unverified", f["diameter"], need=_need_holes(obs))
        return []
    ax = _axis_vec(f.get("axis"))
    pool = [h for h in obs.holes if h["used"] is None and (ax is None or _parallel(h["axis"], ax, ang))]
    cands = [h for h in pool if _check_dim(h["dia"], f["diameter"], tol)[0]]
    if not cands:
        near = min(pool, key=lambda h: abs(h["dia"] - f["diameter"]), default=None)
        rep.add(fid, "diameter", "missed", f["diameter"], _r(near["dia"]) if near else None,
                (near["dia"] - f["diameter"]) if near else None, _band(tol), src,
                "no hole of this diameter" + ("" if ax is None else " on this axis"))
        rep.add(fid, "count", "missed", f["count"], 0, source=src)
        return []

    chosen: List[Dict] = []
    if f["positions"] is not None:
        if offset is None:
            for i in range(f["count"]):
                rep.add(fid, f"position[{i}]", "unverified", f["positions"][i], need="analyze_part",
                        note="datum needs the bounding box")
            chosen = sorted(cands, key=lambda h: abs(h["dia"] - f["diameter"]))[:f["count"]]
        else:
            pts = _spec_points(f, offset)
            for i, j, d in _assign(pts, cands, lambda c: c["axis"], lambda c: c["point"]):
                if j is None:
                    rep.add(fid, f"position[{i}]", "missed", f["positions"][i], None, None,
                            [0, f["position_tol"]], src, "no hole left for this position")
                    continue
                ok = 2 * d <= f["position_tol"] + _EPS
                rep.add(fid, f"position[{i}]", "met" if ok else "missed", f["positions"][i],
                        _obs_pos(cands[j]["point"], offset, f), 2 * d, [0, f["position_tol"]], src,
                        "deviation is the position-zone diameter (2 x offset)")
                if ok:
                    chosen.append(cands[j])
            if len(chosen) < f["count"]:  # holes that exist but are out of position still count
                rest = [c for c in cands if c not in chosen]
                chosen += rest[:f["count"] - len(chosen)]
    else:
        chosen = sorted(cands, key=lambda h: abs(h["dia"] - f["diameter"]))[:f["count"]]
    for h in chosen:
        h["used"] = fid

    worst = max(chosen, key=lambda h: abs(h["dia"] - f["diameter"]))
    rep.dim(fid, "diameter", worst["dia"], f["diameter"], tol, src)
    rep.add(fid, "count", "met" if len(chosen) >= f["count"] else "missed", f["count"], len(chosen),
            source=src, note=f"{len(cands)} hole(s) of this diameter" if len(cands) != f["count"] else None)

    # depth
    if f["depth"] == "thru":
        states = [obs.thru(h, tol[1]) for h in chosen]
        if all(x is True for x in states):
            rep.add(fid, "depth", "met", "thru", "thru", source=src)
        elif any(x is False for x in states):
            rep.add(fid, "depth", "missed", "thru", "blind " + str(_r(min(h["depth"] for h in chosen))), source=src)
        else:
            rep.add(fid, "depth", "unverified", "thru", _r(min(h["depth"] for h in chosen)), source=src,
                    note="shorter than the part; may be thru a thinner section", need="analyze_part")
    else:
        if any(h.get("thru") is True for h in chosen) and obs.holes_src == "analyze_part":
            rep.add(fid, "depth", "missed", f["depth"], "thru", source=src)
        else:
            full = [h["depth"] - (h["cbore_depth"] or 0) for h in chosen]
            w = max(full, key=lambda d: abs(d - f["depth"]))
            rep.dim(fid, "depth", w, f["depth"], tol, src, "depth of the full diameter")

    cb = f.get("cbore")
    if cb:
        cds = [h["cbore_dia"] for h in chosen]
        if any(c is None for c in cds):
            rep.add(fid, "cbore.diameter", "missed", cb["diameter"], None, source=src, note="no counterbore")
            rep.add(fid, "cbore.depth", "missed", cb["depth"], None, source=src)
        else:
            w = max(chosen, key=lambda h: abs(h["cbore_dia"] - cb["diameter"]))
            rep.dim(fid, "cbore.diameter", w["cbore_dia"], cb["diameter"], tol, src)
            w = max(chosen, key=lambda h: abs(h["cbore_depth"] - cb["depth"]))
            rep.dim(fid, "cbore.depth", w["cbore_depth"], cb["depth"], tol, src)
    elif any(h["cbore_dia"] for h in chosen):
        rep.add(fid, "cbore", "missed", None, _r(next(h["cbore_dia"] for h in chosen if h["cbore_dia"])),
                source=src, note="counterbore in the model but not in the spec")
    if f.get("csink"):
        rep.add(fid, "csink", "unverified", f["csink"], note="countersinks are not read yet")
    bc = f.get("bolt_circle")
    if bc:
        if len(chosen) < 3:
            rep.add(fid, "bolt_circle", "missed", bc["diameter"], None, source=src, note="fewer than 3 holes")
        else:
            a = chosen[0]["axis"]
            c = _circle_center([h["point"] for h in chosen], a)
            rs = [_line_dist(c, h["point"], a) for h in chosen]
            obs_d = 2 * sum(rs) / len(rs)
            if max(rs) - min(rs) > tol[1]:
                rep.add(fid, "bolt_circle", "missed", bc["diameter"], _r(obs_d), source=src,
                        note="holes not on one circle")
            else:
                rep.dim(fid, "bolt_circle", obs_d, bc["diameter"], tol, src)
    return chosen


def _obs_pos(point: List[float], offset: List[float], f: Dict) -> List[float]:
    """An observed axis point in the spec's frame (2D when the spec uses 2D positions)."""
    q = _sub(point, offset)
    letter = _axis_letter(f.get("axis"))
    if f["positions"] and len(f["positions"][0]) == 2 and letter:
        i, j = _PLANE[letter]
        return [_r(q[i]), _r(q[j])]
    return [_r(x) for x in q]


def _check_slot(f: Dict, obs: _Obs, rep: _Report, offset, ang) -> None:
    fid, tol = f["id"], tuple(f["tol"])
    src = obs.holes_src
    if src is None:
        rep.add(fid, "width", "unverified", f["width"], need=["recognize_holes"])
        return
    ax = _axis_vec(f.get("axis"))
    arcs = [h for h in obs.holes if h["used"] is None and (ax is None or _parallel(h["axis"], ax, ang))
            and _check_dim(h["dia"], f["width"], tol)[0]]
    span = f["length"] - f["width"]
    pairs = []
    for i in range(len(arcs)):
        for j in range(i + 1, len(arcs)):
            a, b = arcs[i], arcs[j]
            if not _parallel(a["axis"], b["axis"], ang):
                continue
            d = _line_dist(b["point"], a["point"], a["axis"])
            if _check_dim(d, span, tol)[0]:
                mid = _scale(_add(a["point"], b["point"]), 0.5)
                pairs.append({"a": a, "b": b, "span": d, "mid": mid, "axis": a["axis"]})
    chosen: List[Dict] = []
    if f["positions"] is not None and offset is not None and pairs:
        pts = _spec_points(f, offset)
        for i, j, d in _assign(pts, pairs, lambda c: c["axis"], lambda c: c["mid"]):
            if j is None:
                rep.add(fid, f"position[{i}]", "missed", f["positions"][i], source=src, note="no slot left")
                continue
            ok = 2 * d <= f["position_tol"] + _EPS
            rep.add(fid, f"position[{i}]", "met" if ok else "missed", f["positions"][i],
                    _obs_pos(pairs[j]["mid"], offset, f), 2 * d, [0, f["position_tol"]], src)
            chosen.append(pairs[j])
    else:
        used = set()
        for p in pairs:
            if id(p["a"]) in used or id(p["b"]) in used:
                continue
            chosen.append(p)
            used.update((id(p["a"]), id(p["b"])))
            if len(chosen) >= f["count"]:
                break
        if f["positions"] is not None:
            for i in range(f["count"]):
                rep.add(fid, f"position[{i}]", "missed" if not pairs else "unverified", f["positions"][i],
                        source=src, need="analyze_part")
    for p in chosen:
        p["a"]["used"] = p["b"]["used"] = fid
    if not chosen:
        rep.add(fid, "width", "missed" if not arcs else "met", f["width"],
                _r(arcs[0]["dia"]) if arcs else None, source=src,
                note="no round ends of this width" if not arcs else "ends found but not the right distance apart")
        rep.add(fid, "length", "missed", f["length"], None, source=src)
        rep.add(fid, "count", "missed", f["count"], 0, source=src)
        return
    ends = [h for p in chosen for h in (p["a"], p["b"])]
    w = max(ends, key=lambda h: abs(h["dia"] - f["width"]))
    rep.dim(fid, "width", w["dia"], f["width"], tol, src, "from the end arcs")
    w = max(chosen, key=lambda p: abs(p["span"] + p["a"]["dia"] - f["length"]))
    rep.dim(fid, "length", w["span"] + (w["a"]["dia"] + w["b"]["dia"]) / 2, f["length"], tol, src)
    rep.add(fid, "count", "met" if len(chosen) >= f["count"] else "missed", f["count"], len(chosen), source=src)
    if f["depth"] == "thru":
        ok = [obs.extent(h["axis"]) for h in ends]
        if any(e is None for e in ok):
            rep.add(fid, "depth", "unverified", "thru", _r(min(h["depth"] for h in ends)), source=src,
                    need="analyze_part")
        elif all(h["depth"] >= e - tol[1] - _EPS for h, e in zip(ends, ok)):
            rep.add(fid, "depth", "met", "thru", "thru", source=src)
        else:
            rep.add(fid, "depth", "unverified", "thru", _r(min(h["depth"] for h in ends)), source=src,
                    note="shorter than the part; may be thru a thinner section")
    else:
        w = max(ends, key=lambda h: abs(h["depth"] - f["depth"]))
        rep.dim(fid, "depth", w["depth"], f["depth"], tol, src, "from the end arcs")


def _check_pocket(f: Dict, obs: _Obs, rep: _Report, offset, ang) -> None:
    fid, tol = f["id"], tuple(f["tol"])
    ax = _axis_vec(f["axis"])
    r = f.get("corner_radius") or 0
    L, W = max(f["length"], f["width"]), min(f["length"], f["width"])
    pts = _spec_points(f, offset) if f["positions"] is not None and offset is not None else [None] * f["count"]
    if f["positions"] is not None and offset is None:
        for i in range(f["count"]):
            rep.add(fid, f"position[{i}]", "unverified",
                    f["positions"][i], need="analyze_part")
    top = f.get("top")
    if top is None:
        top = obs.top(ax)
    found = 0
    for inst, p in enumerate(pts):
        sfx = "" if len(pts) == 1 else f"[{inst}]"
        center = None
        # floor
        if f["depth"] != "thru":
            if obs.faces is None:
                rep.add(fid, "depth" + sfx, "unverified", f["depth"], need="list_faces")
            else:
                floors = [fc for fc in obs.faces if fc["kind"] == "plane" and fc["used"] is None
                          and fc.get("normal") and _dot(fc["normal"], ax) > math.cos(math.radians(max(ang, 0.01)))]
                area0 = L * W - (4 - math.pi) * r * r
                if top is not None:
                    floors = [fc for fc in floors if abs((top - _dot(fc["point"], ax)) - f["depth"]) <= 0.5 * f["depth"]]
                if p is not None:
                    floors.sort(key=lambda fc: _line_dist(fc["point"], p, ax))
                else:
                    floors.sort(key=lambda fc: abs(fc["area"] - area0))
                if not floors:
                    rep.add(fid, "depth" + sfx, "missed", f["depth"], None, source="list_faces",
                            note="no floor face facing " + str(f["axis"]))
                else:
                    fl = floors[0]
                    fl["used"] = fid
                    found += 1
                    center = fl["point"]
                    if top is None:
                        rep.add(fid, "depth" + sfx, "unverified", f["depth"], need="analyze_part",
                                note="top face level unknown")
                    else:
                        rep.dim(fid, "depth" + sfx, top - _dot(fl["point"], ax), f["depth"], tol, "list_faces")
                    at = (L + W) * max(tol) + 1e-9
                    rep.dim(fid, "floor_area" + sfx, fl["area"], area0, (at, at), "list_faces",
                            "an island or extra cut in the floor also changes the area")
        # corners
        if r > 0:
            if obs.holes_src is None:
                rep.add(fid, "corner_radius" + sfx, "unverified", r, need="recognize_holes")
            else:
                arcs = [h for h in obs.holes if h["used"] is None and _parallel(h["axis"], ax, ang)
                        and _check_dim(h["dia"], 2 * r, (2 * tol[0], 2 * tol[1]))[0]]
                ref = p or center
                if ref is not None:
                    half = math.hypot(L - 2 * r, W - 2 * r) / 2
                    arcs = [h for h in arcs if abs(_line_dist(h["point"], ref, ax) - half) <= 2 * max(tol) + 0.01 * half]
                arcs = arcs[:4]
                if len(arcs) < 4:
                    rep.add(fid, "corner_radius" + sfx, "missed", r, len(arcs), source=obs.holes_src,
                            note=f"{len(arcs)} of 4 corner arcs found")
                else:
                    for h in arcs:
                        h["used"] = fid
                    found += 0 if center else 1
                    w = max(arcs, key=lambda h: abs(h["dia"] / 2 - r))
                    rep.dim(fid, "corner_radius" + sfx, w["dia"] / 2, r, tol, obs.holes_src)
                    c = _scale([sum(h["point"][i] for h in arcs) for i in range(3)], 0.25)
                    # corner-centre rectangle: shortest pair distance is one side, longest the diagonal
                    ds = sorted(_line_dist(a["point"], b["point"], ax) for a in arcs for b in arcs if a is not b)
                    side_a, diag = ds[0], ds[-1]
                    side_b = math.sqrt(max(diag * diag - side_a * side_a, 0))
                    ow, ol = sorted([side_a + 2 * r, side_b + 2 * r])
                    rep.dim(fid, "length" + sfx, ol, L, tol, obs.holes_src, "from the corner arcs")
                    rep.dim(fid, "width" + sfx, ow, W, tol, obs.holes_src, "from the corner arcs")
                    if center is None:
                        center = c
                    if f["depth"] != "thru":
                        dw = max(arcs, key=lambda h: abs(h["depth"] - f["depth"]))
                        if obs.faces is None:
                            rep.dim(fid, "depth" + sfx + ".arcs", dw["depth"], f["depth"], tol, obs.holes_src,
                                    "from the corner arcs")
                    else:
                        exts = [obs.extent(h["axis"]) for h in arcs]
                        if None in exts:
                            rep.add(fid, "depth" + sfx, "unverified", "thru", need="analyze_part")
                        else:
                            ok = all(h["depth"] >= e - tol[1] - _EPS for h, e in zip(arcs, exts))
                            rep.add(fid, "depth" + sfx, "met" if ok else "missed", "thru",
                                    "thru" if ok else _r(min(h["depth"] for h in arcs)), source=obs.holes_src)
        elif f["depth"] == "thru":
            rep.add(fid, "depth" + sfx, "unverified", "thru", note="a sharp-cornered thru pocket is not read yet")
        if p is not None:
            if center is None:
                rep.add(fid, f"position[{inst}]", "missed" if obs.faces is not None else "unverified",
                        f["positions"][inst], need="list_faces")
            else:
                d = _line_dist(center, p, ax)
                rep.add(fid, f"position[{inst}]", "met" if 2 * d <= f["position_tol"] + _EPS else "missed",
                        f["positions"][inst], _obs_pos(center, offset, f), 2 * d, [0, f["position_tol"]],
                        "list_faces" if obs.faces is not None else obs.holes_src)
    if f["count"] > 1 and (obs.faces is not None or obs.holes_src):
        rep.add(fid, "count", "met" if found >= f["count"] else "missed", f["count"], found)


def _check_step(f: Dict, obs: _Obs, rep: _Report, ang) -> List[Dict]:
    fid, tol = f["id"], tuple(f["tol"])
    ax = _axis_vec(f.get("axis"))
    if obs.faces is None:
        if obs.od is not None and _check_dim(obs.od, f["diameter"], tol)[0]:
            rep.dim(fid, "diameter", obs.od, f["diameter"], tol, "analyze_part", "matches the outer diameter")
            rep.add(fid, "length", "unverified", f["length"], need="list_faces")
            return [{"dia": obs.od}]
        rep.add(fid, "diameter", "unverified", f["diameter"], need="list_faces")
        return []
    # one entry per axis line + diameter (a face split in two keeps the longer length)
    cyls: List[Dict] = []
    for fc in obs.faces:
        if fc["kind"] != "cylinder" or fc["used"] is not None or "dia" not in fc:
            continue
        if ax is not None and not _parallel(fc["axis"], ax, ang):
            continue
        for c in cyls:
            if abs(c["dia"] - fc["dia"]) < 1e-6 and _parallel(c["axis"], fc["axis"], 0.1) \
                    and _line_dist(fc["center"], c["center"], c["axis"]) < 1e-3 \
                    and abs(_dot(_sub(fc["point"], c["point"]), c["axis"])) < max(c["length"], fc["length"]) / 2 + 1e-6:
                c["faces"].append(fc)
                c["length"] = max(c["length"], fc["length"])
                break
        else:
            cyls.append({"dia": fc["dia"], "axis": fc["axis"], "center": fc["center"], "point": fc["point"],
                         "length": fc["length"], "faces": [fc]})
    cands = [c for c in cyls if _check_dim(c["dia"], f["diameter"], tol)[0]]
    if not cands:
        near = min(cyls, key=lambda c: abs(c["dia"] - f["diameter"]), default=None)
        rep.add(fid, "diameter", "missed", f["diameter"], _r(near["dia"]) if near else None,
                (near["dia"] - f["diameter"]) if near else None, _band(tol), "list_faces",
                "no outside cylinder of this diameter")
        rep.add(fid, "length", "missed", f["length"], None, source="list_faces")
        return []
    cands.sort(key=lambda c: abs(c["length"] - f["length"]))
    chosen = cands[:f["count"]]
    for c in chosen:
        for fc in c["faces"]:
            fc["used"] = fid
    w = max(chosen, key=lambda c: abs(c["dia"] - f["diameter"]))
    rep.dim(fid, "diameter", w["dia"], f["diameter"], tol, "list_faces")
    w = max(chosen, key=lambda c: abs(c["length"] - f["length"]))
    rep.dim(fid, "length", w["length"], f["length"], tol, "list_faces")
    if f["count"] > 1:
        rep.add(fid, "count", "met" if len(chosen) >= f["count"] else "missed", f["count"], len(chosen),
                source="list_faces")
    return chosen


def _check_thread(f: Dict, obs: _Obs, rep: _Report, offset, ang, matched: Dict, by_id: Dict) -> None:
    fid = f["id"]
    th = f.get("thread")
    internal = f.get("internal", True)
    # presence in the feature tree
    if obs.features is None:
        rep.add(fid, "present", "unverified", "thread feature", need="list_features")
    else:
        types = [x["type"] for x in obs.features]
        if any("thread" in t.lower() for t in types):
            rep.add(fid, "present", "met", "thread feature",
                    next(t for t in types if "thread" in t.lower()), source="list_features")
        elif internal and any(t in ("HoleWzd", "AdvHoleWzd") for t in types):
            rep.add(fid, "present", "unverified", "thread feature", "HoleWzd", source="list_features",
                    note="Hole Wizard feature found; whether it is tapped is not readable")
        else:
            rep.add(fid, "present", "missed", "thread feature", None, source="list_features",
                    note="no thread or cosmetic thread feature in the tree")
    rep.add(fid, "depth", "unverified", f["depth"], note="thread length is not readable from the model")
    if th is None:
        rep.add(fid, "diameter_fit", "unverified", f["designation"], note="designation not understood")
        return
    D, P = th["major_mm"] / _TO_MM[obs.units], th["pitch_mm"] / _TO_MM[obs.units]
    lin = f["tol"]
    lo, hi = (D - 1.25 * P - lin[0], D - 0.75 * P + lin[1]) if internal else (D - 0.25 * P - lin[0], D + lin[1])
    note = (f"tap drill to minor diameter for {f['designation']}" if internal
            else f"major diameter for {f['designation']}")
    src = obs.holes_src if internal else "list_faces"
    if f.get("on"):
        targets = matched.get(f["on"]) or []
        if not targets:
            rep.add(fid, "diameter_fit", "unverified" if (src is None or (not internal and obs.faces is None))
                    else "missed", f"{_r(lo)}..{_r(hi)}", note=f"{f['on']} was not found",
                    need=["analyze_part", "recognize_holes"] if internal else "list_faces")
            return
        dias = [t["dia"] for t in targets]
        bad = [d for d in dias if not (lo - _EPS <= d <= hi + _EPS)]
        rep.add(fid, "diameter_fit", "missed" if bad else "met", [_r(lo), _r(hi)],
                _r(bad[0] if bad else dias[0]), source=src or "analyze_part", note=note)
        if f["count"] > 1 or len(targets) != f["count"]:
            rep.add(fid, "count", "met" if len(targets) >= f["count"] else "missed", f["count"], len(targets),
                    source=src)
        return
    if internal:
        if obs.holes_src is None:
            rep.add(fid, "diameter_fit", "unverified", [_r(lo), _r(hi)], need=["analyze_part", "recognize_holes"])
            return
        ax = _axis_vec(f.get("axis"))
        # a thread can sit in a hole another feature already claimed (a plain 'hole' spec for the drill)
        cands = [h for h in obs.holes if (ax is None or _parallel(h["axis"], ax, ang))
                 and lo - _EPS <= h["dia"] <= hi + _EPS]
        cands.sort(key=lambda h: h["used"] is not None)
        if not cands:
            rep.add(fid, "diameter_fit", "missed", [_r(lo), _r(hi)], None, source=src, note="no hole fits " + note)
            rep.add(fid, "count", "missed", f["count"], 0, source=src)
            return
        chosen = []
        if f["positions"] is not None and offset is not None:
            pts = _spec_points(f, offset)
            for i, j, d in _assign(pts, cands, lambda c: c["axis"], lambda c: c["point"]):
                if j is None:
                    rep.add(fid, f"position[{i}]", "missed", f["positions"][i], source=src)
                    continue
                ok = 2 * d <= f["position_tol"] + _EPS
                rep.add(fid, f"position[{i}]", "met" if ok else "missed", f["positions"][i],
                        _obs_pos(cands[j]["point"], offset, f), 2 * d, [0, f["position_tol"]], src)
                chosen.append(cands[j])
        else:
            chosen = cands[:f["count"]]
        for h in chosen:
            if h["used"] is None:
                h["used"] = fid
        rep.add(fid, "diameter_fit", "met", [_r(lo), _r(hi)], _r(chosen[0]["dia"]) if chosen else None,
                source=src, note=note)
        rep.add(fid, "count", "met" if len(chosen) >= f["count"] else "missed", f["count"], len(chosen), source=src)
    else:
        if obs.faces is None:
            rep.add(fid, "diameter_fit", "unverified", [_r(lo), _r(hi)], need="list_faces")
            return
        cyl = [fc for fc in obs.faces if fc["kind"] == "cylinder" and "dia" in fc and lo - _EPS <= fc["dia"] <= hi + _EPS]
        rep.add(fid, "diameter_fit", "met" if cyl else "missed", [_r(lo), _r(hi)],
                _r(cyl[0]["dia"]) if cyl else None, source="list_faces", note=note)


def _check_fillet(f: Dict, obs: _Obs, rep: _Report) -> None:
    fid, tol = f["id"], tuple(f["tol"])
    if obs.faces is None:
        rep.add(fid, "radius", "unverified", f["radius"], need="list_faces")
        return
    used_lines = [h for h in obs.holes if h["used"] is not None]
    faces = []
    for fc in obs.faces:
        if fc["kind"] not in ("hole", "cylinder") or "dia" not in fc or fc["used"] is not None:
            continue
        if not _check_dim(fc["dia"] / 2, f["radius"], tol)[0]:
            continue
        if fc["kind"] == "hole" and any(_parallel(h["axis"], fc["axis"], 0.1)
                                        and _line_dist(fc["center"], h["point"], h["axis"]) < 1e-3
                                        for h in used_lines):
            continue  # that is a hole, not a fillet
        faces.append(fc)
    for fc in faces:
        fc["used"] = fid
    note = None
    if obs.features is not None and not any("fillet" in x["type"].lower() for x in obs.features):
        note = "no Fillet feature in the tree (sketch fillets count)"
    if not faces:
        rep.add(fid, "radius", "missed", f["radius"], None, source="list_faces",
                note="no round face of this radius")
        rep.add(fid, "count", "missed", f["count"], 0, source="list_faces")
        return
    w = max(faces, key=lambda fc: abs(fc["dia"] / 2 - f["radius"]))
    rep.dim(fid, "radius", w["dia"] / 2, f["radius"], tol, "list_faces", note)
    rep.add(fid, "count", "met" if len(faces) >= f["count"] else "missed", f["count"], len(faces),
            source="list_faces", note="faces of this radius (at least count)")


def _check_chamfer(f: Dict, obs: _Obs, rep: _Report) -> None:
    fid = f["id"]
    if obs.features is None:
        rep.add(fid, "present", "unverified", "Chamfer feature", need="list_features")
    else:
        n = sum(x["type"] == "Chamfer" for x in obs.features)
        if n:
            rep.add(fid, "present", "met", "Chamfer feature", n, source="list_features")
        elif obs.faces is not None and any(fc["kind"] == "cone" for fc in obs.faces):
            rep.add(fid, "present", "unverified", "Chamfer feature", None, source="list_faces",
                    note="cone faces found; may be chamfers drawn in a revolve sketch")
        else:
            rep.add(fid, "present", "missed", "Chamfer feature", None, source="list_features")
    rep.add(fid, "size", "unverified", f["size"], note="chamfer size is not readable; check with a measurement")


# ----------------------------------------------------------------------------------------------
# diff_state
# ----------------------------------------------------------------------------------------------
def diff_state(before: Dict, after: Dict, units: str = "mm") -> Dict[str, Any]:
    """What changed between two observed snapshots (same tool names as compare)."""
    units = _SPEC_UNITS.get(str(units).lower(), "mm")
    a, b = _Obs(before or {}, units), _Obs(after or {}, units)
    out: Dict[str, Any] = {"units": units, "changed": False, "summary": []}
    say = out["summary"]

    if a.features is not None and b.features is not None:
        names_a = {x["name"]: x["type"] for x in a.features}
        names_b = {x["name"]: x["type"] for x in b.features}
        added = [{"name": n, "type": t} for n, t in names_b.items() if n not in names_a]
        removed = [{"name": n, "type": t} for n, t in names_a.items() if n not in names_b]
        retyped = [{"name": n, "before": names_a[n], "after": t} for n, t in names_b.items()
                   if n in names_a and names_a[n] != t]
        out["features"] = {"added": added, "removed": removed, "retyped": retyped,
                           "count_before": len(a.features), "count_after": len(b.features)}
        for x in added:
            say.append(f"added feature {x['name']} ({x['type']})")
        for x in removed:
            say.append(f"removed feature {x['name']} ({x['type']})")
    if a.size is not None and b.size is not None:
        delta = [_r(y - x) for x, y in zip(a.size, b.size)]
        out["envelope"] = {"before": [_r(x) for x in a.size], "after": [_r(x) for x in b.size], "delta": delta}
        if any(abs(d) > 1e-6 for d in delta):
            say.append(f"size {_fmt(a.size)} -> {_fmt(b.size)} {units}")
    for key, x, y, unit in (("volume", a.volume, b.volume, f"{units}^3"), ("mass_g", a.mass_g, b.mass_g, "g")):
        if x is not None and y is not None:
            out[key] = {"before": _r(x, 6), "after": _r(y, 6), "delta": _r(y - x, 6),
                        "delta_pct": _r(100.0 * (y - x) / x, 3) if x else None}
            if abs(y - x) > 1e-9 * max(abs(x), 1):
                say.append(f"{key.split('_')[0]} {_r(x, 3)} -> {_r(y, 3)} {unit}")
    if a.holes_src and b.holes_src:
        def sig(h):
            ax = h["axis"]
            if max(ax, key=abs) < 0:
                ax = [-c for c in ax]
            t = _dot(h["point"], ax)
            foot = [h["point"][i] - t * ax[i] for i in range(3)]
            return (round(h["dia"], 3), tuple(round(c, 3) for c in ax), tuple(round(c, 2) for c in foot),
                    round(h["cbore_dia"] or 0, 3))

        sa = {sig(h): h for h in a.holes}
        sb = {sig(h): h for h in b.holes}

        def show(h):
            return {"diameter": _r(h["dia"]), "axis": [_r(c) for c in h["axis"]],
                    "point": [_r(c) for c in h["point"]], "depth": _r(h["depth"]),
                    "cbore_diameter": _r(h["cbore_dia"])}

        added = [show(sb[k]) for k in sb if k not in sa]
        removed = [show(sa[k]) for k in sa if k not in sb]
        out["holes"] = {"added": added, "removed": removed, "count_before": len(a.holes),
                        "count_after": len(b.holes)}
        if added:
            say.append(f"{len(added)} hole(s) added: " + ", ".join(sorted({f"Ø{h['diameter']}" for h in added})))
        if removed:
            say.append(f"{len(removed)} hole(s) removed: " + ", ".join(sorted({f"Ø{h['diameter']}" for h in removed})))
    if a.faces is not None and b.faces is not None:
        def kinds(fs):
            k: Dict[str, int] = {}
            for fc in fs:
                k[fc["kind"]] = k.get(fc["kind"], 0) + 1
            return k

        ka, kb = kinds(a.faces), kinds(b.faces)
        delta = {k: kb.get(k, 0) - ka.get(k, 0) for k in sorted(set(ka) | set(kb)) if kb.get(k, 0) != ka.get(k, 0)}
        out["faces"] = {"before": ka, "after": kb, "delta": delta}
        if delta:
            say.append("faces " + ", ".join(f"{k} {'+' if d > 0 else ''}{d}" for k, d in delta.items()))
    if "get_mass_properties" in a.sources and "get_mass_properties" in b.sources:
        out["material"] = {"before": a.material, "after": b.material}
        if a.material != b.material:
            say.append(f"material {a.material} -> {b.material}")
    out["changed"] = bool(say)
    if not say:
        say.append("no change seen" if (a.sources & b.sources) else "nothing to compare: no common observations")
    out["compared"] = sorted(a.sources & b.sources)
    return out


def _fmt(v) -> str:
    return " x ".join(f"{x:g}" for x in (round(c, 4) for c in v))
