"""L0 Topology Construction, Symmetry, and Analytical Profiling for the LOD Engine.

Provides clean all-quad base-cage builders and topological operators that preserve
Catmull-Clark symmetry, manifoldness, and semantic region tags:
  - `build_mirror_map`: fast KD-tree exact X=0 symmetry pairing at any LOD level
  - `lod_loft`: multi-station asymmetric cross-section lofting (parallel-transport
    frame along arbitrary 3D curves, smooth radial bumps/pleats, all-quad Coons caps)
  - `lod_inset`: L0 face-region inset/recess with mirror_x & auto-tagging
  - `lod_loop_cut`: quad edge-ring subdivision (1..N cuts) with tag inheritance
  - `lod_delete_faces`: open boundary holes cleanly with mirror_x & loop readout
  - `lod_bridge`: bridge open boundary loops (same object or join+bridge two objects)
  - `lod_profile`: multi-station cross-section / silhouette scanner (widths, front/back
    depths, S-curve centerline, per-shell measurements, squareness)
"""

import heapq
import math

import bmesh
import bpy
import mathutils
import numpy as np
from mathutils import Vector
from mathutils.kdtree import KDTree


# ── Fast Exact Bijective X=0 Mirror Map (Topological BFS + C-KDTree) ─────────

def build_mirror_map(V, tol_m=None, faces=None):
    """Map every vertex index i to its unique X=0 mirror twin j (or i on centerline).

    Enforces strict 1-to-1 bijectivity (never maps two vertices onto the same twin!).
    When `faces` is supplied, also propagates exact topological symmetry outward from
    the X=0 centerline so even asymmetrically deformed limbs pair 100% cleanly.
    """
    n = len(V)
    if n == 0:
        return {}
    kd = KDTree(n)
    for i in range(n):
        kd.insert((float(V[i, 0]), float(V[i, 1]), float(V[i, 2])), i)
    kd.balance()

    if tol_m is None:
        span = float(np.linalg.norm(V.max(axis=0) - V.min(axis=0)))
        tol_m = max(0.0008, min(0.006, span * 0.006))

    mmap = {}
    used = set()
    ctr_tol = max(1e-4, tol_m * 0.18)

    # 1. Centerline vertices map strictly to themselves
    for i in range(n):
        if abs(float(V[i, 0])) <= ctr_tol:
            mmap[i] = i
            used.add(i)

    # 2. Topological BFS from exact X=0 centerline edges FIRST (100% immune to deformed/twisted limbs!)
    if faces is not None and used:
        e_to_f = {}
        for fi, f in enumerate(faces):
            m = len(f)
            for c in range(m):
                a, b = int(f[c]), int(f[(c + 1) % m])
                ek = (a, b) if a < b else (b, a)
                e_to_f.setdefault(ek, []).append(fi)

        from collections import deque
        q = deque()
        seen_fpair = set()
        for (a, b), flist in e_to_f.items():
            if a in mmap and b in mmap and mmap[a] == a and mmap[b] == b and len(flist) == 2:
                q.append((a, b, flist[0], flist[1]))

        while q:
            a, b, fa, fb = q.popleft()
            key_fp = (fa, fb) if fa < fb else (fb, fa)
            if key_fp in seen_fpair or fa == fb:
                continue
            fA, fB = faces[fa], faces[fb]
            if len(fA) != len(fB) or len(fA) != 4:
                continue
            ma, mb = mmap.get(a), mmap.get(b)
            if ma is None or mb is None or ma not in fB or mb not in fB:
                continue
            ia, ib = list(fA).index(a), list(fA).index(b)
            stepA = 1 if (ia + 1) % 4 == ib else -1
            ordA = [int(fA[(ia + k * stepA) % 4]) for k in range(4)]

            ima, imb = list(fB).index(ma), list(fB).index(mb)
            stepB = 1 if (ima + 1) % 4 == imb else -1
            ordB = [int(fB[(ima + k * stepB) % 4]) for k in range(4)]

            conflict = False
            for va, vb in zip(ordA, ordB):
                if va in mmap and mmap[va] != vb:
                    conflict = True
                    break
                if vb in mmap and mmap[vb] != va:
                    conflict = True
                    break
            if conflict:
                continue
            seen_fpair.add(key_fp)
            for va, vb in zip(ordA, ordB):
                if va not in used and vb not in used:
                    mmap[va] = vb
                    mmap[vb] = va
                    used.add(va)
                    used.add(vb)
            for k in range(4):
                u1, u2 = ordA[k], ordA[(k + 1) % 4]
                mu1, mu2 = ordB[k], ordB[(k + 1) % 4]
                ek1 = (u1, u2) if u1 < u2 else (u2, u1)
                ek2 = (mu1, mu2) if mu1 < mu2 else (mu2, mu1)
                fs1 = [nf for nf in e_to_f.get(ek1, ()) if nf != fa]
                fs2 = [nf for nf in e_to_f.get(ek2, ()) if nf != fb]
                if len(fs1) == 1 and len(fs2) == 1:
                    q.append((u1, u2, fs1[0], fs2[0]))

    # 3. Bijective geometric matching fallback for any remaining unpaired/disconnected verts
    if len(used) < n:
        cand_pairs = []
        for i in range(n):
            if i in used or float(V[i, 0]) <= 0.0:
                continue
            x, y, z = float(V[i, 0]), float(V[i, 1]), float(V[i, 2])
            _co, j, dist = kd.find((-x, y, z))
            if j is not None and j != i and j not in used and dist <= tol_m and float(V[j, 0]) < 0.0:
                cand_pairs.append((float(dist), i, int(j)))
        cand_pairs.sort(key=lambda t: t[0])
        for _d, i, j in cand_pairs:
            if i not in used and j not in used:
                mmap[i] = j
                mmap[j] = i
                used.add(i)
                used.add(j)

    return mmap


