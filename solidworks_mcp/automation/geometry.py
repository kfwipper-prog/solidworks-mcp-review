"""
Finding geometry (SolidWorks 2026)
----------------------------------
Pick faces and edges by what they are instead of by coordinates, and keep a handle on them.

- list_faces / list_edges: every face (plane, cylinder, cone...) or edge of the active part with
  area or length, normal or axis, diameter, a point ON it (feed it to select_geometry, add_custom_hole,
  create_sketch_on_face...) and a stable id.
- find_face: "top", "+x", "largest", "largest_hole", "hole:8"... -> that face, selected.
- select_by_id: re-select a face/edge by the id from list_faces / list_edges / find_face. Ids are
  SolidWorks persistent references, so they survive rebuilds and later features.
- select_geometry: the face or edge nearest a point (kind=face|edge). It replaces the select_face
  and select_edge tools (old names kept in tool_aliases.py); those methods stay, other code and
  tests/live call them.
- recognize_holes: holes grouped by diameter, with axis, centre and depth (also for imported parts).
  As a tool it is now analyze_part(each_hole=true) (tool_aliases.py); the method stays for the
  spec and drawing planners and tests/live.
- import_step: open a STEP/IGES file as a new part and report what it is (volume, size, holes).

Directions follow the SolidWorks views: top = +Y, bottom = -Y, front = +Z, back = -Z, right = +X,
left = -X. Points are mm by default.

Credits (MIT, re-implemented): HarrierPigeon/Solidworks-MCP-Server (c) 2026 Joseph Robertson for
the ideas of face finding by description, entity ids and STEP import with feature recognition;
hjbaard/SolidWorks-MCP (c) 2026 Henk Jan Baard for listing faces and edges with indices.
"""

import base64
import math
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

_DIRS = {"top": (0, 1, 0), "bottom": (0, -1, 0), "front": (0, 0, 1), "back": (0, 0, -1),
         "right": (1, 0, 0), "left": (-1, 0, 0), "+x": (1, 0, 0), "-x": (-1, 0, 0), "+y": (0, 1, 0),
         "-y": (0, -1, 0), "+z": (0, 0, 1), "-z": (0, 0, -1)}


def _v(obj, name, *args):
    val = getattr(obj, name)
    return val(*args) if callable(val) and not hasattr(val, "_oleobj_") else val


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _r(v, n=4):
    return round(v, n)


