"""Multi-Mesh Diagnostics, Clearance Conforming, Curve-Lofted Strands, Garment Shells, and Region Materials.

General 3D authoring & surgical-editing primitives for multi-part LOD characters and assets:
  - `lod_diagnose`: exact self-intersection locator (mapped to L0 region tags + 3D coords)
    and inter-mesh signed clearance / penetration analyzer
  - `conform_window_to_target`: push/wrap window vertices outside/onto a reference mesh
    with exact millimeter clearance via BVHTree (propagates through full LOD pyramid)
  - `lod_create_strand`: 3D curve-lofted tapered quad strands/ribbons (hair clumps, bangs,
    eyelashes, eyebrows, straps) with surface-normal alignment, ridge creases, and mirror_x
  - `lod_extract_shell`: extract offset/solidified all-quad garment/scalp/armor shells
    directly from any region or spatial slice of a source LOD mesh
  - `lod_material`: assign clean Principled colors per object or per semantic region tag
"""

import fnmatch
import math

import bmesh
import bpy
import mathutils
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

from . import lod_pins, lod_topo


# ── BVH Builder & Signed Distance Helper ─────────────────────────────────────

def _world_bvh_from_object(obj):
    dg = bpy.context.evaluated_depsgraph_get()
    oe = obj.evaluated_get(dg)
    me = oe.to_mesh()
    if me is None:
        return None
    bm = bmesh.new()
    bm.from_mesh(me)
    oe.to_mesh_clear()
    bm.transform(obj.matrix_world)
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    bvh = BVHTree.FromBMesh(bm)
    bm.free()
    return bvh


def _signed_dist_to_bvh(bvh, pt_w):
    """Return (signed_dist_m, nearest_loc_w, nearest_normal_w). Positive = outside, negative = inside."""
    loc, nrm, _idx, dist = bvh.find_nearest(pt_w)
    if loc is None:
        return None, None, None
    vec = pt_w - loc
    # Use ray parity + nearest normal agreement for robust signed distance on watertight meshes
    dot_n = float(vec.dot(nrm)) if nrm.length > 1e-8 else 1.0
    sign = 1.0 if dot_n >= 0.0 else -1.0
    # Cross-check with odd-even ray parity along +X when very close or near concave regions
    if abs(dot_n) < dist * 0.25 and dist > 1e-5:
        hits = 0
        ray_o = pt_w + Vector((1e-5, 0.0, 0.0))
        ray_d = Vector((1.0, 0.0, 0.0))
        for _ in range(16):
            hl, _hn, _hi, hd = bvh.ray_cast(ray_o, ray_d)
            if hl is None:
                break
            hits += 1
            ray_o = hl + ray_d * 1e-4
        sign = -1.0 if (hits % 2 == 1) else 1.0
    return sign * float(dist), loc, nrm


# ── Exact Self-Intersection & Inter-Mesh Clearance Diagnostics ───────────────

