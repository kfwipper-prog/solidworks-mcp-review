"""
Design-for-manufacturing checks (SolidWorks 2026)
-------------------------------------------------
dfm_check(process=...) inspects the active part's geometry and points at problem faces/edges:

  mill   3-axis milling: sharp inside vertical corners, inside radii smaller than a practical end
         mill, deep narrow pockets (tool reach), hole depth/diameter, thin walls, faces that need an
         angled setup, number of setups.
  lathe  turning: is it really a turned part (features off the axis), long bores, deep grooves,
         sharp inside corners, slenderness (needs tailstock).
  plate  waterjet/laser from plate: constant thickness, nothing that isn't cut straight through,
         holes/slots smaller than the plate thickness, thin webs.
  fdm    filament printing: best of 6 build orientations, overhangs > 45 deg, long bridges, thin
         walls, small vertical holes (print undersize), large horizontal holes, build volume.

Every issue has severity (error / warning / info), what and why, a fix, and a location in mm; the
offending faces can be selected in SolidWorks (highlight=true) so the user sees them.
Rules are deliberately simple shop rules of thumb, not a quote from a machine shop.
"""

import math
import logging
import traceback
from typing import Dict, List, Optional

import win32com.client
import pythoncom

from ..constants import SwErrors

logger = logging.getLogger(__name__)

_AXES = {"+X": (1, 0, 0), "-X": (-1, 0, 0), "+Y": (0, 1, 0), "-Y": (0, -1, 0), "+Z": (0, 0, 1), "-Z": (0, 0, -1)}

DEFAULTS = {
    "mill": {"min_inside_radius_mm": 1.5, "max_tool_reach_ratio": 4.0, "hole_depth_ratio_warn": 6.0,
             "hole_depth_ratio_max": 10.0, "min_wall_mm": 0.8, "min_hole_mm": 1.0},
    "lathe": {"max_bore_ratio": 4.0, "max_slenderness": 6.0, "min_groove_mm": 1.5, "nose_radius_mm": 0.4},
    "plate": {"min_hole_factor": 1.0, "min_feature_mm": 1.0, "min_web_factor": 1.0},
    "fdm": {"nozzle_mm": 0.4, "min_wall_mm": 0.8, "overhang_deg": 45.0, "max_bridge_mm": 10.0,
            "hole_shrink_mm": 0.2, "max_horizontal_hole_mm": 6.0, "build_volume_mm": [256, 256, 256],
            "min_pin_mm": 2.0},
}

RULES = {
    "mill": ["Inside vertical corners need a radius >= end mill radius (>= 1.5 mm / 1/16 in; larger is "
             "cheaper). Square inside corners need dog-bone or T-bone reliefs.",
             "Pocket depth <= 4x the tool diameter that fits its corners.",
             "Holes: standard drill sizes, depth <= 6x diameter (10x max), avoid blind tapped holes "
             "shallower than 1.5x thread diameter + tap point.",
             "Walls >= 0.8 mm metal, >= 1.5 mm plastic; floors and walls square to a few setup directions.",
             "Put features on as few sides as possible (each extra side = another setup)."],
    "lathe": ["Keep the part axisymmetric; off-axis holes/flats need live tooling or a mill op.",
              "Bores <= 4x diameter deep; grooves >= 1.5 mm wide; inside corners get a >= 0.4 mm radius.",
              "Length > 6x diameter needs tailstock support; add a chamfer on outside edges."],
    "plate": ["Constant thickness, every feature cut straight through (no pockets, countersinks, fillets "
              "on the faces).",
              "Holes and slots >= plate thickness (laser on steel) and >= 1 mm; webs between cuts >= thickness.",
              "Ream/drill holes that need precision; laser/waterjet holes have taper and heat effects."],
    "fdm": ["Orient so the biggest flat face sits on the bed and overhangs stay <= 45 deg from vertical.",
            "Walls >= 2 nozzle widths (0.8 mm); pins >= 2 mm; bridges <= 10 mm.",
            "Vertical holes print ~0.2 mm undersize: add clearance or drill out; horizontal holes > 6 mm "
            "sag - use a teardrop or diamond top.",
            "Chamfer (not fillet) bottom edges; fillets are fine on vertical edges."],
}