def lod_symmetrize(params, resolve_obj, load_lod, eval_fn, sync_fn):
    """Enforce exact 0.000mm X=0 mirror symmetry from `source_side` (+X or -X) across L0..Lmax.

    - Default (`rebuild_half=False`): in-place topological BFS + KDTree pairing (preserves indices).
    - `rebuild_half=True`: discards the opposite half at L0, mirrors the clean `source_side` half
      across X=0 with centerline welding, mirrors `_L`/`_R` tags, re-projects all L1..Lmax fine
      deltas cleanly from the source half onto BOTH halves, and re-binds all persistent pins!
      Guarantees 100% topological + geometric symmetry even after asymmetric topology edits.
    """
    from . import lod_pins

    obj, err = resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    src_side = str(params.get("source_side", "+X")).upper().strip()
    from_pos = (src_side != "-X")
    rebuild_half = bool(params.get("rebuild_half", False))

    eval_res = eval_fn(data)
    V0 = eval_res["V"][0].copy()
    f0 = data["f0"]
    max_lvl = int(data["max_level"])

    if rebuild_half:
        # Snapshot live fine surfaces, creases & pins before L0 half-mirror rebuild
        old_V_base = [None if eval_res["V_base"][l] is None else eval_res["V_base"][l].copy() for l in range(max_lvl + 1)]
        old_V_cur = [eval_res["V"][l].copy() for l in range(max_lvl + 1)]
        old_creases_all = {k: dict(v) for k, v in (data.get("creases") or {}).items()}
        old_pins_m = {}
        for pname, prec in (data.get("pins") or {}).items():
            pm = lod_pins.eval_pin_pos_m(eval_res, prec)
            if pm is not None:
                old_pins_m[pname] = pm

        # Partition L0 faces: source-half vs straddling X=0
        old_tags_l0 = data.get("tags", {}).get("0") or {}
        f_to_tags = {}
        for tname, flist in old_tags_l0.items():
            for fi in flist:
                f_to_tags.setdefault(int(fi), set()).add(tname)

        ctr_tol = 0.0008
        src_fids = []
        straddle_fids = []
        for fi, f in enumerate(f0):
            # Skip any pre-existing degenerate faces cleanly
            if len(set(int(vi) for vi in f)) != len(f):
                continue
            xs = [float(V0[int(vi), 0]) for vi in f]
            src_xs = [abs(x) for x in xs if (x > ctr_tol if from_pos else x < -ctr_tol)]
            opp_xs = [abs(x) for x in xs if (x < -ctr_tol if from_pos else x > ctr_tol)]
            n_src = len(src_xs)
            n_opp = len(opp_xs)
            n_ctr = len(xs) - n_src - n_opp
            mean_x = sum(xs) / max(len(xs), 1)
            if n_opp == 0:
                # Pure source-half or centerline face
                src_fids.append(fi)
            elif n_src == 0:
                # Pure opposite-half face -> replaced by mirrored source half
                continue
            elif (
                n_src == n_opp
                and n_ctr < 2
                and min(max(src_xs), max(opp_xs)) >= 0.45 * max(max(src_xs), max(opp_xs))
            ):
                # Balanced centerline-straddling quad (symmetric across X=0, no edge lying on X=0)
                straddle_fids.append(fi)
            elif (mean_x > 0.0 if from_pos else mean_x < 0.0):
                # Source-half face with 1 vertex slightly poking across X=0 -> keep & clamp on X=0
                src_fids.append(fi)
            else:
                # Opposite-half face with 1 vertex slightly poking across X=0 -> discard cleanly
                continue
        if not src_fids and not straddle_fids:
            return {"error": f"No L0 faces found on {src_side} side"}

        new_v0 = []
        src_to_new = {}
        mir_to_new = {}

        def _get_src_v(old_vi):
            if old_vi in src_to_new:
                return src_to_new[old_vi]
            p = V0[old_vi]
            px = float(p[0])
            # Clamp centerline & slightly wrong-sign vertices cleanly onto X=0
            if abs(px) <= ctr_tol or (px < 0.0 if from_pos else px > 0.0):
                x = 0.0
            else:
                x = px
            idx = len(new_v0)
            new_v0.append([round(x, 6), round(float(p[1]), 6), round(float(p[2]), 6)])
            src_to_new[old_vi] = idx
            if x == 0.0:
                mir_to_new[old_vi] = idx
            return idx

        def _get_mir_v(old_vi):
            if old_vi in mir_to_new:
                return mir_to_new[old_vi]
            p = V0[old_vi]
            px = float(p[0])
            if abs(px) <= ctr_tol or (px < 0.0 if from_pos else px > 0.0):
                return _get_src_v(old_vi)
            idx = len(new_v0)
            new_v0.append([round(-px, 6), round(float(p[1]), 6), round(float(p[2]), 6)])
            mir_to_new[old_vi] = idx
            return idx

        def _mirror_tag(t):
            if t.endswith("_L"):
                return t[:-2] + "_R"
            if t.endswith("_R"):
                return t[:-2] + "_L"
            return t

        new_f0 = []
        new_tags = {}
        for fi in src_fids:
            f = f0[fi]
            # Source half face
            fs = [_get_src_v(int(vi)) for vi in f]
            fm = [_get_mir_v(int(vi)) for vi in reversed(f)]
            if len(set(fs)) != len(fs) or len(set(fm)) != len(fm):
                continue
            nfi_s = len(new_f0)
            new_f0.append(fs)
            for t in f_to_tags.get(fi, ()):
                new_tags.setdefault(t, []).append(nfi_s)
            # Mirrored half face (reversed winding preserves outward normal!)
            nfi_m = len(new_f0)
            new_f0.append(fm)
            for t in f_to_tags.get(fi, ()):
                new_tags.setdefault(_mirror_tag(t), []).append(nfi_m)

        # Keep balanced straddling X=0 centerline faces once (strict 1-to-1 distinct matching!)
        for fi in straddle_fids:
            f = f0[fi]
            src_vs = [
                int(vi) for vi in f
                if ((float(V0[int(vi), 0]) > ctr_tol) if from_pos else (float(V0[int(vi), 0]) < -ctr_tol))
            ]
            used_mir_sv = set()
            new_face = []
            for vi in f:
                vi = int(vi)
                x = float(V0[vi, 0])
                on_src = (x >= -ctr_tol) if from_pos else (x <= ctr_tol)
                if on_src:
                    new_face.append(_get_src_v(vi))
                else:
                    # Strictly distinct 1-to-1 match to an unused source-side vert in this face
                    q = np.array([-x, float(V0[vi, 1]), float(V0[vi, 2])])
                    cands = [sv for sv in src_vs if sv not in used_mir_sv]
                    if not cands:
                        break
                    best_sv = min(cands, key=lambda sv: float(np.linalg.norm(V0[sv] - q)))
                    used_mir_sv.add(best_sv)
                    new_face.append(_get_mir_v(best_sv))
            if len(new_face) != len(f) or len(set(new_face)) != len(new_face):
                continue
            nfi_c = len(new_f0)
            new_f0.append(new_face)
            for t in f_to_tags.get(fi, ()):
                new_tags.setdefault(t, []).append(nfi_c)

        new_tags = {k: sorted(set(v)) for k, v in new_tags.items() if v}

        # Remap L0 creases cleanly from source half onto BOTH halves
        new_creases = {}
        old_c0 = old_creases_all.get("0") or {}
        if old_c0:
            c0_new = {}
            for ks, sval in old_c0.items():
                a_s, b_s = ks.split(",")
                a, b = int(a_s), int(b_s)
                if a in src_to_new and b in src_to_new:
                    na, nb = src_to_new[a], src_to_new[b]
                    c0_new[f"{min(na,nb)},{max(na,nb)}"] = sval
                    ma, mb = _get_mir_v(a), _get_mir_v(b)
                    c0_new[f"{min(ma,mb)},{max(ma,mb)}"] = sval
            if c0_new:
                new_creases["0"] = c0_new

        data["v0"] = new_v0
        data["f0"] = new_f0
        data["tags"] = {"0": new_tags}
        data["deltas"] = {}
        data["creases"] = new_creases

        # Re-project all L1..Lmax fine deltas & creases cleanly from the source half onto BOTH mirrored halves!
        moved_fine = 0
        for lvl in range(1, max_lvl + 1):
            old_disp = old_V_cur[lvl] - old_V_base[lvl]
            old_c_lvl = old_creases_all.get(str(lvl)) or {}
            has_deltas = float(np.linalg.norm(old_disp, axis=1).max()) >= 1e-7
            if not has_deltas and not old_c_lvl:
                continue
            cur_ev = eval_fn(data)
            V_b_new = cur_ev["V_base"][lvl]
            T1, T2, N_f, scale_f = cur_ev["frames"][lvl]
            # Build KDTree on old_V_base[lvl] (source side matches to 0.000mm!)
            kd_old = KDTree(len(old_V_base[lvl]))
            for oi, p in enumerate(old_V_base[lvl]):
                if (float(p[0]) >= -0.002) if from_pos else (float(p[0]) <= 0.002):
                    kd_old.insert((float(p[0]), float(p[1]), float(p[2])), oi)
            kd_old.balance()

            vi_to_oi = {}
            ld_new = {}
            for vi, p in enumerate(V_b_new):
                px, py, pz = float(p[0]), float(p[1]), float(p[2])
                on_src = (px >= -1e-4) if from_pos else (px <= 1e-4)
                qx = px if on_src else -px
                _co, oi, dist = kd_old.find((qx, py, pz))
                if oi is None or dist > 0.004:
                    continue
                vi_to_oi[vi] = int(oi)
                if not has_deltas:
                    continue
                d_vec = old_disp[oi].copy()
                if not on_src:
                    d_vec[0] = -d_vec[0]
                elif abs(px) <= 1e-4:
                    d_vec[0] = 0.0
                if float(np.linalg.norm(d_vec)) < 1e-7:
                    continue
                s = float(scale_f[vi])
                du = float(np.dot(d_vec, T1[vi])) / s
                dv = float(np.dot(d_vec, T2[vi])) / s
                dn = float(np.dot(d_vec, N_f[vi])) / s
                if abs(du) + abs(dv) + abs(dn) > 1e-7:
                    ld_new[str(vi)] = [round(du, 6), round(dv, 6), round(dn, 6)]
                    moved_fine += 1
            if ld_new:
                data["deltas"][str(lvl)] = ld_new

            if old_c_lvl:
                c_new = {}
                for f in cur_ev["topo"][lvl]["faces"]:
                    m = len(f)
                    for c_i in range(m):
                        u, v = int(f[c_i]), int(f[(c_i + 1) % m])
                        ou, ov = vi_to_oi.get(u), vi_to_oi.get(v)
                        if ou is None or ov is None or ou == ov:
                            continue
                        ok = f"{min(ou, ov)},{max(ou, ov)}"
                        if ok in old_c_lvl:
                            c_new[f"{min(u, v)},{max(u, v)}"] = old_c_lvl[ok]
                if c_new:
                    data["creases"][str(lvl)] = c_new

        # Re-bind all persistent pins symmetrically onto the rebuilt mesh!
        new_eval = eval_fn(data)
        dl = int(data.get("display_level", max_lvl))
        if old_pins_m:
            rebound = {}
            src_sfx, dst_sfx = ("_L", "_R") if from_pos else ("_R", "_L")
            for pname, pm in old_pins_m.items():
                pt = pm.copy()
                if pname.endswith(dst_sfx):
                    partner = pname[:-2] + src_sfx
                    if partner in old_pins_m:
                        pt = old_pins_m[partner].copy()
                        pt[0] = -float(pt[0])
                elif not pname.endswith(src_sfx) and abs(float(pt[0])) <= ctr_tol * 2.0:
                    pt[0] = 0.0
                rebound[pname] = lod_pins._bind_pin_at_point(new_eval, dl, pt)
            data["pins"] = rebound

        new_eval = sync_fn(obj, data)
        return {
            "success": True,
            "object": obj.name,
            "source_side": "+X" if from_pos else "-X",
            "rebuild_half": True,
            "paired_l0_verts": len(new_v0),
            "total_l0_verts": len(new_v0),
            "symmetrized_l0": len(new_v0),
            "symmetrized_fine": moved_fine,
            "rebound_pins": len(old_pins_m),
            "display_verts": len(new_eval["V"][dl]),
            "status_focus": obj.name,
        }

    mmap0 = build_mirror_map(V0, tol_m=0.012, faces=f0)

    moved_l0 = 0
    for i, j in list(mmap0.items()):
        if i == j:
            if abs(data["v0"][i][0]) > 1e-6:
                data["v0"][i][0] = 0.0
                moved_l0 += 1
            continue
        xi, xj = float(V0[i, 0]), float(V0[j, 0])
        is_src = (xi > xj) if from_pos else (xi < xj)
        if not is_src:
            continue
        p = data["v0"][i]
        target_p = [round(-float(p[0]), 6), round(float(p[1]), 6), round(float(p[2]), 6)]
        if data["v0"][j] != target_p:
            data["v0"][j] = target_p
            moved_l0 += 1

    # Also symmetrize L1..Lmax stored deltas cleanly onto exact post-L0-symmetrized positions!
    eval_mid = eval_fn(data)
    max_lvl = int(data["max_level"])
    moved_fine = 0
    for lvl in range(1, max_lvl + 1):
        lvl_key = str(lvl)
        ld = (data.get("deltas") or {}).get(lvl_key)
        if not ld:
            continue
        V_cur = eval_mid["V"][lvl].copy()
        V_base = eval_mid["V_base"][lvl]
        T1, T2, N_f, scale_f = eval_mid["frames"][lvl]
        mmap_l = build_mirror_map(V_base, tol_m=0.005)
        for vi_s in list(ld.keys()):
            vi = int(vi_s)
            vj = mmap_l.get(vi)
            if vj is None or vj == vi:
                continue
            xi, xj = float(V_base[vi, 0]), float(V_base[vj, 0])
            is_src = (xi > xj) if from_pos else (xi < xj)
            if not is_src:
                continue
            p_src = V_cur[vi]
            p_mir = np.array([-p_src[0], p_src[1], p_src[2]])
            diff = p_mir - V_base[vj]
            s = float(scale_f[vj])
            ld[str(vj)] = [
                round(float(np.dot(diff, T1[vj])) / s, 6),
                round(float(np.dot(diff, T2[vj])) / s, 6),
                round(float(np.dot(diff, N_f[vj])) / s, 6),
            ]
            moved_fine += 1

    new_eval = sync_fn(obj, data)
    dl = int(data["display_level"])
    return {
        "success": True,
        "object": obj.name,
        "source_side": "+X" if from_pos else "-X",
        "paired_l0_verts": len(mmap0),
        "total_l0_verts": len(V0),
        "symmetrized_l0": moved_l0,
        "symmetrized_fine": moved_fine,
        "display_verts": len(new_eval["V"][dl]),
        "status_focus": obj.name,
    }