def lod_diagnose(params, resolve_obj, load_lod, eval_fn):
    """Pinpoint self-intersections (mapped to L0 region tags + mm coords) and inter-mesh clearance."""
    obj, err = resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    eval_res = eval_fn(data)
    dl = int(data.get("display_level", data["max_level"]))
    lvl = dl if params.get("level") is None else max(0, min(int(data["max_level"]), int(params["level"])))
    V = eval_res["V"][lvl]
    topo = eval_res["topo"][lvl]
    faces = topo["faces"]
    root_faces = topo["root_faces"]

    # Build L0 face -> tag names lookup
    l0_tags = {}
    for tname, flist in (data.get("tags", {}).get("0") or {}).items():
        if tname in ("base", "torso", "head"):
            continue
        for fi in flist:
            l0_tags.setdefault(int(fi), []).append(tname)

    def _tag_for_face(fi):
        rf = int(root_faces[fi])
        ts = l0_tags.get(rf)
        return ts[0] if ts else f"L0_f{rf}"

    # 1. Exact self-intersection check via BVH overlap on triangulated mesh
    bm = bmesh.new()
    bverts = [bm.verts.new((float(p[0]), float(p[1]), float(p[2]))) for p in V]
    orig_f_for_bm = {}
    for fi, f in enumerate(faces):
        try:
            bf = bm.faces.new([bverts[i] for i in f])
            orig_f_for_bm[bf] = fi
        except ValueError:
            pass
    bm.faces.ensure_lookup_table()
    # Map each triangulated face back to original quad index
    tri_res = bmesh.ops.triangulate(bm, faces=bm.faces[:])
    tri_to_orig = {}
    bm.faces.index_update()
    bm.faces.ensure_lookup_table()
    face_map = tri_res.get("face_map") or {}
    for bf in bm.faces:
        src = face_map.get(bf, bf)
        tri_to_orig[bf.index] = orig_f_for_bm.get(src, 0)

    bvh = BVHTree.FromBMesh(bm, epsilon=1e-6)
    overlaps = bvh.overlap(bvh)
    self_by_region = {}
    self_count = 0
    seen_pairs = set()
    for i, j in overlaps:
        if i >= j:
            continue
        fi_a = tri_to_orig.get(i, -1)
        fi_b = tri_to_orig.get(j, -1)
        if fi_a == fi_b:
            continue
        # Skip adjacent quads sharing a vertex
        if set(faces[fi_a]) & set(faces[fi_b]):
            continue
        pk = (fi_a, fi_b) if fi_a < fi_b else (fi_b, fi_a)
        if pk in seen_pairs:
            continue
        seen_pairs.add(pk)
        self_count += 1
        ta, tb = _tag_for_face(fi_a), _tag_for_face(fi_b)
        rkey = f"{ta} ↔ {tb}" if ta <= tb else f"{tb} ↔ {ta}"
        ctr = (V[list(faces[fi_a])].mean(axis=0) * 1000.0).tolist()
        rec = self_by_region.setdefault(rkey, {"pairs": 0, "sum_xyz": [0.0, 0.0, 0.0]})
        rec["pairs"] += 1
        for k in range(3):
            rec["sum_xyz"][k] += ctr[k]
    bm.free()

    self_regions_out = [
        {
            "regions": rk,
            "pairs": info["pairs"],
            "center_mm": [round(info["sum_xyz"][k] / info["pairs"], 1) for k in range(3)],
        }
        for rk, info in sorted(self_by_region.items(), key=lambda kv: -kv[1]["pairs"])[:12]
    ]

    # 2. Optional inter-mesh clearance / penetration against `against` object(s)
    against_raw = params.get("against") or ""
    against_names = [s.strip() for s in str(against_raw).split(",") if s.strip()] if against_raw else []
    clearance_reports = []
    if against_names:
        mw = obj.matrix_world
        # Map each vert to a region tag for clear reporting
        v_region = {}
        for fi, f in enumerate(faces):
            t = _tag_for_face(fi)
            for vi in f:
                if vi not in v_region:
                    v_region[int(vi)] = t
        for aname in against_names:
            aobj = bpy.data.objects.get(aname)
            if aobj is None or aobj.type != 'MESH':
                clearance_reports.append({"against": aname, "error": "not found"})
                continue
            abvh = _world_bvh_from_object(aobj)
            if abvh is None:
                continue
            min_sd = float("inf")
            worst_pt = None
            worst_reg = None
            clip_verts = 0
            tight_verts = 0
            tight_thresh_m = float(params.get("min_clearance_mm", 2.0)) / 1000.0
            clip_by_reg = {}
            for vi in range(len(V)):
                pw = mw @ Vector((float(V[vi, 0]), float(V[vi, 1]), float(V[vi, 2])))
                sd, _loc, _nrm = _signed_dist_to_bvh(abvh, pw)
                if sd is None:
                    continue
                if sd < min_sd:
                    min_sd = sd
                    worst_pt = [round(float(c) * 1000.0, 1) for c in pw]
                    worst_reg = v_region.get(vi, "mesh")
                if sd < 0.0:
                    clip_verts += 1
                    rk = v_region.get(vi, "mesh")
                    clip_by_reg[rk] = clip_by_reg.get(rk, 0) + 1
                elif sd < tight_thresh_m:
                    tight_verts += 1
            clearance_reports.append({
                "against": aname,
                "min_clearance_mm": round(min_sd * 1000.0, 2) if min_sd < 1e8 else None,
                "penetration_mm": round(max(0.0, -min_sd) * 1000.0, 2) if min_sd < 1e8 else 0.0,
                "clipping_verts": clip_verts,
                "tight_verts": tight_verts,
                "worst_point_mm": worst_pt,
                "worst_region": worst_reg,
                "clip_by_region": dict(sorted(clip_by_reg.items(), key=lambda kv: -kv[1])[:6]),
            })

    return {
        "success": True,
        "object": obj.name,
        "level": lvl,
        "self_intersection_pairs": self_count,
        "self_intersections_by_region": self_regions_out,
        "clearance": clearance_reports,
    }


# ── Inter-Mesh Clearance Conforming Inside lod_edit ──────────────────────────