class GeometryOperations:
    """Mixin for faces, edges, ids, hole recognition and STEP import."""

    # ------------------------------------------------------------------ helpers
    def _geo_part(self):
        doc, err = self.get_active_doc()
        if err:
            return None, err
        if doc.GetType != 1:
            return None, self._result(False, "Active document is not a part", SwErrors.swInvalidInput)
        return doc, None

    def _geo_bodies(self, doc):
        return list(doc.GetBodies2(0, True) or [])

    def _geo_faces(self, doc):
        return [f for b in self._geo_bodies(doc) for f in list(_v(b, "GetFaces") or [])]

    def _geo_id(self, doc, obj) -> Optional[str]:
        try:
            ref = doc.Extension.GetPersistReference3(obj)
            return base64.b64encode(bytes(ref)).decode("ascii") if ref is not None else None
        except Exception as e:
            logger.debug(f"persist id: {e}")
            return None

    def _geo_resolve(self, doc, ident):
        raw = base64.b64decode(ident)
        arr = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_UI1, raw)
        err = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        obj = doc.Extension.GetObjectByPersistReference3(arr, err)
        return obj, err.value

    def _geo_face(self, doc, face, index, with_id=True):
        """Facts about a face, in mm (outward normals)."""
        surf = _v(face, "GetSurface")
        box = list(_v(face, "GetBox"))
        c = [(box[i] + box[i + 3]) / 2 for i in range(3)]
        p = list(face.GetClosestPointOn(*c))[:3]
        info = {"index": index, "area_mm2": _r(_v(face, "GetArea") * 1e6, 3),
                "point_mm": [_r(x * 1000) for x in p]}
        if _v(surf, "IsPlane"):
            n = list(_v(face, "Normal"))
            info.update(kind="plane", normal=[_r(x) for x in n])
        elif _v(surf, "IsCylinder"):
            cp = list(_v(surf, "CylinderParams"))
            o, ax, rad = cp[0:3], cp[3:6], cp[6]
            t = _dot([p[i] - o[i] for i in range(3)], ax)
            foot = [o[i] + t * ax[i] for i in range(3)]
            inward = self._geo_cyl_is_hole(face, o, ax)
            # axial extent of the face = depth for a hole
            ts = [_dot([q[i] - o[i] for i in range(3)], ax) for q in
                  [(x, y, z) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])]]
            info.update(kind="hole" if inward else "cylinder", diameter_mm=_r(2 * rad * 1000, 4),
                        axis=[_r(x) for x in ax], center_mm=[_r(x * 1000) for x in foot],
                        length_mm=_r((max(ts) - min(ts)) * 1000, 3))
        elif _v(surf, "IsCone"):
            info.update(kind="cone")
        elif _v(surf, "IsSphere"):
            info.update(kind="sphere")
        else:
            info.update(kind="other")
        if with_id:
            info["id"] = self._geo_id(doc, face)
        return info

    def _geo_cyl_is_hole(self, face, o, ax) -> bool:
        """A cylinder face is a hole when its outward (material-leaving) normal points at the axis.
        Tessellation normals are outward; EvaluateAtPoint / FaceInSurfaceSense did not tell a hole
        from a boss in SolidWorks 2026 (checked live)."""
        tris = list(face.GetTessTriangles(True) or [])
        norms = list(_v(face, "GetTessNorms") or [])
        votes = 0
        for t in range(min(len(tris), len(norms)) // 9):
            a, n = tris[9 * t:9 * t + 3], norms[9 * t:9 * t + 3]
            s = _dot([a[i] - o[i] for i in range(3)], ax)
            to_axis = [o[i] + s * ax[i] - a[i] for i in range(3)]
            votes += 1 if _dot(to_axis, n) > 0 else -1
            if abs(votes) >= 5:
                break
        return votes > 0

    def _geo_select(self, doc, obj, append=False, mark=0):
        data = _v(doc.SelectionManager, "CreateSelectData")
        data.Mark = mark
        if not append:
            doc.ClearSelection2(True)
        return bool(obj.Select4(bool(append), data))

    # ------------------------------------------------------------------ faces
    def list_faces(self, kind: str = None, limit: int = 200) -> Dict:
        """Faces of the active part: kind plane / hole / cylinder / cone / sphere / other, area, normal
        or axis and diameter, a point on the face, and an id for select_by_id."""
        try:
            doc, err = self._geo_part()
            if err:
                return err
            out = []
            for i, f in enumerate(self._geo_faces(doc)):
                info = self._geo_face(doc, f, i)
                if kind and info["kind"] != kind:
                    continue
                out.append(info)
                if len(out) >= int(limit):
                    break
            return self._result(True, f"{len(out)} face(s)", SwErrors.swSuccess, {"faces": out})
        except Exception as e:
            logger.error(f"list_faces error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def find_face(self, which: str, select: bool = True, append: bool = False) -> Dict:
        """Find one face by description and select it: top/bottom/front/back/left/right or +x/-x/+y/-y/
        +z/-z (outermost planar face pointing that way), largest, smallest, largest_hole,
        smallest_hole, or hole:<diameter mm>."""
        try:
            doc, err = self._geo_part()
            if err:
                return err
            w = (which or "").strip().lower()
            faces = self._geo_faces(doc)
            infos = [(f, self._geo_face(doc, f, i, with_id=False)) for i, f in enumerate(faces)]
            pick = None
            if w in _DIRS:
                d = _DIRS[w]
                cands = [(f, i) for f, i in infos if i["kind"] == "plane" and _dot(i["normal"], d) > 0.999]
                if cands:   # outermost along d, then largest
                    pick = max(cands, key=lambda t: (round(_dot(t[1]["point_mm"], d), 3), t[1]["area_mm2"]))
            elif w in ("largest", "smallest"):
                pick = (max if w == "largest" else min)(infos, key=lambda t: t[1]["area_mm2"])
            elif w in ("largest_hole", "smallest_hole"):
                holes = [t for t in infos if t[1]["kind"] == "hole"]
                if holes:
                    pick = (max if w == "largest_hole" else min)(holes, key=lambda t: t[1]["diameter_mm"])
            elif w.startswith("hole:"):
                dia = float(w.split(":", 1)[1].replace("mm", ""))
                holes = [t for t in infos if t[1]["kind"] == "hole" and abs(t[1]["diameter_mm"] - dia) < 0.01]
                pick = holes[0] if holes else None
            else:
                return self._result(False, "which: top/bottom/front/back/left/right, +x..-z, largest, smallest, "
                                    "largest_hole, smallest_hole or hole:<diameter>", SwErrors.swInvalidInput)
            if pick is None:
                return self._result(False, f"No face matches '{which}'", SwErrors.swFeatureError)
            face, info = pick
            info["id"] = self._geo_id(doc, face)
            if select:
                info["selected"] = self._geo_select(doc, face, append)
            return self._result(True, f"{which}: {info['kind']} face, {info['area_mm2']} mm^2", SwErrors.swSuccess, info)
        except Exception as e:
            logger.error(f"find_face error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ------------------------------------------------------------------ edges
    def list_edges(self, kind: str = None, limit: int = 300) -> Dict:
        """Edges of the active part: kind line / circle / other, length, ends or centre and diameter,
        and an id for select_by_id."""
        try:
            doc, err = self._geo_part()
            if err:
                return err
            out = []
            for b in self._geo_bodies(doc):
                for e in list(_v(b, "GetEdges") or []):
                    curve = _v(e, "GetCurve")
                    info = {"index": len(out)}
                    sv, ev = _v(e, "GetStartVertex"), _v(e, "GetEndVertex")
                    ends = [list(_v(x, "GetPoint"))[:3] for x in (sv, ev) if x is not None]
                    if _v(curve, "IsLine") and len(ends) == 2:
                        info.update(kind="line", start_mm=[_r(c * 1000) for c in ends[0]],
                                    end_mm=[_r(c * 1000) for c in ends[1]],
                                    length_mm=_r(math.dist(ends[0], ends[1]) * 1000, 4),
                                    point_mm=[_r((ends[0][i] + ends[1][i]) * 500) for i in range(3)])
                    elif _v(curve, "IsCircle"):
                        cp = list(_v(curve, "CircleParams"))
                        info.update(kind="circle", center_mm=[_r(c * 1000) for c in cp[0:3]],
                                    axis=[_r(c) for c in cp[3:6]], diameter_mm=_r(2 * cp[6] * 1000, 4))
                        if ends:
                            info["point_mm"] = [_r(c * 1000) for c in ends[0]]
                    else:
                        info["kind"] = "other"
                    if kind and info["kind"] != kind:
                        continue
                    info["id"] = self._geo_id(doc, e)
                    out.append(info)
                    if len(out) >= int(limit):
                        break
            return self._result(True, f"{len(out)} edge(s)", SwErrors.swSuccess, {"edges": out})
        except Exception as e:
            logger.error(f"list_edges error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ------------------------------------------------------------------ by point
    def select_geometry(self, kind: str, x: float, y: float, z: float, append: bool = False,
                        component: str = None, unit: str = None) -> Dict:
        """Select the face or edge nearest a point: kind=face runs select_face (works on hidden
        faces; component for a point in that part's own coordinates in an assembly), kind=edge
        runs select_edge."""
        k = (kind or "").strip().lower()
        if k == "face":
            return self.select_face(x, y, z, append=append, component=component, unit=unit)
        if k == "edge":
            if component:
                return self._result(False, "component works only with kind=face; for an edge in an "
                                    "assembly, open the part or use list_edges and select_by_id",
                                    SwErrors.swInvalidInput)
            return self.select_edge(x, y, z, append=append, unit=unit)
        return self._result(False, f"kind must be face or edge, not {kind!r}", SwErrors.swInvalidInput)

    # ------------------------------------------------------------------ ids
    def select_by_id(self, id: str, append: bool = False, mark: int = 0) -> Dict:
        """Select a face or edge by the id list_faces / list_edges / find_face gave."""
        try:
            doc, err = self._geo_part()
            if err:
                return err
            obj, code = self._geo_resolve(doc, id)
            if obj is None:
                return self._result(False, f"Id no longer resolves (error {code}); the face may be gone",
                                    SwErrors.swSelectionError)
            ok = self._geo_select(doc, obj, append, mark)
            data = {"selected": ok}
            try:
                data.update(self._geo_face(doc, obj, None, with_id=False))
            except Exception:
                pass
            return self._result(ok, "Selected" if ok else "Could not select", SwErrors.swSuccess if ok
                                else SwErrors.swSelectionError, data)
        except Exception as e:
            logger.error(f"select_by_id error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swSelectionError)

    # ------------------------------------------------------------------ recognition
    def _geo_holes(self, doc):
        groups = {}
        for i, f in enumerate(self._geo_faces(doc)):
            info = self._geo_face(doc, f, i, with_id=False)
            if info["kind"] != "hole":
                continue
            ax = info["axis"]
            if max(ax, key=abs) < 0:      # one direction per axis
                ax = [-a for a in ax]
            c = info["center_mm"]
            # key on the axis line: drop the component along the axis
            t = _dot(c, ax)
            foot = tuple(round(c[k] - t * ax[k], 2) for k in range(3))
            key = (foot, tuple(round(a, 3) for a in ax), round(info["diameter_mm"], 3))
            g = groups.setdefault(key, {"diameter_mm": info["diameter_mm"], "axis": [round(a, 4) for a in ax],
                                        "center_mm": list(foot), "depth_mm": 0.0, "faces": 0})
            g["depth_mm"] = round(g["depth_mm"] + info["length_mm"], 3)
            g["faces"] += 1
        holes = sorted(groups.values(), key=lambda g: (g["diameter_mm"], g["center_mm"]))
        sizes = {}
        for h in holes:
            sizes[h["diameter_mm"]] = sizes.get(h["diameter_mm"], 0) + 1
        return holes, [{"diameter_mm": d, "count": n} for d, n in sorted(sizes.items())]

    def recognize_holes(self) -> Dict:
        """Holes of the active part (also imported, featureless parts): each hole's diameter, axis,
        centre line and depth, plus a count per diameter. A counterbore shows as two holes on one axis."""
        try:
            doc, err = self._geo_part()
            if err:
                return err
            holes, sizes = self._geo_holes(doc)
            return self._result(True, f"{len(holes)} hole(s)", SwErrors.swSuccess, {"holes": holes, "sizes": sizes})
        except Exception as e:
            logger.error(f"recognize_holes error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def import_step(self, filepath: str) -> Dict:
        """Open a STEP / IGES / Parasolid file as a new part and report volume, size, faces and holes.
        The new part is unsaved; save_document to keep it."""
        import os
        try:
            if not os.path.isfile(filepath):
                return self._result(False, f"No such file: {filepath}", SwErrors.swInvalidInput)
            sw = self._sw_app
            if sw is None:
                return self._result(False, "Not connected to SolidWorks", SwErrors.swUnknownError)
            imp = sw.GetImportFileData(filepath)
            errs = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            before = self._open_docs_or_none()
            doc = sw.LoadFile4(filepath, "r", imp if imp is not None else
                               win32com.client.VARIANT(pythoncom.VT_DISPATCH, None), errs)
            if doc is not None:
                # A new, unsaved part made by this import. Only claim it when it verifiably was not open
                # before: if LoadFile4 handed back a document that was already open, it stays the user's.
                from ..docguard import same_instance
                if before is not None and not any(same_instance(doc, d) for d in before):
                    self._register_created(doc)
            if doc is None:
                return self._result(False, f"Import failed (error {errs.value})", SwErrors.swFileLoadError
                                    if hasattr(SwErrors, "swFileLoadError") else SwErrors.swUnknownError)
            if doc.GetType != 1:
                return self._result(True, f"Imported {os.path.basename(filepath)} (not a part)", SwErrors.swSuccess,
                                    {"title": doc.GetTitle})
            doc.ForceRebuild3(False)
            bodies = self._geo_bodies(doc)
            data = {"title": doc.GetTitle, "bodies": len(bodies)}
            try:
                mp = doc.Extension.CreateMassProperty
                data["volume_mm3"] = _r(mp.Volume * 1e9, 3)
            except Exception:
                pass
            if bodies:
                bx = [list(b.GetBodyBox()) for b in bodies]
                lo = [min(b[i] for b in bx) for i in range(3)]
                hi = [max(b[i + 3] for b in bx) for i in range(3)]
                data["size_mm"] = [_r((hi[i] - lo[i]) * 1000, 3) for i in range(3)]
            faces = self._geo_faces(doc)
            kinds = {}
            for i, f in enumerate(faces):
                k = self._geo_face(doc, f, i, with_id=False)["kind"]
                kinds[k] = kinds.get(k, 0) + 1
            data["faces"] = kinds
            data["holes"], data["hole_sizes"] = self._geo_holes(doc)
            return self._result(True, f"Imported {os.path.basename(filepath)} as {doc.GetTitle}", SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"import error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
