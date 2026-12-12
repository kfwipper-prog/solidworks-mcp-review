"""
Model clean-up tools (SolidWorks 2026)
--------------------------------------
- suggest_parameters / create_parameters: turn repeated hard-coded values into named global
  variables and link the dimensions to them, checking that the geometry did not change.
- describe_features / rename_features: understand the feature tree and give features real names.
- bulk_edit_features: change one dimension on every feature of a type (all fillets -> 2 mm).
- fillet_edges_by_type (old name fillet_internal_edges): fillet all concave (or convex) edges of a part in one feature.
- snapshot_model / compare_to_snapshot: before/after review of any change (features, dimensions,
  equations, mass properties, pictures).
Relies on InspectOperations (checks.py) helpers being in the same class.
"""

import os
import re
import json
import math
import time
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

_SYSTEM_TYPES = {"FavoriteFolder", "HistoryFolder", "SelectionSetFolder", "SensorFolder", "DocsFolder",
                 "DetailCabinet", "InkMarkupFolder", "EnvFolder", "SolidBodyFolder", "SurfaceBodyFolder",
                 "CommentsFolder", "EqnFolder", "MaterialFolder", "OriginProfileFeature", "MateGroup",
                 "FtrFolder", "CutListFolder", "BlockFolder", "SketchHatchFolder"}
_DEFAULT_PLANES = {"Front Plane", "Top Plane", "Right Plane", "Front", "Top", "Right"}
_FRIENDLY = {"Extrusion": "base extrude", "Cut": "cut extrude", "Fillet": "fillet", "Chamfer": "chamfer",
             "HoleWzd": "hole wizard holes", "AdvHoleWzd": "advanced hole", "LPattern": "linear pattern",
             "CirPattern": "circular pattern", "MirrorPattern": "mirror", "Revolution": "revolve",
             "RevCut": "revolved cut", "Shell": "shell", "ProfileFeature": "sketch", "RefPlane": "plane",
             "RefAxis": "axis", "Sweep": "sweep", "SweepCut": "swept cut", "Blend": "loft", "BlendCut": "lofted cut",
             "Thicken": "thicken", "Draft": "draft", "Rib": "rib", "MateCoincident": "mate", "Reference": "component"}
_SNAP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                         "captures", "snapshots")
_BAD_NAME = re.compile(r"[@/\\\"<>|:*?]")


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _unit(v):
    n = math.sqrt(_dot(v, v)) or 1.0
    return [x / n for x in v]