def apply_conform_to_window(obj, win_verts, border_set, pin_border, frame, local_mm, to_local_fn, from_local_fn, conform_spec):
    """Push or wrap window vertices relative to `target_object` with exact millimeter clearance."""
    ref_name = str(conform_spec.get("target_object") or conform_spec.get("target") or "").strip()
    ref_obj = bpy.data.objects.get(ref_name)
    if ref_obj is None or ref_obj.type != 'MESH':
        return None, f"conform target_object '{ref_name}' not found"
    bvh = _world_bvh_from_object(ref_obj)
    if bvh is None:
        return None, f"Could not evaluate BVH for '{ref_name}'"

    mode = str(conform_spec.get("mode", "outside")).lower().strip()
    min_c = float(conform_spec.get("min_clearance_mm", conform_spec.get("offset_mm", 3.0))) / 1000.0
    max_c_raw = conform_spec.get("max_clearance_mm")
    max_c = float(max_c_raw) / 1000.0 if max_c_raw is not None else None
    strength = max(0.0, min(1.0, float(conform_spec.get("strength", 1.0))))
    max_dist_m = float(conform_spec.get("max_search_mm", 80.0)) / 1000.0

    mw = obj.matrix_world
    mw_inv = mw.inverted()
    moved = set()

    for vi in win_verts:
        if pin_border and vi in border_set:
            continue
        p_obj = from_local_fn(np.array([local_mm[vi]]), frame)[0]
        p_w = mw @ Vector((float(p_obj[0]), float(p_obj[1]), float(p_obj[2])))
        sd, loc_w, nrm_w = _signed_dist_to_bvh(bvh, p_w)
        if sd is None or abs(sd) > max_dist_m:
            continue
        nrm_u = nrm_w.normalized() if nrm_w.length > 1e-8 else (p_w - loc_w).normalized()
        target_w = None
        if mode == "shrinkwrap":
            target_w = loc_w + nrm_u * min_c
        elif mode == "outside":
            if sd < min_c:
                target_w = loc_w + nrm_u * min_c
        elif mode == "band":
            if sd < min_c:
                target_w = loc_w + nrm_u * min_c
            elif max_c is not None and sd > max_c:
                target_w = loc_w + nrm_u * max_c
        if target_w is not None:
            new_w = p_w.lerp(target_w, strength)
            new_obj = mw_inv @ new_w
            local_mm[vi] = to_local_fn(np.array([[float(new_obj.x), float(new_obj.y), float(new_obj.z)]]), frame)[0]
            moved.add(vi)

    return moved, None


# ── 3D Curve-Lofted All-Quad Strands / Ribbons (Hair, Eyelashes, Brows, Straps) ──

def _resample_polyline_catmull_rom(pts, samples_per_seg=1):
    """Smoothly subdivide a 3D polyline via centripetal Catmull-Rom interpolation."""
    n = len(pts)
    if samples_per_seg <= 1 or n < 2:
        return pts, [i / max(n - 1, 1) for i in range(n)]
    out = []
    ts = []
    for i in range(n - 1):
        p0 = pts[max(0, i - 1)]
        p1 = pts[i]
        p2 = pts[i + 1]
        p3 = pts[min(n - 1, i + 2)]
        for s in range(samples_per_seg):
            u = s / float(samples_per_seg)
            u2 = u * u
            u3 = u2 * u
            pt = 0.5 * (
                (2.0 * p1)
                + (-p0 + p2) * u
                + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * u2
                + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * u3
            )
            out.append(pt)
            ts.append((i + u) / float(n - 1))
    out.append(pts[-1].copy())
    ts.append(1.0)
    return out, ts


def _interp_list(val, t_list):
    if isinstance(val, (int, float)):
        return [float(val)] * len(t_list)
    arr = [float(x) for x in val]
    if len(arr) == 1:
        return [arr[0]] * len(t_list)
    n = len(arr)
    out = []
    for t in t_list:
        pos = t * (n - 1)
        lo = min(n - 2, max(0, int(math.floor(pos))))
        frac = pos - lo
        out.append(arr[lo] * (1.0 - frac) + arr[lo + 1] * frac)
    return out