def _nothing():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _unit(v):
    n = math.sqrt(_dot(v, v)) or 1.0
    return [x / n for x in v]


def _mm(p):
    return [round(v * 1000, 3) for v in p]


def _fmt_len(m):
    return f"{m * 1000:.2f} mm ({m / 0.0254:.3f} in)"


class DFMOperations:
    """Mixin: manufacturability checks."""

    # ------------------------------------------------------------ geometry model
    def _dfm_faces(self, doc):
        out = []
        for b in (doc.GetBodies2(0, True) or []):
            for f in (b.GetFaces() or []):
                s = f.GetSurface
                box = list(f.GetBox)
                c = [(box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2]
                rec = {"face": f, "box": box, "area": f.GetArea, "center": c}
                if s.IsPlane:
                    rec["kind"] = "plane"
                    rec["normal"] = _unit(list(f.Normal))
                    cp = list(f.GetClosestPointOn(*c))[:3]
                    rec["point"] = cp
                    rec["offset"] = _dot(cp, rec["normal"])
                elif s.IsCylinder:
                    p = list(s.CylinderParams)
                    rec["kind"] = "cylinder"
                    rec["axis_pt"], rec["axis"], rec["radius"] = p[:3], _unit(p[3:6]), p[6]
                    # axial extent from the face's edge geometry
                    proj = []
                    for e in (f.GetEdges or []):
                        try:
                            cp = list(e.GetCurveParams2)
                            for q in (cp[0:3], cp[3:6]):
                                proj.append(_dot([q[k] - p[k] for k in range(3)], rec["axis"]))
                            if e.GetCurve.IsCircle:
                                cc = list(e.GetCurve.CircleParams)[:3]
                                proj.append(_dot([cc[k] - p[k] for k in range(3)], rec["axis"]))
                        except Exception:
                            pass
                    rec["length"] = (max(proj) - min(proj)) if proj else 0.0
                    full_area = 2 * math.pi * p[6] * rec["length"]
                    rec["full"] = full_area > 0 and rec["area"] / full_area > 0.98
                    try:
                        cp = list(f.GetClosestPointOn(*c))[:3]
                        ev = list(s.EvaluateAtPoint(*cp))
                        n = [-v for v in ev[:3]] if f.FaceInSurfaceSense else ev[:3]
                        radial = [cp[k] - p[k] for k in range(3)]
                        d = _dot(radial, rec["axis"])
                        radial = [radial[k] - d * rec["axis"][k] for k in range(3)]
                        rec["concave"] = _dot(radial, n) < 0
                        rec["point"] = cp
                    except Exception:
                        rec["concave"] = False
                        rec["point"] = c
                else:
                    rec["kind"] = "cone" if s.IsCone else ("torus" if s.IsTorus else
                                                           ("sphere" if s.IsSphere else "freeform"))
                    try:
                        rec["point"] = list(f.GetClosestPointOn(*c))[:3]
                    except Exception:
                        rec["point"] = c
                out.append(rec)
        return out

    @staticmethod
    def _principal(n, tol=1e-6):
        for k, v in _AXES.items():
            if _dot(n, v) > 1 - tol:
                return k
        return None

    def _issue(self, issues, sev, check, msg, fix, point=None, faces=None, value=None):
        it = {"severity": sev, "check": check, "issue": msg, "fix": fix}
        if point is not None:
            it["location_mm"] = _mm(point)
        if value is not None:
            it["value"] = value
        if faces:
            it["_faces"] = faces
        issues.append(it)

    def _opposed_planes(self, faces, max_gap, material_between=True):
        """Pairs of parallel planar faces facing away from each other (material between them) or toward
        each other (a gap) closer than max_gap whose outlines overlap. Returns (gap, f1, f2, mid point)."""
        planes = [f for f in faces if f["kind"] == "plane"]
        out = []
        for i in range(len(planes)):
            a = planes[i]
            for j in range(i + 1, len(planes)):
                b = planes[j]
                if _dot(a["normal"], b["normal"]) > -0.9999:
                    continue
                n = a["normal"]
                gap = (a["offset"] - _dot(b["point"], n))       # >0: b is behind a (inside material side)
                if material_between and gap <= 1e-7:
                    continue
                if not material_between:
                    gap = -gap
                    if gap <= 1e-7:
                        continue
                if gap >= max_gap:
                    continue
                # outlines overlap when projected along n: compare boxes on the two other axes
                ba, bb = a["box"], b["box"]
                ax = max(range(3), key=lambda k: abs(n[k]))
                ok = True
                for k in range(3):
                    if k == ax:
                        continue
                    if min(ba[k + 3], bb[k + 3]) - max(ba[k], bb[k]) < 1e-6:
                        ok = False
                        break
                if not ok:
                    continue
                mid = [(a["point"][k] + b["point"][k]) / 2 for k in range(3)]
                out.append((gap, a, b, mid))
        return out

    def _accessible(self, f, faces):
        """Can a tool come straight at planar face f along its normal (nothing of the part in front)?"""
        n = f["normal"]
        ax = max(range(3), key=lambda k: abs(n[k]))
        ba = f["box"]
        for g in faces:
            if g is f:
                continue
            bb = g["box"]
            # g must be in front of f
            front = max(_dot(q, n) for q in (bb[0:3], bb[3:6], [bb[0], bb[4], bb[2]], [bb[3], bb[1], bb[5]]))
            if front <= f["offset"] + 1e-6:
                continue
            overlap = True
            for k in range(3):
                if k == ax:
                    continue
                if min(ba[k + 3], bb[k + 3]) - max(ba[k], bb[k]) < 1e-6:
                    overlap = False
                    break
            if not overlap:
                continue
            if g["kind"] == "plane" and _dot(g["normal"], n) < -0.5:
                return False   # a face looking back at f = material in the way
        return True

    # ------------------------------------------------------------ processes
    def _check_mill(self, doc, faces, P, issues):
        # 1. sharp inside vertical corners
        sharp = 0
        for body in (doc.GetBodies2(0, True) or []):
            for e in (body.GetEdges() or []):
                try:
                    c = e.GetCurve
                    if not c.IsLine:
                        continue
                    adj = e.GetTwoAdjacentFaces2
                    if not adj or len(adj) < 2 or adj[0] is None or adj[1] is None:
                        continue
                    s1, s2 = adj[0].GetSurface, adj[1].GetSurface
                    if not (s1.IsPlane and s2.IsPlane):
                        continue
                    d = _unit(list(c.LineParams)[3:6])
                    if self._edge_convexity(e) != "concave":
                        continue
                    # a flat end mill leaves this corner sharp if it can come straight at one of the two
                    # faces (that face is the floor, the tool's side cuts the other). Inside a pocket both
                    # walls are blocked by the opposite wall -> the tool axis runs along the corner -> radius.
                    recs = [next((r for r in faces if self._sw_app.IsSame(r["face"], a) == 1), None) for a in adj]
                    if any(r is not None and self._accessible(r, faces) for r in recs):
                        continue
                    cp = list(e.GetCurveParams2)
                    mid = [(cp[k] + cp[3 + k]) / 2 for k in range(3)]
                    sharp += 1
                    tool_ax = self._principal([abs(v) for v in d]) or "angled"
                    self._issue(issues, "error", "sharp inside corner",
                                f"Sharp inside corner along {tool_ax.strip('+')} ({_fmt_len(math.dist(cp[0:3], cp[3:6]))} "
                                "long): a rotating end mill can't cut a square inside corner.",
                                f"Fillet it with R >= {P['min_inside_radius_mm']} mm (bigger = faster, e.g. R3 mm "
                                "or 1/8 in), or add a dog-bone relief if a square part must fit.",
                                mid, [adj[0], adj[1]])
                except Exception:
                    continue
        # 2. inside radii (concave partial cylinders) vs tool + reach
        for f in faces:
            if f["kind"] != "cylinder" or not f.get("concave") or f.get("full"):
                continue
            r = f["radius"]
            if r * 1000 < P["min_inside_radius_mm"] - 1e-6:
                self._issue(issues, "warning", "small inside radius",
                            f"Inside radius R{r * 1000:.2f} mm needs a {2 * r * 1000:.2f} mm or smaller end mill.",
                            f"Use R >= {P['min_inside_radius_mm']} mm where you can.", f["point"], [f["face"]],
                            round(r * 1000, 3))
            depth = f["length"]
            if r > 0 and depth / (2 * r) > P["max_tool_reach_ratio"]:
                self._issue(issues, "warning", "deep narrow pocket",
                            f"Corner R{r * 1000:.2f} mm is {depth * 1000:.1f} mm deep ({depth / (2 * r):.1f}x the "
                            "tool diameter): needs a long, slow, chattery tool.",
                            f"Increase the corner radius to >= {depth * 1000 / (2 * P['max_tool_reach_ratio']):.1f} mm "
                            "or make the pocket shallower.", f["point"], [f["face"]], round(depth / (2 * r), 2))
        # 3. holes
        for f in faces:
            if f["kind"] != "cylinder" or not f.get("concave") or not f.get("full"):
                continue
            dia, depth = 2 * f["radius"], f["length"]
            ratio = depth / dia if dia else 0
            if dia * 1000 < P["min_hole_mm"]:
                self._issue(issues, "warning", "tiny hole", f"Hole dia {dia * 1000:.2f} mm is very small to drill.",
                            "Use >= 1 mm, or EDM/laser.", f["point"], [f["face"]], round(dia * 1000, 3))
            if ratio > P["hole_depth_ratio_max"]:
                self._issue(issues, "error", "deep hole", f"Hole dia {dia * 1000:.2f} mm is {ratio:.1f}x as deep "
                            "as wide.", f"Keep depth <= {P['hole_depth_ratio_warn']:.0f}x dia, or drill from both sides.",
                            f["point"], [f["face"]], round(ratio, 2))
            elif ratio > P["hole_depth_ratio_warn"]:
                self._issue(issues, "warning", "deep hole", f"Hole dia {dia * 1000:.2f} mm is {ratio:.1f}x as deep "
                            "as wide (needs peck drilling / long drill).",
                            "Fine if needed; shorter is cheaper.", f["point"], [f["face"]], round(ratio, 2))
            if self._principal([abs(v) for v in f["axis"]]) is None:
                self._issue(issues, "warning", "angled hole", f"Hole dia {dia * 1000:.2f} mm is not square to any "
                            "side of the part.", "Needs an angled setup or 4/5-axis; align it with a side if "
                            "possible.", f["point"], [f["face"]])
        # 4. thin walls
        for gap, a, b, mid in self._opposed_planes(faces, P["min_wall_mm"] / 1000):
            self._issue(issues, "warning", "thin wall", f"Wall {_fmt_len(gap)} thick.",
                        f"Make it >= {P['min_wall_mm']} mm (metal) / 1.5 mm (plastic) or expect chatter and bending.",
                        mid, [a["face"], b["face"]], round(gap * 1000, 3))
        # 5. setups and angled faces
        dirs = set()
        for f in faces:
            if f["kind"] == "plane":
                k = self._principal(f["normal"])
                if k:
                    dirs.add(k)
                elif f["area"] > 1e-7:
                    self._issue(issues, "warning", "angled face",
                                f"Flat face at an angle (normal {[round(v, 3) for v in f['normal']]}).",
                                "Needs an angled fixture, a 4th axis or a chamfer/form tool; fine if it's a small "
                                "chamfer.", f["point"], [f["face"]])
        return {"setup_directions": sorted(dirs),
                "note": "Each side with machined faces is roughly one setup; stock faces (left as-is) don't count."}

    def _check_lathe(self, doc, faces, P, issues):
        cyls = [f for f in faces if f["kind"] == "cylinder"]
        if not cyls:
            self._issue(issues, "error", "not a turned part", "No cylindrical faces: this isn't a lathe part.",
                        "Use process='mill' or 'plate'.")
            return {}
        main = max(cyls, key=lambda f: f["area"])
        ax, ap = main["axis"], main["axis_pt"]

        def on_axis(f):
            if f["kind"] in ("cylinder",):
                d = [f["axis_pt"][k] - ap[k] for k in range(3)]
                t = _dot(d, ax)
                off = math.sqrt(max(0.0, _dot(d, d) - t * t))
                return abs(abs(_dot(f["axis"], ax)) - 1) < 1e-6 and off < 1e-6
            if f["kind"] == "plane":
                return abs(abs(_dot(f["normal"], ax)) - 1) < 1e-6
            return f["kind"] in ("cone", "torus", "sphere")
        off = [f for f in faces if not on_axis(f)]
        if off:
            self._issue(issues, "warning", "off-axis features",
                        f"{len(off)} face(s) are not turned about the main axis (flats, cross holes, slots).",
                        "Needs a mill op or live tooling; keep them if required, otherwise drop them.",
                        off[0]["point"], [f["face"] for f in off])
        # overall size
        projs, rads = [], []
        for f in faces:
            for q in (f["box"][0:3], f["box"][3:6]):
                projs.append(_dot([q[k] - ap[k] for k in range(3)], ax))
        for f in cyls:
            if on_axis(f) and not f.get("concave"):
                rads.append(f["radius"])
        L = max(projs) - min(projs) if projs else 0
        D = 2 * max(rads) if rads else 2 * main["radius"]
        if D and L / D > P["max_slenderness"]:
            self._issue(issues, "warning", "slender part", f"Length {L * 1000:.1f} mm is {L / D:.1f}x the "
                        "diameter.", "Needs tailstock/steady-rest support; keep L/D <= 6 if you can.",
                        main["point"], None, round(L / D, 2))
        for f in cyls:
            if not on_axis(f) or not f.get("concave"):
                continue
            dia, depth = 2 * f["radius"], f["length"]
            if dia and depth / dia > P["max_bore_ratio"]:
                self._issue(issues, "warning", "deep bore", f"Bore dia {dia * 1000:.2f} mm is {depth / dia:.1f}x "
                            "as deep as wide.", f"Boring bars reach ~{P['max_bore_ratio']:.0f}x dia; open it up or "
                            "make it shallower.", f["point"], [f["face"]], round(depth / dia, 2))
        # grooves: outside concave? (groove floor is a convex cylinder between two facing planes)
        for gap, a, b, mid in self._opposed_planes(faces, P["min_groove_mm"] / 1000, material_between=False):
            if abs(abs(_dot(a["normal"], ax)) - 1) < 1e-6:
                self._issue(issues, "warning", "narrow groove", f"Groove {_fmt_len(gap)} wide.",
                            f"Grooving tools are >= {P['min_groove_mm']} mm; widen it.", mid, [a["face"], b["face"]],
                            round(gap * 1000, 3))
        # sharp inside corners (concave circular edges without a fillet)
        n_sharp = 0
        for body in (doc.GetBodies2(0, True) or []):
            for e in (body.GetEdges() or []):
                try:
                    if not e.GetCurve.IsCircle:
                        continue
                    if self._edge_convexity(e) == "concave":
                        n_sharp += 1
                except Exception:
                    pass
        if n_sharp:
            self._issue(issues, "info", "inside corners", f"{n_sharp} sharp inside corner(s) (shoulders/grooves).",
                        f"The tool nose leaves ~R{P['nose_radius_mm']} mm anyway; model a small radius or an undercut "
                        "relief where a mating part must seat flat.")
        return {"axis": [round(v, 4) for v in ax], "length_mm": round(L * 1000, 3), "max_diameter_mm": round(D * 1000, 3)}

    def _check_plate(self, doc, faces, P, issues):
        planes = [f for f in faces if f["kind"] == "plane"]
        if not planes:
            self._issue(issues, "error", "not a plate", "No flat faces.", "Use another process.")
            return {}
        # the two biggest opposite faces define the plate
        big = sorted(planes, key=lambda f: -f["area"])
        top = big[0]
        n = top["normal"]
        bottoms = [f for f in planes if _dot(f["normal"], n) < -0.9999]
        if not bottoms:
            self._issue(issues, "error", "not a plate", "No face opposite the largest face.", "Use another process.")
            return {}
        bot = max(bottoms, key=lambda f: f["area"])
        t = top["offset"] - _dot(bot["point"], n)
        bad = []
        for f in faces:
            if f is top or f is bot:
                continue
            if f["kind"] == "plane":
                if abs(_dot(f["normal"], n)) < 1e-6:
                    continue        # side wall: cut straight through
                bad.append(f)       # extra flat level (pocket / step)
            elif f["kind"] == "cylinder" and abs(_dot(f["axis"], n)) > 1 - 1e-6 and f["length"] >= t - 1e-6:
                continue            # straight-through hole or round end
            else:
                bad.append(f)
        if bad:
            self._issue(issues, "error", "not cut straight through",
                        f"{len(bad)} face(s) aren't straight through the {_fmt_len(t)} plate (pockets, steps, "
                        "countersinks, chamfers or fillets on the faces).",
                        "Laser/waterjet only cut straight through. Remove them or plan a machining op after cutting.",
                        bad[0]["point"], [f["face"] for f in bad])
        minhole = max(P["min_hole_factor"] * t, P["min_feature_mm"] / 1000)
        for f in faces:
            if f["kind"] == "cylinder" and f.get("concave") and abs(_dot(f["axis"], n)) > 1 - 1e-6:
                dia = 2 * f["radius"]
                if dia < minhole - 1e-7:
                    self._issue(issues, "warning", "small hole", f"{'Hole' if f.get('full') else 'Inside radius'} "
                                f"dia {dia * 1000:.2f} mm in {t * 1000:.2f} mm plate.",
                                f"Make it >= {minhole * 1000:.2f} mm (~plate thickness), or cut undersize and drill.",
                                f["point"], [f["face"]], round(dia * 1000, 3))
        for gap, a, b, mid in self._opposed_planes(faces, minhole, material_between=False):
            if abs(_dot(a["normal"], n)) < 1e-6:
                self._issue(issues, "warning", "narrow slot", f"Slot/gap {_fmt_len(gap)} wide in "
                            f"{t * 1000:.2f} mm plate.", f"Make it >= {minhole * 1000:.2f} mm.", mid,
                            [a["face"], b["face"]], round(gap * 1000, 3))
        minweb = P["min_web_factor"] * t
        for gap, a, b, mid in self._opposed_planes(faces, minweb, material_between=True):
            if abs(_dot(a["normal"], n)) < 1e-6:
                self._issue(issues, "warning", "thin web", f"Web {_fmt_len(gap)} between cuts.",
                            f"Keep >= {minweb * 1000:.2f} mm (plate thickness) or it warps/burns away.", mid,
                            [a["face"], b["face"]], round(gap * 1000, 3))
        return {"thickness_mm": round(t * 1000, 3), "thickness_in": round(t / 0.0254, 4),
                "normal": [round(v, 4) for v in n],
                "export": "Make a drawing of the flat face (or use export_file with .dxf from a drawing) for the cutter."}

    def _check_fdm(self, doc, faces, P, issues, build_direction=None):
        thr = math.cos(math.radians(90 - P["overhang_deg"]))   # downward component beyond which support is needed
        mins = {}
        total_area = sum(f["area"] for f in faces) or 1
        best = None
        for name, up in _AXES.items():
            if build_direction and name != build_direction:
                continue
            down = [-v for v in up]
            lows = [min(_dot(q, up) for q in (f["box"][0:3], f["box"][3:6])) for f in faces]
            base = min(lows)
            bed_area = sum(f["area"] for f in faces
                           if f["kind"] == "plane" and _dot(f["normal"], down) > 0.9999
                           and abs(_dot(f["point"], up) - base) < 1e-6)
            over = 0.0
            for f in faces:
                if f["kind"] == "plane":
                    dn = _dot(f["normal"], down)
                    if dn > thr and abs(_dot(f["point"], up) - base) > 1e-6:
                        over += f["area"]
                elif f["kind"] == "cylinder" and not f.get("concave"):
                    pass
            ext = [max(_dot(q, a) for f in faces for q in (f["box"][0:3], f["box"][3:6])) -
                   min(_dot(q, a) for f in faces for q in (f["box"][0:3], f["box"][3:6])) for a in
                   [_AXES["+X"], _AXES["+Y"], _AXES["+Z"]]]
            h = ext[[0, 1, 2][[abs(v) for v in up].index(1)]]
            score = over / total_area * 3 - bed_area / total_area + h * 0.5
            mins[name] = {"support_area_mm2": round(over * 1e6, 1), "bed_contact_mm2": round(bed_area * 1e6, 1),
                          "height_mm": round(h * 1000, 2)}
            if best is None or score < best[0]:
                best = (score, name)
        up_name = best[1]
        up = _AXES[up_name]
        down = [-v for v in up]
        base = min(min(_dot(q, up) for q in (f["box"][0:3], f["box"][3:6])) for f in faces)
        # overhang faces in the chosen orientation
        for f in faces:
            if f["kind"] == "plane":
                dn = _dot(f["normal"], down)
                if dn > thr and abs(_dot(f["point"], up) - base) > 1e-6:
                    ang = math.degrees(math.acos(min(1, dn)))
                    if dn > 0.9999:
                        # flat ceiling: bridge if not too wide
                        bx = f["box"]
                        dims = sorted([bx[3] - bx[0], bx[4] - bx[1], bx[5] - bx[2]])
                        span = dims[1]
                        if span * 1000 > P["max_bridge_mm"]:
                            self._issue(issues, "warning", "long bridge / flat overhang",
                                        f"Flat downward face spanning {span * 1000:.1f} mm.",
                                        f"Bridges > {P['max_bridge_mm']:.0f} mm sag: add supports, reorient, or "
                                        "add a 45 deg chamfer under it.", f["point"], [f["face"]], round(span * 1000, 1))
                    else:
                        self._issue(issues, "warning", "overhang", f"Face overhangs {90 - ang:.0f} deg from vertical.",
                                    f"Keep overhangs <= {P['overhang_deg']:.0f} deg or it needs support.",
                                    f["point"], [f["face"]], round(90 - ang, 1))
        for gap, a, b, mid in self._opposed_planes(faces, P["min_wall_mm"] / 1000):
            self._issue(issues, "warning", "thin wall", f"Wall {_fmt_len(gap)} thick.",
                        f"Make it >= {P['min_wall_mm']} mm (2 extrusion widths) or it may not print solid.",
                        mid, [a["face"], b["face"]], round(gap * 1000, 3))
        for f in faces:
            if f["kind"] != "cylinder" or not f.get("full"):
                continue
            dia = 2 * f["radius"]
            vertical = abs(_dot(f["axis"], up)) > 1 - 1e-6
            horizontal = abs(_dot(f["axis"], up)) < 1e-6
            if f.get("concave"):
                if vertical:
                    self._issue(issues, "info", "vertical hole", f"Hole dia {dia * 1000:.2f} mm prints ~"
                                f"{P['hole_shrink_mm']} mm small.", f"Model it +{P['hole_shrink_mm']} mm for a "
                                "clearance fit, or print undersize and drill/ream.", f["point"], [f["face"]],
                                round(dia * 1000, 3))
                elif horizontal and dia * 1000 > P["max_horizontal_hole_mm"]:
                    self._issue(issues, "warning", "horizontal hole", f"Horizontal hole dia {dia * 1000:.2f} mm: "
                                "its top sags.", "Use a teardrop/diamond top or supports, or reorient.", f["point"],
                                [f["face"]], round(dia * 1000, 3))
            elif dia * 1000 < P["min_pin_mm"]:
                self._issue(issues, "warning", "thin pin", f"Pin dia {dia * 1000:.2f} mm.",
                            f"Pins < {P['min_pin_mm']} mm are weak and wobbly; thicken or use a metal pin.",
                            f["point"], [f["face"]], round(dia * 1000, 3))
        bv = P["build_volume_mm"]
        ext = []
        for a in ([1, 0, 0], [0, 1, 0], [0, 0, 1]):
            vals = [_dot(q, a) for f in faces for q in (f["box"][0:3], f["box"][3:6])]
            ext.append((max(vals) - min(vals)) * 1000)
        if any(x > y for x, y in zip(sorted(ext), sorted(bv))):
            self._issue(issues, "error", "too big", f"Part is {ext[0]:.0f} x {ext[1]:.0f} x {ext[2]:.0f} mm; build "
                        f"volume {bv[0]} x {bv[1]} x {bv[2]} mm.", "Split it into parts that bolt or glue together.")
        return {"recommended_up": up_name, "orientations": mins,
                "note": "'up' is the model direction that should point up on the printer (away from the bed)."}

    def _dfm_printability(self, doc, info, P):
        """Add the tessellation print check (polish._printability_data) for the chosen 'up' to the
        FDM info. The face checks above only count flat overhangs; this one also counts curved
        faces, and gives bed contact, height, size and whether it fits the build volume."""
        fn = getattr(self, "_printability_data", None)
        if fn is None or not info.get("recommended_up"):
            return
        try:
            data = fn(doc, info["recommended_up"].lower(), P["overhang_deg"], P["build_volume_mm"])
        except Exception as e:
            info["printability_error"] = str(e)
            return
        if data is not None:
            info["printability"] = data

    # ------------------------------------------------------------ tool
    def dfm_check(self, process: str = "mill", document: str = None, highlight: bool = True,
                  params: Dict = None, build_direction: str = None) -> Dict:
        """Manufacturability check of a part. process: mill | lathe | plate | fdm | all."""
        try:
            if document:
                doc, opened, err = self._ins_doc(document)
            else:
                doc, err = self.get_active_doc()
            if err:
                return err
            if doc.GetType != 1:
                return self._result(False, "DFM checks work on parts; open the part", SwErrors.swInvalidInput)
            procs = ["mill", "lathe", "plate", "fdm"] if process == "all" else [p.strip() for p in process.split(",")]
            for p in procs:
                if p not in DEFAULTS:
                    return self._result(False, f"Unknown process '{p}': use mill, lathe, plate, fdm or all",
                                        SwErrors.swInvalidInput)
            if build_direction:
                build_direction = build_direction.strip().upper()
                if build_direction not in _AXES:
                    return self._result(False, f"build_direction must be one of {', '.join(_AXES)}, "
                                        f"not '{build_direction}'", SwErrors.swInvalidInput)
            faces = self._dfm_faces(doc)
            report = {"document": doc.GetTitle, "faces": len(faces), "processes": {}}
            hl = []
            for p in procs:
                P = dict(DEFAULTS[p])
                P.update({k: v for k, v in (params or {}).items() if k in P})
                issues = []
                fn = {"mill": self._check_mill, "lathe": self._check_lathe, "plate": self._check_plate,
                      "fdm": lambda d, f, P_, i: self._check_fdm(d, f, P_, i, build_direction)}[p]
                info = fn(doc, faces, P, issues)
                if p == "fdm":
                    self._dfm_printability(doc, info, P)
                for it in issues:
                    hl.extend(it.pop("_faces", None) or [])
                counts = {s: sum(1 for i in issues if i["severity"] == s) for s in ("error", "warning", "info")}
                report["processes"][p] = {"summary": counts, "issues": issues, "info": info, "rules": RULES[p],
                                          "settings": P}
            if highlight and hl:
                try:
                    doc.ClearSelection2(True)
                    seen = 0
                    for f in hl[:200]:
                        f.Select4(True, _nothing())
                        seen += 1
                    report["highlighted_faces"] = seen
                except Exception:
                    pass
            parts = []
            for p, r in report["processes"].items():
                c = r["summary"]
                parts.append(f"{p}: {c['error']} error(s), {c['warning']} warning(s), {c['info']} note(s)")
            msg = f"DFM {doc.GetTitle} - " + "; ".join(parts)
            if highlight and hl:
                msg += " (problem faces are selected in SolidWorks)"
            return self._result(True, msg, SwErrors.swSuccess, report)
        except Exception as e:
            logger.error(f"dfm_check error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