class ModelToolsOperations:
    """Mixin: parametrize, describe/rename, bulk edit, internal fillets, snapshots."""

    # ================================================================ shared
    def _mt_doc(self, document):
        doc, opened, err = self._ins_doc(document)
        return doc, err

    def _user_features(self, doc):
        """Model features in tree order, without folders, origin and the three default planes."""
        out = []
        f = doc.FirstFeature
        while f is not None:
            try:
                t = f.GetTypeName2
                if t not in _SYSTEM_TYPES and not (t == "RefPlane" and f.Name in _DEFAULT_PLANES):
                    out.append(f)
            except Exception:
                pass
            f = f.GetNextFeature
        return out

    def _feature_kind(self, f):
        t = f.GetTypeName2
        if t == "ICE":
            try:
                return "boss extrude" if f.GetDefinition.IsBossFeature else "cut extrude"
            except Exception:
                return "extrude"
        return _FRIENDLY.get(t, t)

    def _dims_of(self, f):
        rows = []
        try:
            dd = f.GetFirstDisplayDimension
        except Exception:
            dd = None
        while dd is not None:
            try:
                d = dd.GetDimension2(0)
                kind = self._dim_kind(dd, d)
                rows.append({"name": "@".join(d.FullName.split("@")[:2]), "value": self._to_user(kind, d.SystemValue),
                             "unit": self._unit_label(kind), "kind": kind, "driven": d.DrivenState == 1})
            except Exception:
                pass
            dd = f.GetNextDisplayDimension(dd)
        return rows

    def _all_dims(self, doc):
        rows, seen, seen_f = [], set(), set()
        for f in self._walk_features(doc):
            fname = f.Name
            if fname in seen_f:
                continue
            seen_f.add(fname)
            dims = self._dims_of(f)
            if not dims:
                continue
            ftype, used_by = None, None
            try:
                ftype = self._feature_kind(f)
                if f.GetTypeName2 == "ProfileFeature":
                    users = [c for c in (f.GetChildren or []) if c.GetTypeName2 != "ProfileFeature"]
                    if users:
                        used_by = [c.Name for c in users]
                        ftype = "sketch of " + self._feature_kind(users[0])
            except Exception:
                pass
            for r in dims:
                if r["name"] in seen:
                    continue
                seen.add(r["name"])
                r["feature"] = fname
                if ftype:
                    r["feature_type"] = ftype
                if used_by:
                    r["used_by"] = used_by
                rows.append(r)
        return rows

    def _mass(self, doc):
        out = {}
        try:
            mp = doc.Extension.CreateMassProperty
            out["volume_mm3"] = round(mp.Volume * 1e9, 4)
            out["surface_area_mm2"] = round(mp.SurfaceArea * 1e6, 4)
            out["mass_g"] = round(mp.Mass * 1000, 4)
            out["center_of_mass_mm"] = [round(v * 1000, 4) for v in mp.CenterOfMass]
        except Exception:
            pass
        try:
            if doc.GetType == 1:
                bb = None
                for b in (doc.GetBodies2(0, True) or []):
                    x = list(b.GetBodyBox())
                    bb = x if bb is None else [min(bb[i], x[i]) for i in range(3)] + [max(bb[i], x[i]) for i in range(3, 6)]
                if bb:
                    out["bounding_box_mm"] = [round(v * 1000, 4) for v in bb]
        except Exception:
            pass
        return out

    # ========================================================= parametrize
    def suggest_parameters(self, document: str = None, include_single: bool = False,
                           ignore_values: List[float] = None) -> Dict:
        """Group dimensions that share a value (candidates for one global variable)."""
        doc, err = self._mt_doc(document)
        if err:
            return err
        try:
            eq = self._equation_lhs(doc)
            ignore = {round(float(v), 6) for v in (ignore_values or [])}
            groups = {}
            for r in self._all_dims(doc):
                if r["driven"] or r["name"].lower() in eq:
                    continue
                key = (r["kind"], round(r["value"], 6))
                if key[1] in ignore or abs(key[1]) < 1e-9:
                    continue  # zero offsets are positional, not design values
                groups.setdefault(key, []).append(r)
            out = []
            for (kind, val), members in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0][0], kv[0][1])):
                if len(members) < 2 and not include_single:
                    continue
                types = sorted({m.get("feature_type", "") for m in members})
                if len(types) == 1 and types[0]:
                    base = re.sub(r"[^A-Za-z0-9]+", "_", types[0].replace("sketch of ", "").title()).strip("_")
                    word = {"fillet": "Radius", "chamfer": "Size", "linear pattern": "Spacing",
                            "circular pattern": "Angle"}.get(types[0], "Value")
                    sug = f"{base}_{word}"
                else:
                    sug = {"length": "Length", "angle": "Angle", "count": "Count"}[kind] + \
                          "_" + str(val).replace(".", "p").rstrip("0").rstrip("p")
                unit = {"length": "mm", "angle": "deg", "count": ""}[kind]
                out.append({"value": val, "unit": unit, "kind": kind, "count": len(members),
                            "suggested_name": sug, "expression": f"{val:g}{unit}",
                            "dimensions": [{k: m[k] for k in ("name", "feature", "feature_type", "used_by") if k in m}
                                           for m in members]})
            already = [k for k in eq]
            msg = (f"{len(out)} group(s) of dimensions sharing a value in {doc.GetTitle}"
                   + (" (singles included)" if include_single else "")
                   + ". Review before linking: equal values can be coincidence (a 3 mm wall and a 3 mm chamfer "
                     "are usually unrelated). Rename the suggestions to say what they mean.")
            return self._result(True, msg, SwErrors.swSuccess,
                                {"document": doc.GetTitle, "groups": out, "already_in_equations": already})
        except Exception as e:
            logger.error(f"suggest_parameters error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def create_parameters(self, parameters: List[Dict], document: str = None, allow_change: bool = False) -> Dict:
        """Create global variables and link dimensions to them.

        parameters: [{"name": "Wall_Thickness", "dimensions": ["D1@Boss-Extrude1", ...],
                      "value": "3mm" (optional; default = first dimension's current value)}]
        The geometry must not change (same volume, no rebuild errors) unless allow_change=True;
        otherwise everything added is removed again.
        """
        doc, err = self._mt_doc(document)
        if err:
            return err
        em = doc.GetEquationMgr
        added = []  # equation texts we added (for rollback)
        replaced = []  # (index, old_text)
        originals = {}  # dimension name -> SystemValue, restored on rollback
        prev_active = self._activate_for_equations(doc)
        try:
            if not parameters:
                return self._result(False, "No parameters given", SwErrors.swInvalidInput)
            dims = {r["name"].lower(): r for r in self._all_dims(doc)}
            eq = self._equation_lhs(doc)
            # ---- validate everything first
            plan = []
            for p in parameters:
                name = str(p.get("name", "")).strip().strip('"')
                if not name or _BAD_NAME.search(name) or "@" in name:
                    return self._result(False, f"Bad variable name '{name}' (no @ / \\ \" < > | : * ?)",
                                        SwErrors.swInvalidInput)
                members = [str(d).strip().strip('"') for d in (p.get("dimensions") or [])]
                rows = []
                for dn in members:
                    short = "@".join(dn.split("@")[:2])
                    r = dims.get(short.lower())
                    if r is None:
                        return self._result(False, f"No dimension '{dn}'", SwErrors.swInvalidInput)
                    if r["driven"] and short.lower() not in eq:
                        return self._result(False, f"{short} is a reference (driven) dimension", SwErrors.swInvalidInput)
                    if short.lower() in eq:
                        return self._result(False, f"{short} already has an equation "
                                            f"({em.Equation(eq[short.lower()])}); remove it first or leave it out",
                                            SwErrors.swInvalidInput)
                    rows.append(r)
                kinds = {r["kind"] for r in rows}
                if len(kinds) > 1:
                    return self._result(False, f"'{name}' mixes {', '.join(sorted(kinds))} dimensions",
                                        SwErrors.swInvalidInput)
                vals = {round(r["value"], 6) for r in rows}
                if len(vals) > 1 and not allow_change and p.get("value") is None:
                    return self._result(False, f"'{name}' links dimensions with different values "
                                        f"({sorted(vals)}); give value= and allow_change=true to do that on purpose",
                                        SwErrors.swInvalidInput)
                expr = p.get("value")
                if expr is None or str(expr).strip() == "":
                    if rows:
                        r0 = rows[0]
                        expr = f"{r0['value']:g}{r0['unit']}"
                    else:
                        return self._result(False, f"'{name}' needs a value or dimensions", SwErrors.swInvalidInput)
                expr = str(expr).strip()
                if re.fullmatch(r"[-+]?\d+(\.\d+)?", expr) and rows and rows[0]["unit"]:
                    expr += rows[0]["unit"]
                if not allow_change and rows:
                    m_ = re.fullmatch(r"([-+]?\d+(?:\.\d+)?)\s*(mm|deg)?", expr)
                    if m_:
                        v = float(m_.group(1))
                        if any(abs(r["value"] - v) > 1e-6 for r in rows):
                            return self._result(False, f"'{name}' = {expr} would change "
                                                + ", ".join(f"{r['name']} ({r['value']:g})" for r in rows
                                                            if abs(r['value'] - v) > 1e-6)
                                                + "; pass allow_change=true to change geometry on purpose",
                                                SwErrors.swInvalidInput)
                plan.append((name, expr, rows))

            before = self._mass(doc)
            for _, _, rows in plan:
                for r in rows:
                    try:
                        originals[r["name"]] = doc.Parameter(r["name"]).SystemValue
                    except Exception:
                        pass
            # ---- apply
            for name, expr, rows in plan:
                text = f'"{name}" = {expr}'
                gi = eq.get(name.lower())
                if gi is not None:
                    old = em.Equation(gi)
                    self._put_equation(em, gi, text)
                    replaced.append((gi, old))
                    if self._norm_eq(em.Equation(gi)) != self._norm_eq(text):
                        raise RuntimeError(f"SolidWorks rejected {text}")
                else:
                    if em.Add2(-1, text, True) == -1:
                        raise RuntimeError(f"SolidWorks rejected {text}")
                    added.append(text)
                for r in rows:
                    t2 = f'"{r["name"]}" = "{name}"'
                    if em.Add2(-1, t2, True) == -1:
                        raise RuntimeError(f"SolidWorks rejected {t2}")
                    added.append(t2)
                eq = self._equation_lhs(doc)
            rep = self._rebuild_report(doc)
            after = self._mass(doc)
            dv = abs(after.get("volume_mm3", 0) - before.get("volume_mm3", 0))
            changed = dv > max(1e-3, 1e-7 * abs(before.get("volume_mm3", 1)))
            if (changed and not allow_change) or rep.get("feature_errors"):
                why = ("rebuild errors in " + ", ".join(x["feature"] for x in rep["feature_errors"])
                       if rep.get("feature_errors") else f"the volume changed by {dv:.4f} mm^3")
                raise RuntimeError(f"{why}; nothing was kept")
            linked = {name: [r["name"] for r in rows] for name, _, rows in plan}
            data = {"document": doc.GetTitle, "variables": {n: e for n, e, _ in plan}, "linked": linked,
                    "volume_mm3": {"before": before.get("volume_mm3"), "after": after.get("volume_mm3")},
                    "geometry_unchanged": not changed, **rep}
            n_links = sum(len(v) for v in linked.values())
            return self._result(True, f"Created {len(plan)} variable(s) driving {n_links} dimension(s); geometry "
                                + ("unchanged" if not changed else f"changed (volume {dv:+.3f} mm^3, allowed)")
                                + ". Not saved.", SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"create_parameters error: {e}\n{traceback.format_exc()}")
            # ---- roll back
            try:
                for t in reversed(added):
                    cur = self._equation_lhs(doc)
                    lhs = t.split("=", 1)[0].strip().strip('"').lower()
                    if lhs in cur:
                        em.Delete(cur[lhs])
                for gi, old in replaced:
                    self._put_equation(em, gi, old)
                for dn, sv in originals.items():  # removing an equation leaves its value behind
                    try:
                        doc.Parameter(dn).SetSystemValue3(sv, 1, _nothing())
                    except Exception:
                        pass
                doc.EditRebuild3
            except Exception as e2:
                logger.error(f"rollback error: {e2}")
            return self._result(False, f"create_parameters failed: {e}", SwErrors.swFeatureError)
        finally:
            self._restore_active(prev_active)

    # ===================================================== describe / rename
    def describe_features(self, document: str = None, include_sketches: bool = False) -> Dict:
        """Feature tree with what each feature is: type, dimensions, sketch contents, where its faces are."""
        doc, err = self._mt_doc(document)
        if err:
            return err
        try:
            rows = []
            for f in self._user_features(doc):
                t = f.GetTypeName2
                if t == "ProfileFeature" and not include_sketches:
                    continue
                row = {"name": f.Name, "type": self._feature_kind(f)}
                try:
                    if f.IsSuppressed:
                        row["suppressed"] = True
                except Exception:
                    pass
                dims = self._dims_of(f)
                # sketch dims of the feature's own sketch(es)
                try:
                    s = f.GetFirstSubFeature
                    while s is not None:
                        if s.GetTypeName2 == "ProfileFeature":
                            row.setdefault("sketches", []).append(s.Name)
                            dims += self._dims_of(s)
                            sk = s.GetSpecificFeature2
                            segs = sk.GetSketchSegments or []
                            if segs:
                                circles = 0
                                lines = 0
                                arcs = 0
                                dia = []
                                for g in segs:
                                    try:
                                        if g.ConstructionGeometry:
                                            continue
                                    except Exception:
                                        pass
                                    gt = g.GetType
                                    if gt == 0:
                                        lines += 1
                                    elif gt == 1:
                                        try:
                                            cp = g.GetCurve.CircleParams
                                            full = abs(g.GetLength - 2 * math.pi * cp[6]) < 1e-7
                                        except Exception:
                                            full = False
                                        if full:
                                            circles += 1
                                            dia.append(round(cp[6] * 2000, 3))
                                        else:
                                            arcs += 1
                                parts = []
                                if lines:
                                    parts.append(f"{lines} lines")
                                if arcs:
                                    parts.append(f"{arcs} arcs")
                                if circles:
                                    parts.append(f"{circles} circles (dia {sorted(set(dia))} mm)")
                                row["sketch_contents"] = ", ".join(parts)
                        s = s.GetNextSubFeature
                except Exception:
                    pass
                if dims:
                    uniq = {}
                    for d in dims:
                        uniq.setdefault(d["name"], d)
                    row["dimensions"] = [f"{d['name']} = {d['value']:g} {d['unit']}".strip() for d in uniq.values()]
                try:
                    faces = f.GetFaces or []
                    if faces:
                        bb = None
                        for fc in faces:
                            x = list(fc.GetBox)
                            bb = x if bb is None else [min(bb[i], x[i]) for i in range(3)] + \
                                [max(bb[i], x[i]) for i in range(3, 6)]
                        row["faces"] = len(faces)
                        row["faces_box_mm"] = [round(v * 1000, 2) for v in bb]
                except Exception:
                    pass
                rows.append(row)
            return self._result(True, f"{len(rows)} feature(s) in {doc.GetTitle}", SwErrors.swSuccess,
                                {"document": doc.GetTitle, "features": rows,
                                 "hint": "Use capture_view to see the part; name features by purpose, e.g. "
                                         "'Base Plate', 'Mounting Holes', 'Motor Boss'."})
        except Exception as e:
            logger.error(f"describe_features error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def rename_features(self, renames: Dict[str, str], document: str = None) -> Dict:
        """Rename features: {"Boss-Extrude1": "Base Plate", ...}. Equations follow automatically."""
        doc, err = self._mt_doc(document)
        if err:
            return err
        try:
            if not renames:
                return self._result(False, "No renames given", SwErrors.swInvalidInput)
            existing = {}
            for f in self._walk_features(doc):
                existing.setdefault(f.Name.lower(), f)
            for f in self._user_features(doc):
                existing.setdefault(f.Name.lower(), f)
            targets = {}
            new_names = set()
            for old, new in renames.items():
                f = existing.get(str(old).lower())
                new = str(new).strip()
                if f is None:
                    return self._result(False, f"No feature named '{old}'", SwErrors.swInvalidInput)
                if not new or _BAD_NAME.search(new):
                    return self._result(False, f"Bad name '{new}' (no @ / \\ \" < > | : * ?)", SwErrors.swInvalidInput)
                if new.lower() in new_names or (new.lower() in existing and new.lower() not in
                                                 {str(o).lower() for o in renames}):
                    return self._result(False, f"Name '{new}' is already used", SwErrors.swInvalidInput)
                new_names.add(new.lower())
                targets[f.Name] = (f, new)
            done, failed = {}, {}
            # two passes avoid clashes when names are swapped
            tmp = {}
            for old, (f, new) in targets.items():
                t = f"__tmp_{abs(hash(old)) % 10**8}"
                f.Name = t
                tmp[old] = (f, new)
            for old, (f, new) in tmp.items():
                f.Name = new
                if f.Name == new:
                    done[old] = new
                else:
                    f.Name = old
                    failed[old] = new
            doc.EditRebuild3
            msg = f"Renamed {len(done)} feature(s)" + (f"; failed: {failed}" if failed else "") + ". Not saved."
            return self._result(not failed, msg, SwErrors.swSuccess if not failed else SwErrors.swFeatureError,
                                {"renamed": done, "failed": failed})
        except Exception as e:
            logger.error(f"rename_features error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ============================================================ bulk edits
    def bulk_edit_features(self, feature_type: str, value: float, dimension: str = "D1",
                           name_contains: str = None, document: str = None) -> Dict:
        """Set one dimension (D1 = radius/depth/size by default) on every feature of a type."""
        doc, err = self._mt_doc(document)
        if err:
            return err
        try:
            want = feature_type.lower().strip().rstrip("s")
            eq = self._equation_lhs(doc)
            hits = [f for f in self._user_features(doc)
                    if want in self._feature_kind(f).lower()
                    and (not name_contains or name_contains.lower() in f.Name.lower())]
            if not hits:
                kinds = sorted({self._feature_kind(f) for f in self._user_features(doc)})
                return self._result(False, f"No '{feature_type}' features. Types here: {', '.join(kinds)}",
                                    SwErrors.swInvalidInput)
            before = self._mass(doc)
            changed, skipped = [], []
            for f in hits:
                dn = f"{dimension}@{f.Name}"
                rows = [r for r in self._dims_of(f) if r["name"].lower() == dn.lower()]
                if not rows:
                    skipped.append(f"{f.Name}: no {dimension}")
                    continue
                r = rows[0]
                if dn.lower() in eq:
                    skipped.append(f"{f.Name}: controlled by an equation")
                    continue
                dim = doc.Parameter(dn)
                if dim is None:
                    skipped.append(f"{f.Name}: dimension not found")
                    continue
                dim.SetSystemValue3(self._to_system(r["kind"], float(value)), 1, _nothing())
                changed.append({"feature": f.Name, "dimension": dn, "old": r["value"], "new": float(value),
                                "unit": r["unit"]})
            rep = self._rebuild_report(doc)
            after = self._mass(doc)
            msg = f"Set {dimension} = {value:g} on {len(changed)} {feature_type} feature(s)"
            if skipped:
                msg += f"; skipped {len(skipped)}"
            if rep.get("feature_errors"):
                msg += f"; WARNING rebuild errors in {', '.join(x['feature'] for x in rep['feature_errors'])}"
            return self._result(True, msg + ". Not saved.", SwErrors.swSuccess,
                                {"changed": changed, "skipped": skipped,
                                 "volume_mm3": {"before": before.get("volume_mm3"), "after": after.get("volume_mm3")},
                                 **rep})
        except Exception as e:
            logger.error(f"bulk_edit_features error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def _outward_normal(self, face, p):
        s = face.GetSurface
        cp = list(face.GetClosestPointOn(*p))[:3]
        ev = list(s.EvaluateAtPoint(*cp))
        n = ev[:3]
        return _unit([-v for v in n] if face.FaceInSurfaceSense else n)

    def _edge_convexity(self, edge):
        """'concave', 'convex' or 'smooth' (tangent) for an edge between two faces."""
        faces = edge.GetTwoAdjacentFaces2
        if not faces or len(faces) < 2 or faces[0] is None or faces[1] is None:
            return None
        f1, f2 = faces[0], faces[1]
        c = edge.GetCurve
        cp = list(edge.GetCurveParams2)
        u = (cp[6] + cp[7]) / 2
        ev = list(c.Evaluate2(u, 1))
        p, t = ev[0:3], _unit(ev[3:6])
        n1 = self._outward_normal(f1, p)
        n2 = self._outward_normal(f2, p)
        d = _unit(_cross(t, n1))
        eps = 5e-5
        best = None
        for sgn in (1, -1):
            q = [p[k] + sgn * eps * d[k] for k in range(3)]
            qc = list(f1.GetClosestPointOn(*q))[:3]
            dist = math.dist(q, qc)
            if best is None or dist < best[0]:
                best = (dist, sgn)
        d1 = [best[1] * v for v in d]   # direction from the edge into face 1
        k = _dot(d1, n2)
        if abs(k) < 0.02:
            return "smooth"
        return "concave" if k > 0 else "convex"

    def fillet_edges_by_type(self, radius: float, which: str = "concave", feature: str = None,
                             document: str = None, dry_run: bool = False) -> Dict:
        """Fillet every concave (internal) edge — or convex (external), or both — of the active part.

        feature: only edges on faces created by this feature (e.g. 'Boss-Extrude2').
        dry_run: just report which edges would be filleted.
        """
        doc, err = self._mt_doc(document)
        if err:
            return err
        try:
            if doc.GetType != 1:
                return self._result(False, "Works on parts", SwErrors.swInvalidInput)
            which = (which or "concave").lower()
            if which in ("internal", "inside"):
                which = "concave"
            if which in ("external", "outside"):
                which = "convex"
            if which not in ("concave", "convex", "all"):
                return self._result(False, "which must be concave, convex or all", SwErrors.swInvalidInput)
            limit_faces = None
            if feature:
                f = doc.FeatureByName(feature)
                if f is None:
                    return self._result(False, f"No feature '{feature}'", SwErrors.swInvalidInput)
                limit_faces = list(f.GetFaces or [])
            picked = []
            counts = {"concave": 0, "convex": 0, "smooth": 0, "other": 0}
            for b in (doc.GetBodies2(0, True) or []):
                for e in (b.GetEdges() or []):
                    try:
                        kind = self._edge_convexity(e)
                    except Exception:
                        kind = None
                    counts[kind or "other"] += 1
                    if kind is None or kind == "smooth":
                        continue
                    if which != "all" and kind != which:
                        continue
                    if limit_faces is not None:
                        adj = e.GetTwoAdjacentFaces2
                        if not any(any(self._sw_app.IsSame(a, lf) == 1 for lf in limit_faces) for a in adj if a is not None):
                            continue
                    picked.append(e)
            info = []
            for e in picked:
                cp = list(e.GetCurveParams2)
                info.append({"start_mm": [round(v * 1000, 3) for v in cp[0:3]],
                             "end_mm": [round(v * 1000, 3) for v in cp[3:6]]})
            if dry_run or not picked:
                return self._result(True, f"{len(picked)} {which} edge(s) found" + ("" if picked else " - nothing to do")
                                    + f" (edge census: {counts})", SwErrors.swSuccess,
                                    {"edges": info, "census": counts})
            vol0 = self._mass(doc).get("volume_mm3")
            doc.ClearSelection2(True)
            for e in picked:
                e.Select4(True, _nothing())
            r = self.fillet_edges(radius, "mm")
            doc.ClearSelection2(True)
            if not r.get("success"):
                return self._result(False, f"Fillet failed on {len(picked)} edges: {r.get('message')}. Try a smaller "
                                    "radius or limit with feature=.", SwErrors.swFeatureError, {"edges": info})
            vol1 = self._mass(doc).get("volume_mm3")
            return self._result(True, f"Filleted {len(picked)} {which} edge(s) at R{radius:g} mm. Not saved.",
                                SwErrors.swSuccess, {"edges": info, "fillet": r.get("message"),
                                                     "volume_mm3": {"before": vol0, "after": vol1}})
        except Exception as e:
            logger.error(f"fillet_edges_by_type error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ============================================================ snapshots

    fillet_internal_edges = fillet_edges_by_type   # old tool name, still accepted (tool_aliases.py); tests/live call it
    def _state(self, doc):
        feats = []
        for f in self._user_features(doc):
            row = {"name": f.Name, "type": f.GetTypeName2}
            try:
                row["id"] = f.GetID
            except Exception:
                pass
            try:
                row["suppressed"] = bool(f.IsSuppressed)
            except Exception:
                pass
            feats.append(row)
        dims = {r["name"]: [r["value"], r["unit"]] for r in self._all_dims(doc)}
        eqs = []
        try:
            em = doc.GetEquationMgr
            eqs = [em.Equation(i) for i in range(em.GetCount)]
        except Exception:
            pass
        errs = []
        for f in self._user_features(doc):
            try:
                w = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
                if f.GetErrorCode2(w):
                    errs.append(f.Name)
            except Exception:
                pass
        return {"document": doc.GetTitle, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "features": feats,
                "dimensions": dims, "equations": eqs, "mass": self._mass(doc), "errors": errs}

    def _snap_image(self, doc, path):
        try:
            if not hasattr(self, "capture_view"):
                return None
            # the snapshot folder is this server's own: a snapshot taken again under the same label
            # replaces its earlier picture
            r = self.capture_view(document=doc.GetTitle, views="isometric", output_path=path, overwrite=True)
            return path if r.get("success") and os.path.exists(path) else None
        except Exception:
            return None

    def snapshot_model(self, label: str = None, document: str = None, capture: bool = True) -> Dict:
        """Record the model's state (features, dimensions, equations, mass, picture) to compare after edits."""
        doc, err = self._mt_doc(document)
        if err:
            return err
        try:
            os.makedirs(_SNAP_DIR, exist_ok=True)
            stem = re.sub(r"[^A-Za-z0-9_-]+", "_", os.path.splitext(doc.GetTitle)[0])
            label = re.sub(r"[^A-Za-z0-9_-]+", "_", label or time.strftime("%Y%m%d_%H%M%S"))
            sid = f"{stem}__{label}"
            st = self._state(doc)
            if capture:
                st["image"] = self._snap_image(doc, os.path.join(_SNAP_DIR, sid + "_before.png"))
            with open(os.path.join(_SNAP_DIR, sid + ".json"), "w", encoding="utf-8") as fh:
                json.dump(st, fh, indent=1)
            return self._result(True, f"Snapshot '{sid}' saved ({len(st['features'])} features, "
                                f"{len(st['dimensions'])} dimensions)", SwErrors.swSuccess,
                                {"snapshot": sid, "mass": st["mass"], "image": st.get("image")})
        except Exception as e:
            logger.error(f"snapshot_model error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def compare_to_snapshot(self, snapshot: str = None, document: str = None, capture: bool = True) -> Dict:
        """Diff the model now against a snapshot: features, dimensions, equations, mass, before/after picture."""
        doc, err = self._mt_doc(document)
        if err:
            return err
        try:
            stem = re.sub(r"[^A-Za-z0-9_-]+", "_", os.path.splitext(doc.GetTitle)[0])
            if not snapshot:
                cands = sorted([f for f in os.listdir(_SNAP_DIR) if f.startswith(stem + "__") and f.endswith(".json")],
                               key=lambda f: os.path.getmtime(os.path.join(_SNAP_DIR, f))) if os.path.isdir(_SNAP_DIR) else []
                if not cands:
                    return self._result(False, f"No snapshot for {doc.GetTitle}; call snapshot_model first",
                                        SwErrors.swInvalidInput)
                snapshot = cands[-1][:-5]
            if os.path.basename(snapshot) != snapshot or snapshot in (".", ".."):
                return self._result(False, f"Snapshot name '{snapshot}' must be a plain name, not a path",
                                    SwErrors.swInvalidInput)
            p = os.path.join(_SNAP_DIR, snapshot + ".json")
            if not os.path.exists(p):  # accept the bare label given to snapshot_model
                p = os.path.join(_SNAP_DIR, f"{stem}__{re.sub(r'[^A-Za-z0-9_-]+', '_', snapshot)}.json")
            if not os.path.exists(p):
                return self._result(False, f"No snapshot '{snapshot}'", SwErrors.swInvalidInput)
            old = json.load(open(p, encoding="utf-8"))
            new = self._state(doc)
            # ---- features (match by id so renames show as renames)
            o_by_id = {f.get("id"): f for f in old["features"] if f.get("id") is not None}
            n_by_id = {f.get("id"): f for f in new["features"] if f.get("id") is not None}
            renamed = {o_by_id[i]["name"]: n_by_id[i]["name"] for i in o_by_id
                       if i in n_by_id and o_by_id[i]["name"] != n_by_id[i]["name"]}
            added = [f["name"] for i, f in n_by_id.items() if i not in o_by_id]
            removed = [f["name"] for i, f in o_by_id.items() if i not in n_by_id]
            supp = [f["name"] for i, f in n_by_id.items() if i in o_by_id and f.get("suppressed") != o_by_id[i].get("suppressed")]
            # ---- dimensions (translate old names through renames)

            def tr(dn):
                a, _, b = dn.partition("@")
                return f"{a}@{renamed.get(b, b)}" if b else dn
            od = {tr(k): v for k, v in old["dimensions"].items()}
            nd = new["dimensions"]
            dchg = [{"dimension": k, "before": od[k][0], "after": nd[k][0], "unit": nd[k][1]}
                    for k in nd if k in od and abs(od[k][0] - nd[k][0]) > 1e-6]
            # ---- equations
            oe, ne = set(old["equations"]), set(new["equations"])
            # ---- mass
            mo, mn = old.get("mass", {}), new.get("mass", {})
            mass = {}
            for k in ("volume_mm3", "surface_area_mm2", "mass_g"):
                if k in mo and k in mn:
                    mass[k] = {"before": mo[k], "after": mn[k], "change": round(mn[k] - mo[k], 4),
                               "change_pct": round(100 * (mn[k] - mo[k]) / mo[k], 3) if mo[k] else None}
            for k in ("center_of_mass_mm", "bounding_box_mm"):
                if k in mo and k in mn and any(abs(a - b) > 1e-4 for a, b in zip(mo[k], mn[k])):
                    mass[k] = {"before": mo[k], "after": mn[k]}
            diff = {"snapshot": snapshot, "taken": old.get("time"), "features_added": added,
                    "features_removed": removed, "features_renamed": renamed, "suppression_changed": supp,
                    "dimensions_changed": dchg, "equations_added": sorted(ne - oe), "equations_removed": sorted(oe - ne),
                    "mass_properties": mass, "new_rebuild_errors": sorted(set(new["errors"]) - set(old["errors"]))}
            # ---- picture
            if capture and old.get("image") and os.path.exists(old["image"]):
                after = os.path.join(_SNAP_DIR, snapshot + "_after.png")
                if self._snap_image(doc, after):
                    try:
                        from PIL import Image, ImageDraw
                        a, b = Image.open(old["image"]).convert("RGB"), Image.open(after).convert("RGB")
                        sc = min(1.0, 800 / a.width)
                        a = a.resize((int(a.width * sc), int(a.height * sc)))
                        b = b.resize((a.width, a.height))
                        sheet = Image.new("RGB", (a.width * 2, a.height + 28), "white")
                        sheet.paste(a, (0, 28))
                        sheet.paste(b, (a.width, 28))
                        dr = ImageDraw.Draw(sheet)
                        dr.text((8, 8), "BEFORE", fill="black")
                        dr.text((a.width + 8, 8), "AFTER", fill="black")
                        out = os.path.join(_SNAP_DIR, snapshot + "_compare.png")
                        sheet.save(out)
                        diff["image"] = out
                    except Exception as e:
                        diff["image"] = after
                        logger.debug(f"compare image: {e}")
            n_changes = (len(added) + len(removed) + len(renamed) + len(supp) + len(dchg)
                         + len(ne - oe) + len(oe - ne))
            vol = mass.get("volume_mm3")
            msg = (f"{n_changes} tree/dimension/equation change(s) since '{snapshot}'"
                   + (f"; volume {vol['before']} -> {vol['after']} mm^3 ({vol['change_pct']:+}%)" if vol else "")
                   + (f"; NEW REBUILD ERRORS: {diff['new_rebuild_errors']}" if diff["new_rebuild_errors"] else ""))
            return self._result(True, msg, SwErrors.swSuccess, diff)
        except Exception as e:
            logger.error(f"compare_to_snapshot error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
