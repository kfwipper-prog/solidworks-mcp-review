"""
Self-test, 3D-print checks and mesh comparison (SolidWorks 2026)
----------------------------------------------------------------
- self_test: proves the whole chain works (connection, template, sketch, extrude, mass
  properties) on a throw-away part, then closes ONLY that part and returns to the document that
  was active before. Nothing else is touched.
- _printability_data: overhangs that need support, bed contact, height and fit for a build
  direction, from the part's tessellation. dfm_check(process="fdm") reports it; the old
  check_printability tool is an alias of that (tool_aliases.py).
- compare_to_mesh: how far an STL (scan, export, supplier mesh) is from the active part: volume and
  size of each, and the deviation of mesh points from the part's faces.

Credits (MIT, re-implemented): hjbaard/SolidWorks-MCP (c) 2026 Henk Jan Baard for the ideas of a
printability check from face tessellation and of comparing a part with a mesh; andrewbartels1/SolidworksMCP-python
(c) 2025 ESPO Corporation for the idea of a built-in self test.
"""

import math
import os
import struct
import logging
import traceback
from typing import Dict, List

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

_UP = {"+x": (1, 0, 0), "-x": (-1, 0, 0), "+y": (0, 1, 0), "-y": (0, -1, 0), "+z": (0, 0, 1), "-z": (0, 0, -1)}


def _v(obj, name, *args):
    val = getattr(obj, name)
    return val(*args) if callable(val) and not hasattr(val, "_oleobj_") else val


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _area(a, b, c):
    ab = [b[i] - a[i] for i in range(3)]
    ac = [c[i] - a[i] for i in range(3)]
    cr = (ab[1] * ac[2] - ab[2] * ac[1], ab[2] * ac[0] - ab[0] * ac[2], ab[0] * ac[1] - ab[1] * ac[0])
    return math.sqrt(_dot(cr, cr)) / 2


def read_stl(path) -> List[tuple]:
    """Triangles [(a, b, c), ...] of an ASCII or binary STL, in the file's units."""
    with open(path, "rb") as fh:
        data = fh.read()
    tris = []
    if len(data) >= 84:
        n = struct.unpack("<I", data[80:84])[0]
        if 84 + 50 * n == len(data):
            for k in range(n):
                vals = struct.unpack("<12f", data[84 + 50 * k:84 + 50 * k + 48])
                tris.append((vals[3:6], vals[6:9], vals[9:12]))
            return tris
    pts = []
    for line in data.decode("ascii", "ignore").splitlines():
        line = line.strip()
        if line.startswith("vertex"):
            pts.append(tuple(float(x) for x in line.split()[1:4]))
            if len(pts) == 3:
                tris.append(tuple(pts))
                pts = []
    return tris