def _build_single_strand(name, pts_mm, params, sync_fn, bvh_align=None):
    pts_raw = [np.array([float(c) / 1000.0 for c in p], dtype=np.float64) for p in pts_mm]
    subdiv = max(1, int(params.get("subdivisions", 1)))
    pts, ts = _resample_polyline_catmull_rom(pts_raw, subdiv)
    m = len(pts)

    widths = [w / 1000.0 for w in _interp_list(params.get("width_mm", [24.0, 20.0, 4.0]), ts)]
    thicks = [h / 1000.0 for h in _interp_list(params.get("thickness_mm", [10.0, 9.0, 2.0]), ts)]
    rolls = [math.radians(r) for r in _interp_list(params.get("roll_deg", 0.0), ts)]
    profile = str(params.get("profile", "diamond")).lower().strip()
    taper_tip = bool(params.get("taper_tip", True))
    clearance_m = float(params.get("clearance_mm", 0.0)) / 1000.0
    levels = max(0, min(5, int(params.get("levels", 2))))
    tag = (params.get("tag") or name.lower()).strip()

    # Optional surface clearance push along spine points
    if bvh_align is not None and clearance_m > 0.0:
        for i in range(m):
            pw = Vector((float(pts[i][0]), float(pts[i][1]), float(pts[i][2])))
            sd, loc, nrm = _signed_dist_to_bvh(bvh_align, pw)
            if sd is not None and sd < clearance_m + thicks[i] * 0.45:
                n_u = nrm.normalized() if nrm.length > 1e-8 else (pw - loc).normalized()
                pushed = loc + n_u * (clearance_m + thicks[i] * 0.45)
                pts[i] = np.array([float(pushed.x), float(pushed.y), float(pushed.z)], dtype=np.float64)

    # Compute smooth parallel-transport frames along strand spine
    up_hint = params.get("up_hint")
    if bvh_align is not None and up_hint is None:
        # Align strand outward normal (+U) with surface normal of reference object at root/mid!
        mid_p = Vector((float(pts[m // 2][0]), float(pts[m // 2][1]), float(pts[m // 2][2])))
        _loc, nrm, _idx, _d = bvh_align.find_nearest(mid_p)
        if nrm is not None and nrm.length > 1e-6:
            up_hint = [float(nrm.x), float(nrm.y), float(nrm.z)]

    frames = lod_topo._compute_curve_frames(pts, up_hint=up_hint)

    # If aligning to reference object, smoothly align each station's outward normal (+U) to local surface normal!
    if bvh_align is not None:
        aligned = []
        for i, (T, U, V) in enumerate(frames):
            pw = Vector((float(pts[i][0]), float(pts[i][1]), float(pts[i][2])))
            _loc, nrm, _idx, _d = bvh_align.find_nearest(pw)
            if nrm is not None and nrm.length > 1e-6:
                nv = np.array([float(nrm.x), float(nrm.y), float(nrm.z)], dtype=np.float64)
                nv = nv - float(np.dot(nv, T)) * T
                nl = float(np.linalg.norm(nv))
                if nl > 0.2:
                    U = nv / nl
                    V = np.cross(T, U)
                    V /= max(float(np.linalg.norm(V)), 1e-12)
            aligned.append((T, U, V))
        frames = aligned

    # Build clean 6-sided or 4-sided cross-section rings!
    # 6-sided anime hair clump: [front_ridge(0), right_mid(1), right_edge(2), back_center(3), left_edge(4), left_mid(5)]
    # 4-sided diamond/flat ribbon: [front_ridge(0), right_edge(1), back_center(2), left_edge(3)]
    if profile == "diamond":
        # Classic 4-sided anime hair clump with crisp front ridge & tapered side edges!
        base_uv = [(0.0, 0.65), (0.5, -0.05), (0.0, -0.45), (-0.5, -0.05)]  # (v_width_frac, u_thick_frac)
        sides = 4
    elif profile == "crescent":
        # 6-sided gently curved anime ribbon (hugs head/cheek smoothly!)
        base_uv = [(0.0, 0.55), (0.32, 0.28), (0.52, -0.18), (0.0, -0.35), (-0.52, -0.18), (-0.32, 0.28)]
        sides = 6
    elif profile == "flat":
        # 4-sided clean flat strap / eyelash / eyebrow ribbon
        base_uv = [(0.45, 0.5), (0.45, -0.5), (-0.45, -0.5), (-0.45, 0.5)]
        sides = 4
    else:  # oval (6-sided smooth lock)
        sides = 6
        base_uv = [
            (0.5 * math.sin(2.0 * math.pi * k / 6.0), 0.5 * math.cos(2.0 * math.pi * k / 6.0))
            for k in range(6)
        ]

    verts = []
    ring_vids = []
    for i in range(m):
        T, U, V = frames[i]
        r = rolls[i]
        if abs(r) > 1e-6:
            cr, sr = math.cos(r), math.sin(r)
            U_e = U * cr + V * sr
            V_e = -U * sr + V * cr
        else:
            U_e, V_e = U, V
        w_i = widths[i]
        h_i = thicks[i]
        if taper_tip and i == m - 1:
            w_i = max(0.0012, w_i * 0.16)
            h_i = max(0.0008, h_i * 0.16)
        s0 = len(verts)
        for vf, uf in base_uv:
            p = pts[i] + V_e * (vf * w_i) + U_e * (uf * h_i)
            verts.append([round(float(p[0]), 6), round(float(p[1]), 6), round(float(p[2]), 6)])
        ring_vids.append(list(range(s0, s0 + sides)))

    faces = []
    for i in range(m - 1):
        r0, r1 = ring_vids[i], ring_vids[i + 1]
        for k in range(sides):
            kn = (k + 1) % sides
            faces.append([r0[k], r0[kn], r1[kn], r1[k]])

    # Clean all-quad caps at root and tip
    lod_topo._add_quad_grid_cap(verts, faces, ring_vids[0], flip=True)
    lod_topo._add_quad_grid_cap(verts, faces, ring_vids[-1], flip=False)

    bm = bmesh.new()
    bv = [bm.verts.new(tuple(p)) for p in verts]
    for f in faces:
        bm.faces.new([bv[idx] for idx in f])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.verts.index_update()
    bm.faces.index_update()
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    v0 = [[round(float(v.co.x), 6), round(float(v.co.y), 6), round(float(v.co.z), 6)] for v in bm.verts]
    f0 = [[int(v.index) for v in f.verts] for f in bm.faces]
    bm.free()

    # Optional center ridge semi-sharp crease along front spine (vertex k=0 of each ring!)
    creases = {}
    ridge_sharp = float(params.get("ridge_crease", 0.0))
    if ridge_sharp > 1e-4 and profile in ("diamond", "crescent"):
        c0 = {}
        for i in range(m - 1):
            a, b = ring_vids[i][0], ring_vids[i + 1][0]
            ek = f"{min(a,b)},{max(a,b)}"
            c0[ek] = round(ridge_sharp, 3)
        creases["0"] = c0

    me = bpy.data.meshes.new(name)
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj

    data = {
        "v0": v0,
        "f0": f0,
        "max_level": levels,
        "display_level": levels,
        "deltas": {},
        "creases": creases,
        "tags": {"0": {tag: list(range(len(f0)))}},
    }
    eval_res = sync_fn(obj, data)
    # Automatically pin root, mid, and tip landmarks onto every created strand for casual 1-call curling/draping!
    try:
        p_root = pts[0]
        p_mid = pts[len(pts) // 2]
        p_tip = pts[-1]
        data["pins"] = {
            "root": lod_pins._bind_pin_at_point(eval_res, levels, p_root),
            "mid": lod_pins._bind_pin_at_point(eval_res, levels, p_mid),
            "tip": lod_pins._bind_pin_at_point(eval_res, levels, p_tip),
        }
        obj.data["bb_lod_v1"] = __import__("json").dumps(data, separators=(",", ":"))
    except Exception:
        pass
    return {
        "object": obj.name,
        "levels": [{"level": i, "verts": len(eval_res["V"][i]), "faces": len(eval_res["topo"][i]["faces"])} for i in range(levels + 1)],
    }


def lod_create_strand(params, sync_fn):
    """Create 3D curve-lofted tapered quad strand(s) (with optional X-mirroring & surface alignment)."""
    name = (params.get("name") or "LODStrand").strip()
    pts_mm = params.get("points_mm") or []
    if len(pts_mm) < 2:
        return {"error": "create_strand requires `points_mm` with >= 2 3D points"}

    align_name = (params.get("align_to_object") or "").strip()
    bvh_align = None
    if align_name:
        aobj = bpy.data.objects.get(align_name)
        if aobj is not None and aobj.type == 'MESH':
            bvh_align = _world_bvh_from_object(aobj)

    created = [_build_single_strand(name, pts_mm, params, sync_fn, bvh_align=bvh_align)]

    if bool(params.get("mirror_x", False)):
        if name.endswith("_L"):
            mname = name[:-2] + "_R"
        elif name.endswith("_R"):
            mname = name[:-2] + "_L"
        else:
            mname = name + "_R"
        mpts = [[-float(p[0]), float(p[1]), float(p[2])] for p in pts_mm]
        mparams = dict(params)
        if isinstance(params.get("roll_deg"), list):
            mparams["roll_deg"] = [-float(r) for r in params["roll_deg"]]
        elif params.get("roll_deg") is not None:
            mparams["roll_deg"] = -float(params["roll_deg"])
        if params.get("up_hint") is not None:
            uh = params["up_hint"]
            mparams["up_hint"] = [-float(uh[0]), float(uh[1]), float(uh[2])]
        created.append(_build_single_strand(mname, mpts, mparams, sync_fn, bvh_align=bvh_align))

    return {
        "success": True,
        "created": created,
        "object": created[0]["object"],
        "status_focus": created[0]["object"],
    }


# ── Garment / Scalp Shell Extraction from Existing LOD Mesh ──────────────────

def lod_extract_shell(params, resolve_obj, load_lod, eval_fn, faces_for_tag_fn, sync_fn):
    """Extract a clean all-quad offset/solidified garment or scalp shell from a source LOD mesh."""
    src_obj, err = resolve_obj(params.get("source") or params.get("target"))
    if err:
        return {"error": err}
    src_data = load_lod(src_obj)
    if src_data is None:
        return {"error": f"Source '{src_obj.name}' has no LOD stack"}

    name = (params.get("name") or f"{src_obj.name}_Shell").strip()
    src_lvl = max(0, min(int(src_data["max_level"]), int(params.get("source_level", 0))))
    levels = max(0, min(5, int(params.get("levels", 2))))
    offset_m = float(params.get("offset_mm", 4.0)) / 1000.0
    thick_m = float(params.get("thickness_mm", 3.0)) / 1000.0
    flare_m = float(params.get("flare_bottom_mm", 0.0)) / 1000.0
    tag = (params.get("tag") or name.lower()).strip()

    eval_res = eval_fn(src_data)
    topo = eval_res["topo"][src_lvl]
    V_src = eval_res["V"][src_lvl]
    faces_src = topo["faces"]
    topos = eval_res["topo"]

    # Gather source faces by region and/or spatial z/x/y range
    region = (params.get("region") or "").strip()
    if region:
        acc = set()
        for rn in [r.strip() for r in region.split(",") if r.strip()]:
            rf = faces_for_tag_fn(src_data, topos, src_lvl, rn)
            if rf is None:
                return {"error": f"Unknown source region '{rn}'"}
            acc.update(rf)
        cand_faces = sorted(acc)
    else:
        cand_faces = list(range(len(faces_src)))

    z_rng = params.get("z_range_mm")
    x_rng = params.get("x_range_mm")
    y_rng = params.get("y_range_mm")
    plane_rng = params.get("plane_range")
    if z_rng or x_rng or y_rng or plane_rng:
        V_mm = V_src * 1000.0
        pr_orig = pr_ax = pr_d0 = pr_d1 = None
        if isinstance(plane_rng, dict):
            pr_orig = np.array([float(c) for c in plane_rng["origin_mm"]], dtype=np.float64)
            pr_ax = np.array([float(c) for c in plane_rng["axis"]], dtype=np.float64)
            pr_ax /= max(float(np.linalg.norm(pr_ax)), 1e-12)
            pr_d0, pr_d1 = float(plane_rng["range_mm"][0]), float(plane_rng["range_mm"][1])
        kept = []
        for fi in cand_faces:
            fc = V_mm[list(faces_src[fi])].mean(axis=0)
            if z_rng and not (float(z_rng[0]) <= fc[2] <= float(z_rng[1])):
                continue
            if x_rng and not (float(x_rng[0]) <= fc[0] <= float(x_rng[1])):
                continue
            if y_rng and not (float(y_rng[0]) <= fc[1] <= float(y_rng[1])):
                continue
            if pr_orig is not None:
                proj = float(np.dot(fc - pr_orig, pr_ax))
                if not (pr_d0 <= proj <= pr_d1):
                    continue
            kept.append(fi)
        cand_faces = kept

    if not cand_faces:
        return {"error": "extract_shell matched 0 faces"}

    # Compute smooth vertex normals on source mesh
    V_nrm = np.zeros_like(V_src)
    for f in faces_src:
        pts = V_src[list(f)]
        fn = np.cross(pts[1] - pts[0], pts[2] - pts[0])
        for vi in f:
            V_nrm[int(vi)] += fn
    lens = np.linalg.norm(V_nrm, axis=1, keepdims=True)
    V_nrm = V_nrm / np.maximum(lens, 1e-12)

    used_vids = sorted({int(vi) for fi in cand_faces for vi in faces_src[fi]})
    old_to_new = {vi: idx for idx, vi in enumerate(used_vids)}
    z_vals = V_src[used_vids, 2]
    z_min, z_max = float(z_vals.min()), float(z_vals.max())
    z_span = max(z_max - z_min, 1e-5)

    # Outer shell vertices (offset along outward normal + optional bottom flare)
    outer_pts = []
    for vi in used_vids:
        p = V_src[vi].copy()
        n = V_nrm[vi]
        t_bot = max(0.0, min(1.0, (z_max - float(p[2])) / z_span))
        extra = flare_m * (t_bot ** 1.6)
        if abs(extra) > 1e-7:
            # Radial horizontal flare around X=0, Y=mean
            rad = np.array([n[0], n[1], 0.0])
            rl = float(np.linalg.norm(rad))
            rad = (rad / rl) if rl > 1e-6 else n
            p_out = p + n * offset_m + rad * extra
        else:
            p_out = p + n * offset_m
        outer_pts.append(p_out)

    outer_faces = [[old_to_new[int(vi)] for vi in faces_src[fi]] for fi in cand_faces]

    bm = bmesh.new()
    if thick_m > 1e-5:
        # Solidify cleanly into a closed watertight all-quad shell with hem/collar rim loops!
        n_o = len(outer_pts)
        inner_pts = []
        for idx, vi in enumerate(used_vids):
            n = V_nrm[vi]
            p_in = outer_pts[idx] - n * thick_m
            inner_pts.append(p_in)
        bv_out = [bm.verts.new((float(p[0]), float(p[1]), float(p[2]))) for p in outer_pts]
        bv_in = [bm.verts.new((float(p[0]), float(p[1]), float(p[2]))) for p in inner_pts]
        for f in outer_faces:
            bm.faces.new([bv_out[i] for i in f])
        for f in outer_faces:
            bm.faces.new([bv_in[i] for i in reversed(f)])
        # Bridge open boundary rim edges between outer & inner shells!
        edge_cnt = {}
        for f in outer_faces:
            m = len(f)
            for c in range(m):
                a, b = f[c], f[(c + 1) % m]
                ek = (a, b) if a < b else (b, a)
                edge_cnt[ek] = edge_cnt.get(ek, 0) + 1
        for f in outer_faces:
            m = len(f)
            for c in range(m):
                a, b = f[c], f[(c + 1) % m]
                ek = (a, b) if a < b else (b, a)
                if edge_cnt[ek] == 1:
                    try:
                        bm.faces.new([bv_out[b], bv_out[a], bv_in[a], bv_in[b]])
                    except ValueError:
                        pass
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    else:
        bv_out = [bm.verts.new((float(p[0]), float(p[1]), float(p[2]))) for p in outer_pts]
        for f in outer_faces:
            bm.faces.new([bv_out[i] for i in f])

    bm.verts.index_update()
    bm.faces.index_update()
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    v0 = [[round(float(v.co.x), 6), round(float(v.co.y), 6), round(float(v.co.z), 6)] for v in bm.verts]
    f0 = [[int(v.index) for v in f.verts] for f in bm.faces]
    bm.free()

    # Optional crisp crease along garment rim edges when solidified
    creases = {}
    if thick_m > 1e-5 and float(params.get("rim_crease", 0.0)) > 1e-4:
        # Crease edges belonging to rim faces (faces created after outer+inner)
        n_shell_f = len(outer_faces) * 2
        rs = round(float(params["rim_crease"]), 3)
        c0 = {}
        for fi in range(n_shell_f, len(f0)):
            f = f0[fi]
            # Rim quad is [out_b, out_a, in_a, in_b] -> outer edge (f[0], f[1]) and inner edge (f[2], f[3])
            for a, b in ((f[0], f[1]), (f[2], f[3])):
                c0[f"{min(a,b)},{max(a,b)}"] = rs
        creases["0"] = c0

    me = bpy.data.meshes.new(name)
    obj = bpy.data.objects.new(name, me)
    obj.matrix_world = src_obj.matrix_world.copy()
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj

    data = {
        "v0": v0,
        "f0": f0,
        "max_level": levels,
        "display_level": levels,
        "deltas": {},
        "creases": creases,
        "tags": {"0": {tag: list(range(len(f0)))}},
    }
    eval_new = sync_fn(obj, data)
    return {
        "success": True,
        "object": obj.name,
        "source": src_obj.name,
        "solidified": thick_m > 1e-5,
        "levels": [{"level": i, "verts": len(eval_new["V"][i]), "faces": len(eval_new["topo"][i]["faces"])} for i in range(levels + 1)],
        "status_focus": obj.name,
    }


# ── Clean Per-Object & Per-Region Material Assignment ────────────────────────

def _get_or_create_principled_mat(mat_name, color_rgba, roughness=0.55, metallic=0.0):
    mat = bpy.data.materials.get(mat_name)
    if mat is None:
        mat = bpy.data.materials.new(name=mat_name)
    if mat.node_tree is None:
        mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if bsdf is None:
        nt.nodes.clear()
        out = nt.nodes.new('ShaderNodeOutputMaterial')
        bsdf = nt.nodes.new('ShaderNodeBsdfPrincipled')
        nt.links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])
    rgba = list(color_rgba) + ([1.0] if len(color_rgba) == 3 else [])
    bsdf.inputs['Base Color'].default_value = tuple(float(c) for c in rgba[:4])
    if 'Roughness' in bsdf.inputs:
        bsdf.inputs['Roughness'].default_value = float(roughness)
    if 'Metallic' in bsdf.inputs:
        bsdf.inputs['Metallic'].default_value = float(metallic)
    return mat


def lod_material(params, resolve_obj, load_lod, eval_fn, faces_for_tag_fn):
    """Assign a clean Principled color material to an LOD object or to a specific semantic region tag."""
    obj, err = resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    mat_name = (params.get("name") or f"Mat_{obj.name}").strip()
    color = params.get("color") or [0.85, 0.75, 0.68, 1.0]
    roughness = float(params.get("roughness", 0.55))
    metallic = float(params.get("metallic", 0.0))
    region = (params.get("region") or "").strip()

    mat = _get_or_create_principled_mat(mat_name, color, roughness=roughness, metallic=metallic)
    me = obj.data

    # Ensure material is in slot list
    slot_idx = None
    for i, m in enumerate(me.materials):
        if m == mat:
            slot_idx = i
            break
    if slot_idx is None:
        me.materials.append(mat)
        slot_idx = len(me.materials) - 1

    assigned = 0
    if region:
        data = load_lod(obj)
        if data is None:
            return {"error": f"Object '{obj.name}' has no LOD stack for region material assignment"}
        eval_res = eval_fn(data)
        dl = int(data.get("display_level", data["max_level"]))
        fset = set()
        for rn in [r.strip() for r in region.split(",") if r.strip()]:
            rf = faces_for_tag_fn(data, eval_res["topo"], dl, rn)
            if rf is None:
                return {"error": f"Unknown region '{rn}' on '{obj.name}'"}
            fset.update(rf)
        for fi in fset:
            if 0 <= fi < len(me.polygons):
                me.polygons[fi].material_index = slot_idx
                assigned += 1
        # Persist region->material mapping on data so _sync_blender_mesh preserves multi-material regions!
        rmats = data.setdefault("region_materials", {})
        rmats[region] = mat.name
        obj.data["bb_lod_v1"] = __import__("json").dumps(data, separators=(",", ":"))
    else:
        for p in me.polygons:
            p.material_index = slot_idx
            assigned += 1

    me.update()
    return {
        "success": True,
        "object": obj.name,
        "material": mat.name,
        "slot": slot_idx,
        "region": region or "whole",
        "assigned_faces": assigned,
    }


# ── Surface Delta-Field Multi-Object Follow (Soft + Rigid Linked Deformation) ──

def _match_scene_objects(spec, exclude_name):
    """Resolve comma-separated object names or fnmatch globs (e.g. 'Hair_*,Outfit_*')."""
    if not spec:
        return []
    pats = [s.strip() for s in (spec if isinstance(spec, list) else str(spec).split(",")) if str(s).strip()]
    out = []
    seen = {exclude_name}
    for o in bpy.context.scene.objects:
        if o.type != 'MESH' or o.name in seen:
            continue
        if any(fnmatch.fnmatch(o.name, p) for p in pats):
            seen.add(o.name)
            out.append(o)
    return out


def propagate_delta_field(
    src_obj, V_before_obj, V_after_obj,
    propagate_spec, rigid_spec, follow_radius_mm,
    load_lod_fn, sync_fn,
):
    """Transfer `src_obj`'s 3D vertex displacement field onto linked soft/rigid LOD objects.

    - `propagate_spec`: soft IDW surface follow (hair, lashes, brows, clothing follow Body edits!).
    - `rigid_spec`: rigid translation follow (eyeballs, clips, buckles move without shearing!).
    """
    deltas_obj = V_after_obj - V_before_obj
    mags = np.linalg.norm(deltas_obj, axis=1)
    if float(mags.max()) < 1e-7:
        return []

    soft_objs = _match_scene_objects(propagate_spec, src_obj.name)
    rigid_objs = _match_scene_objects(rigid_spec, src_obj.name)
    if not soft_objs and not rigid_objs:
        return []

    # Build world-space pre-edit positions and displacements of src_obj
    mw_s = src_obj.matrix_world
    R_s = mw_s.to_3x3()
    n_src = len(V_before_obj)
    kd = KDTree(n_src)
    w_deltas = np.empty((n_src, 3), dtype=np.float64)
    for i in range(n_src):
        pw = mw_s @ Vector((float(V_before_obj[i, 0]), float(V_before_obj[i, 1]), float(V_before_obj[i, 2])))
        kd.insert(pw, i)
        dw = R_s @ Vector((float(deltas_obj[i, 0]), float(deltas_obj[i, 1]), float(deltas_obj[i, 2])))
        w_deltas[i] = (float(dw.x), float(dw.y), float(dw.z))
    kd.balance()

    rad_m = max(0.005, float(follow_radius_mm) / 1000.0)
    updated = []

    # 1. Soft IDW follow on each linked LOD mesh's L0 cage (preserving its own finer L1/L2 details!)
    for tobj in soft_objs:
        tdata = load_lod_fn(tobj)
        if tdata is None:
            continue
        mw_t = tobj.matrix_world
        R_t_inv = mw_t.to_3x3().inverted()
        v0 = tdata["v0"]
        moved_cnt = 0
        for vi, p in enumerate(v0):
            pw = mw_t @ Vector((float(p[0]), float(p[1]), float(p[2])))
            nbrs = kd.find_n(pw, 6)
            w_sum = 0.0
            d_acc = np.zeros(3, dtype=np.float64)
            for _co, si, dist in nbrs:
                if dist > rad_m:
                    continue
                w = 1.0 / (dist * dist + 1e-6)
                w_sum += w
                d_acc += w * w_deltas[si]
            if w_sum > 0.0:
                disp_w = d_acc / w_sum
                if float(np.linalg.norm(disp_w)) > 1e-7:
                    disp_t = R_t_inv @ Vector((float(disp_w[0]), float(disp_w[1]), float(disp_w[2])))
                    v0[vi] = [
                        round(float(p[0]) + float(disp_t.x), 6),
                        round(float(p[1]) + float(disp_t.y), 6),
                        round(float(p[2]) + float(disp_t.z), 6),
                    ]
                    moved_cnt += 1
        if moved_cnt > 0:
            sync_fn(tobj, tdata)
            updated.append({"object": tobj.name, "mode": "soft", "moved_l0_verts": moved_cnt})

    # 2. Rigid translation follow (eyeballs, clips, buckles move solidly with nearest moved socket!)
    for robj in rigid_objs:
        rdata = load_lod_fn(robj)
        if rdata is None:
            continue
        mw_r = robj.matrix_world
        R_r_inv = mw_r.to_3x3().inverted()
        v0 = rdata["v0"]
        ctr_local = np.mean(np.array(v0, dtype=np.float64), axis=0)
        ctr_w = mw_r @ Vector((float(ctr_local[0]), float(ctr_local[1]), float(ctr_local[2])))
        nbrs = kd.find_n(ctr_w, 16)
        w_sum = 0.0
        d_acc = np.zeros(3, dtype=np.float64)
        for _co, si, dist in nbrs:
            if dist > rad_m * 1.5:
                continue
            w = 1.0 / (dist * dist + 1e-5)
            w_sum += w
            d_acc += w * w_deltas[si]
        if w_sum > 0.0:
            disp_w = d_acc / w_sum
            if float(np.linalg.norm(disp_w)) > 1e-7:
                disp_r = R_r_inv @ Vector((float(disp_w[0]), float(disp_w[1]), float(disp_w[2])))
                dx, dy, dz = float(disp_r.x), float(disp_r.y), float(disp_r.z)
                for vi, p in enumerate(v0):
                    v0[vi] = [round(float(p[0]) + dx, 6), round(float(p[1]) + dy, 6), round(float(p[2]) + dz, 6)]
                sync_fn(robj, rdata)
                updated.append({"object": robj.name, "mode": "rigid", "delta_mm": [round(dx * 1000, 2), round(dy * 1000, 2), round(dz * 1000, 2)]})

    return updated