def mirror_face_ids_l0(bm, face_ids, tol_m=0.004):
    """Find the X=0 mirror twin L0 face indices for a list of BMFace indices."""
    n_f = len(bm.faces)
    if n_f == 0:
        return []
    kd = KDTree(n_f)
    centers = []
    for fi, f in enumerate(bm.faces):
        c = f.calc_center_median()
        centers.append(c)
        kd.insert(c, fi)
    kd.balance()

    out = []
    seen = set()
    for fi in face_ids:
        if fi < 0 or fi >= n_f:
            continue
        c = centers[fi]
        _co, idx, dist = kd.find((-c.x, c.y, c.z))
        if idx is not None and dist <= tol_m and idx not in seen:
            seen.add(idx)
            out.append(int(idx))
    return out


# ── All-Quad Coons Patch Capper (Zero N-gons, Zero High-Valence Poles) ───────

def _add_quad_grid_cap(verts, faces, ring_vids, flip=False):
    """Cap a closed even-length vertex loop `ring_vids` with 100% symmetric quads.

    ring_vids[0] sits on the front centerline (X=0), proceeding CCW around +X -> +Y -> -X.
    Splits the loop into 4 balanced sides (cols along front/back, rows along left/right)
    and fills the interior with a smooth Coons-interpolated grid of quads.
    Returns list of newly created face indices.
    """
    n = len(ring_vids)
    assert n >= 4 and n % 2 == 0, f"Quad grid cap requires even ring >= 4 (got {n})"
    pts = [np.array(verts[vi], dtype=np.float64) for vi in ring_vids]
    new_fids = []

    def _emit_quad(a, b, c, d):
        fi = len(faces)
        faces.append([d, c, b, a] if flip else [a, b, c, d])
        new_fids.append(fi)

    if n == 4:
        _emit_quad(ring_vids[0], ring_vids[1], ring_vids[2], ring_vids[3])
        return new_fids

    # Split n = 2 * (w + h) into grid of w columns (front/back) x h rows (left/right)
    half = n // 2
    # Keep w even whenever possible (and both w, h even for n % 4 == 0) so front/back centerline X=0 stays exact!
    if half % 2 == 0:
        w = h = half // 2
        if w % 2 != 0:
            w += 1
            h -= 1
    else:
        # e.g. n=6 -> half=3 -> w=2, h=1; n=10 -> half=5 -> w=2, h=3; n=14 -> w=4, h=3
        w = half // 2
        h = half - w
        if w % 2 != 0 and h % 2 == 0:
            w, h = h, w

    # Map perimeter indices onto grid (u in 0..w, v in 0..h) so that u=w/2 aligns with ring_vids[0] (front)
    # and ring_vids[half] (back) whenever w is even!
    # Start corner (0, 0) = index (-w//2) mod n
    start_off = (-w // 2) % n

    def ring_at(step):
        return ring_vids[(start_off + step) % n]

    grid = [[None] * (w + 1) for _ in range(h + 1)]
    # Bottom edge (v = 0, u = 0..w): Front edge (-Y)
    for u in range(w + 1):
        grid[0][u] = ring_at(u)
    # Right edge (u = w, v = 0..h): Left side (+X)
    for v in range(h + 1):
        grid[v][w] = ring_at(w + v)
    # Top edge (v = h, u = w..0): Back edge (+Y)
    for u in range(w + 1):
        grid[h][w - u] = ring_at(w + h + u)
    # Left edge (u = 0, v = h..0): Right side (-X)
    for v in range(h + 1):
        grid[h - v][0] = ring_at(w + h + w + v)

    # Interior grid points via smooth Coons bilinear-boundary interpolation
    def _pt(vi):
        return np.array(verts[vi], dtype=np.float64)

    p00 = _pt(grid[0][0])
    p10 = _pt(grid[0][w])
    p01 = _pt(grid[h][0])
    p11 = _pt(grid[h][w])

    for v in range(1, h):
        sv = v / float(h)
        p_l = _pt(grid[v][0])
        p_r = _pt(grid[v][w])
        for u in range(1, w):
            su = u / float(w)
            p_b = _pt(grid[0][u])
            p_t = _pt(grid[h][u])
            coons = (
                (1.0 - su) * p_l + su * p_r
                + (1.0 - sv) * p_b + sv * p_t
                - (
                    (1.0 - su) * (1.0 - sv) * p00
                    + su * (1.0 - sv) * p10
                    + (1.0 - su) * sv * p01
                    + su * sv * p11
                )
            )
            vi = len(verts)
            verts.append([round(float(coons[0]), 6), round(float(coons[1]), 6), round(float(coons[2]), 6)])
            grid[v][u] = vi

    for v in range(h):
        for u in range(w):
            _emit_quad(grid[v][u], grid[v][u + 1], grid[v + 1][u + 1], grid[v + 1][u])
    return new_fids


# ── Parallel-Transport (Bishop) Frame Along 3D Curve ─────────────────────────

def _compute_curve_frames(centers, explicit_axes=None, up_hint=None):
    """Return list of (T, U, V) orthonormal frames along 3D station centers.

    T = tangent along curve (start -> end).
    U = angle=0 radial direction (e.g. front -Y when lofting along +Z).
    V = T x U (so angle=+pi/2 points along +X when T=+Z and U=-Y!).
    """
    m = len(centers)
    tangents = []
    for i in range(m):
        if explicit_axes and explicit_axes[i] is not None:
            t = np.array(explicit_axes[i], dtype=np.float64)
        elif i == 0:
            t = centers[1] - centers[0]
        elif i == m - 1:
            t = centers[-1] - centers[-2]
        else:
            t = centers[i + 1] - centers[i - 1]
        nrm = float(np.linalg.norm(t))
        if nrm < 1e-10:
            t = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        else:
            t = t / nrm
        tangents.append(t)

    # Initial U vector (angle = 0): default -Y (front) when roughly vertical, else +Z
    t0 = tangents[0]
    if up_hint is not None:
        h = np.array(up_hint, dtype=np.float64)
    elif abs(float(t0[2])) > 0.7:
        h = np.array([0.0, -1.0, 0.0], dtype=np.float64)
    else:
        h = np.array([0.0, 0.0, 1.0], dtype=np.float64)

    u0 = h - float(np.dot(h, t0)) * t0
    if float(np.linalg.norm(u0)) < 1e-6:
        fallback = np.array([0.0, -1.0, 0.0]) if abs(float(t0[1])) < 0.8 else np.array([1.0, 0.0, 0.0])
        u0 = fallback - float(np.dot(fallback, t0)) * t0
    u0 = u0 / max(float(np.linalg.norm(u0)), 1e-12)
    # Note: for T=(0,0,1) and U=(0,-1,0), cross(T, U) = (+1, 0, 0) = +X!
    v0 = np.cross(t0, u0)
    v0 = v0 / max(float(np.linalg.norm(v0)), 1e-12)

    frames = [(t0, u0, v0)]
    for i in range(1, m):
        t_prev, u_prev, _v_prev = frames[-1]
        t_cur = tangents[i]
        # Minimal-rotation parallel transport from t_prev to t_cur
        axis = np.cross(t_prev, t_cur)
        sin_a = float(np.linalg.norm(axis))
        cos_a = max(-1.0, min(1.0, float(np.dot(t_prev, t_cur))))
        if sin_a > 1e-8:
            axis = axis / sin_a
            angle = math.atan2(sin_a, cos_a)
            # Rodrigues rotation of u_prev around axis by angle
            u_cur = (
                u_prev * math.cos(angle)
                + np.cross(axis, u_prev) * math.sin(angle)
                + axis * float(np.dot(axis, u_prev)) * (1.0 - math.cos(angle))
            )
        else:
            u_cur = u_prev.copy()
        u_cur = u_cur - float(np.dot(u_cur, t_cur)) * t_cur
        u_cur = u_cur / max(float(np.linalg.norm(u_cur)), 1e-12)
        v_cur = np.cross(t_cur, u_cur)
        v_cur = v_cur / max(float(np.linalg.norm(v_cur)), 1e-12)
        frames.append((t_cur, u_cur, v_cur))
    return frames


def _eval_section_ring(center, frame, sides, sec):
    """Generate `sides` 3D points (meters) around a cross-section station.

    Convention (for standard vertical Z-loft):
      angle = 0       -> +U (front, -Y in Blender)
      angle = +90 deg -> +V (left,  +X in Blender)
      angle = 180 deg -> -U (back,  +Y in Blender)
      angle = -90 deg -> -V (right, -X in Blender)
    """
    T, U, V = frame
    roll_rad = math.radians(float(sec.get("roll_deg", 0.0)))
    if abs(roll_rad) > 1e-6:
        cu, su = math.cos(roll_rad), math.sin(roll_rad)
        U_eff = U * cu + V * su
        V_eff = -U * su + V * cu
    else:
        U_eff, V_eff = U, V

    r_default = float(sec.get("r_mm", 50.0))
    rx = float(sec.get("rx_mm", r_default)) / 1000.0
    ry_base = float(sec.get("ry_mm", r_default)) / 1000.0
    ry_front = float(sec.get("ry_front_mm", ry_base * 1000.0)) / 1000.0
    ry_back = float(sec.get("ry_back_mm", ry_base * 1000.0)) / 1000.0

    shape = str(sec.get("shape", "oval")).lower().strip()
    power = float(sec.get("power", 2.0))
    pleat_count = int(sec.get("pleat_count", 0))
    pleat_depth = float(sec.get("pleat_depth_mm", 0.0)) / 1000.0
    bumps = sec.get("bumps") or []

    pts = []
    for k in range(sides):
        theta = (2.0 * math.pi * k) / sides
        ct = math.cos(theta)  # +1 at front (+U), -1 at back (-U)
        st = math.sin(theta)  # +1 at left (+V / +X), -1 at right (-V / -X)

        ry = ry_front if ct >= 0.0 else ry_back
        if shape == "superellipse" and abs(power - 2.0) > 1e-3:
            p_exp = 2.0 / max(0.4, power)
            u_coord = math.copysign(abs(ct) ** p_exp, ct) * ry
            v_coord = math.copysign(abs(st) ** p_exp, st) * rx
        elif shape == "diamond":
            u_coord = math.copysign(abs(ct) ** 1.35, ct) * ry
            v_coord = math.copysign(abs(st) ** 1.35, st) * rx
        else:
            u_coord = ct * ry
            v_coord = st * rx

        # General smooth radial bumps/grooves: {angle_deg, width_deg, delta_mm, mirror?}
        rad_delta = 0.0
        if pleat_count > 0 and abs(pleat_depth) > 1e-7:
            rad_delta += pleat_depth * math.cos(pleat_count * theta)

        theta_deg = math.degrees(theta)
        for b in bumps:
            ang_list = [float(b.get("angle_deg", 0.0))]
            if b.get("mirror", False):
                a0 = ang_list[0] % 360.0
                if abs(a0) > 1e-3 and abs(a0 - 180.0) > 1e-3:
                    ang_list.append((-a0) % 360.0)
            w_deg = max(5.0, float(b.get("width_deg", 35.0)))
            d_m = float(b.get("delta_mm", 0.0)) / 1000.0
            for target_deg in ang_list:
                diff = ((theta_deg - target_deg + 180.0) % 360.0) - 180.0
                if abs(diff) < w_deg:
                    u_n = diff / w_deg
                    rad_delta += d_m * (0.5 * (1.0 + math.cos(math.pi * u_n)))

        if abs(rad_delta) > 1e-8:
            base_vec = U_eff * u_coord + V_eff * v_coord
            blen = float(np.linalg.norm(base_vec))
            if blen > 1e-8:
                out_dir = base_vec / blen
            else:
                out_dir = U_eff * ct + V_eff * st
            pt = center + base_vec + out_dir * rad_delta
        else:
            pt = center + U_eff * u_coord + V_eff * v_coord

        pts.append([round(float(pt[0]), 6), round(float(pt[1]), 6), round(float(pt[2]), 6)])
    return pts


def lod_loft(params, sync_fn):
    """Build a clean, symmetric all-quad LOD-0 cage by lofting 3D cross-section rings."""
    name = (params.get("name") or "LODLoft").strip()
    sections = params.get("sections") or []
    if len(sections) < 2:
        return {"error": "`sections` requires at least 2 cross-section stations"}

    sides = int(params.get("sides", 16))
    if sides < 4:
        sides = 4
    if sides % 2 != 0:
        sides += 1
    levels = max(0, min(5, int(params.get("levels", 2))))
    display_level = params.get("display_level")
    display_level = levels if display_level is None else max(0, min(levels, int(display_level)))
    def _want_cap(val):
        if isinstance(val, bool):
            return val
        return str(val).lower().strip() in ("quad", "true", "yes", "1")

    do_cap_start = _want_cap(params.get("cap_start", "quad"))
    do_cap_end = _want_cap(params.get("cap_end", "quad"))
    up_hint = params.get("up_hint")
    default_tag = (params.get("tag") or "base").strip()

    centers = [np.array([float(c) / 1000.0 for c in s["center_mm"]], dtype=np.float64) for s in sections]
    explicit_axes = [s.get("axis") for s in sections]
    frames = _compute_curve_frames(centers, explicit_axes=explicit_axes, up_hint=up_hint)

    verts = []
    ring_vids = []
    for i, sec in enumerate(sections):
        start_vi = len(verts)
        ring_pts = _eval_section_ring(centers[i], frames[i], sides, sec)
        verts.extend(ring_pts)
        ring_vids.append(list(range(start_vi, start_vi + sides)))

    faces = []
    tags_l0 = {}

    def _add_tag(tname, fids):
        if not tname or not fids:
            return
        tags_l0.setdefault(tname, []).extend(fids)

    # Connect consecutive rings with outward-facing quads
    # For T=+Z, U=-Y (k=0), V=+X (k=sides/4): going k -> k+1 moves CCW from -Y toward +X
    # Looking from outside (-Y), bottom-left is k=0, bottom-right is k=1, top-right is r1[1], top-left is r1[0]
    # Wait: (r0[k+1] - r0[k]) = +X, (r1[k] - r0[k]) = +Z => (+X) x (+Z) = -Y (OUTWARD!)
    # So CCW outward quad is [r0[k], r0[k+1], r1[k+1], r1[k]]!
    for i in range(len(sections) - 1):
        r0 = ring_vids[i]
        r1 = ring_vids[i + 1]
        band_fids = []
        for k in range(sides):
            kn = (k + 1) % sides
            fi = len(faces)
            faces.append([r0[k], r0[kn], r1[kn], r1[k]])
            band_fids.append(fi)
        seg_tag = (sections[i + 1].get("tag") or sections[i].get("tag") or default_tag).strip()
        _add_tag(seg_tag, band_fids)
        if default_tag and seg_tag != default_tag:
            _add_tag(default_tag, band_fids)

    start_cap_fids = []
    end_cap_fids = []
    if do_cap_start:
        start_cap_fids = _add_quad_grid_cap(verts, faces, ring_vids[0], flip=True)
        _add_tag((sections[0].get("cap_tag") or sections[0].get("tag") or default_tag).strip(), start_cap_fids)
        _add_tag("cap_start", start_cap_fids)
    if do_cap_end:
        end_cap_fids = _add_quad_grid_cap(verts, faces, ring_vids[-1], flip=False)
        _add_tag((sections[-1].get("cap_tag") or sections[-1].get("tag") or default_tag).strip(), end_cap_fids)
        _add_tag("cap_end", end_cap_fids)

    # Verify outward normals via bmesh recalc on closed meshes
    bm = bmesh.new()
    bv = [bm.verts.new(tuple(p)) for p in verts]
    for f in faces:
        bm.faces.new([bv[i] for i in f])
    if do_cap_start and do_cap_end:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.verts.index_update()
    bm.faces.index_update()
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    v0 = [[round(float(v.co.x), 6), round(float(v.co.y), 6), round(float(v.co.z), 6)] for v in bm.verts]
    f0 = [[int(v.index) for v in f.verts] for f in bm.faces]
    bm.free()

    tags_l0 = {k: sorted(set(v)) for k, v in tags_l0.items() if v}

    me = bpy.data.meshes.new(name)
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj

    data = {
        "v0": v0,
        "f0": f0,
        "max_level": levels,
        "display_level": display_level,
        "deltas": {},
        "creases": {},
        "tags": {"0": tags_l0},
    }
    eval_res = sync_fn(obj, data)
    level_stats = [
        {"level": i, "verts": len(eval_res["V"][i]), "faces": len(eval_res["topo"][i]["faces"])}
        for i in range(levels + 1)
    ]
    return {
        "success": True,
        "object": obj.name,
        "sides": sides,
        "sections": len(sections),
        "levels": level_stats,
        "tags": {k: len(v) for k, v in sorted(tags_l0.items())},
        "ring_verts_start": ring_vids[0],
        "ring_verts_end": ring_vids[-1],
        "cap_start_faces": start_cap_fids,
        "cap_end_faces": end_cap_fids,
        "status_focus": obj.name,
    }


# ── L0 Topology Modifiers: Inset, Loop Cut, Delete Faces, Bridge ─────────────

def _bm_from_l0(data):
    bm = bmesh.new()
    bverts = [bm.verts.new((float(p[0]), float(p[1]), float(p[2]))) for p in data["v0"]]
    for f in data["f0"]:
        bm.faces.new([bverts[i] for i in f])
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.normal_update()
    orig_tags = {}
    for tname, flist in (data.get("tags", {}).get("0") or {}).items():
        for fi in flist:
            if 0 <= fi < len(bm.faces):
                orig_tags.setdefault(bm.faces[fi], set()).add(tname)
    return bm, orig_tags


def _commit_l0_bm(obj, data, bm, orig_tags, sync_fn, recalc_normals=True):
    if recalc_normals:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.verts.index_update()
    bm.edges.index_update()
    bm.faces.index_update()
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    new_v0 = [[round(float(v.co.x), 6), round(float(v.co.y), 6), round(float(v.co.z), 6)] for v in bm.verts]
    new_f0 = [[int(v.index) for v in f.verts] for f in bm.faces]
    new_tags = {}
    for fi, f in enumerate(bm.faces):
        for t in orig_tags.get(f, ()):
            new_tags.setdefault(t, []).append(fi)
    new_tags = {k: sorted(set(v)) for k, v in new_tags.items() if v}

    had_deltas = any(bool(d) for d in (data.get("deltas") or {}).values())
    data["v0"] = new_v0
    data["f0"] = new_f0
    data["deltas"] = {}
    data["creases"] = {}
    data["tags"] = {"0": new_tags}
    eval_res = sync_fn(obj, data)
    level_stats = [
        {"level": i, "verts": len(eval_res["V"][i]), "faces": len(eval_res["topo"][i]["faces"])}
        for i in range(int(data["max_level"]) + 1)
    ]
    return eval_res, level_stats, new_tags, had_deltas


def lod_inset(params, resolve_obj, load_lod, sync_fn, parse_int_list):
    """Inset L0 faces (creating clean concentric quad rim loops — eye sockets, mouth, joints)."""
    obj, err = resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    bm, orig_tags = _bm_from_l0(data)
    face_ids = parse_int_list(params.get("faces"))
    region = (params.get("region") or "").strip()
    if not face_ids and region:
        face_ids = list((data.get("tags", {}).get("0") or {}).get(region, []))
    if not face_ids:
        bm.free()
        return {"error": "lod_inset requires `faces` or `region` at L0"}

    bad = [fi for fi in face_ids if fi < 0 or fi >= len(bm.faces)]
    if bad:
        bm.free()
        return {"error": f"Invalid L0 face indices: {bad[:8]}"}

    mirror_x = bool(params.get("mirror_x", False))
    groups = [face_ids]
    if mirror_x:
        mir = mirror_face_ids_l0(bm, face_ids)
        mir_only = [fi for fi in mir if fi not in set(face_ids)]
        if mir_only:
            groups.append(mir_only)

    thick_frac = max(0.02, min(0.48, float(params.get("thickness_frac", 0.22))))
    depth_m = float(params.get("depth_mm", 0.0)) / 1000.0
    individual = bool(params.get("individual", False))
    tag_inner = (params.get("tag") or "").strip()
    tag_rim = (params.get("rim_tag") or "").strip()

    inner_face_objs = []
    rim_face_objs = []

    # Resolve BMFace object references upfront BEFORE bmesh.ops mutates bm.faces lookup table!
    resolved_groups = [[bm.faces[fi] for fi in g_fids if 0 <= fi < len(bm.faces)] for g_fids in groups]

    for g_idx, raw_sel in enumerate(resolved_groups):
        sel_faces = [f for f in raw_sel if f.is_valid]
        if not sel_faces:
            continue
        parent_tags = set()
        for f in sel_faces:
            parent_tags |= orig_tags.get(f, set())

        edge_lens = [e.calc_length() for f in sel_faces for e in f.edges]
        avg_e = sum(edge_lens) / max(len(edge_lens), 1)
        thick_m = float(params.get("thickness_mm", 0.0)) / 1000.0
        if thick_m <= 1e-6:
            thick_m = thick_frac * avg_e * 0.5

        if individual:
            res = bmesh.ops.inset_individual(
                bm, faces=sel_faces, thickness=thick_m, depth=depth_m,
                use_even_offset=True, use_interpolate=True, use_relative_offset=False,
            )
        else:
            res = bmesh.ops.inset_region(
                bm, faces=sel_faces, thickness=thick_m, depth=depth_m,
                use_boundary=True, use_even_offset=True, use_relative_offset=False,
                use_outset=False, use_interpolate=True,
            )
        rims = res.get("faces", [])
        # Tagging (support _L -> _R suffix auto-mirror)
        t_in = tag_inner
        t_rm = tag_rim
        if g_idx == 1:
            if t_in.endswith("_L"):
                t_in = t_in[:-2] + "_R"
            elif t_in.endswith("_R"):
                t_in = t_in[:-2] + "_L"
            if t_rm.endswith("_L"):
                t_rm = t_rm[:-2] + "_R"
            elif t_rm.endswith("_R"):
                t_rm = t_rm[:-2] + "_L"

        for rf in rims:
            if rf.is_valid:
                rim_face_objs.append(rf)
                s = orig_tags.setdefault(rf, set())
                s |= parent_tags
                if t_rm:
                    s.add(t_rm)
        for sf in sel_faces:
            if sf.is_valid:
                inner_face_objs.append(sf)
                if t_in:
                    orig_tags.setdefault(sf, set()).add(t_in)

    bm.faces.index_update()
    bm.faces.ensure_lookup_table()
    inner_ids = sorted({f.index for f in inner_face_objs if f.is_valid})
    rim_ids = sorted({f.index for f in rim_face_objs if f.is_valid})
    _ev, lvls, tags_out, had_deltas = _commit_l0_bm(obj, data, bm, orig_tags, sync_fn)
    bm.free()

    res = {
        "success": True,
        "object": obj.name,
        "inner_faces_l0": inner_ids,
        "rim_faces_l0": rim_ids,
        "levels": lvls,
        "tags": {k: len(v) for k, v in sorted(tags_out.items())},
        "status_focus": obj.name,
    }
    if had_deltas:
        res["warning"] = "L0 topology changed; finer-level deltas were reset."
    return res


def _walk_quad_edge_ring(start_edge):
    """Walk a topological quad edge ring in both directions from `start_edge`."""
    ring = [start_edge]
    seen = {start_edge}

    def _step(edge, prev_face):
        for f in edge.link_faces:
            if f == prev_face or len(f.verts) != 4:
                continue
            # Opposite edge in a quad shares zero vertices with `edge`
            e_vs = set(edge.verts)
            for oe in f.edges:
                if not (set(oe.verts) & e_vs):
                    return oe, f
        return None, None

    for init_face in list(start_edge.link_faces):
        if len(init_face.verts) != 4:
            continue
        cur_e, cur_f = start_edge, None
        # Step specifically across init_face first
        e_vs = set(start_edge.verts)
        opp = next((oe for oe in init_face.edges if not (set(oe.verts) & e_vs)), None)
        if opp is None or opp in seen:
            continue
        cur_e, cur_f = opp, init_face
        while cur_e is not None and cur_e not in seen:
            seen.add(cur_e)
            ring.append(cur_e)
            cur_e, cur_f = _step(cur_e, cur_f)
    return ring


def lod_loop_cut(params, resolve_obj, load_lod, sync_fn):
    """Insert clean quad edge loop cut(s) across the edge ring containing edge [v1, v2] at L0."""
    obj, err = resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    edge_spec = params.get("edge")
    if not edge_spec or len(edge_spec) != 2:
        return {"error": "lod_loop_cut requires `edge`: [v1, v2] at L0"}
    v1, v2 = int(edge_spec[0]), int(edge_spec[1])
    cuts = max(1, min(12, int(params.get("cuts", 1))))
    smooth = float(params.get("smoothness", 0.0))
    mirror_x = bool(params.get("mirror_x", False))

    bm, orig_tags = _bm_from_l0(data)
    if v1 < 0 or v1 >= len(bm.verts) or v2 < 0 or v2 >= len(bm.verts):
        bm.free()
        return {"error": f"Invalid L0 vertex indices ({v1}, {v2})"}

    seed_e = bm.edges.get((bm.verts[v1], bm.verts[v2]))
    if seed_e is None:
        bm.free()
        return {"error": f"Edge ({v1}, {v2}) does not exist at L0"}

    ring_edges = _walk_quad_edge_ring(seed_e)
    if mirror_x:
        # Also find mirror edge ring if disjoint
        V0 = np.array(data["v0"], dtype=np.float64)
        mmap = build_mirror_map(V0)
        mv1, mv2 = mmap.get(v1), mmap.get(v2)
        if mv1 is not None and mv2 is not None:
            me = bm.edges.get((bm.verts[mv1], bm.verts[mv2]))
            if me is not None and me not in set(ring_edges):
                ring_edges = list(dict.fromkeys(ring_edges + _walk_quad_edge_ring(me)))

    # Map each face touched by ring_edges to its tags before splitting
    ring_edge_set = set(ring_edges)
    touched_face_tags = {}
    for e in ring_edges:
        for f in e.link_faces:
            touched_face_tags[f] = set(orig_tags.get(f, set()))

    res = bmesh.ops.subdivide_edges(
        bm,
        edges=ring_edges,
        cuts=cuts,
        smooth=smooth,
        use_grid_fill=False,
        quad_corner_type='STRAIGHT_CUT',
    )
    # Inherit tags onto newly created faces from their adjacent original faces
    new_faces = [g for g in res.get("geom_inner", []) + res.get("geom_split", []) if isinstance(g, bmesh.types.BMFace)]
    for nf in bm.faces:
        if nf not in orig_tags:
            # Inherit intersection/union from edge-adjacent tagged faces
            inherited = set()
            for e in nf.edges:
                for af in e.link_faces:
                    if af != nf and af in orig_tags:
                        inherited |= orig_tags[af]
            if inherited:
                orig_tags[nf] = inherited

    bm.verts.index_update()
    new_verts = [g.index for g in res.get("geom_inner", []) if isinstance(g, bmesh.types.BMVert) and g.is_valid]
    _ev, lvls, tags_out, had_deltas = _commit_l0_bm(obj, data, bm, orig_tags, sync_fn)
    bm.free()

    out = {
        "success": True,
        "object": obj.name,
        "ring_edges_cut": len(ring_edge_set),
        "cuts": cuts,
        "new_verts_count": len(new_verts),
        "levels": lvls,
        "status_focus": obj.name,
    }
    if had_deltas:
        out["warning"] = "L0 topology changed; finer-level deltas were reset."
    return out


def _extract_boundary_loops(bm):
    """Return ordered closed boundary vertex-index loops on a bmesh."""
    bnd_edges = [e for e in bm.edges if len(e.link_faces) == 1]
    adj = {}
    for e in bnd_edges:
        a, b = e.verts[0].index, e.verts[1].index
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    visited = set()
    loops = []
    for start in sorted(adj):
        if start in visited:
            continue
        loop = [start]
        visited.add(start)
        cur = start
        while True:
            nbs = [nb for nb in adj.get(cur, []) if nb not in visited]
            if not nbs:
                break
            cur = nbs[0]
            visited.add(cur)
            loop.append(cur)
        loops.append(loop)
    return loops


def lod_delete_faces(params, resolve_obj, load_lod, sync_fn, parse_int_list):
    """Delete L0 faces cleanly (opening holes for sockets/mouth/cuffs) and return boundary loops."""
    obj, err = resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    bm, orig_tags = _bm_from_l0(data)
    face_ids = parse_int_list(params.get("faces"))
    region = (params.get("region") or "").strip()
    if not face_ids and region:
        face_ids = list((data.get("tags", {}).get("0") or {}).get(region, []))
    if not face_ids:
        bm.free()
        return {"error": "lod_delete_faces requires `faces` or `region` at L0"}

    if bool(params.get("mirror_x", False)):
        face_ids = sorted(set(face_ids) | set(mirror_face_ids_l0(bm, face_ids)))

    to_del = [bm.faces[fi] for fi in face_ids if 0 <= fi < len(bm.faces)]
    if not to_del:
        bm.free()
        return {"error": "No valid L0 faces to delete"}

    bmesh.ops.delete(bm, geom=to_del, context='FACES_ONLY')
    loose_e = [e for e in bm.edges if e.is_valid and not e.link_faces]
    if loose_e:
        bmesh.ops.delete(bm, geom=loose_e, context='EDGES_FACES')
    loose_v = [v for v in bm.verts if v.is_valid and not v.link_faces]
    if loose_v:
        bmesh.ops.delete(bm, geom=loose_v, context='VERTS')

    bm.verts.index_update()
    bm.edges.index_update()
    bm.faces.index_update()
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    loops = _extract_boundary_loops(bm)
    loop_info = []
    for lp in loops:
        pts = np.array([list(bm.verts[vi].co) for vi in lp], dtype=np.float64)
        ctr = pts.mean(axis=0) * 1000.0
        loop_info.append({
            "verts": lp,
            "count": len(lp),
            "center_mm": [round(float(c), 1) for c in ctr],
        })

    _ev, lvls, tags_out, had_deltas = _commit_l0_bm(obj, data, bm, orig_tags, sync_fn, recalc_normals=False)
    bm.free()

    out = {
        "success": True,
        "object": obj.name,
        "deleted_faces_l0": len(to_del),
        "boundary_loops": loop_info,
        "levels": lvls,
        "status_focus": obj.name,
    }
    if had_deltas:
        out["warning"] = "L0 topology changed; finer-level deltas were reset."
    return out


def lod_bridge(params, resolve_obj, load_lod, sync_fn, parse_int_list):
    """Bridge two open boundary loops at L0 (optionally joining `other_target` into `target` first!).

    Makes attaching separately authored clean cages (Head -> Torso neck, Arm -> Shoulder socket,
    Leg -> Hip socket, Hand -> Forearm wrist) effortless and 100% manifold all-quads.
    """
    obj, err = resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    other_name = (params.get("other_target") or "").strip()
    other_obj = None
    other_data = None
    if other_name:
        other_obj, oerr = resolve_obj(other_name)
        if oerr:
            return {"error": oerr}
        other_data = load_lod(other_obj)
        if other_data is None:
            return {"error": f"Object '{other_obj.name}' has no LOD stack"}

    bm, orig_tags = _bm_from_l0(data)
    n_v_a = len(bm.verts)

    if other_obj is not None:
        # Transform other's L0 verts into target's object space
        mat_rel = obj.matrix_world.inverted() @ other_obj.matrix_world
        bverts_b = []
        for p in other_data["v0"]:
            co_a = mat_rel @ Vector((float(p[0]), float(p[1]), float(p[2])))
            bverts_b.append(bm.verts.new(co_a))
        faces_b = []
        for f in other_data["f0"]:
            bf = bm.faces.new([bverts_b[i] for i in f])
            faces_b.append(bf)
        tag_prefix = (params.get("other_prefix") or "").strip()
        for tname, flist in (other_data.get("tags", {}).get("0") or {}).items():
            full_t = f"{tag_prefix}{tname}" if tag_prefix else tname
            for fi in flist:
                if 0 <= fi < len(faces_b):
                    orig_tags.setdefault(faces_b[fi], set()).add(full_t)

    bm.verts.index_update()
    bm.edges.index_update()
    bm.faces.index_update()
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    loops = _extract_boundary_loops(bm)
    if len(loops) < 2:
        bm.free()
        return {"error": f"Need at least 2 open boundary loops to bridge (found {len(loops)})"}

    # Select which two loops to bridge (explicit vertex lists, or closest pair with matching/compatible counts)
    la_spec = parse_int_list(params.get("loop_a"))
    lb_spec = parse_int_list(params.get("loop_b"))

    def _find_loop_containing(vlist):
        vset = set(vlist)
        best = max(loops, key=lambda lp: len(set(lp) & vset))
        return best if (set(best) & vset) else None

    if la_spec and lb_spec:
        lp_a = _find_loop_containing(la_spec)
        lp_b = _find_loop_containing(lb_spec)
    else:
        # Auto-pick the closest pair of loops (preferring loops from A vs B when joining two objects, and equal vertex counts)
        centers = [np.mean([list(bm.verts[vi].co) for vi in lp], axis=0) for lp in loops]
        best_pair = None
        best_score = float("inf")
        for i in range(len(loops)):
            for j in range(i + 1, len(loops)):
                if other_obj is not None:
                    a_in_first = all(vi < n_v_a for vi in loops[i])
                    b_in_first = all(vi < n_v_a for vi in loops[j])
                    if a_in_first == b_in_first:
                        continue
                d = float(np.linalg.norm(centers[i] - centers[j]))
                count_pen = 0.0 if len(loops[i]) == len(loops[j]) else 0.5
                score = d + count_pen
                if score < best_score:
                    best_score = score
                    best_pair = (loops[i], loops[j])
        if best_pair is None:
            bm.free()
            return {"error": "Could not auto-match two boundary loops to bridge"}
        lp_a, lp_b = best_pair

    if not lp_a or not lp_b or lp_a == lp_b:
        bm.free()
        return {"error": "Could not resolve two distinct boundary loops to bridge"}

    segments = max(1, int(params.get("segments", 1)))
    tag_name = (params.get("tag") or "bridge").strip()
    created_faces = []

    if len(lp_a) == len(lp_b):
        # Exact minimum-twist, consistent-winding cyclic bridge (100% quad, zero bow-tie flips!)
        n = len(lp_a)
        pts_a = np.array([list(bm.verts[vi].co) for vi in lp_a], dtype=np.float64)
        pts_b = np.array([list(bm.verts[vi].co) for vi in lp_b], dtype=np.float64)
        ca, cb = pts_a.mean(axis=0), pts_b.mean(axis=0)
        axis_ab = cb - ca
        alen = float(np.linalg.norm(axis_ab))
        if alen < 1e-8:
            axis_ab = np.array([0.0, 0.0, 1.0])
        else:
            axis_ab = axis_ab / alen

        def _signed_area(pts, ctr, normal):
            acc = 0.0
            for k in range(len(pts)):
                p0 = pts[k] - ctr
                p1 = pts[(k + 1) % len(pts)] - ctr
                acc += float(np.dot(np.cross(p0, p1), normal))
            return acc

        if _signed_area(pts_a, ca, axis_ab) < 0.0:
            lp_a = list(reversed(lp_a))
            pts_a = pts_a[::-1]
        if _signed_area(pts_b, cb, axis_ab) < 0.0:
            lp_b = list(reversed(lp_b))
            pts_b = pts_b[::-1]

        # Global minimum-twist cyclic alignment
        best_s = 0
        best_cost = float("inf")
        for s in range(n):
            rolled = np.roll(pts_b, -s, axis=0)
            cost = float(np.sum((pts_a - rolled) ** 2))
            if cost < best_cost:
                best_cost = cost
                best_s = s
        lp_b = lp_b[best_s:] + lp_b[:best_s]
        pts_b = np.roll(pts_b, -best_s, axis=0)

        ring_a = [bm.verts[vi] for vi in lp_a]
        ring_b = [bm.verts[vi] for vi in lp_b]
        rings = [ring_a]
        for seg_i in range(1, segments):
            t = seg_i / float(segments)
            mid_ring = []
            for k in range(n):
                p = (1.0 - t) * pts_a[k] + t * pts_b[k]
                mid_ring.append(bm.verts.new((float(p[0]), float(p[1]), float(p[2]))))
            rings.append(mid_ring)
        rings.append(ring_b)

        for ri in range(len(rings) - 1):
            r0, r1 = rings[ri], rings[ri + 1]
            for k in range(n):
                kn = (k + 1) % n
                try:
                    cf = bm.faces.new((r0[k], r0[kn], r1[kn], r1[k]))
                    created_faces.append(cf)
                except ValueError:
                    pass
    else:
        sa, sb = set(lp_a), set(lp_b)
        bridge_edges = [
            e for e in bm.edges
            if len(e.link_faces) == 1 and (
                (e.verts[0].index in sa and e.verts[1].index in sa)
                or (e.verts[0].index in sb and e.verts[1].index in sb)
            )
        ]
        res = bmesh.ops.bridge_loops(
            bm,
            edges=bridge_edges,
            use_pairs=False,
            use_cyclic=True,
            use_merge=False,
            twist_offset=0,
        )
        created_faces = res.get("faces", [])

    if not created_faces:
        bm.free()
        return {"error": "bridge produced 0 faces (check loop vertex counts/alignment)"}

    for cf in created_faces:
        if cf.is_valid and tag_name:
            orig_tags.setdefault(cf, set()).add(tag_name)

    _ev, lvls, tags_out, had_deltas = _commit_l0_bm(obj, data, bm, orig_tags, sync_fn, recalc_normals=True)
    bm.free()

    delete_other = bool(params.get("delete_other", True))
    if other_obj is not None and delete_other:
        try:
            bpy.data.objects.remove(other_obj, do_unlink=True)
        except Exception:
            pass

    out = {
        "success": True,
        "object": obj.name,
        "bridged_loop_counts": [len(lp_a), len(lp_b)],
        "created_faces_l0": len(created_faces),
        "tag": tag_name,
        "levels": lvls,
        "tags": {k: len(v) for k, v in sorted(tags_out.items())},
        "status_focus": obj.name,
    }
    if had_deltas:
        out["warning"] = "L0 topology changed; finer-level deltas were reset."
    return out


# ── Geodesic Dijkstra Distance on Active LOD Mesh ────────────────────────────

def geodesic_distances_from(V, faces, win_verts, seed_vids, max_dist_m):
    """Exact edge-graph Dijkstra surface distance (meters) from `seed_vids` inside `win_verts`.

    Stops immediately once popped distance >= max_dist_m (visits only the local patch!).
    """
    win_vset = set(win_verts)
    adj = {}
    for f in faces:
        m = len(f)
        for c in range(m):
            a, b = int(f[c]), int(f[(c + 1) % m])
            if a in win_vset and b in win_vset:
                w = float(np.linalg.norm(V[a] - V[b]))
                adj.setdefault(a, []).append((b, w))
                adj.setdefault(b, []).append((a, w))

    dist = {}
    pq = []
    for sv in seed_vids:
        if sv in win_vset:
            dist[sv] = 0.0
            heapq.heappush(pq, (0.0, sv))

    while pq:
        d, u = heapq.heappop(pq)
        if d > dist.get(u, float("inf")) + 1e-12:
            continue
        if d >= max_dist_m:
            break
        for nb, w in adj.get(u, ()):
            nd = d + w
            if nd < max_dist_m and nd < dist.get(nb, float("inf")):
                dist[nb] = nd
                heapq.heappush(pq, (nd, nb))
    return dist


# ── Multi-Station Anatomical Cross-Section / Silhouette Scanner ──────────────

def lod_profile(params, resolve_obj, load_lod, eval_fn):
    """Scan cross-sections along an axis (default Z) to read proportions, silhouette, S-curve, and squareness."""
    obj, err = resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    eval_res = eval_fn(data)
    lvl = params.get("level")
    lvl = int(data.get("display_level", data["max_level"])) if lvl is None else max(0, min(int(data["max_level"]), int(lvl)))
    V = eval_res["V"][lvl]
    faces = eval_res["topo"][lvl]["faces"]

    axis_str = str(params.get("axis", "Z")).upper().strip()
    ax_idx = {"X": 0, "Y": 1, "Z": 2}.get(axis_str, 2)
    other_axes = [i for i in (0, 1, 2) if i != ax_idx]

    V_mm = V * 1000.0
    lo = V_mm.min(axis=0)
    hi = V_mm.max(axis=0)
    span = hi - lo

    heights_mm = params.get("heights_mm")
    if heights_mm:
        stations = [float(h) for h in heights_mm]
    else:
        steps = max(3, min(60, int(params.get("steps", 16))))
        margin = span[ax_idx] * 0.02
        stations = np.linspace(lo[ax_idx] + margin, hi[ax_idx] - margin, steps).tolist()

    head_h_mm = float(params.get("head_h_mm", 240.0))

    # Build exact plane-edge intersections for clean sub-millimeter cross-sections!
    # Precompute unique edges
    edge_set = set()
    for f in faces:
        m = len(f)
        for c in range(m):
            a, b = int(f[c]), int(f[(c + 1) % m])
            edge_set.add((a, b) if a < b else (b, a))
    edges = np.array(sorted(edge_set), dtype=np.int32)
    p0 = V_mm[edges[:, 0]]
    p1 = V_mm[edges[:, 1]]
    c0 = p0[:, ax_idx]
    c1 = p1[:, ax_idx]

    slices = []
    for h in stations:
        # Edges crossing plane coord == h
        mask = ((c0 <= h) & (c1 >= h)) | ((c1 <= h) & (c0 >= h))
        idxs = np.nonzero(mask)[0]
        if len(idxs) == 0:
            slices.append({"pos_mm": round(float(h), 1), "empty": True})
            continue
        dc = c1[idxs] - c0[idxs]
        safe = np.abs(dc) > 1e-8
        t = np.where(safe, (h - c0[idxs]) / np.where(safe, dc, 1.0), 0.5)
        t = np.clip(t, 0.0, 1.0)
        pts = p0[idxs] + t[:, None] * (p1[idxs] - p0[idxs])

        u_vals = pts[:, other_axes[0]]  # X when axis=Z
        v_vals = pts[:, other_axes[1]]  # Y when axis=Z
        u_min, u_max = float(u_vals.min()), float(u_vals.max())
        v_min, v_max = float(v_vals.min()), float(v_vals.max())
        w_u = u_max - u_min
        w_v = v_max - v_min

        # Detect separate left/right shells (e.g. legs or arms!) by checking gap near X=0
        shells_info = None
        if ax_idx == 2 and u_min < -15.0 and u_max > 15.0:
            mid_pts = pts[(u_vals > -10.0) & (u_vals < 10.0)]
            if len(mid_pts) == 0:
                left_pts = pts[u_vals > 0.0]
                right_pts = pts[u_vals < 0.0]
                if len(left_pts) >= 4 and len(right_pts) >= 4:
                    shells_info = {
                        "count": 2,
                        "left_x_mm": [round(float(left_pts[:, 0].min()), 1), round(float(left_pts[:, 0].max()), 1)],
                        "left_w_mm": round(float(left_pts[:, 0].max() - left_pts[:, 0].min()), 1),
                        "left_d_mm": round(float(left_pts[:, 1].max() - left_pts[:, 1].min()), 1),
                        "right_w_mm": round(float(right_pts[:, 0].max() - right_pts[:, 0].min()), 1),
                    }

        # Estimate cross-section ovalness/squareness on single shell
        sq = None
        if shells_info is None and w_u > 1.0 and w_v > 1.0:
            cu, cv = 0.5 * (u_min + u_max), 0.5 * (v_min + v_max)
            ru, rv = 0.5 * w_u, 0.5 * w_v
            norm_r = np.sqrt(((u_vals - cu) / ru) ** 2 + ((v_vals - cv) / rv) ** 2)
            # Perfect ellipse has norm_r == 1.0 everywhere; square has corners at sqrt(2)=1.414!
            sq = round(float(np.percentile(norm_r, 95)), 2)

        entry = {
            "pos_mm": round(float(h), 1),
            "heads": round(float(h - lo[ax_idx]) / max(head_h_mm, 1.0), 2) if ax_idx == 2 else None,
            "width_mm": round(w_u, 1),
            "depth_mm": round(w_v, 1),
            "x_range_mm": [round(u_min, 1), round(u_max, 1)],
            "y_front_mm": round(v_min, 1),
            "y_back_mm": round(v_max, 1),
            "y_center_mm": round(0.5 * (v_min + v_max), 1),
        }
        if sq is not None:
            entry["corner_ratio"] = sq  # ~1.00 = smooth oval, ~1.41 = sharp box
        if shells_info is not None:
            entry["shells"] = shells_info
        slices.append(entry)

    return {
        "success": True,
        "object": obj.name,
        "level": lvl,
        "axis": axis_str,
        "bounds_mm": {
            "X": [round(float(lo[0]), 1), round(float(hi[0]), 1)],
            "Y": [round(float(lo[1]), 1), round(float(hi[1]), 1)],
            "Z": [round(float(lo[2]), 1), round(float(hi[2]), 1)],
            "span": [round(float(s), 1) for s in span],
        },
        "total_heads": round(float(span[2]) / max(head_h_mm, 1.0), 2) if ax_idx == 2 else None,
        "slices": slices,
    }