class PolishOperations:
    """Mixin: self_test, check_printability, compare_to_mesh."""

    # ------------------------------------------------------------------ self test
    def self_test(self) -> Dict:
        """Build a 40 x 20 x 10 mm block in a new throw-away part, check its volume is 8000 mm^3,
        then close that part (unsaved) and re-activate the document that was active before."""
        checks = []
        sw = self._sw_app
        if sw is None:
            r = self.connect()
            checks.append({"step": "connect", "ok": bool(r.get("success")), "detail": r.get("message")})
            sw = self._sw_app
            if sw is None:
                return self._result(False, "Could not connect to SolidWorks", SwErrors.swUnknownError, {"checks": checks})
        try:
            checks.append({"step": "connect", "ok": True, "detail": _v(sw, "RevisionNumber")})
            prev = sw.ActiveDoc
            prev_title = prev.GetTitle if prev is not None else None
            before = {d.GetTitle for d in list(_v(sw, "GetDocuments") or [])}
            r = self.create_new_part()
            doc = sw.ActiveDoc
            title = doc.GetTitle if doc is not None else None
            ok_new = bool(r.get("success")) and title is not None and title not in before
            checks.append({"step": "new part", "ok": ok_new, "detail": title})
            if not ok_new:
                return self._result(False, "Could not create a test part", SwErrors.swUnknownError, {"checks": checks})
            try:
                steps = [("sketch", self.create_sketch("Front")),
                         ("rectangle", self.draw_rectangle(-20, -10, 20, 10, unit="mm")),
                         ("extrude", self.extrude_sketch(10, unit="mm"))]
                for name, res in steps:
                    checks.append({"step": name, "ok": bool(res.get("success")), "detail": res.get("message")})
                vol = doc.Extension.CreateMassProperty.Volume * 1e9
                checks.append({"step": "volume 8000 mm^3", "ok": abs(vol - 8000) < 0.01, "detail": round(vol, 3)})
            finally:
                if sw.ActiveDoc is not None and sw.ActiveDoc.GetTitle == title:
                    self._close_doc(sw.ActiveDoc)      # refused unless it is our unsaved test part
                closed = title not in {d.GetTitle for d in list(_v(sw, "GetDocuments") or [])}
                checks.append({"step": "close test part", "ok": closed, "detail": title})
                if prev_title:
                    e = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
                    sw.ActivateDoc3(prev_title, False, 0, e)
            ok = all(c["ok"] for c in checks)
            return self._result(ok, "Self test passed" if ok else "Self test FAILED: " +
                                ", ".join(c["step"] for c in checks if not c["ok"]),
                                SwErrors.swSuccess if ok else SwErrors.swUnknownError, {"checks": checks})
        except Exception as e:
            logger.error(f"self_test error: {e}\n{traceback.format_exc()}")
            checks.append({"step": "exception", "ok": False, "detail": str(e)})
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError, {"checks": checks})

    # ------------------------------------------------------------------ printability
    def _pol_triangles(self, doc):
        """[(face_index, a, b, c, unit outward normal)] in mm."""
        out = []
        idx = 0
        for b in list(doc.GetBodies2(0, True) or []):
            for f in list(_v(b, "GetFaces") or []):
                tris = list(f.GetTessTriangles(True) or [])
                norms = list(_v(f, "GetTessNorms") or [])
                for t in range(min(len(tris), len(norms)) // 9):
                    a, b_, c = (tuple(x * 1000 for x in tris[9 * t + 3 * k:9 * t + 3 * k + 3]) for k in range(3))
                    n = [sum(norms[9 * t + 3 * k + i] for k in range(3)) for i in range(3)]
                    ln = math.sqrt(_dot(n, n))
                    if ln:
                        out.append((idx, a, b_, c, [x / ln for x in n]))
                idx += 1
        return out

    def _printability_data(self, doc, up: str = "+z", overhang_deg: float = 45.0,
                           bed_mm: List[float] = None):
        """Tessellation-based print check for build direction `up`: downward faces leaning past
        overhang_deg from vertical need support (flat and curved faces alike), bed contact area,
        height, size along X/Y/Z and, with bed_mm, whether that size fits. None if there is no solid
        body. Raises ValueError for a bad `up` or angle. dfm_check(process="fdm") adds this block."""
        u = _UP.get((up or "+z").lower())
        if u is None or not 0 < overhang_deg < 90:
            raise ValueError("up: +x..-z; overhang_deg between 0 and 90")
        tris = self._pol_triangles(doc)
        if not tris:
            return None
        heights = [_dot(p, u) for t in tris for p in t[1:4]]
        floor, top = min(heights), max(heights)
        limit = math.sin(math.radians(overhang_deg))
        down = [-x for x in u]
        over, bed, faces = 0.0, 0.0, {}
        for fi, a, b, c, n in tris:
            ar = _area(a, b, c)
            d = _dot(n, down)
            on_bed = max(_dot(p, u) for p in (a, b, c)) - floor < 0.01
            if on_bed and d > 0.999:
                bed += ar
            elif d > limit:
                over += ar
                faces[fi] = faces.get(fi, 0.0) + ar
        lo = [min(t[k][i] for t in tris for k in (1, 2, 3)) for i in range(3)]
        hi = [max(t[k][i] for t in tris for k in (1, 2, 3)) for i in range(3)]
        size = [round(hi[i] - lo[i], 3) for i in range(3)]
        data = {"up": up.lower(), "height_mm": round(top - floor, 3), "size_mm": size,
                "bed_contact_mm2": round(bed, 2), "overhang_mm2": round(over, 2),
                "support_faces": [{"face": k, "area_mm2": round(v, 2)} for k, v in sorted(faces.items())],
                "needs_support": over > 0.5}
        if bed_mm:
            data["fits_bed"] = all(size[i] <= bed_mm[i] for i in range(3))
        return data

    def check_printability(self, up: str = "+z", overhang_deg: float = 45.0, bed_mm: List[float] = None) -> Dict:
        """Old tool, now part of dfm_check(process="fdm") (tool_aliases.py). Kept as a method for
        tests/live: 3D-print check for build direction `up` (+x..-z)."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if doc.GetType != 1:
                return self._result(False, "Active document is not a part", SwErrors.swInvalidInput)
            try:
                data = self._printability_data(doc, up, overhang_deg, bed_mm)
            except ValueError as ve:
                return self._result(False, str(ve), SwErrors.swInvalidInput)
            if data is None:
                return self._result(False, "No solid body", SwErrors.swInvalidInput)
            data["up"] = up
            msg = (f"Needs support under {data['overhang_mm2']:.1f} mm^2" if data["needs_support"]
                   else "No support needed") + f"; {data['bed_contact_mm2']:.1f} mm^2 on the bed"
            return self._result(True, msg, SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"printability error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    # ------------------------------------------------------------------ mesh compare
    def compare_to_mesh(self, stl_path: str, stl_unit: str = "mm", samples: int = 400, align: bool = True) -> Dict:
        """Compare the active part with an STL: volume and bounding box of each, and how far mesh
        points lie from the part's surface (max and mean, mm; up to `samples` points). align moves the
        mesh so its bounding-box corner meets the part's first (SolidWorks STL export often shifts
        parts into positive space); the offset used is returned."""
        try:
            doc, err = self.get_active_doc()
            if err:
                return err
            if doc.GetType != 1:
                return self._result(False, "Active document is not a part", SwErrors.swInvalidInput)
            if not os.path.isfile(stl_path):
                return self._result(False, f"No such file: {stl_path}", SwErrors.swInvalidInput)
            k = {"mm": 1.0, "m": 1000.0, "inch": 25.4, "in": 25.4, "cm": 10.0}.get(stl_unit, 1.0)
            tris = [tuple(tuple(c * k for c in p) for p in t) for t in read_stl(stl_path)]
            if not tris:
                return self._result(False, "No triangles in the STL", SwErrors.swInvalidInput)
            mvol = abs(sum(_dot(a, (b[1] * c[2] - b[2] * c[1], b[2] * c[0] - b[0] * c[2], b[0] * c[1] - b[1] * c[0]))
                           for a, b, c in tris) / 6.0)
            pts = list({p for t in tris for p in t})
            lo = [min(p[i] for p in pts) for i in range(3)]
            hi = [max(p[i] for p in pts) for i in range(3)]
            pvol = doc.Extension.CreateMassProperty.Volume * 1e9
            bodies = list(doc.GetBodies2(0, True) or [])
            bb = [list(b.GetBodyBox()) for b in bodies]
            plo = [min(b[i] for b in bb) * 1000 for i in range(3)]
            phi = [max(b[i + 3] for b in bb) * 1000 for i in range(3)]
            shift = [plo[i] - lo[i] for i in range(3)] if align else [0.0, 0.0, 0.0]
            # sample points spread over the mesh by area (vertices alone miss flat regions), seeded
            import random
            rng = random.Random(0)
            areas = [_area(*t) for t in tris]
            total = sum(areas) or 1.0
            pts = []
            for t, ar in zip(tris, areas):
                m = max(1, round(int(samples) * ar / total))
                for _ in range(m):
                    r1, r2 = rng.random(), rng.random()
                    if r1 + r2 > 1:
                        r1, r2 = 1 - r1, 1 - r2
                    a, b, c = t
                    pts.append(tuple(a[i] + r1 * (b[i] - a[i]) + r2 * (c[i] - a[i]) + shift[i] for i in range(3)))
            faces = [f for b in bodies for f in list(_v(b, "GetFaces") or [])]
            dev = []
            for p in pts:
                pm = tuple(c / 1000 for c in p)
                best = float("inf")
                for f in faces:
                    q = list(f.GetClosestPointOn(*pm))[:3]
                    best = min(best, math.dist(pm, q))
                dev.append(best * 1000)
            data = {"mesh_volume_mm3": round(mvol, 2), "part_volume_mm3": round(pvol, 2),
                    "volume_diff_pct": round(100 * (mvol - pvol) / pvol, 3) if pvol else None,
                    "mesh_size_mm": [round(hi[i] - lo[i], 3) for i in range(3)],
                    "part_size_mm": [round(phi[i] - plo[i], 3) for i in range(3)],
                    "max_deviation_mm": round(max(dev), 4), "mean_deviation_mm": round(sum(dev) / len(dev), 4),
                    "points_checked": len(dev), "triangles": len(tris),
                    "alignment_offset_mm": [round(x, 4) for x in shift]}
            return self._result(True, f"Max deviation {data['max_deviation_mm']} mm, volume diff "
                                f"{data['volume_diff_pct']} %", SwErrors.swSuccess, data)
        except Exception as e:
            logger.error(f"mesh compare error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
