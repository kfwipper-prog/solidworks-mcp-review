"""
Inspect & Edit (SolidWorks 2026)
--------------------------------
Edit existing parts by dimension / equation, and check assemblies:
  list_dimensions, set_dimension, list_equations, set_equation,
  measure_distance, check_interference, check_clearance.
Values are millimetres / degrees unless stated.
"""

import os
import re
import time
import logging
import traceback
from itertools import combinations
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

# swDimensionType_e (IDisplayDimension.Type2)
_ANGULAR = {3}
_SCALAR = {13}


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _byref_int():
    return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


def _strip_ext(t: str) -> str:
    return re.sub(r"\.(sldprt|sldasm|slddrw)$", "", t or "", flags=re.I)


class InspectOperations:
    """Mixin: dimension/equation editing and assembly checks."""

    # ------------------------------------------------------------------ helpers
    def _ins_doc(self, document: Optional[str]):
        """Return (doc, opened_here, error). Opens a saved file if it isn't open."""
        if not self.is_connected:
            r = self.connect()
            if not r["success"]:
                return None, False, r
        if not document:
            d = self._sw_app.ActiveDoc
            if d is None:
                return None, False, self._result(False, "No document open", SwErrors.swNoActiveDocument)
            return d, False, None
        d = self._find_open_doc(document)
        if d is not None:
            return d, False, None
        if os.path.exists(document):
            ext = os.path.splitext(document)[1].lower()
            t = {".sldprt": 1, ".sldasm": 2, ".slddrw": 3}.get(ext, 1)
            d, opened_here, code = self._open_existing(document, t, 1)
            if d is None:
                return None, False, self._result(False, f"Could not open {document} (error {code})",
                                                 SwErrors.swFileNotFoundError)
            return d, opened_here, None
        return None, False, self._result(False, f"'{document}' is not open and no such file exists",
                                         SwErrors.swFileNotFoundError)

    @staticmethod
    def _dim_kind(dd, dim) -> str:
        try:
            t = dd.Type2
        except Exception:
            t = None
        if t in _ANGULAR:
            return "angle"
        if t in _SCALAR:
            return "count"
        return "length"

    @staticmethod
    def _to_user(kind, sysval):
        if kind == "length":
            return round(sysval * 1000.0, 6)
        if kind == "angle":
            return round(sysval * 180.0 / 3.141592653589793, 6)
        return round(sysval, 6)

    @staticmethod
    def _to_system(kind, val):
        if kind == "length":
            return val / 1000.0
        if kind == "angle":
            return val * 3.141592653589793 / 180.0
        return val

    @staticmethod
    def _unit_label(kind):
        return {"length": "mm", "angle": "deg", "count": ""}[kind]

    def _walk_features(self, doc):
        """Yield every feature including sub-features (absorbed sketches)."""
        f = doc.FirstFeature
        while f is not None:
            yield f
            try:
                s = f.GetFirstSubFeature
            except Exception:
                s = None
            while s is not None:
                yield s
                try:
                    s = s.GetNextSubFeature
                except Exception:
                    s = None
            f = f.GetNextFeature

    def _equation_lhs(self, doc) -> Dict[str, int]:
        out = {}
        try:
            em = doc.GetEquationMgr
            for i in range(em.GetCount):
                lhs = em.Equation(i).split("=", 1)[0].strip().strip('"')
                out[lhs.lower()] = i
        except Exception:
            pass
        return out

    @staticmethod
    def _doc_length_unit(doc) -> str:
        try:
            return {0: "mm", 1: "cm", 2: "m", 3: "in", 4: "ft", 5: "ft-in"}.get(doc.LengthUnit, str(doc.LengthUnit))
        except Exception:
            return "unknown"

    @staticmethod
    def _put_equation(em, i, text):
        """IEquationMgr.Equation(i) = text (indexed property put; not exposed as a method by pywin32)."""
        o = em._oleobj_
        o.Invoke(o.GetIDsOfNames("Equation"), 0, pythoncom.DISPATCH_PROPERTYPUT, False, i, text)

    @staticmethod
    def _norm_eq(t):
        return re.sub(r"\s+", "", t or "").lower()

    def _dimension_values(self, doc, names):
        """mm/deg values of dimensions by short name (for reporting after equation changes)."""
        out = {}
        want = {n.lower() for n in names}
        if not want:
            return out
        for f in self._walk_features(doc):
            try:
                dd = f.GetFirstDisplayDimension
            except Exception:
                dd = None
            while dd is not None:
                try:
                    dim = dd.GetDimension2(0)
                    short = "@".join(dim.FullName.split("@")[:2])
                    if short.lower() in want:
                        kind = self._dim_kind(dd, dim)
                        out[short] = f"{self._to_user(kind, dim.SystemValue)} {self._unit_label(kind)}".strip()
                except Exception:
                    pass
                dd = f.GetNextDisplayDimension(dd)
        return out

    def _activate_for_equations(self, doc):
        """Equations that reference other names only parse in the ACTIVE document (SW2026).
        Returns the title to switch back to afterwards (or None)."""
        try:
            a = self._sw_app.ActiveDoc
            prev = a.GetTitle if a is not None else None
            if prev != doc.GetTitle:
                self._sw_app.ActivateDoc3(doc.GetTitle, False, 0, _byref_int())
                return prev
        except Exception:
            pass
        return None

    def _restore_active(self, prev):
        if prev:
            try:
                self._sw_app.ActivateDoc3(prev, False, 0, _byref_int())
            except Exception:
                pass

    def _rebuild_report(self, doc) -> Dict:
        rep = {"rebuilt": False}
        try:
            rep["rebuilt"] = bool(doc.EditRebuild3)
        except Exception as e:
            rep["rebuild_error"] = str(e)
        errs = []
        try:
            for f in self._walk_features(doc):
                try:
                    # IFeature.GetErrorCode2(out bool IsWarning): a VT_I4 byref raised a type mismatch
                    # here, which the except below hid, so no feature error was ever reported
                    w = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
                    code = f.GetErrorCode2(w)
                    if code:
                        errs.append({"feature": f.Name, "error_code": code})
                except Exception:
                    pass
        except Exception:
            pass
        if errs:
            rep["feature_errors"] = errs
        return rep

    def _volume_mm3(self, doc):
        try:
            if doc.GetType != 1:
                return None
            return round(doc.Extension.CreateMassProperty.Volume * 1e9, 3)
        except Exception:
            return None

    # --------------------------------------------------------------- dimensions
    def list_dimensions(self, document: str = None, feature: str = None) -> Dict:
        """List the dimensions that drive a part or assembly (feature and sketch dimensions)."""
        doc, opened, err = self._ins_doc(document)
        if err:
            return err
        try:
            title = doc.GetTitle
            eq = self._equation_lhs(doc)
            rows, seen = [], set()
            for f in self._walk_features(doc):
                if feature and feature.lower() not in f.Name.lower():
                    continue
                try:
                    dd = f.GetFirstDisplayDimension
                except Exception:
                    dd = None
                while dd is not None:
                    try:
                        dim = dd.GetDimension2(0)
                        full = dim.FullName
                        short = "@".join(full.split("@")[:2])
                        if short not in seen:
                            seen.add(short)
                            kind = self._dim_kind(dd, dim)
                            row = {"name": short, "feature": f.Name, "value": self._to_user(kind, dim.SystemValue),
                                   "unit": self._unit_label(kind), "kind": kind}
                            if short.lower() in eq:
                                row["equation"] = doc.GetEquationMgr.Equation(eq[short.lower()])
                            elif dim.DrivenState == 1:
                                row["driven"] = True  # reference dimension, can't be set
                            rows.append(row)
                    except Exception as e:
                        logger.debug(f"dim read error in {f.Name}: {e}")
                    dd = f.GetNextDisplayDimension(dd)
            msg = f"{len(rows)} dimension(s) in {title}"
            if not rows:
                msg += (" (none found; tool-drawn sketches without dimensions only have feature dimensions"
                        + (", and the filter matched nothing" if feature else "") + ")")
            return self._result(True, msg, SwErrors.swSuccess, {"document": title, "dimensions": rows})
        except Exception as e:
            logger.error(f"list_dimensions error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
        finally:
            if opened:
                pass  # keep it open: the user will likely edit it next

    def set_dimension(self, name: str, value: float, document: str = None,
                      all_configurations: bool = False) -> Dict:
        """Change a dimension (mm, deg, or a count) and rebuild."""
        doc, opened, err = self._ins_doc(document)
        if err:
            return err
        try:
            title = doc.GetTitle
            want = name.strip().strip('"')
            parts = want.split("@")
            short = "@".join(parts[:2]) if len(parts) >= 2 else want
            dim, kind, dd_found = None, None, None
            # locate the display dimension (gives the kind) and its Dimension
            for f in self._walk_features(doc):
                if len(parts) >= 2 and f.Name.lower() != parts[1].lower():
                    continue
                try:
                    dd = f.GetFirstDisplayDimension
                except Exception:
                    dd = None
                while dd is not None:
                    d = dd.GetDimension2(0)
                    if "@".join(d.FullName.split("@")[:2]).lower() == short.lower() or (
                            len(parts) == 1 and d.Name.lower() == want.lower()):
                        dim, dd_found = d, dd
                        break
                    dd = f.GetNextDisplayDimension(dd)
                if dim is not None:
                    break
            if dim is None:
                try:
                    dim = doc.Parameter(short)
                except Exception:
                    dim = None
            if dim is None:
                return self._result(False, f"No dimension '{name}' in {title}. Use list_dimensions to see names "
                                    "like D1@Boss-Extrude1.", SwErrors.swInvalidInput)
            kind = self._dim_kind(dd_found, dim) if dd_found is not None else "length"
            eq = self._equation_lhs(doc)
            if short.lower() in eq:
                return self._result(False, f"{short} is controlled by the equation "
                                    f"{doc.GetEquationMgr.Equation(eq[short.lower()])}; change it with set_equation",
                                    SwErrors.swInvalidInput)
            if dim.DrivenState == 1:
                return self._result(False, f"{short} is a driven (reference) dimension and can't be set",
                                    SwErrors.swInvalidInput)
            old = self._to_user(kind, dim.SystemValue)
            vol0 = self._volume_mm3(doc)
            r = dim.SetSystemValue3(self._to_system(kind, float(value)), 2 if all_configurations else 1, _nothing())
            if r != 0:
                return self._result(False, f"SolidWorks refused the value (code {r})", SwErrors.swUnknownError)
            rep = self._rebuild_report(doc)
            new = self._to_user(kind, dim.SystemValue)
            data = {"document": title, "name": short, "old": old, "new": new, "unit": self._unit_label(kind), **rep}
            vol1 = self._volume_mm3(doc)
            if vol0 is not None and vol1 is not None:
                data["volume_mm3"] = {"before": vol0, "after": vol1}
            u = self._unit_label(kind)
            msg = f"{short}: {old} -> {new} {u}".rstrip()
            if rep.get("feature_errors"):
                msg += f"; WARNING rebuild errors in {', '.join(x['feature'] for x in rep['feature_errors'])}"
            msg += ". Not saved."
            return self._result(True, msg, SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"set_dimension error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ---------------------------------------------------------------- equations
    def list_equations(self, document: str = None) -> Dict:
        """List global variables and equations."""
        doc, opened, err = self._ins_doc(document)
        if err:
            return err
        try:
            em = doc.GetEquationMgr
            rows = []
            for i in range(em.GetCount):
                rows.append({"index": i, "equation": em.Equation(i), "value": em.Value(i),
                             "global_variable": bool(em.GlobalVariable(i))})
            return self._result(True, f"{len(rows)} equation(s) in {doc.GetTitle}", SwErrors.swSuccess,
                                {"document": doc.GetTitle, "equations": rows,
                                 "document_length_unit": self._doc_length_unit(doc),
                                 "dimension_values": self._dimension_values(
                                     doc, [r["equation"].split("=", 1)[0].strip().strip('"') for r in rows
                                           if "@" in r["equation"].split("=", 1)[0]]),
                                 "note": "Equation values are in the document's units; plain numbers in length "
                                         "equations are document units, so write units explicitly (25mm, 30deg)."})
        except Exception as e:
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def set_equation(self, name: str, expression: str = None, document: str = None,
                     remove: bool = False) -> Dict:
        """Create, change or remove a global variable or a dimension equation.

        name: global variable (e.g. Thickness) or dimension (e.g. D1@Boss-Extrude1).
        expression: right-hand side, e.g. 8mm, "Thickness" * 2, 30deg.
        """
        doc, opened, err = self._ins_doc(document)
        if err:
            return err
        prev_active = self._activate_for_equations(doc)
        try:
            em = doc.GetEquationMgr
            lhs_name = name.strip().strip('"')
            if "@" in lhs_name:
                lhs_name = "@".join(lhs_name.split("@")[:2])
            existing = self._equation_lhs(doc).get(lhs_name.lower())
            if remove:
                if existing is None:
                    return self._result(False, f"No equation for '{lhs_name}'", SwErrors.swInvalidInput)
                old = em.Equation(existing)
                em.Delete(existing)
                rep = self._rebuild_report(doc)
                return self._result(True, f"Removed {old}. Not saved.", SwErrors.swSuccess,
                                    {"removed": old, **rep})
            if expression is None or str(expression).strip() == "":
                return self._result(False, "expression is required (or remove=true)", SwErrors.swInvalidInput)
            if "@" in lhs_name:
                try:
                    if doc.Parameter(lhs_name) is None:
                        return self._result(False, f"No dimension '{lhs_name}'", SwErrors.swInvalidInput)
                except Exception:
                    pass
            expr = str(expression).strip()
            auto_unit = None
            if "@" in lhs_name and re.fullmatch(r"[-+]?\d+(\.\d+)?", expr):
                kinds = {}
                for f in self._walk_features(doc):
                    try:
                        dd = f.GetFirstDisplayDimension
                    except Exception:
                        dd = None
                    while dd is not None:
                        d = dd.GetDimension2(0)
                        kinds["@".join(d.FullName.split("@")[:2]).lower()] = self._dim_kind(dd, d)
                        dd = f.GetNextDisplayDimension(dd)
                k = kinds.get(lhs_name.lower(), "length")
                auto_unit = {"length": "mm", "angle": "deg"}.get(k)
                if auto_unit:
                    expr += auto_unit
            text = f'"{lhs_name}" = {expr}'
            old = None
            vol0 = self._volume_mm3(doc)
            if existing is not None:
                old = em.Equation(existing)
                self._put_equation(em, existing, text)
                idx = existing
                if self._norm_eq(em.Equation(existing)) != self._norm_eq(text):
                    return self._result(False, f"SolidWorks rejected '{text}' (kept {em.Equation(existing)}). Check "
                                        "names are quoted, e.g. \"Thickness\" * 2, and referenced variables/"
                                        "dimensions exist.", SwErrors.swInvalidInput)
            else:
                idx = em.Add2(-1, text, True)
                if idx == -1:
                    return self._result(False, f"SolidWorks rejected '{text}'. Check names are quoted, "
                                        "e.g. \"Thickness\" * 2, and referenced variables/dimensions exist.",
                                        SwErrors.swInvalidInput)
            rep = self._rebuild_report(doc)
            dims = [em.Equation(i).split("=", 1)[0].strip().strip('"') for i in range(em.GetCount)]
            data = {"document": doc.GetTitle, "equation": em.Equation(idx), "value": em.Value(idx),
                    "previous": old, "document_length_unit": self._doc_length_unit(doc),
                    "dimension_values": self._dimension_values(doc, [d for d in dims if "@" in d]), **rep}
            if auto_unit:
                data["unit_added"] = auto_unit
            vol1 = self._volume_mm3(doc)
            if vol0 is not None and vol1 is not None and vol0 != vol1:
                data["volume_mm3"] = {"before": vol0, "after": vol1}
            # report dimensions now driven by equations, in mm/deg
            msg = f"{'Changed' if old else 'Added'} {em.Equation(idx)} (value {em.Value(idx)})"
            if rep.get("feature_errors"):
                msg += f"; WARNING rebuild errors in {', '.join(x['feature'] for x in rep['feature_errors'])}"
            return self._result(True, msg + ". Not saved.", SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"set_equation error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
        finally:
            self._restore_active(prev_active)

    # --------------------------------------------------------- assembly checks
    def _asm(self, document):
        doc, opened, err = self._ins_doc(document)
        if err:
            return None, False, err
        if doc.GetType != 2:
            return None, opened, self._result(False, f"{doc.GetTitle} is not an assembly", SwErrors.swInvalidInput)
        return doc, opened, None

    @staticmethod
    def _match_components(comps, query):
        q = query.lower().strip()
        qb = re.sub(r"-\d+$", "", q)

        def base(n):
            return re.sub(r"-\d+$", "", n.split("/")[-1].lower())
        exact = [c for c in comps if c.Name2.lower() == q or c.Name2.split("/")[-1].lower() == q]
        if not exact:
            exact = [c for c in comps if base(c.Name2) == qb]
        partial = [c for c in comps if q in c.Name2.lower()]
        hits = sorted(exact or partial, key=lambda c: c.Name2.count("/"))
        if hits:
            top = hits[0].Name2
            if all(h.Name2 == top or h.Name2.startswith(top + "/") for h in hits):
                hits = [hits[0]]
        return hits

    def _one_component(self, comps, query):
        hits = self._match_components(comps, query)
        if not hits:
            return None, f"No component matching '{query}'"
        if len(hits) > 1:
            return None, (f"'{query}' matches several components: "
                          + ", ".join(h.Name2 for h in hits[:8]) + ". Be more specific.")
        return hits[0], None

    def _select_component(self, asm, comp, append):
        """Select a component in the (active) assembly. Select4 is unreliable here, so use the ID path."""
        top = _strip_ext(asm.GetTitle)
        parts = comp.Name2.split("/")
        path, parent = [], top
        for p in parts:
            path.append(f"{p}@{parent}")
            parent = re.sub(r"-\d+$", "", p)
        try:
            if asm.Extension.SelectByID2("/".join(path), "COMPONENT", 0, 0, 0, append, 0, _nothing(), 0):
                return True
        except Exception:
            pass
        try:
            return bool(comp.Select(append))
        except Exception:
            return False

    def _min_distance(self, asm, c1, c2):
        """Min distance in mm; 0.0 when touching/overlapping; None if it couldn't be measured."""
        asm.ClearSelection2(True)
        if not (self._select_component(asm, c1, False) and self._select_component(asm, c2, True)):
            asm.ClearSelection2(True)
            return None
        try:
            ms = asm.Extension.CreateMeasure
            ms.ArcOption = 1  # minimum distance
            ok = ms.Calculate  # (property-style call in SW2026 COM: measures the current selection)
            d = ms.Distance if ok else -1
        finally:
            asm.ClearSelection2(True)
        if not ok:
            return None
        return 0.0 if d < 0 else round(d * 1000.0, 4)

    def _with_active(self, doc, fn):
        prev = None
        try:
            a = self._sw_app.ActiveDoc
            prev = a.GetTitle if a is not None else None
        except Exception:
            pass
        e = _byref_int()
        self._sw_app.ActivateDoc3(doc.GetTitle, False, 0, e)
        try:
            return fn()
        finally:
            if prev and prev != doc.GetTitle:
                try:
                    self._sw_app.ActivateDoc3(prev, False, 0, _byref_int())
                except Exception:
                    pass

    @staticmethod
    def _leaf_parts(comps, include_hidden=False):
        out = []
        for c in comps:
            try:
                if c.IsSuppressed:
                    continue
                if not include_hidden and c.Visible == 0:
                    continue
                m = c.GetModelDoc2
                if m is None or m.GetType != 1:
                    continue
                out.append(c)
            except Exception:
                continue
        return out

    @staticmethod
    def _hidden_ancestor(c, comps_by_name):
        n = c.Name2
        while "/" in n:
            n = n.rsplit("/", 1)[0]
            p = comps_by_name.get(n)
            try:
                if p is not None and p.Visible == 0:
                    return True
            except Exception:
                pass
        return False

    def measure_distance(self, component1: str, component2: str, document: str = None) -> Dict:
        """Minimum distance between two assembly components (mm)."""
        asm, opened, err = self._asm(document)
        if err:
            return err
        try:
            comps = asm.GetComponents(False) or []
            c1, m1 = self._one_component(comps, component1)
            c2, m2 = self._one_component(comps, component2)
            if m1 or m2:
                return self._result(False, m1 or m2, SwErrors.swInvalidInput)
            d = self._with_active(asm, lambda: self._min_distance(asm, c1, c2))
            if d is None:
                return self._result(False, "Could not measure (selection or measure failed)", SwErrors.swUnknownError)
            note = "touching or overlapping; use check_interference for overlap volume" if d == 0 else "clear"
            return self._result(True, f"{c1.Name2} <-> {c2.Name2}: {d} mm ({note})", SwErrors.swSuccess,
                                {"component1": c1.Name2, "component2": c2.Name2, "min_distance_mm": d,
                                 "status": "contact_or_overlap" if d == 0 else "clear"})
        except Exception as e:
            logger.error(f"measure_distance error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def check_interference(self, document: str = None, component: str = None,
                           include_coincident: bool = False, subassemblies_as_components: bool = False,
                           max_results: int = 50) -> Dict:
        """Run interference detection on an assembly; results grouped by component pair."""
        asm, opened, err = self._asm(document)
        if err:
            return err
        idm = None
        try:
            idm = asm.InterferenceDetectionManager
            idm.TreatCoincidenceAsInterference = bool(include_coincident)
            idm.TreatSubAssembliesAsComponents = bool(subassemblies_as_components)
            t0 = time.time()
            ints = idm.GetInterferences or []
            pairs = {}
            for it in ints:
                names = sorted(c.Name2 for c in (it.Components or []))
                if component and not any(component.lower() in n.lower() for n in names):
                    continue
                key = " <-> ".join(names)
                p = pairs.setdefault(key, {"components": names, "volume_mm3": 0.0, "regions": 0})
                p["volume_mm3"] += it.Volume * 1e9
                p["regions"] += 1
            rows = sorted(pairs.values(), key=lambda r: -r["volume_mm3"])
            for r in rows:
                r["volume_mm3"] = round(r["volume_mm3"], 3)
            total = len(rows)
            rows = rows[:max_results]
            msg = (f"{total} interfering pair(s)" + (f" involving '{component}'" if component else "")
                   + f" in {asm.GetTitle} ({len(ints)} region(s), {round(time.time() - t0, 1)} s)")
            if total > len(rows):
                msg += f"; showing largest {len(rows)}"
            return self._result(True, msg, SwErrors.swSuccess,
                                {"document": asm.GetTitle, "pairs": rows, "pair_count": total,
                                 "coincident_counted": bool(include_coincident)})
        except Exception as e:
            logger.error(f"check_interference error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
        finally:
            if idm is not None:
                try:
                    idm.Done
                except Exception:
                    pass

    def check_clearance(self, min_clearance: float, document: str = None, component: str = None,
                        include_hidden: bool = False, max_pairs: int = 400) -> Dict:
        """Find part pairs closer than min_clearance mm (but not touching).

        component: only check pairs involving this component (or anything inside it, for a subassembly).
        """
        asm, opened, err = self._asm(document)
        if err:
            return err
        try:
            t0 = time.time()
            comps = asm.GetComponents(False) or []
            by_name = {c.Name2: c for c in comps}
            leaves = [c for c in self._leaf_parts(comps, include_hidden)
                      if include_hidden or not self._hidden_ancestor(c, by_name)]
            focus = None
            if component:
                focus, msg = self._one_component(comps, component)
                if msg:
                    return self._result(False, msg, SwErrors.swInvalidInput)
            gap = float(min_clearance) / 1000.0
            boxes = {}
            for c in leaves:
                try:
                    b = c.GetBox(False, False)
                    boxes[c.Name2] = tuple(b) if b else None
                except Exception:
                    boxes[c.Name2] = None

            def near(a, b):
                ba, bb = boxes.get(a.Name2), boxes.get(b.Name2)
                if not ba or not bb:
                    return True
                return all(ba[i] - gap <= bb[i + 3] and bb[i] - gap <= ba[i + 3] for i in range(3))

            def in_focus(c):
                return focus is None or c.Name2 == focus.Name2 or c.Name2.startswith(focus.Name2 + "/")
            cand = [(a, b) for a, b in combinations(leaves, 2)
                    if (in_focus(a) or in_focus(b)) and near(a, b)]
            skipped = 0
            if len(cand) > max_pairs:
                skipped = len(cand) - max_pairs
                cand = cand[:max_pairs]

            def run():
                close, contact, failed = [], [], []
                for a, b in cand:
                    d = self._min_distance(asm, a, b)
                    if d is None:
                        failed.append(f"{a.Name2} <-> {b.Name2}")
                    elif d == 0:
                        contact.append([a.Name2, b.Name2])
                    elif d < float(min_clearance):
                        close.append({"components": [a.Name2, b.Name2], "distance_mm": d})
                return close, contact, failed
            close, contact, failed = self._with_active(asm, run)
            close.sort(key=lambda r: r["distance_mm"])
            msg = (f"{len(close)} pair(s) closer than {min_clearance} mm (not touching), {len(contact)} touching/"
                   f"overlapping; checked {len(cand)} of {len(leaves) * (len(leaves) - 1) // 2} part pairs after a "
                   f"bounding-box screen ({round(time.time() - t0, 1)} s)")
            if skipped:
                msg += f"; {skipped} candidate pairs NOT checked (raise max_pairs or use component=)"
            data = {"document": asm.GetTitle, "min_clearance_mm": min_clearance, "too_close": close,
                    "touching_or_overlapping": contact, "pairs_checked": len(cand)}
            if failed:
                data["not_measured"] = failed
            return self._result(True, msg, SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"check_clearance error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
