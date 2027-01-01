"""Multiresolution LOD + Local-Frame Authoring Engine for Blender Buttons.

Core representation:
- A clean Level-0 base cage (all-quads preferred; arbitrary polygons become all-quads
  at Level >= 1) stored persistently on the mesh datablock (`bb_lod_v1`).
- Exact Catmull-Clark subdivision hierarchy (L0 -> L1 -> ... -> Lmax) where every
  finer level stores sparse vertex offsets in the **local tangent frame**
  (t1, t2, normal, scaled by local mean edge length) of its smooth subdivided parent.
- Editing at ANY LOD level updates that level and propagates ("follows along")
  cleanly through all finer levels with zero T-junctions and zero discarded detail.
- Windowed local-frame reading and editing: zoom into any semantic region, seam
  between regions, or explicit face patch (targeting ~15-60 verts per window) in a
  deterministic, metric-unit (mm) local coordinate frame (origin, +X, +Y, +Z).
"""

import json
import math

import bmesh
import bpy
import mathutils
import numpy as np
from mathutils import Vector
from mathutils.kdtree import KDTree

from . import lod_multi, lod_pins, lod_topo

_LOD_PROP_KEY = "bb_lod_v1"

# Active window stack (server-side attention per session)
_WINDOWS = {}       # wid -> window dict
_STACK = []         # [wid, ...]
_WIN_COUNTER = [0]

# Compiled topology cache: key -> list of level topology dicts
_TOPO_CACHE = {}

_SOFT_VERT_WARN = 90


def reset():
    """Clear open LOD windows and topology cache (called on new_scene / load)."""
    _WINDOWS.clear()
    _STACK.clear()
    _TOPO_CACHE.clear()


# ── Exact Catmull-Clark Multiresolution Math (pure numpy) ────────────────────

def _topo_key(f0, max_level):
    return (tuple(tuple(f) for f in f0), int(max_level))


def _compile_level_topo(n_v, faces, prev_root_faces):
    """Compile one exact Catmull-Clark subdivision step from (n_v, faces).

    Returns a dict containing precomputed numpy index arrays for fast evaluation
    of smooth subdivided vertices, child quad faces, parent/root ancestry, and
    deterministic tangent-frame reference neighbors.
    """
    n_f = len(faces)
    edge_to_idx = {}
    edge_verts = []     # [(a, b), ...] with a < b
    edge_faces = []     # [[fi, ...], ...]

    for fi, f in enumerate(faces):
        m = len(f)
        for c in range(m):
            a = int(f[c])
            b = int(f[(c + 1) % m])
            ek = (a, b) if a < b else (b, a)
            ei = edge_to_idx.get(ek)
            if ei is None:
                ei = len(edge_verts)
                edge_to_idx[ek] = ei
                edge_verts.append(ek)
                edge_faces.append([fi])
            else:
                edge_faces[ei].append(fi)

    n_e = len(edge_verts)
    total_v = n_v + n_e + n_f

    # Build child quad faces + ancestry
    child_faces = []
    parent_faces = []
    root_faces = []
    for fi, f in enumerate(faces):
        m = len(f)
        fp_idx = n_v + n_e + fi
        rf = prev_root_faces[fi]
        for c in range(m):
            vc = int(f[c])
            vn = int(f[(c + 1) % m])
            vp = int(f[(c - 1) % m])
            ek_n = (vc, vn) if vc < vn else (vn, vc)
            ek_p = (vp, vc) if vp < vc else (vc, vp)
            en_idx = n_v + edge_to_idx[ek_n]
            ep_idx = n_v + edge_to_idx[ek_p]
            child_faces.append((vc, en_idx, fp_idx, ep_idx))
            parent_faces.append(fi)
            root_faces.append(rf)

    # Edge classification for vectorized EP computation
    ev_arr = np.array(edge_verts, dtype=np.int32) if n_e else np.zeros((0, 2), dtype=np.int32)
    int_e_idx = []
    int_e_f0 = []
    int_e_f1 = []
    bnd_e_idx = []
    for ei, flist in enumerate(edge_faces):
        if len(flist) == 2:
            int_e_idx.append(ei)
            int_e_f0.append(flist[0])
            int_e_f1.append(flist[1])
        else:
            bnd_e_idx.append(ei)

    # Vertex update rules (interior Catmull-Clark vs boundary 1/8-6/8-1/8 vs crease)
    v_inc_faces = [[] for _ in range(n_v)]
    for fi, f in enumerate(faces):
        for vi in f:
            v_inc_faces[int(vi)].append(fi)

    v_inc_edges = [[] for _ in range(n_v)]
    v_bnd_nbrs = [[] for _ in range(n_v)]
    for ei, (a, b) in enumerate(edge_verts):
        v_inc_edges[a].append(ei)
        v_inc_edges[b].append(ei)
        if len(edge_faces[ei]) == 1:
            v_bnd_nbrs[a].append(b)
            v_bnd_nbrs[b].append(a)

    # Precompute sparse linear weights for VP = sum(w_v * V) + sum(w_f * FP)
    vp_v_dst = []
    vp_v_src = []
    vp_v_w = []
    vp_f_dst = []
    vp_f_src = []
    vp_f_w = []

    for vi in range(n_v):
        bn = v_bnd_nbrs[vi]
        if bn:
            if len(bn) == 2:
                vp_v_dst.extend((vi, vi, vi))
                vp_v_src.extend((vi, bn[0], bn[1]))
                vp_v_w.extend((0.75, 0.125, 0.125))
            else:
                vp_v_dst.append(vi)
                vp_v_src.append(vi)
                vp_v_w.append(1.0)
        else:
            flist = v_inc_faces[vi]
            elist = v_inc_edges[vi]
            nf = len(flist)
            ne = len(elist)
            if nf >= 3 and ne == nf:
                n = float(nf)
                # VP = (Q + 2*R + (n-3)*V)/n
                # Q = (1/n) * sum(FP[f]) -> weight 1/n^2 on each FP[f]
                # 2*R = (2/n) * sum((V[i] + V[nb])/2) = (1/n)*(n*V[i] + sum(V[nb]))
                # Total weight on V[i] = ((n-3) + 1) / n = (n - 2) / n
                # Weight on each neighbor V[nb] = 1 / n^2
                inv_n2 = 1.0 / (n * n)
                vp_v_dst.append(vi)
                vp_v_src.append(vi)
                vp_v_w.append((n - 2.0) / n)
                for ei in elist:
                    a, b = edge_verts[ei]
                    nb = b if a == vi else a
                    vp_v_dst.append(vi)
                    vp_v_src.append(nb)
                    vp_v_w.append(inv_n2)
                for fi in flist:
                    vp_f_dst.append(vi)
                    vp_f_src.append(fi)
                    vp_f_w.append(inv_n2)
            else:
                # Non-manifold / valence < 3 fallback: stay anchored
                vp_v_dst.append(vi)
                vp_v_src.append(vi)
                vp_v_w.append(1.0)

    # All-quad check on input faces for fast FP evaluation
    all_quads_in = all(len(f) == 4 for f in faces)
    faces_in_arr = np.array(faces, dtype=np.int32) if (all_quads_in and n_f) else None
    child_faces_arr = np.array(child_faces, dtype=np.int32) if child_faces else np.zeros((0, 4), dtype=np.int32)

    # Child-level unique edges & deterministic tangent ref neighbor
    c_ref_nbr, c_edges_arr, c_edge_to_idx = _build_frame_topology(total_v, child_faces)

    return {
        "n_v_in": n_v,
        "n_f_in": n_f,
        "n_e_in": n_e,
        "n_v": total_v,
        "faces_in": faces,
        "faces_in_arr": faces_in_arr,
        "ev_arr": ev_arr,
        "edge_to_idx_in": edge_to_idx,
        "is_bnd_v_in": [bool(v_bnd_nbrs[vi]) for vi in range(n_v)],
        "int_e_set": set(int_e_idx),
        "int_e_idx": np.array(int_e_idx, dtype=np.int32),
        "int_e_f0": np.array(int_e_f0, dtype=np.int32),
        "int_e_f1": np.array(int_e_f1, dtype=np.int32),
        "bnd_e_idx": np.array(bnd_e_idx, dtype=np.int32),
        "vp_v_dst": np.array(vp_v_dst, dtype=np.int32),
        "vp_v_src": np.array(vp_v_src, dtype=np.int32),
        "vp_v_w": np.array(vp_v_w, dtype=np.float64),
        "vp_f_dst": np.array(vp_f_dst, dtype=np.int32),
        "vp_f_src": np.array(vp_f_src, dtype=np.int32),
        "vp_f_w": np.array(vp_f_w, dtype=np.float64),
        "faces": child_faces,
        "faces_arr": child_faces_arr,
        "parent_faces": parent_faces,
        "root_faces": root_faces,
        "ref_nbr": c_ref_nbr,
        "edges_arr": c_edges_arr,
        "edge_to_idx": c_edge_to_idx,
    }


def _build_frame_topology(n_v, faces):
    """Build deterministic first-neighbor index per vertex + unique undirected edge array."""
    ref_nbr = np.full(n_v, -1, dtype=np.int32)
    edge_set = {}
    edges = []
    for f in faces:
        m = len(f)
        for c in range(m):
            a = int(f[c])
            b = int(f[(c + 1) % m])
            if ref_nbr[a] == -1:
                ref_nbr[a] = b
            ek = (a, b) if a < b else (b, a)
            if ek not in edge_set:
                edge_set[ek] = len(edges)
                edges.append(ek)
    # Any isolated vertex points to itself safely
    for i in range(n_v):
        if ref_nbr[i] == -1:
            ref_nbr[i] = i
    edges_arr = np.array(edges, dtype=np.int32) if edges else np.zeros((0, 2), dtype=np.int32)
    return ref_nbr, edges_arr, edge_set


def _get_pyramid_topo(n_v0, f0, max_level):
    """Get or compile cached Catmull-Clark topology hierarchy [L0, L1, ..., Lmax]."""
    key = (int(n_v0), _topo_key(f0, max_level))
    cached = _TOPO_CACHE.get(key)
    if cached is not None:
        return cached

    l0_faces = [tuple(int(x) for x in f) for f in f0]
    ref0, edges0, edge_to_idx0 = _build_frame_topology(n_v0, l0_faces)
    all_q0 = all(len(f) == 4 for f in l0_faces)
    levels = [{
        "n_v": n_v0,
        "faces": l0_faces,
        "faces_arr": np.array(l0_faces, dtype=np.int32) if (all_q0 and l0_faces) else None,
        "parent_faces": list(range(len(l0_faces))),
        "root_faces": list(range(len(l0_faces))),
        "ref_nbr": ref0,
        "edges_arr": edges0,
        "edge_to_idx": edge_to_idx0,
    }]

    cur_nv = n_v0
    cur_faces = l0_faces
    cur_roots = list(range(len(l0_faces)))
    for _lvl in range(1, max_level + 1):
        step = _compile_level_topo(cur_nv, cur_faces, cur_roots)
        levels.append(step)
        cur_nv = step["n_v"]
        cur_faces = step["faces"]
        cur_roots = step["root_faces"]

    # Keep cache bounded
    if len(_TOPO_CACHE) > 24:
        _TOPO_CACHE.clear()
    _TOPO_CACHE[key] = levels
    return levels


def _parse_edge_key(k):
    """Normalize an edge key ('a,b' or (a,b)) into sorted (lo, hi) int tuple."""
    if isinstance(k, (tuple, list)):
        a, b = int(k[0]), int(k[1])
    else:
        parts = str(k).replace("-", ",").split(",")
        a, b = int(parts[0].strip()), int(parts[1].strip())
    return (a, b) if a < b else (b, a)


def _subdivide_positions(V_prev, step, active_creases=None):
    """Compute Catmull-Clark positions V_hat at level k from V_{k-1}, with
    DeRose-Kass-Truong (Pixar/OpenSubdiv) semi-sharp edge creasing."""
    n_v = step["n_v_in"]
    n_e = step["n_e_in"]
    n_f = step["n_f_in"]

    # Face points
    if step["faces_in_arr"] is not None:
        FP = V_prev[step["faces_in_arr"]].mean(axis=1)
    else:
        FP = np.empty((n_f, 3), dtype=np.float64)
        for fi, f in enumerate(step["faces_in"]):
            FP[fi] = V_prev[list(f)].mean(axis=0)

    # Edge points
    EP = np.empty((n_e, 3), dtype=np.float64)
    ev = step["ev_arr"]
    ie = step["int_e_idx"]
    if len(ie):
        EP[ie] = 0.25 * (
            V_prev[ev[ie, 0]] + V_prev[ev[ie, 1]]
            + FP[step["int_e_f0"]] + FP[step["int_e_f1"]]
        )
    be = step["bnd_e_idx"]
    if len(be):
        EP[be] = 0.5 * (V_prev[ev[be, 0]] + V_prev[ev[be, 1]])

    # Updated original vertices (smooth rule)
    VP = np.zeros((n_v, 3), dtype=np.float64)
    if len(step["vp_v_dst"]):
        np.add.at(VP, step["vp_v_dst"], step["vp_v_w"][:, None] * V_prev[step["vp_v_src"]])
    if len(step["vp_f_dst"]):
        np.add.at(VP, step["vp_f_dst"], step["vp_f_w"][:, None] * FP[step["vp_f_src"]])

    # Semi-sharp Catmull-Clark crease rules (sparse: zero cost when no creases)
    if active_creases:
        e2i = step["edge_to_idx_in"]
        int_e_set = step["int_e_set"]
        is_bnd_v = step["is_bnd_v_in"]
        v_creases = {}  # vi -> list of (neighbor_vi, sharpness)
        for (a, b), sharp in active_creases.items():
            s = float(sharp)
            if s <= 1e-6:
                continue
            ei = e2i.get((a, b))
            if ei is None:
                continue
            w = 1.0 if s >= 1.0 else s
            if ei in int_e_set:
                ep_sharp = 0.5 * (V_prev[a] + V_prev[b])
                EP[ei] = (1.0 - w) * EP[ei] + w * ep_sharp
            v_creases.setdefault(a, []).append((b, s))
            v_creases.setdefault(b, []).append((a, s))

        for vi, inc in v_creases.items():
            if is_bnd_v[vi]:
                continue
            k = len(inc)
            if k == 2:
                (u1, s1), (u2, s2) = inc
                w = min(1.0, 0.5 * (s1 + s2))
                vp_crease = 0.75 * V_prev[vi] + 0.125 * V_prev[u1] + 0.125 * V_prev[u2]
                VP[vi] = (1.0 - w) * VP[vi] + w * vp_crease
            elif k >= 3:
                w = min(1.0, sum(sj for _, sj in inc) / k)
                VP[vi] = (1.0 - w) * VP[vi] + w * V_prev[vi]

    return np.vstack((VP, EP, FP))


def _compute_vertex_normals(V, faces, faces_arr=None):
    """Area-weighted unit outward vertex normals."""
    n_v = len(V)
    acc = np.zeros((n_v, 3), dtype=np.float64)
    if faces_arr is not None and len(faces_arr):
        # Diagonal cross product of quad (v0,v1,v2,v3): (v2-v0) x (v3-v1) = 2*area*normal
        fn = np.cross(V[faces_arr[:, 2]] - V[faces_arr[:, 0]], V[faces_arr[:, 3]] - V[faces_arr[:, 1]])
        for c in range(4):
            np.add.at(acc, faces_arr[:, c], fn)
    else:
        for f in faces:
            m = len(f)
            if m < 3:
                continue
            v0 = V[f[0]]
            fn = np.zeros(3, dtype=np.float64)
            for c in range(1, m - 1):
                fn += np.cross(V[f[c]] - v0, V[f[c + 1]] - v0)
            for vi in f:
                acc[vi] += fn

    norms = np.linalg.norm(acc, axis=1, keepdims=True)
    bad = norms[:, 0] < 1e-12
    norms = np.where(norms < 1e-12, 1.0, norms)
    N = acc / norms
    if np.any(bad):
        N[bad] = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    return N


def _compute_tangent_frames(V, topo):
    """Compute per-vertex orthonormal tangent frames (T1, T2, N, scale) on V.

    Right-handed: cross(T1, T2) == N.
    scale[i] = mean incident edge length at vertex i (clamped >= 1e-5 m).
    """
    n_v = len(V)
    N = _compute_vertex_normals(V, topo["faces"], topo.get("faces_arr"))
    ref_nbr = topo["ref_nbr"]
    e_ref = V[ref_nbr] - V
    proj = np.sum(e_ref * N, axis=1, keepdims=True)
    T1 = e_ref - proj * N
    t1_len = np.linalg.norm(T1, axis=1, keepdims=True)

    # Deterministic orthogonal fallback for degenerate tangents
    bad = t1_len[:, 0] < 1e-9
    if np.any(bad):
        nb = N[bad]
        alt = np.where(np.abs(nb[:, 0:1]) < 0.9, np.array([[1.0, 0.0, 0.0]]), np.array([[0.0, 1.0, 0.0]]))
        fb = np.cross(nb, alt)
        fb_len = np.linalg.norm(fb, axis=1, keepdims=True)
        fb = fb / np.where(fb_len < 1e-12, 1.0, fb_len)
        T1[bad] = fb
        t1_len[bad] = 1.0
    T1 = T1 / np.where(t1_len < 1e-12, 1.0, t1_len)
    T2 = np.cross(N, T1)

    # Mean incident edge length per vertex
    edges = topo["edges_arr"]
    sum_l = np.zeros(n_v, dtype=np.float64)
    deg = np.zeros(n_v, dtype=np.float64)
    if len(edges):
        el = np.linalg.norm(V[edges[:, 1]] - V[edges[:, 0]], axis=1)
        np.add.at(sum_l, edges[:, 0], el)
        np.add.at(sum_l, edges[:, 1], el)
        np.add.at(deg, edges[:, 0], 1.0)
        np.add.at(deg, edges[:, 1], 1.0)
    scale = np.where(deg > 0.0, sum_l / np.maximum(deg, 1.0), 0.01)
    scale = np.maximum(scale, 1e-5)
    return T1, T2, N, scale


def _load_level_creases(data, lvl):
    """Return dict {(lo, hi): sharpness} of explicitly authored creases at `lvl`."""
    raw = (data.get("creases") or {}).get(str(lvl)) or {}
    out = {}
    for k_str, val in raw.items():
        s = float(val)
        if s > 1e-6:
            out[_parse_edge_key(k_str)] = s
    return out


def _evaluate_pyramid(data):
    """Evaluate all LOD levels [0..max_level] with semi-sharp creases & tangent-space deltas.

    Returns dict:
      topo: list of topology dicts per level
      V_base: list of parent-subdivided positions (None at L0)
      V: list of final positions (with tangent-space deltas applied) per level
      frames: list of (T1, T2, N, scale) on V_base (None at L0)
      effective_creases: list of {(a,b): sharpness} active at each level
    """
    v0 = np.array(data["v0"], dtype=np.float64)
    f0 = data["f0"]
    max_level = int(data["max_level"])
    deltas = data.get("deltas") or {}

    topos = _get_pyramid_topo(len(v0), f0, max_level)
    V_base = [None]
    V_list = [v0]
    frames = [None]

    cur_creases = _load_level_creases(data, 0)
    effective_creases = [cur_creases]

    for lvl in range(1, max_level + 1):
        step = topos[lvl]
        v_hat = _subdivide_positions(V_list[lvl - 1], step, active_creases=cur_creases)
        T1, T2, N, scale = _compute_tangent_frames(v_hat, step)
        v_cur = v_hat.copy()

        lvl_deltas = deltas.get(str(lvl))
        if lvl_deltas:
            n_cur = len(v_cur)
            idxs = []
            dvals = []
            for k_str, d_vec in lvl_deltas.items():
                vi = int(k_str)
                if 0 <= vi < n_cur:
                    idxs.append(vi)
                    dvals.append(d_vec)
            if idxs:
                idx_arr = np.asarray(idxs, dtype=np.int32)
                dv_arr = np.asarray(dvals, dtype=np.float64)
                s_arr = scale[idx_arr, None]
                v_cur[idx_arr] = (
                    v_hat[idx_arr]
                    + s_arr * (
                        dv_arr[:, 0:1] * T1[idx_arr]
                        + dv_arr[:, 1:2] * T2[idx_arr]
                        + dv_arr[:, 2:3] * N[idx_arr]
                    )
                )

        # Propagate remaining crease sharpness (s - 1.0) to child sub-edges, merged with authored creases at `lvl`
        nxt_creases = {}
        if cur_creases:
            e2i = step["edge_to_idx_in"]
            n_v_in = step["n_v_in"]
            for (a, b), s in cur_creases.items():
                if s > 1.0 + 1e-6:
                    ei = e2i.get((a, b))
                    if ei is not None:
                        ep = n_v_in + ei
                        rem = s - 1.0
                        nxt_creases[(a, ep)] = max(nxt_creases.get((a, ep), 0.0), rem)
                        nxt_creases[(b, ep)] = max(nxt_creases.get((b, ep), 0.0), rem)
        for ek, sval in _load_level_creases(data, lvl).items():
            nxt_creases[ek] = max(nxt_creases.get(ek, 0.0), sval)
        cur_creases = nxt_creases
        effective_creases.append(cur_creases)

        V_base.append(v_hat)
        V_list.append(v_cur)
        frames.append((T1, T2, N, scale))

    return {
        "topo": topos,
        "V_base": V_base,
        "V": V_list,
        "frames": frames,
        "effective_creases": effective_creases,
    }


# ── Persistence & Blender Mesh Sync ──────────────────────────────────────────

def _load_lod(obj):
    if obj is None or obj.type != 'MESH' or obj.data is None:
        return None
    raw = obj.data.get(_LOD_PROP_KEY)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def _save_lod(obj, data):
    obj.data[_LOD_PROP_KEY] = json.dumps(data, separators=(",", ":"))


def _sync_blender_mesh(obj, data, eval_res=None, force_rebuild=False):
    """Write the active display_level geometry directly onto obj.data (all smooth quads).

    Uses C-level `foreach_set` fast-path (~1ms for 92k verts!) whenever vertex/face topology
    matches the existing mesh, and fast `foreach_set` quad rebuild when topology/level changes.
    """
    if eval_res is None:
        eval_res = _evaluate_pyramid(data)
    lvl = max(0, min(int(data.get("display_level", data["max_level"])), int(data["max_level"])))
    V = eval_res["V"][lvl]
    topo_lvl = eval_res["topo"][lvl]
    faces = topo_lvl["faces"]
    faces_arr = topo_lvl.get("faces_arr")
    n_v = len(V)
    n_f = len(faces)

    me = obj.data
    saved_prop = json.dumps(data, separators=(",", ":"))
    topo_sig = f"{lvl}:{n_v}:{n_f}:{_topo_key(data['f0'], lvl)}"
    same_topo = (
        not force_rebuild
        and len(me.vertices) == n_v
        and len(me.polygons) == n_f
        and me.get("_bb_lod_topo_sig") == topo_sig
    )

    if same_topo:
        # Ultra-fast C-level in-place vertex position update (~1ms even at L3 = 92k verts!)
        me.vertices.foreach_set("co", np.ascontiguousarray(V, dtype=np.float32).ravel())
        me[_LOD_PROP_KEY] = saved_prop
        me.update()
    else:
        mats = list(me.materials)
        if faces_arr is not None and len(faces_arr) == n_f and n_f > 0:
            # Fast C-level all-quad geometry rebuild (~15ms at L3 vs ~700ms BMesh loop)
            me.clear_geometry()
            me.vertices.add(n_v)
            me.vertices.foreach_set("co", np.ascontiguousarray(V, dtype=np.float32).ravel())
            me.loops.add(n_f * 4)
            me.loops.foreach_set("vertex_index", np.ascontiguousarray(faces_arr, dtype=np.int32).ravel())
            me.polygons.add(n_f)
            me.polygons.foreach_set("loop_start", np.arange(0, n_f * 4, 4, dtype=np.int32))
            me.polygons.foreach_set("loop_total", np.full(n_f, 4, dtype=np.int32))
            me.polygons.foreach_set("use_smooth", np.ones(n_f, dtype=bool))
            me.update(calc_edges=True)
        else:
            bm = bmesh.new()
            bverts = [bm.verts.new((float(p[0]), float(p[1]), float(p[2]))) for p in V]
            for f in faces:
                try:
                    bm.faces.new([bverts[i] for i in f])
                except ValueError:
                    pass
            bm.normal_update()
            bm.to_mesh(me)
            bm.free()
            if len(me.polygons):
                me.polygons.foreach_set("use_smooth", np.ones(len(me.polygons), dtype=bool))

        me.materials.clear()
        for m in mats:
            me.materials.append(m)
        # Reapply persisted per-region materials across LOD re-evaluations / topology rebuilds
        rmats = data.get("region_materials") or {}
        if rmats and len(me.polygons):
            slot_by_name = {m.name: idx for idx, m in enumerate(me.materials) if m is not None}
            mat_indices = np.zeros(len(me.polygons), dtype=np.int32)
            me.polygons.foreach_get("material_index", mat_indices)
            for reg_str, mname in rmats.items():
                sidx = slot_by_name.get(mname)
                if sidx is None:
                    mat_db = bpy.data.materials.get(mname)
                    if mat_db is not None:
                        me.materials.append(mat_db)
                        sidx = len(me.materials) - 1
                        slot_by_name[mname] = sidx
                if sidx is not None:
                    for rn in [r.strip() for r in reg_str.split(",") if r.strip()]:
                        rf = _faces_for_tag(data, eval_res["topo"], lvl, rn)
                        if rf:
                            rf_arr = np.asarray([fi for fi in rf if 0 <= fi < len(me.polygons)], dtype=np.int32)
                            if len(rf_arr):
                                mat_indices[rf_arr] = sidx
            me.polygons.foreach_set("material_index", mat_indices)
        me[_LOD_PROP_KEY] = saved_prop
        me["_bb_lod_topo_sig"] = topo_sig
        me.update()

    try:
        bpy.context.view_layer.update()
    except Exception:
        pass
    return eval_res


def _resolve_obj(target):
    if target:
        obj = bpy.data.objects.get(target)
        if obj is None:
            return None, f"Object '{target}' not found"
        if obj.type != 'MESH':
            return None, f"Object '{target}' is {obj.type}, expected MESH"
        return obj, None
    obj = getattr(bpy.context, "active_object", None)
    if obj is None or obj.type != 'MESH':
        meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH']
        if len(meshes) == 1:
            return meshes[0], None
        return None, "Specify `target` mesh object"
    return obj, None


# ── Region Tags & Face Selection Helpers ─────────────────────────────────────

def _faces_for_tag(data, topos, level, region_name):
    """Resolve a semantic region tag at `level` (inherits from coarser levels)."""
    name = region_name.strip()
    tags_by_lvl = data.get("tags") or {}

    # Exact level tag first
    lvl_map = tags_by_lvl.get(str(level)) or {}
    if name in lvl_map:
        n_f = len(topos[level]["faces"])
        return sorted({int(fi) for fi in lvl_map[name] if 0 <= int(fi) < n_f})

    # Inherit from coarser level (start from closest coarser level down to 0)
    for src_lvl in range(level - 1, -1, -1):
        smap = tags_by_lvl.get(str(src_lvl)) or {}
        if name not in smap:
            continue
        cur_set = {int(fi) for fi in smap[name]}
        for step_lvl in range(src_lvl + 1, level + 1):
            pf = topos[step_lvl]["parent_faces"]
            cur_set = {cfi for cfi, pfi in enumerate(pf) if pfi in cur_set}
        return sorted(cur_set)
    return None


def _all_tag_names(data):
    out = {}
    for lvl_s, mp in (data.get("tags") or {}).items():
        for name, fs in mp.items():
            out.setdefault(name, []).append((int(lvl_s), len(fs)))
    return out


def _face_adjacency(faces):
    """Return face_neighbors[fi] = set of faces sharing at least one edge (and vert-adjacent)."""
    edge_to_f = {}
    vert_to_f = {}
    for fi, f in enumerate(faces):
        m = len(f)
        for c in range(m):
            a, b = int(f[c]), int(f[(c + 1) % m])
            vert_to_f.setdefault(a, set()).add(fi)
            ek = (a, b) if a < b else (b, a)
            edge_to_f.setdefault(ek, []).append(fi)
    f_edge_adj = [set() for _ in range(len(faces))]
    for flist in edge_to_f.values():
        if len(flist) >= 2:
            for i in range(len(flist)):
                for j in range(i + 1, len(flist)):
                    f_edge_adj[flist[i]].add(flist[j])
                    f_edge_adj[flist[j]].add(flist[i])
    return f_edge_adj, vert_to_f


def _expand_faces(faces, seed_set, rings=1):
    if rings <= 0 or not seed_set:
        return set(seed_set)
    f_adj, vert_to_f = _face_adjacency(faces)
    cur = set(seed_set)
    for _ in range(int(rings)):
        nxt = set(cur)
        for fi in cur:
            for vi in faces[fi]:
                nxt |= vert_to_f.get(int(vi), set())
        cur = nxt
    return cur


def _seam_faces(data, topos, level, reg_a, reg_b, expand=1):
    """Find faces straddling the boundary between two semantic regions (+ expand rings)."""
    fa = _faces_for_tag(data, topos, level, reg_a)
    fb = _faces_for_tag(data, topos, level, reg_b)
    if fa is None:
        return None, f"Unknown region tag '{reg_a}'"
    if fb is None:
        return None, f"Unknown region tag '{reg_b}'"
    set_a, set_b = set(fa), set(fb)
    faces = topos[level]["faces"]
    verts_a = {int(v) for fi in set_a for v in faces[fi]}
    verts_b = {int(v) for fi in set_b for v in faces[fi]}
    shared_verts = verts_a & verts_b
    if not shared_verts:
        return None, f"Regions '{reg_a}' and '{reg_b}' do not share a boundary at L{level}"

    seed = set()
    for fi in (set_a | set_b):
        if any(int(v) in shared_verts for v in faces[fi]):
            seed.add(fi)
    if expand > 0:
        # Grow within union of both regions + 1 ring if needed
        grown = _expand_faces(faces, seed, rings=int(expand))
        # Prefer faces within the two regions if enough exist
        in_pair = grown & (set_a | set_b)
        seed = in_pair if len(in_pair) >= 4 else grown
    return sorted(seed), None


def _parse_int_list(val):
    if val is None or val == "":
        return []
    if isinstance(val, (list, tuple)):
        return [int(x) for x in val]
    out = []
    for tok in str(val).replace(";", ",").split(","):
        tok = tok.strip()
        if not tok:
            continue
        if "-" in tok and not tok.startswith("-"):
            a, b = tok.split("-", 1)
            out.extend(range(int(a.strip()), int(b.strip()) + 1))
        else:
            out.append(int(tok))
    return out


# ── Local Coordinate Frame Derivation (Deterministic, Metric mm) ─────────────

def _axis_word(vec):
    """Human/LLM-readable description of a unit vector in object space."""
    axes = ("X", "Y", "Z")
    order = sorted(range(3), key=lambda i: -abs(float(vec[i])))
    a = order[0]
    va = float(vec[a])
    s = f"{'+' if va >= 0 else '-'}{axes[a]}"
    if abs(va) >= 0.94:
        return s
    b = order[1]
    vb = float(vec[b])
    if abs(vb) >= 0.18:
        s += f"({'+' if vb >= 0 else '-'}{abs(vb):.2f}{axes[b]})"
    return s


def _compute_window_frame(V, faces, win_faces, border_verts, win_verts, frame_mode="auto"):
    """Compute a deterministic right-handed orthonormal local frame (O, X, Y, Z).

    All positions stay in object-space meters; caller converts to mm (*1000).
    """
    n_total = len(faces)
    if frame_mode == "object" or len(win_faces) >= n_total:
        return {
            "kind": "object",
            "origin": np.array([0.0, 0.0, 0.0], dtype=np.float64),
            "X": np.array([1.0, 0.0, 0.0], dtype=np.float64),
            "Y": np.array([0.0, 1.0, 0.0], dtype=np.float64),
            "Z": np.array([0.0, 0.0, 1.0], dtype=np.float64),
        }

    # Area-weighted centroid and average normal of the patch
    avg_n = np.zeros(3, dtype=np.float64)
    cent_acc = np.zeros(3, dtype=np.float64)
    total_area = 0.0
    for fi in win_faces:
        f = faces[fi]
        pts = V[list(f)]
        fc = pts.mean(axis=0)
        fn = np.zeros(3, dtype=np.float64)
        for c in range(1, len(f) - 1):
            fn += np.cross(pts[c] - pts[0], pts[c + 1] - pts[0])
        area = 0.5 * float(np.linalg.norm(fn))
        avg_n += 0.5 * fn
        cent_acc += fc * max(area, 1e-12)
        total_area += max(area, 1e-12)

    patch_center = cent_acc / max(total_area, 1e-12)
    n_len = float(np.linalg.norm(avg_n))
    coherence = n_len / max(total_area, 1e-12)

    # Check if this patch is an elongated protrusion (e.g. a finger/thumb/limb)
    is_protrusion = False
    border_center = None
    tip_vec = None
    if len(border_verts) >= 3:
        bpts = V[sorted(border_verts)]
        border_center = bpts.mean(axis=0)
        b_rad = float(np.mean(np.linalg.norm(bpts - border_center, axis=1)))
        tip_vec = patch_center - border_center
        tip_len = float(np.linalg.norm(tip_vec))
        if tip_len > max(1e-5, 0.45 * b_rad) and (coherence < 0.55 or tip_len > 0.9 * b_rad):
            is_protrusion = True

    if is_protrusion:
        origin = border_center
        Y = tip_vec / float(np.linalg.norm(tip_vec))
        # Dorsal / outward Z reference: prefer coherent normal perpendicular to Y, else object +Z
        if coherence > 0.25:
            z_cand = avg_n / n_len
            z_cand = z_cand - float(np.dot(z_cand, Y)) * Y
            if float(np.linalg.norm(z_cand)) < 0.2:
                z_cand = None
        else:
            z_cand = None

        if z_cand is None:
            ref = np.array([0.0, 0.0, 1.0], dtype=np.float64)
            if abs(float(np.dot(ref, Y))) > 0.92:
                ref = np.array([1.0, 0.0, 0.0], dtype=np.float64)
            z_cand = ref - float(np.dot(ref, Y)) * Y
        Z = z_cand / max(float(np.linalg.norm(z_cand)), 1e-12)
        X = np.cross(Y, Z)
        X = X / max(float(np.linalg.norm(X)), 1e-12)
        Z = np.cross(X, Y)
        Z = Z / max(float(np.linalg.norm(Z)), 1e-12)
        return {"kind": "auto-protrusion", "origin": origin, "X": X, "Y": Y, "Z": Z}

    # Surface-patch frame: +Z = outward surface normal, +Y = principal tangent axis
    origin = patch_center
    if n_len > 1e-12:
        Z = avg_n / n_len
    else:
        Z = np.array([0.0, 0.0, 1.0], dtype=np.float64)

    pts = V[win_verts] - origin
    pts_t = pts - np.outer(pts @ Z, Z)
    cov = pts_t.T @ pts_t
    eigvals, eigvecs = np.linalg.eigh(cov)
    y_cand = eigvecs[:, -1]
    y_cand = y_cand - float(np.dot(y_cand, Z)) * Z
    if float(np.linalg.norm(y_cand)) < 1e-9:
        ref = np.array([0.0, 1.0, 0.0], dtype=np.float64)
        if abs(float(np.dot(ref, Z))) > 0.92:
            ref = np.array([1.0, 0.0, 0.0], dtype=np.float64)
        y_cand = ref - float(np.dot(ref, Z)) * Z
    Y = y_cand / max(float(np.linalg.norm(y_cand)), 1e-12)

    # Deterministic sign stabilization for Y (prefer +Z world-up first so vertical
    # character/face/body patches always view right-side up, then +Y, then +X!)
    for ref in (
        np.array([0.0, 0.0, 1.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([1.0, 0.0, 0.0]),
    ):
        d = float(np.dot(Y, ref))
        if abs(d) > 0.25:
            if d < 0:
                Y = -Y
            break

    X = np.cross(Y, Z)
    X = X / max(float(np.linalg.norm(X)), 1e-12)
    Y = np.cross(Z, X)
    Y = Y / max(float(np.linalg.norm(Y)), 1e-12)
    return {"kind": "auto-patch", "origin": origin, "X": X, "Y": Y, "Z": Z}


def _to_local_mm(pts_obj, frame):
    rel = pts_obj - frame["origin"]
    basis = np.vstack((frame["X"], frame["Y"], frame["Z"]))  # (3, 3) rows = X, Y, Z
    return (rel @ basis.T) * 1000.0


def _vec_to_local(vecs_obj, frame):
    basis = np.vstack((frame["X"], frame["Y"], frame["Z"]))
    return vecs_obj @ basis.T


def _from_local_mm(pts_mm, frame):
    basis = np.vstack((frame["X"], frame["Y"], frame["Z"]))
    return frame["origin"] + (pts_mm / 1000.0) @ basis


def _bfs_ring_depths(faces, win_faces, win_verts, border_verts):
    """Compute BFS ring depth from border_verts (0 = border, 1 = next ring, ...)."""
    adj = {vi: set() for vi in win_verts}
    for fi in win_faces:
        f = faces[fi]
        m = len(f)
        for c in range(m):
            a, b = int(f[c]), int(f[(c + 1) % m])
            if a in adj and b in adj:
                adj[a].add(b)
                adj[b].add(a)

    if not border_verts:
        return {vi: 0 for vi in win_verts}

    depths = {}
    frontier = set(border_verts)
    d = 0
    while frontier:
        for vi in frontier:
            depths[vi] = d
        nxt = set()
        for vi in frontier:
            for nb in adj.get(vi, ()):
                if nb not in depths:
                    nxt.add(nb)
        frontier = nxt
        d += 1
    for vi in win_verts:
        depths.setdefault(vi, d)
    return depths


# ── Public Tool Operations ───────────────────────────────────────────────────

def lod_init(params):
    """Promote an existing mesh object into a persistent Catmull-Clark Multires LOD stack."""
    obj, err = _resolve_obj(params.get("target"))
    if err:
        return {"error": err}

    levels = max(0, min(5, int(params.get("levels", 2))))
    display_level = params.get("display_level")
    display_level = levels if display_level is None else max(0, min(levels, int(display_level)))

    me = obj.data
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    if len(bm.verts) == 0 or len(bm.faces) == 0:
        bm.free()
        return {"error": f"Object '{obj.name}' has no geometry"}

    v0 = [[round(float(v.co.x), 6), round(float(v.co.y), 6), round(float(v.co.z), 6)] for v in bm.verts]
    f0 = [[int(v.index) for v in f.verts] for f in bm.faces]

    # Optionally import existing vertex groups as L0 face tags (faces where all verts belong to group)
    tags_l0 = {}
    try:
        deform = bm.verts.layers.deform.active
    except Exception:
        deform = None
    if deform is not None and obj.vertex_groups:
        vgroups = {vg.index: vg.name for vg in obj.vertex_groups}
        for gi, gname in vgroups.items():
            fids = [
                f.index for f in bm.faces
                if all(gi in v[deform] and v[deform][gi] > 0.5 for v in f.verts)
            ]
            if fids:
                tags_l0[gname] = fids
    bm.free()

    # Optional explicit tags passed in params
    if isinstance(params.get("tags"), dict):
        for k, v in params["tags"].items():
            tags_l0[str(k)] = _parse_int_list(v)

    data = {
        "v0": v0,
        "f0": f0,
        "max_level": levels,
        "display_level": display_level,
        "deltas": {},
        "tags": {"0": tags_l0} if tags_l0 else {},
    }
    eval_res = _sync_blender_mesh(obj, data)
    level_stats = [
        {"level": i, "verts": len(eval_res["V"][i]), "faces": len(eval_res["topo"][i]["faces"])}
        for i in range(levels + 1)
    ]
    return {
        "success": True,
        "object": obj.name,
        "max_level": levels,
        "display_level": display_level,
        "levels": level_stats,
        "tags": sorted(tags_l0.keys()),
        "status_focus": obj.name,
    }


def lod_create_box(params):
    """Create a clean subdivided all-quad box cage directly as an LOD pyramid.

    Great for bootstrapping organic forms (e.g. 4x3x1 palm slab for a hand).
    size_mm = [width_X, length_Y, thickness_Z] in millimeters.
    """
    name = (params.get("name") or "LODMesh").strip()
    size_mm = params.get("size_mm") or [84.0, 96.0, 26.0]
    if len(size_mm) != 3:
        return {"error": "size_mm must be [width_x, length_y, thickness_z] in mm"}
    sx, sy, sz = (float(size_mm[0]) / 1000.0, float(size_mm[1]) / 1000.0, float(size_mm[2]) / 1000.0)
    nx = max(1, int(params.get("nx", 4)))
    ny = max(1, int(params.get("ny", 3)))
    nz = max(1, int(params.get("nz", 1)))
    levels = max(0, min(5, int(params.get("levels", 2))))
    tag = (params.get("tag") or "base").strip()
    z_floor = bool(params.get("on_floor", False))

    # Build clean grid-box surface (only boundary grid points!)
    grid_vid = {}
    verts = []

    def get_v(ix, iy, iz):
        key = (ix, iy, iz)
        vi = grid_vid.get(key)
        if vi is None:
            x = -0.5 * sx + (ix / nx) * sx
            y = -0.5 * sy + (iy / ny) * sy
            z = (iz / nz) * sz if z_floor else (-0.5 * sz + (iz / nz) * sz)
            vi = len(verts)
            grid_vid[key] = vi
            verts.append([round(x, 6), round(y, 6), round(z, 6)])
        return vi

    faces = []
    face_sides = {"front": [], "back": [], "left": [], "right": [], "top": [], "bottom": []}

    # Top (+Z): normal +Z -> CCW looking from +Z: (ix, iy) -> (ix+1, iy) -> (ix+1, iy+1) -> (ix, iy+1)
    for iy in range(ny):
        for ix in range(nx):
            fi = len(faces)
            faces.append([get_v(ix, iy, nz), get_v(ix + 1, iy, nz), get_v(ix + 1, iy + 1, nz), get_v(ix, iy + 1, nz)])
            face_sides["top"].append(fi)
    # Bottom (-Z): normal -Z
    for iy in range(ny):
        for ix in range(nx):
            fi = len(faces)
            faces.append([get_v(ix, iy, 0), get_v(ix, iy + 1, 0), get_v(ix + 1, iy + 1, 0), get_v(ix + 1, iy, 0)])
            face_sides["bottom"].append(fi)
    # Front (+Y): normal +Y -> CCW looking from +Y: (ix+1, ny, iz) -> (ix, ny, iz) -> (ix, ny, iz+1) -> (ix+1, ny, iz+1)
    for iz in range(nz):
        for ix in range(nx):
            fi = len(faces)
            faces.append([get_v(ix + 1, ny, iz), get_v(ix, ny, iz), get_v(ix, ny, iz + 1), get_v(ix + 1, ny, iz + 1)])
            face_sides["front"].append(fi)
    # Back (-Y): normal -Y -> CCW looking from -Y: (ix, 0, iz) -> (ix+1, 0, iz) -> (ix+1, 0, iz+1) -> (ix, 0, iz+1)
    for iz in range(nz):
        for ix in range(nx):
            fi = len(faces)
            faces.append([get_v(ix, 0, iz), get_v(ix + 1, 0, iz), get_v(ix + 1, 0, iz + 1), get_v(ix, 0, iz + 1)])
            face_sides["back"].append(fi)
    # Right (+X): normal +X -> CCW looking from +X: (nx, iy, iz) -> (nx, iy+1, iz) -> (nx, iy+1, iz+1) -> (nx, iy, iz+1)
    for iz in range(nz):
        for iy in range(ny):
            fi = len(faces)
            faces.append([get_v(nx, iy, iz), get_v(nx, iy + 1, iz), get_v(nx, iy + 1, iz + 1), get_v(nx, iy, iz + 1)])
            face_sides["right"].append(fi)
    # Left (-X): normal -X -> CCW looking from -X: (0, iy+1, iz) -> (0, iy, iz) -> (0, iy, iz+1) -> (0, iy+1, iz+1)
    for iz in range(nz):
        for iy in range(ny):
            fi = len(faces)
            faces.append([get_v(0, iy + 1, iz), get_v(0, iy, iz), get_v(0, iy, iz + 1), get_v(0, iy + 1, iz + 1)])
            face_sides["left"].append(fi)

    me = bpy.data.meshes.new(name)
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj

    tags_l0 = {tag: list(range(len(faces)))}
    data = {
        "v0": verts,
        "f0": faces,
        "max_level": levels,
        "display_level": levels,
        "deltas": {},
        "tags": {"0": tags_l0},
    }
    eval_res = _sync_blender_mesh(obj, data)
    level_stats = [
        {"level": i, "verts": len(eval_res["V"][i]), "faces": len(eval_res["topo"][i]["faces"])}
        for i in range(levels + 1)
    ]
    return {
        "success": True,
        "object": obj.name,
        "size_mm": [round(float(x), 2) for x in size_mm],
        "grid": [nx, ny, nz],
        "levels": level_stats,
        "side_faces": face_sides,
        "status_focus": obj.name,
    }


def lod_branch(params):
    """Topological branching at Level 0: optionally inset face(s) and extrude N segments
    in the face's local frame (with per-segment length_mm, scale, tilt/yaw/pitch/roll),
    auto-tagging all new faces into a semantic region.

    This is how Level-0 branching topology (fingers, thumb, ears, limbs) is grown
    cleanly as 100% quads without manual face-index wiring.
    """
    obj, err = _resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = _load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack (call lod op=init first)"}

    face_ids = _parse_int_list(params.get("faces"))
    if not face_ids:
        return {"error": "`faces` (L0 face indices to branch from) is required"}

    inset_frac = float(params.get("inset", 0.0))
    tag = (params.get("tag") or "").strip()
    roundness = max(0.0, min(1.0, float(params.get("roundness", 0.0))))
    open_tip = bool(params.get("open_tip", False))
    mirror_x = bool(params.get("mirror_x", False))
    segments = params.get("segments")
    if not segments:
        length_mm = float(params.get("length_mm", 60.0))
        steps = max(1, int(params.get("steps", 3)))
        taper = float(params.get("taper", 0.78))
        per_step_scale = taper ** (1.0 / steps)
        segments = [{"length_mm": length_mm / steps, "scale": per_step_scale} for _ in range(steps)]

    # Build bmesh from L0 cage
    bm = bmesh.new()
    bverts = [bm.verts.new((float(p[0]), float(p[1]), float(p[2]))) for p in data["v0"]]
    for f in data["f0"]:
        bm.faces.new([bverts[i] for i in f])
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.normal_update()

    bad = [fi for fi in face_ids if fi < 0 or fi >= len(bm.faces)]
    if bad:
        bm.free()
        return {"error": f"Invalid L0 face indices: {bad} (valid 0..{len(bm.faces)-1})"}

    # Optional mirror_x: locate twin cap faces on opposite side of X=0 before modifying mesh
    branch_groups = [(face_ids, False)]
    if mirror_x:
        mir_ids = lod_topo.mirror_face_ids_l0(bm, face_ids)
        mir_only = [fi for fi in mir_ids if fi not in set(face_ids)]
        if mir_only:
            branch_groups.append((mir_only, True))

    # Track original tags on faces using a custom int/id mapping via original face object identity
    orig_tags_by_face = {}
    for tname, flist in (data.get("tags", {}).get("0") or {}).items():
        for fi in flist:
            if 0 <= fi < len(bm.faces):
                orig_tags_by_face.setdefault(bm.faces[fi], set()).add(tname)

    # Resolve BMFace object references upfront before topology mutations shift indices
    resolved_groups = [([bm.faces[fi] for fi in g_ids], is_mir) for g_ids, is_mir in branch_groups]
    branch_faces_by_tag = {}
    all_tip_caps = []

    for sel_faces, is_mir in resolved_groups:
        sel_faces = [f for f in sel_faces if f.is_valid]
        if not sel_faces:
            continue
        sign_m = -1.0 if is_mir else 1.0
        g_tag = tag
        if is_mir and g_tag:
            if g_tag.endswith("_L"):
                g_tag = g_tag[:-2] + "_R"
            elif g_tag.endswith("_R"):
                g_tag = g_tag[:-2] + "_L"
        g_branch_faces = set()

        # Optional inset on the root face(s) to create clean webbing/collar ring
        if inset_frac > 1e-4:
            edge_lens = [e.calc_length() for f in sel_faces for e in f.edges]
            avg_e = sum(edge_lens) / max(len(edge_lens), 1)
            thick = max(1e-5, min(0.45, inset_frac) * avg_e * 0.5)
            res_in = bmesh.ops.inset_region(
                bm,
                faces=sel_faces,
                thickness=thick,
                depth=0.0,
                use_boundary=True,
                use_even_offset=True,
                use_relative_offset=False,
                use_outset=False,
            )
            for rf in res_in.get("faces", []):
                for t in orig_tags_by_face.get(sel_faces[0], ()):
                    orig_tags_by_face.setdefault(rf, set()).add(t)

        # Compute initial branch local frame from sel_faces
        avg_n = Vector((0.0, 0.0, 0.0))
        for f in sel_faces:
            avg_n += f.normal * f.calc_area()
        if avg_n.length < 1e-10:
            avg_n = Vector((0.0, 1.0, 0.0))
        else:
            avg_n.normalize()

        dir_y = avg_n.copy()
        ref_z = Vector((0.0, 0.0, 1.0))
        if abs(dir_y.dot(ref_z)) > 0.92:
            ref_z = Vector((0.0, 1.0, 0.0))
        dir_z = (ref_z - ref_z.dot(dir_y) * dir_y).normalized()
        dir_x = dir_y.cross(dir_z).normalized()
        dir_z = dir_x.cross(dir_y).normalized()

        prev_x, prev_y, prev_z = dir_x.copy(), dir_y.copy(), dir_z.copy()

        yaw0 = math.radians(float(params.get("yaw_deg", 0.0))) * sign_m
        pitch0 = math.radians(float(params.get("pitch_deg", 0.0)))
        roll0 = math.radians(float(params.get("roll_deg", 0.0))) * sign_m
        if abs(yaw0) > 1e-6:
            q = mathutils.Quaternion(dir_z, yaw0)
            dir_y = (q @ dir_y).normalized()
            dir_x = (q @ dir_x).normalized()
        if abs(pitch0) > 1e-6:
            q = mathutils.Quaternion(dir_x, pitch0)
            dir_y = (q @ dir_y).normalized()
            dir_z = (q @ dir_z).normalized()
        if abs(roll0) > 1e-6:
            q = mathutils.Quaternion(dir_y, roll0)
            dir_x = (q @ dir_x).normalized()
            dir_z = (q @ dir_z).normalized()

        cur_cap = list(sel_faces)
        if g_tag:
            for f in cur_cap:
                orig_tags_by_face.pop(f, None)
                g_branch_faces.add(f)

        for seg in segments:
            seg_len = float(seg.get("length_mm", 20.0)) / 1000.0
            scale = seg.get("scale", 1.0)
            if isinstance(scale, (list, tuple)):
                sx_s, sz_s = float(scale[0]), float(scale[1])
            else:
                sx_s = sz_s = float(scale)

            syaw = math.radians(float(seg.get("yaw_deg", 0.0))) * sign_m
            spitch = math.radians(float(seg.get("pitch_deg", 0.0)))
            sroll = math.radians(float(seg.get("roll_deg", 0.0))) * sign_m
            if abs(syaw) > 1e-6:
                q = mathutils.Quaternion(dir_z, syaw)
                dir_y = (q @ dir_y).normalized()
                dir_x = (q @ dir_x).normalized()
            if abs(spitch) > 1e-6:
                q = mathutils.Quaternion(dir_x, spitch)
                dir_y = (q @ dir_y).normalized()
                dir_z = (q @ dir_z).normalized()
            if abs(sroll) > 1e-6:
                q = mathutils.Quaternion(dir_y, sroll)
                dir_x = (q @ dir_x).normalized()
                dir_z = (q @ dir_z).normalized()

            before_faces = set(bm.faces[:])
            ext = bmesh.ops.extrude_face_region(bm, geom=cur_cap)
            geom_new = ext["geom"]
            new_verts = [g for g in geom_new if isinstance(g, bmesh.types.BMVert)]
            ext_faces = [g for g in geom_new if isinstance(g, bmesh.types.BMFace)]
            created_faces = [f for f in bm.faces if f not in before_faces]

            nv_set = set(new_verts)
            next_cap = [f for f in ext_faces if all(v in nv_set for v in f.verts)]
            next_cap_set = set(next_cap)
            side_faces = [f for f in created_faces if f not in next_cap_set]

            old_to_del = [f for f in cur_cap if f.is_valid and f not in next_cap_set]
            if old_to_del:
                bmesh.ops.delete(bm, geom=old_to_del, context='FACES_ONLY')
                loose_e = [e for e in bm.edges if e.is_valid and not e.link_faces]
                if loose_e:
                    bmesh.ops.delete(bm, geom=loose_e, context='EDGES_FACES')
                loose_v = [v for v in bm.verts if v.is_valid and not v.link_faces]
                if loose_v:
                    bmesh.ops.delete(bm, geom=loose_v, context='VERTS')

            cap_center = sum((v.co for v in new_verts), Vector((0.0, 0.0, 0.0))) / max(len(new_verts), 1)
            shift_x = float(seg.get("shift_x_mm", 0.0)) * sign_m / 1000.0
            shift_z = float(seg.get("shift_z_mm", 0.0)) / 1000.0
            target_center = cap_center + dir_y * seg_len + dir_x * shift_x + dir_z * shift_z

            # Compute ring coordinates in local (rx, ry, rz)
            seg_round = float(seg.get("roundness", roundness))
            loc_coords = []
            for v in new_verts:
                rel = v.co - cap_center
                loc_coords.append([rel.dot(prev_x) * sx_s, rel.dot(prev_y), rel.dot(prev_z) * sz_s])

            # Optional ovalization of boundary ring vertices (eliminates blocky square-brick extrusions!)
            if seg_round > 1e-4 and len(new_verts) >= 4:
                # Identify outer ring vertices (those belonging to side_faces)
                side_vset = {v for sf in side_faces if sf.is_valid for v in sf.verts} & nv_set
                ring_idx = [i for i, v in enumerate(new_verts) if v in side_vset]
                if len(ring_idx) >= 4:
                    rxs = [abs(loc_coords[i][0]) for i in ring_idx]
                    rzs = [abs(loc_coords[i][2]) for i in ring_idx]
                    ax_r = max(max(rxs), 1e-6)
                    az_r = max(max(rzs), 1e-6)
                    # Preserve mean radius so rounding doesn't inflate/deflate area
                    mean_norm = sum(math.hypot(loc_coords[i][0] / ax_r, loc_coords[i][2] / az_r) for i in ring_idx) / len(ring_idx)
                    for i in ring_idx:
                        rx, ry, rz = loc_coords[i]
                        nr = math.hypot(rx / ax_r, rz / az_r)
                        if nr > 1e-6:
                            fac = mean_norm / nr
                            loc_coords[i][0] = rx * (1.0 + seg_round * (fac - 1.0))
                            loc_coords[i][2] = rz * (1.0 + seg_round * (fac - 1.0))

            for v, (rx, ry, rz) in zip(new_verts, loc_coords):
                v.co = target_center + dir_x * rx + dir_y * ry + dir_z * rz

            prev_x, prev_y, prev_z = dir_x.copy(), dir_y.copy(), dir_z.copy()
            if g_tag:
                for f in side_faces:
                    g_branch_faces.add(f)
            cur_cap = next_cap

        if open_tip:
            to_del_tip = [f for f in cur_cap if f.is_valid]
            if to_del_tip:
                bmesh.ops.delete(bm, geom=to_del_tip, context='FACES_ONLY')
                loose_e = [e for e in bm.edges if e.is_valid and not e.link_faces]
                if loose_e:
                    bmesh.ops.delete(bm, geom=loose_e, context='EDGES_FACES')
                loose_v = [v for v in bm.verts if v.is_valid and not v.link_faces]
                if loose_v:
                    bmesh.ops.delete(bm, geom=loose_v, context='VERTS')
        else:
            if g_tag:
                for f in cur_cap:
                    if f.is_valid:
                        g_branch_faces.add(f)
            all_tip_caps.extend(cur_cap)

        if g_tag:
            branch_faces_by_tag.setdefault(g_tag, set()).update(g_branch_faces)

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    # Rebuild L0 cage + updated tags (topology changed, so finer-level deltas reset)
    new_v0 = [[round(float(v.co.x), 6), round(float(v.co.y), 6), round(float(v.co.z), 6)] for v in bm.verts]
    new_f0 = [[int(v.index) for v in f.verts] for f in bm.faces]
    new_tags_l0 = {}
    for fi, f in enumerate(bm.faces):
        for t in orig_tags_by_face.get(f, ()):
            new_tags_l0.setdefault(t, []).append(fi)
    for tname, fset in branch_faces_by_tag.items():
        for f in fset:
            if f.is_valid:
                new_tags_l0.setdefault(tname, []).append(f.index)
    # Deduplicate & sort
    new_tags_l0 = {k: sorted(set(v)) for k, v in new_tags_l0.items() if v}
    tip_fids = [f.index for f in all_tip_caps if f.is_valid]
    bm.free()

    data["v0"] = new_v0
    data["f0"] = new_f0
    data["deltas"] = {}
    data["creases"] = {}
    data["tags"] = {"0": new_tags_l0}
    eval_res = _sync_blender_mesh(obj, data)
    level_stats = [
        {"level": i, "verts": len(eval_res["V"][i]), "faces": len(eval_res["topo"][i]["faces"])}
        for i in range(int(data["max_level"]) + 1)
    ]
    return {
        "success": True,
        "object": obj.name,
        "tag": tag or None,
        "branch_faces_l0": len(new_tags_l0.get(tag, [])) if tag else None,
        "tip_faces_l0": tip_fids,
        "levels": level_stats,
        "status_focus": obj.name,
    }


def lod_from_skeleton(params):
    """Build a continuous all-quad LOD-0 base cage from a 1D branching skeleton graph
    using Blender's native Skin modifier, and auto-tag L0 faces by nearest bone/branch.

    nodes: list of {"id": str, "pos_mm": [x,y,z], "parent": str|None, "rx_mm": float, "rz_mm": float, "tag": str}
    """
    name = (params.get("name") or "LODSkelMesh").strip()
    nodes = params.get("nodes") or []
    if len(nodes) < 2:
        return {"error": "`nodes` must contain at least 2 skeleton nodes"}
    levels = max(0, min(5, int(params.get("levels", 2))))

    id_to_idx = {}
    bm = bmesh.new()
    skin_layer = bm.verts.layers.skin.verify()
    node_meta = []

    for nd in nodes:
        nid = str(nd["id"])
        p_mm = nd["pos_mm"]
        v = bm.verts.new((float(p_mm[0]) / 1000.0, float(p_mm[1]) / 1000.0, float(p_mm[2]) / 1000.0))
        rx = float(nd.get("rx_mm", nd.get("r_mm", 10.0))) / 1000.0
        rz = float(nd.get("rz_mm", nd.get("r_mm", rx * 1000.0))) / 1000.0
        sv = v[skin_layer]
        sv.radius = (rx, rz)
        sv.use_root = bool(nd.get("parent") is None)
        id_to_idx[nid] = len(node_meta)
        node_meta.append((v, nd))

    bm.verts.ensure_lookup_table()
    # Ensure at least one root
    if not any(v[skin_layer].use_root for v, _ in node_meta):
        node_meta[0][0][skin_layer].use_root = True

    edges_meta = []
    for v, nd in node_meta:
        pid = nd.get("parent")
        if pid is not None:
            pidx = id_to_idx.get(str(pid))
            if pidx is None:
                bm.free()
                return {"error": f"Unknown parent node '{pid}' for node '{nd['id']}'"}
            pv = node_meta[pidx][0]
            try:
                bm.edges.new((pv, v))
            except ValueError:
                pass
            tag = str(nd.get("tag") or nd["id"])
            edges_meta.append((pv.co.copy(), v.co.copy(), tag))

    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj

    skin = obj.modifiers.new("Skin", 'SKIN')
    skin.use_smooth_shade = True
    skin.branch_smoothing = float(params.get("branch_smoothing", 0.35))

    # Evaluate Skin modifier into clean L0 quad cage
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(dg)
    ev_me = ev.to_mesh()
    bm2 = bmesh.new()
    bm2.from_mesh(ev_me)
    ev.to_mesh_clear()
    obj.modifiers.remove(skin)

    bmesh.ops.remove_doubles(bm2, verts=bm2.verts[:], dist=1e-5)
    bmesh.ops.recalc_face_normals(bm2, faces=bm2.faces[:])
    bm2.verts.ensure_lookup_table()
    bm2.faces.ensure_lookup_table()

    v0 = [[round(float(v.co.x), 6), round(float(v.co.y), 6), round(float(v.co.z), 6)] for v in bm2.verts]
    f0 = [[int(v.index) for v in f.verts] for f in bm2.faces]

    # Auto-tag each L0 face by nearest bone segment
    tags_l0 = {}
    for fi, f in enumerate(bm2.faces):
        fc = f.calc_center_median()
        best_d = float("inf")
        best_tag = "base"
        for a, b, tname in edges_meta:
            ab = b - a
            ab_len2 = ab.length_squared
            t = max(0.0, min(1.0, (fc - a).dot(ab) / ab_len2)) if ab_len2 > 1e-12 else 0.0
            proj = a + ab * t
            d = (fc - proj).length
            if d < best_d:
                best_d = d
                best_tag = tname
        tags_l0.setdefault(best_tag, []).append(fi)
    bm2.free()

    data = {
        "v0": v0,
        "f0": f0,
        "max_level": levels,
        "display_level": levels,
        "deltas": {},
        "tags": {"0": tags_l0},
    }
    eval_res = _sync_blender_mesh(obj, data)
    level_stats = [
        {"level": i, "verts": len(eval_res["V"][i]), "faces": len(eval_res["topo"][i]["faces"])}
        for i in range(levels + 1)
    ]
    return {
        "success": True,
        "object": obj.name,
        "levels": level_stats,
        "tags": {k: len(v) for k, v in sorted(tags_l0.items())},
        "status_focus": obj.name,
    }


def lod_tag(params):
    """Assign a semantic region tag to faces at a given LOD level (inherited by all finer levels)."""
    obj, err = _resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = _load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}
    name = (params.get("name") or "").strip()
    if not name:
        return {"error": "`name` is required"}
    level = int(params.get("level", 0))
    max_level = int(data["max_level"])
    if level < 0 or level > max_level:
        return {"error": f"level must be 0..{max_level}"}

    topos = _get_pyramid_topo(len(data["v0"]), data["f0"], max_level)
    n_f = len(topos[level]["faces"])
    fids = [fi for fi in _parse_int_list(params.get("faces")) if 0 <= fi < n_f]
    if not fids:
        return {"error": "No valid face indices provided"}

    tags = data.setdefault("tags", {})
    lvl_tags = tags.setdefault(str(level), {})
    lvl_tags[name] = sorted(set(fids))
    _save_lod(obj, data)
    return {
        "success": True,
        "object": obj.name,
        "tag": name,
        "level": level,
        "face_count": len(lvl_tags[name]),
    }


def lod_set_level(params):
    """Set which LOD level is displayed on the Blender mesh (or grow max_level)."""
    obj, err = _resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = _load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    if params.get("max_level") is not None:
        new_max = max(0, min(5, int(params["max_level"])))
        data["max_level"] = new_max
        if int(data["display_level"]) > new_max:
            data["display_level"] = new_max
    if params.get("display_level") is not None:
        dl = int(params["display_level"])
        if dl < 0 or dl > int(data["max_level"]):
            return {"error": f"display_level must be 0..{data['max_level']}"}
        data["display_level"] = dl

    eval_res = _sync_blender_mesh(obj, data)
    dl = int(data["display_level"])
    return {
        "success": True,
        "object": obj.name,
        "max_level": int(data["max_level"]),
        "display_level": dl,
        "verts": len(eval_res["V"][dl]),
        "faces": len(eval_res["topo"][dl]["faces"]),
        "status_focus": obj.name,
    }


def _build_window_payload(obj, data, eval_res, win, include_faces=True, vert_limit=120):
    """Format the current local-frame coordinate table + metadata for an open window."""
    lvl = win["level"]
    topo = eval_res["topo"][lvl]
    V = eval_res["V"][lvl]
    faces = topo["faces"]
    N = _compute_vertex_normals(V, faces, topo.get("faces_arr"))
    frame = win["frame"]

    win_faces = win["faces"]
    win_verts = win["verts"]
    border_set = set(win["border_verts"])
    depths = win["ring_depths"]

    # Local mm positions & local normals
    pts_mm = _to_local_mm(V[win_verts], frame)
    nrms_l = _vec_to_local(N[win_verts], frame)

    # Order vertices cleanly: by (ring_depth, rounded y, x, z) for readable structure
    idx_map = {vi: k for k, vi in enumerate(win_verts)}
    ordered_verts = sorted(
        win_verts,
        key=lambda vi: (
            depths.get(vi, 0),
            round(float(pts_mm[idx_map[vi], 1]), 1),
            round(float(pts_mm[idx_map[vi], 0]), 1),
            vi,
        ),
    )

    lo = pts_mm.min(axis=0)
    hi = pts_mm.max(axis=0)
    span = hi - lo

    verts_out = []
    truncated = len(ordered_verts) > vert_limit
    for vi in ordered_verts[:vert_limit]:
        k = idx_map[vi]
        p = pts_mm[k]
        n = nrms_l[k]
        verts_out.append({
            "id": int(vi),
            "border": vi in border_set,
            "ring": int(depths.get(vi, 0)),
            "pos_mm": [round(float(p[0]), 2), round(float(p[1]), 2), round(float(p[2]), 2)],
            "normal": [round(float(n[0]), 2), round(float(n[1]), 2), round(float(n[2]), 2)],
        })

    faces_out = []
    if include_faces:
        pf = topo["parent_faces"]
        for fi in win_faces[:120]:
            faces_out.append({
                "id": int(fi),
                "verts": [int(x) for x in faces[fi]],
                "parent": int(pf[fi]),
            })

    warning = None
    if len(win_verts) > _SOFT_VERT_WARN:
        warning = (
            f"Window has {len(win_verts)} verts (> {_SOFT_VERT_WARN} recommended). "
            f"Consider inspecting at L{max(0, lvl-1)} or narrowing to a smaller face subset."
        )

    # Active creases touching vertices inside this window
    win_vset_pay = set(win_verts)
    eff_c = eval_res["effective_creases"][lvl]
    creases_out = [
        {"edge": [int(a), int(b)], "sharpness": round(float(s), 3)}
        for (a, b), s in sorted(eff_c.items())
        if a in win_vset_pay and b in win_vset_pay and s > 1e-4
    ]

    return {
        "success": True,
        "window_id": win["id"],
        "object": obj.name,
        "level": lvl,
        "max_level": int(data["max_level"]),
        "display_level": int(data["display_level"]),
        "total_verts_at_level": len(V),
        "total_faces_at_level": len(faces),
        "scope": win["scope"],
        "n_verts": len(win_verts),
        "n_faces": len(win_faces),
        "n_border": len(border_set),
        "n_interior": len(win_verts) - len(border_set),
        "truncated_verts": truncated,
        "warning": warning,
        "frame": {
            "kind": frame["kind"],
            "origin_obj_mm": [round(float(c) * 1000.0, 2) for c in frame["origin"]],
            "X_in_obj": _axis_word(frame["X"]),
            "Y_in_obj": _axis_word(frame["Y"]),
            "Z_in_obj": _axis_word(frame["Z"]),
            "X_vec": [round(float(c), 4) for c in frame["X"]],
            "Y_vec": [round(float(c), 4) for c in frame["Y"]],
            "Z_vec": [round(float(c), 4) for c in frame["Z"]],
        },
        "bounds_local_mm": {
            "X": [round(float(lo[0]), 2), round(float(hi[0]), 2)],
            "Y": [round(float(lo[1]), 2), round(float(hi[1]), 2)],
            "Z": [round(float(lo[2]), 2), round(float(hi[2]), 2)],
            "span": [round(float(span[0]), 2), round(float(span[1]), 2), round(float(span[2]), 2)],
        },
        "verts": verts_out,
        "faces": faces_out,
        "creases": creases_out,
    }


def _open_window_internal(obj, data, level, win_faces, scope_desc, frame_mode="auto", parent_wid=None, eval_res=None):
    if eval_res is None:
        eval_res = _evaluate_pyramid(data)
    topo = eval_res["topo"][level]
    faces = topo["faces"]
    faces_arr = topo.get("faces_arr")
    V = eval_res["V"][level]

    win_face_set = set(win_faces)
    if faces_arr is not None and len(win_faces):
        wf_idx = np.asarray(list(win_face_set), dtype=np.int32)
        win_verts = np.unique(faces_arr[wf_idx]).tolist()
    else:
        win_verts = sorted({int(vi) for fi in win_faces for vi in faces[fi]})

    # Border verts: incident to at least one face outside win_face_set (vectorized fast path for L3!)
    if len(win_face_set) >= len(faces):
        border_verts = []
    elif faces_arr is not None:
        n_f = len(faces_arr)
        win_fmask = np.zeros(n_f, dtype=bool)
        win_fmask[wf_idx] = True
        in_win_v = np.zeros(len(V), dtype=bool)
        in_win_v[win_verts] = True
        # Only inspect outside faces that actually touch at least one window vertex!
        out_touch = (~win_fmask) & np.any(in_win_v[faces_arr], axis=1)
        if np.any(out_touch):
            ov = np.unique(faces_arr[out_touch])
            border_verts = ov[in_win_v[ov]].tolist()
        else:
            border_verts = []
    else:
        outside_verts = set()
        for fi, f in enumerate(faces):
            if fi not in win_face_set:
                for vi in f:
                    outside_verts.add(int(vi))
        border_verts = sorted(set(win_verts) & outside_verts)

    frame = _compute_window_frame(V, faces, win_faces, border_verts, win_verts, frame_mode=frame_mode)
    depths = _bfs_ring_depths(faces, win_faces, win_verts, border_verts)

    _WIN_COUNTER[0] += 1
    wid = f"w{_WIN_COUNTER[0]}"
    win = {
        "id": wid,
        "object": obj.name,
        "level": level,
        "scope": scope_desc,
        "faces": sorted(win_face_set),
        "verts": win_verts,
        "border_verts": border_verts,
        "ring_depths": depths,
        "frame": frame,
        "parent": parent_wid,
    }
    _WINDOWS[wid] = win
    _STACK.append(wid)
    return _build_window_payload(obj, data, eval_res, win)


def lod_open(params):
    """Open a local-frame coordinate window at any LOD level (whole mesh, region tag,
    seam between two regions, explicit faces, or parent_faces from level-1)."""
    obj, err = _resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = _load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack (call lod op=init first)"}

    max_level = int(data["max_level"])
    lvl_raw = params.get("level", 0)
    if isinstance(lvl_raw, str):
        ls = lvl_raw.strip().lower()
        if ls in ("display", "disp", "active"):
            level = int(data.get("display_level", max_level))
        elif ls in ("max", "finest", "top"):
            level = max_level
        else:
            level = int(ls)
    else:
        level = int(lvl_raw)
        if level < 0:
            level = int(data.get("display_level", max_level))
    if level < 0 or level > max_level:
        return {"error": f"level must be 0..{max_level}"}

    topos = _get_pyramid_topo(len(data["v0"]), data["f0"], max_level)
    faces = topos[level]["faces"]
    n_f = len(faces)
    frame_mode = (params.get("frame") or "auto").lower().strip()
    expand = max(0, int(params.get("expand", 0)))

    region = (params.get("region") or "").strip()
    seam = (params.get("seam") or "").strip()
    faces_param = params.get("faces")
    parent_faces_param = params.get("parent_faces")
    from_selection = bool(params.get("from_selection", False))
    loop_edge = params.get("loop_edge")

    if loop_edge is not None and len(loop_edge) == 2:
        ordered_v, _closed, loop_fids = lod_pins.trace_edge_loop(faces, int(loop_edge[0]), int(loop_edge[1]))
        if not loop_fids:
            return {"error": f"Edge ({loop_edge[0]}, {loop_edge[1]}) not found at L{level}"}
        fset = set(loop_fids)
        if expand > 0:
            fset = _expand_faces(faces, fset, rings=expand)
        win_faces = sorted(fset)
        scope_desc = f"loop({loop_edge[0]}-{loop_edge[1]}:{len(ordered_v)}v)"
    elif from_selection:
        disp_lvl = int(data.get("display_level", max_level))
        sel_f = []
        if obj.mode == 'EDIT':
            bm_ed = bmesh.from_edit_mesh(obj.data)
            bm_ed.faces.ensure_lookup_table()
            sel_f = [f.index for f in bm_ed.faces if f.select]
            if not sel_f:
                sel_v = {v.index for v in bm_ed.verts if v.select}
                if sel_v:
                    sel_f = [f.index for f in bm_ed.faces if any(v.index in sel_v for v in f.verts)]
        else:
            sel_f = [p.index for p in obj.data.polygons if p.select]
            if not sel_f:
                sel_v = {v.index for v in obj.data.vertices if v.select}
                if sel_v:
                    sel_f = [p.index for p in obj.data.polygons if any(vi in sel_v for vi in p.vertices)]
        if not sel_f:
            return {"error": f"No selected faces/verts on '{obj.name}'"}
        # Map selected display_level faces to requested `level` via parent_faces ancestry
        cur_f = set(sel_f)
        if level < disp_lvl:
            for step_l in range(disp_lvl, level, -1):
                pf = topos[step_l]["parent_faces"]
                cur_f = {pf[fi] for fi in cur_f if 0 <= fi < len(pf)}
        elif level > disp_lvl:
            for step_l in range(disp_lvl + 1, level + 1):
                pf = topos[step_l]["parent_faces"]
                cur_f = {cfi for cfi, pfi in enumerate(pf) if pfi in cur_f}
        if expand > 0:
            cur_f = _expand_faces(faces, cur_f, rings=expand)
        win_faces = sorted(cur_f)
        scope_desc = f"selection(L{disp_lvl}:{len(sel_f)}f→L{level})"
    elif seam:
        parts = [p.strip() for p in seam.replace(":", ",").split(",") if p.strip()]
        if len(parts) != 2:
            return {"error": "`seam` must be 'regionA,regionB' (e.g. 'thumb,palm')"}
        win_faces, serr = _seam_faces(data, topos, level, parts[0], parts[1], expand=max(1, expand))
        if serr:
            return {"error": serr}
        scope_desc = f"seam={parts[0]}↔{parts[1]}"
    elif region:
        # Support comma-joined multi-region union (e.g. "thumb,palm")
        rnames = [r.strip() for r in region.split(",") if r.strip()]
        acc = set()
        for rn in rnames:
            rf = _faces_for_tag(data, topos, level, rn)
            if rf is None:
                avail = sorted(_all_tag_names(data).keys())
                return {"error": f"Unknown region '{rn}'. Available tags: {avail}"}
            acc.update(rf)
        if expand > 0:
            acc = _expand_faces(faces, acc, rings=expand)
        win_faces = sorted(acc)
        scope_desc = f"region={region}" + (f"+{expand}r" if expand else "")
    elif parent_faces_param:
        if level == 0:
            return {"error": "`parent_faces` requires level >= 1"}
        pf_ids = set(_parse_int_list(parent_faces_param))
        pf_map = topos[level]["parent_faces"]
        acc = {cfi for cfi, pfi in enumerate(pf_map) if pfi in pf_ids}
        if expand > 0:
            acc = _expand_faces(faces, acc, rings=expand)
        win_faces = sorted(acc)
        scope_desc = f"children(L{level-1}:{len(pf_ids)}f)"
    elif faces_param:
        fids = {fi for fi in _parse_int_list(faces_param) if 0 <= fi < n_f}
        if not fids:
            return {"error": f"No valid face indices in 0..{n_f-1}"}
        if expand > 0:
            fids = _expand_faces(faces, fids, rings=expand)
        win_faces = sorted(fids)
        scope_desc = f"faces({len(win_faces)}f)"
    else:
        win_faces = list(range(n_f))
        scope_desc = "whole"

    if not win_faces:
        return {"error": "Selected window is empty"}

    # Optional spatial & directional refinement (vectorized NumPy fast path for 100k-quad L3 speed!)
    x_rng = params.get("x_range_mm")
    y_rng = params.get("y_range_mm")
    z_rng = params.get("z_range_mm")
    plane_rng = params.get("plane_range")
    around_mm = params.get("around_mm")
    around_ref = params.get("around")
    radius_mm = params.get("radius_mm")
    facing_raw = params.get("facing")
    facing_min = float(params.get("facing_min", 0.25))
    eval_f = None
    if any(p is not None for p in (x_rng, y_rng, z_rng, plane_rng, around_mm, around_ref, facing_raw)):
        eval_f = _evaluate_pyramid(data)
        V_lvl = eval_f["V"][level]
        V_mm = V_lvl * 1000.0
        faces_arr = topos[level].get("faces_arr")
        pr_orig = pr_ax = pr_d0 = pr_d1 = None
        if isinstance(plane_rng, dict):
            pr_orig = np.array([float(c) for c in plane_rng["origin_mm"]], dtype=np.float64)
            pr_ax = np.array([float(c) for c in plane_rng["axis"]], dtype=np.float64)
            pr_ax /= max(float(np.linalg.norm(pr_ax)), 1e-12)
            pr_d0, pr_d1 = float(plane_rng["range_mm"][0]), float(plane_rng["range_mm"][1])
        # Resolve `around="pin:name"` or `around=[x,y,z]`
        if around_mm is None and around_ref is not None:
            if isinstance(around_ref, (list, tuple)) and len(around_ref) == 3:
                around_mm = list(around_ref)
            elif isinstance(around_ref, str):
                pname = around_ref.strip()
                if pname.startswith("pin:"):
                    pname = pname[4:]
                pins_now = lod_pins.eval_all_pins_mm(data, eval_f)
                if pname not in pins_now:
                    return {"error": f"Unknown pin '{pname}'. Available pins: {sorted(pins_now.keys())}"}
                around_mm = pins_now[pname]
                if radius_mm is None:
                    radius_mm = 30.0
        f_dir = None
        if facing_raw is not None:
            f_dir = np.array([float(c) for c in facing_raw], dtype=np.float64)
            f_dir /= max(float(np.linalg.norm(f_dir)), 1e-12)

        # Vectorized face-centroid / plane / facing / Euclidean pre-filter (0.5ms on 92k quads!)
        if faces_arr is not None and len(win_faces):
            wf_arr = np.asarray(win_faces, dtype=np.int32)
            fpts = V_mm[faces_arr[wf_arr]]
            fc_arr = fpts.mean(axis=1)
            mask = np.ones(len(wf_arr), dtype=bool)
            if x_rng is not None:
                mask &= (fc_arr[:, 0] >= float(x_rng[0])) & (fc_arr[:, 0] <= float(x_rng[1]))
            if y_rng is not None:
                mask &= (fc_arr[:, 1] >= float(y_rng[0])) & (fc_arr[:, 1] <= float(y_rng[1]))
            if z_rng is not None:
                mask &= (fc_arr[:, 2] >= float(z_rng[0])) & (fc_arr[:, 2] <= float(z_rng[1]))
            if pr_orig is not None:
                projs = (fc_arr - pr_orig) @ pr_ax
                mask &= (projs >= pr_d0) & (projs <= pr_d1)
            if f_dir is not None:
                e1 = fpts[:, 1, :] - fpts[:, 0, :]
                e2 = fpts[:, 2, :] - fpts[:, 0, :]
                fn = np.cross(e1, e2)
                fn_len = np.linalg.norm(fn, axis=1)
                valid_n = fn_len >= 1e-9
                dots = np.zeros(len(wf_arr), dtype=np.float64)
                dots[valid_n] = (fn[valid_n] / fn_len[valid_n, None]) @ f_dir
                mask &= valid_n & (dots >= facing_min)
            # Euclidean pre-filter before Dijkstra geodesic radius (geodesic >= Euclidean always!)
            if around_mm is not None and radius_mm is not None:
                pt_mm = np.array([float(c) for c in around_mm], dtype=np.float64)
                euclid_pad = max(float(radius_mm) * 1.85, float(radius_mm) + 45.0)
                pre_mask = mask & (np.linalg.norm(fc_arr - pt_mm, axis=1) <= euclid_pad)
                pre_fids = wf_arr[pre_mask]
                if len(pre_fids) == 0:
                    # Fallback if point is slightly off surface: grab nearest face + neighborhood
                    d_fc = np.linalg.norm(fc_arr - pt_mm, axis=1)
                    d_fc = np.where(mask, d_fc, np.inf)
                    min_d = float(d_fc.min())
                    pre_fids = wf_arr[mask & (d_fc <= min_d + euclid_pad)]
                if len(pre_fids):
                    cand_vs = np.unique(faces_arr[pre_fids])
                    pt_m = pt_mm / 1000.0
                    seed_v = int(cand_vs[int(np.argmin(np.linalg.norm(V_lvl[cand_vs] - pt_m, axis=1)))])
                    pre_face_list = [faces[int(fi)] for fi in pre_fids]
                    g_dists = lod_topo.geodesic_distances_from(
                        V_lvl, pre_face_list, cand_vs.tolist(), [seed_v], float(radius_mm) / 1000.0
                    )
                    geo_vset = set(g_dists.keys())
                    filtered = [int(fi) for fi in pre_fids if any(int(vi) in geo_vset for vi in faces[int(fi)])]
                else:
                    filtered = []
            else:
                filtered = wf_arr[mask].tolist()
        else:
            geo_vset = None
            if around_mm is not None and radius_mm is not None:
                pt_m = np.array([float(c) / 1000.0 for c in around_mm], dtype=np.float64)
                cand_vs = sorted({int(vi) for fi in win_faces for vi in faces[fi]})
                if cand_vs:
                    seed_v = min(cand_vs, key=lambda vi: float(np.linalg.norm(V_lvl[vi] - pt_m)))
                    win_face_list = [faces[fi] for fi in win_faces]
                    g_dists = lod_topo.geodesic_distances_from(V_lvl, win_face_list, cand_vs, [seed_v], float(radius_mm) / 1000.0)
                    geo_vset = set(g_dists.keys())

            filtered = []
            for fi in win_faces:
                f = faces[fi]
                pts = V_mm[list(f)]
                fc = pts.mean(axis=0)
                if x_rng is not None and not (float(x_rng[0]) <= fc[0] <= float(x_rng[1])):
                    continue
                if y_rng is not None and not (float(y_rng[0]) <= fc[1] <= float(y_rng[1])):
                    continue
                if z_rng is not None and not (float(z_rng[0]) <= fc[2] <= float(z_rng[1])):
                    continue
                if pr_orig is not None:
                    proj = float(np.dot(fc - pr_orig, pr_ax))
                    if not (pr_d0 <= proj <= pr_d1):
                        continue
                if geo_vset is not None and not any(int(vi) in geo_vset for vi in f):
                    continue
                if f_dir is not None:
                    e1 = pts[1] - pts[0]
                    e2 = pts[2] - pts[0]
                    fn = np.cross(e1, e2)
                    fn_len = float(np.linalg.norm(fn))
                    if fn_len < 1e-9 or float(np.dot(fn / fn_len, f_dir)) < facing_min:
                        continue
                filtered.append(fi)
        if not filtered:
            return {"error": "Spatial/facing filter matched 0 faces in window"}
        if expand > 0 and not (seam or region or parent_faces_param or faces_param or from_selection):
            filtered = sorted(_expand_faces(faces, set(filtered), rings=expand))
        win_faces = filtered
        scope_desc += f"[filtered:{len(win_faces)}f]"

    return _open_window_internal(obj, data, level, win_faces, scope_desc, frame_mode=frame_mode, eval_res=eval_f)


def _get_active_window(window_id=None):
    wid = window_id or (_STACK[-1] if _STACK else None)
    if not wid or wid not in _WINDOWS:
        return None, "No open LOD window (call `lod op=open` first)"
    return _WINDOWS[wid], None


def lod_zoom(params):
    """Descend one LOD level from the active window into child faces of selected faces
    (or into a region/seam)."""
    win, err = _get_active_window(params.get("window_id"))
    if err:
        return {"error": err}
    obj = bpy.data.objects.get(win["object"])
    if obj is None:
        return {"error": f"Object '{win['object']}' no longer exists"}
    data = _load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    next_lvl = win["level"] + 1
    if next_lvl > int(data["max_level"]):
        return {"error": f"Already at max_level L{data['max_level']}. Raise max_level via `lod op=set_level max_level={next_lvl}` first."}

    fids = _parse_int_list(params.get("faces"))
    if not fids:
        # Zoom into all faces of current window if none specified
        fids = list(win["faces"])
    pf_set = set(fids)
    topos = _get_pyramid_topo(len(data["v0"]), data["f0"], int(data["max_level"]))
    pf_map = topos[next_lvl]["parent_faces"]
    child_faces = [cfi for cfi, pfi in enumerate(pf_map) if pfi in pf_set]
    expand = max(0, int(params.get("expand", 0)))
    if expand > 0:
        child_faces = sorted(_expand_faces(topos[next_lvl]["faces"], child_faces, rings=expand))
    if not child_faces:
        return {"error": f"No child faces at L{next_lvl} for parent faces {sorted(pf_set)[:10]}"}

    frame_mode = (params.get("frame") or "auto").lower().strip()
    scope_desc = f"zoom({win['id']}:{len(pf_set)}f→L{next_lvl})"
    return _open_window_internal(obj, data, next_lvl, child_faces, scope_desc, frame_mode=frame_mode, parent_wid=win["id"])


def lod_up(params=None):
    """Pop back to the parent LOD window on the stack."""
    if len(_STACK) <= 1:
        if not _STACK:
            return {"error": "No open LOD windows"}
        win = _WINDOWS[_STACK[-1]]
    else:
        _STACK.pop()
        win = _WINDOWS[_STACK[-1]]
    obj = bpy.data.objects.get(win["object"])
    data = _load_lod(obj)
    if obj is None or data is None:
        return {"error": "Parent window object no longer exists"}
    eval_res = _evaluate_pyramid(data)
    return _build_window_payload(obj, data, eval_res, win)


def lod_read(params=None):
    """Re-read the active (or specified) LOD window with current coordinates."""
    params = params or {}
    win, err = _get_active_window(params.get("window_id"))
    if err:
        return {"error": err}
    obj = bpy.data.objects.get(win["object"])
    data = _load_lod(obj)
    if obj is None or data is None:
        return {"error": "Window object no longer exists"}
    eval_res = _evaluate_pyramid(data)
    return _build_window_payload(obj, data, eval_res, win)


def _closest_point_on_polyline(pt, poly):
    """Return (dist, closest_pt) from 3D point `pt` to polyline `poly` (N x 3)."""
    if len(poly) == 1:
        cp = poly[0]
        return float(np.linalg.norm(pt - cp)), cp
    best_d2 = float("inf")
    best_cp = poly[0]
    for i in range(len(poly) - 1):
        a = poly[i]
        b = poly[i + 1]
        ab = b - a
        ab2 = float(np.dot(ab, ab))
        t = 0.0 if ab2 < 1e-12 else max(0.0, min(1.0, float(np.dot(pt - a, ab)) / ab2))
        cp = a + t * ab
        d2 = float(np.dot(pt - cp, pt - cp))
        if d2 < best_d2:
            best_d2 = d2
            best_cp = cp
    return math.sqrt(best_d2), best_cp


def lod_edit(params):
    """Edit vertices and sharpness inside an open LOD window in its derived local frame (mm).

    Supported modes (composable in one call):
      - `set`:           {vid: [x, y, z]} exact local-frame positions in mm
      - `delta`:         {vid: [dx, dy, dz]} relative local-frame offsets in mm
      - `push`:          {vid: dist_mm} (or scalar float applied to all interior verts)
                         along each vertex's outward surface normal
      - `translate`:     [dx, dy, dz] mm applied across window (weighted by border falloff)
      - `scale`:         [sx, sy, sz] or float about local origin (weighted by border falloff)
      - `rotate_deg`:    [rx, ry, rz] deg about local origin (weighted by border falloff)
      - `flatten`:       bool | float | {"verts": [...], "normal": [nx,ny,nz], "offset_mm": float,
                         "center_mm": [x,y,z], "strength": 0..1, "side": "both"|"above"|"below"}
                         planar flattening / scraping in window local mm frame
      - `crease_line`:   dict or list of dicts: {"points": [[x,y,z],...], "radius_mm": float,
                         "depth_mm": float (<0 carve valley, >0 raise ridge), "pinch": -0.8..0.8,
                         "normal": [nx,ny,nz] (opt), "facing": [nx,ny,nz] (opt),
                         "facing_min": float, "profile": "smooth"|"sharp"}
      - `smooth_iters`:  int Laplacian relax passes inside the window (border pinned)
      - `creases`:       {"v1,v2": sharpness} or [[v1, v2, sharpness], ...] semi-sharp
                         Catmull-Clark edge crease weights at this LOD (0 removes crease)
      - `crease_border`: float sharpness along the window's border loop edges (e.g. nail bed)
      - `pin_border`:    bool (default True for region-wide ops; explicit vid edits honor exact vids)
      - `falloff`:       "smooth" (default) | "none" — ramps region-wide transforms across rings near border
      - `mirror_x`:      bool (default False) — mirror edited local positions across object X=0

    Automatically projects updates into tangent-space deltas at this LOD level and
    propagates ("follows along") through all finer LODs up to display_level.
    """
    # Support one-shot inline-scoped editing: if no `window_id` is given and `target` (or scope)
    # is specified directly, open the exact local window automatically!
    # Always default inline one-shot edits to `frame="object"` so world/object axes are unambiguous
    # without having to read a PCA patch frame first!
    wid_arg = params.get("window_id")
    if not wid_arg and any(params.get(k) for k in ("target", "region", "seam", "around", "around_mm", "loop_edge", "plane_range", "z_range_mm")):
        open_p = {
            "target": params.get("target") or "",
            "level": params.get("level", 0),
            "frame": params.get("frame") or "object",
            "expand": int(params.get("expand", 0)),
        }
        for k in ("region", "seam", "faces", "parent_faces", "from_selection", "loop_edge",
                  "x_range_mm", "y_range_mm", "z_range_mm", "plane_range", "around", "around_mm", "radius_mm", "facing", "facing_min"):
            if params.get(k) is not None and params.get(k) != "":
                open_p[k] = params[k]
        w_auto = lod_open(open_p)
        if not w_auto.get("success"):
            return w_auto
        wid_arg = w_auto["window_id"]

    win, err = _get_active_window(wid_arg)
    if err:
        return {"error": err}
    obj = bpy.data.objects.get(win["object"])
    if obj is None:
        return {"error": f"Object '{win['object']}' no longer exists"}
    data = _load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    lvl = win["level"]
    eval_res = _evaluate_pyramid(data)
    topo = eval_res["topo"][lvl]
    V_cur = eval_res["V"][lvl].copy()
    V_before = V_cur.copy()
    N_cur = _compute_vertex_normals(V_cur, topo["faces"], topo.get("faces_arr"))
    frame = win["frame"]

    win_verts = win["verts"]
    win_vset = set(win_verts)
    border_set = set(win["border_verts"])
    depths = win["ring_depths"]
    max_depth = max(depths.values()) if depths else 0

    pin_border = bool(params.get("pin_border", True))
    falloff = (params.get("falloff") or "smooth").lower().strip()

    # Compute per-vertex smooth weight for region-wide operations (translate/scale/rotate/scalar push)
    def _region_weight(vi):
        if not border_set:
            return 1.0
        d = depths.get(vi, 0)
        if pin_border and d == 0:
            return 0.0
        if falloff == "none" or max_depth <= 1:
            return 1.0
        if d == 0:
            return 0.35
        if d == 1:
            return 0.65 if max_depth >= 2 else 1.0
        return 1.0

    # Convert window verts to local mm (vectorized — fast even on 50k-vert windows)
    pts_win_mm = _to_local_mm(V_cur[win_verts], frame)
    nrm_win_l = _vec_to_local(N_cur[win_verts], frame)
    local_mm = {vi: pts_win_mm[k] for k, vi in enumerate(win_verts)}
    local_nrm = {vi: nrm_win_l[k] for k, vi in enumerate(win_verts)}
    edited_vids = set()

    # 1. Region-wide transform (scale -> rotate -> translate in local frame, with optional pivot & smooth joint blend!)
    sc = params.get("scale")
    rot_deg = params.get("rotate_deg")
    trans = params.get("translate")
    if sc is not None or rot_deg is not None or trans is not None:
        if sc is None:
            sc_vec = np.array([1.0, 1.0, 1.0], dtype=np.float64)
        elif isinstance(sc, (int, float)):
            sc_vec = np.array([float(sc)] * 3, dtype=np.float64)
        else:
            sc_vec = np.array([float(x) for x in sc], dtype=np.float64)

        if rot_deg is not None:
            rx, ry, rz = (math.radians(float(x)) for x in rot_deg)
            rot_m = mathutils.Euler((rx, ry, rz), 'XYZ').to_matrix()
            R = np.array([[rot_m[r][c] for c in range(3)] for r in range(3)], dtype=np.float64)
        else:
            R = np.eye(3, dtype=np.float64)

        t_vec = np.array([float(x) for x in trans], dtype=np.float64) if trans is not None else np.zeros(3)

        # Optional custom pivot (pin:name or [x,y,z] mm) + smooth organic joint blend radius
        pivot_raw = params.get("pivot")
        if pivot_raw is not None:
            if isinstance(pivot_raw, str):
                pname = pivot_raw.strip()[4:] if pivot_raw.strip().startswith("pin:") else pivot_raw.strip()
                pins_now = lod_pins.eval_all_pins_mm(data, eval_res)
                if pname not in pins_now:
                    return {"error": f"Unknown pivot pin '{pname}'"}
                piv_obj_m = np.array(pins_now[pname], dtype=np.float64) / 1000.0
                piv_mm = _to_local_mm(np.array([piv_obj_m]), frame)[0]
            else:
                piv_mm = np.array([float(x) for x in pivot_raw], dtype=np.float64)
        else:
            # In object frame, default pivot is the window centroid (never world [0,0,0]!)
            # unless pivot=[0,0,0] is explicitly passed. In auto/patch frame, local origin IS centroid.
            piv_mm = pts_win_mm.mean(axis=0) if (frame.get("kind") == "object" and len(pts_win_mm)) else np.zeros(3, dtype=np.float64)
        blend_rad = float(params.get("blend_radius_mm", 0.0))

        for vi in win_verts:
            w = _region_weight(vi)
            if w <= 0.0:
                continue
            p0 = local_mm[vi]
            if blend_rad > 1e-3:
                d_piv = float(np.linalg.norm(p0 - piv_mm))
                u_b = min(1.0, max(0.0, d_piv / blend_rad))
                w = w * (3.0 * u_b * u_b - 2.0 * u_b * u_b * u_b)
            if w <= 1e-6:
                continue
            p1 = piv_mm + (R @ ((p0 - piv_mm) * sc_vec)) + t_vec
            local_mm[vi] = p0 + w * (p1 - p0)
            edited_vids.add(vi)

    # 2. Normal push (scalar or per-vert dict in mm)
    push = params.get("push")
    if push is not None:
        if isinstance(push, (int, float)):
            dist = float(push)
            for vi in win_verts:
                w = _region_weight(vi)
                if w <= 0.0:
                    continue
                local_mm[vi] = local_mm[vi] + local_nrm[vi] * (dist * w)
                edited_vids.add(vi)
        elif isinstance(push, dict):
            for k, v in push.items():
                vi = int(k)
                if vi not in win_vset:
                    return {"error": f"Vertex v{vi} is not in open window {win['id']}"}
                local_mm[vi] = local_mm[vi] + local_nrm[vi] * float(v)
                edited_vids.add(vi)

    # 3. Relative local delta {vid: [dx, dy, dz]} in mm
    delta_map = params.get("delta")
    if isinstance(delta_map, dict):
        for k, v in delta_map.items():
            vi = int(k)
            if vi not in win_vset:
                return {"error": f"Vertex v{vi} is not in open window {win['id']}"}
            local_mm[vi] = local_mm[vi] + np.array([float(x) for x in v], dtype=np.float64)
            edited_vids.add(vi)

    # 4. Exact local set {vid: [x, y, z]} in mm
    set_map = params.get("set")
    if isinstance(set_map, dict):
        for k, v in set_map.items():
            vi = int(k)
            if vi not in win_vset:
                return {"error": f"Vertex v{vi} is not in open window {win['id']}"}
            local_mm[vi] = np.array([float(x) for x in v], dtype=np.float64)
            edited_vids.add(vi)

    # 5. Planar flatten / scrape in local mm frame
    flatten_spec = params.get("flatten")
    if flatten_spec is not None and flatten_spec is not False:
        if isinstance(flatten_spec, bool):
            f_cfg = {"strength": 0.85}
        elif isinstance(flatten_spec, (int, float)):
            f_cfg = {"strength": float(flatten_spec)}
        elif isinstance(flatten_spec, dict):
            f_cfg = flatten_spec
        else:
            return {"error": "`flatten` must be bool, float, or dict"}

        explicit_vids = f_cfg.get("verts")
        if explicit_vids is not None:
            cand_vids = [int(x) for x in _parse_int_list(explicit_vids)]
            bad_fv = [vi for vi in cand_vids if vi not in win_vset]
            if bad_fv:
                return {"error": f"flatten verts not in window {win['id']}: {bad_fv[:8]}"}
            use_reg_w = False
        else:
            cand_vids = [vi for vi in win_verts if (not pin_border or vi not in border_set)]
            if not cand_vids:
                cand_vids = list(win_verts)
            use_reg_w = True

        # Optional facing filter so flatten can target only dorsal (+Z) or palmar (-Z) faces
        facing_vec = f_cfg.get("facing")
        facing_min = float(f_cfg.get("facing_min", 0.25))
        if facing_vec is not None:
            fv_n = np.array([float(x) for x in facing_vec], dtype=np.float64)
            fv_n /= max(float(np.linalg.norm(fv_n)), 1e-12)
            cand_vids = [vi for vi in cand_vids if float(np.dot(local_nrm[vi], fv_n)) >= facing_min]

        if cand_vids:
            pts_f = np.array([local_mm[vi] for vi in cand_vids], dtype=np.float64)
            if f_cfg.get("normal") is not None:
                n_pl = np.array([float(x) for x in f_cfg["normal"]], dtype=np.float64)
                n_pl /= max(float(np.linalg.norm(n_pl)), 1e-12)
            else:
                if len(pts_f) >= 3:
                    ctr_f = pts_f.mean(axis=0)
                    cov_f = (pts_f - ctr_f).T @ (pts_f - ctr_f)
                    _ev, evecs = np.linalg.eigh(cov_f)
                    n_pl = evecs[:, 0]
                    mean_n = np.mean([local_nrm[vi] for vi in cand_vids], axis=0)
                    if float(np.dot(n_pl, mean_n)) < 0.0:
                        n_pl = -n_pl
                    n_pl /= max(float(np.linalg.norm(n_pl)), 1e-12)
                else:
                    n_pl = np.array([0.0, 0.0, 1.0], dtype=np.float64)

            if f_cfg.get("offset_mm") is not None:
                d_pl = float(f_cfg["offset_mm"])
            elif f_cfg.get("center_mm") is not None:
                c_pl = np.array([float(x) for x in f_cfg["center_mm"]], dtype=np.float64)
                d_pl = float(np.dot(c_pl, n_pl))
            else:
                d_pl = float(np.mean(pts_f @ n_pl))

            strength = max(0.0, min(1.0, float(f_cfg.get("strength", 0.85))))
            side = str(f_cfg.get("side", "both")).lower().strip()
            for vi in cand_vids:
                w = (_region_weight(vi) if use_reg_w else 1.0) * strength
                if w <= 0.0:
                    continue
                signed = float(np.dot(local_mm[vi], n_pl)) - d_pl
                if side == "above" and signed <= 0.0:
                    continue
                if side == "below" and signed >= 0.0:
                    continue
                local_mm[vi] = local_mm[vi] - (w * signed) * n_pl
                edited_vids.add(vi)

    # 6. Crease / ridge polyline carving + lateral pinch in local mm frame
    crease_lines = params.get("crease_line")
    if crease_lines is not None:
        if isinstance(crease_lines, dict):
            cl_list = [crease_lines]
        elif isinstance(crease_lines, list):
            cl_list = crease_lines
        else:
            return {"error": "`crease_line` must be a dict or list of dicts"}

        for spec in cl_list:
            pts_raw = spec.get("points") or []
            if not pts_raw and spec.get("edge_path"):
                wp = [int(str(x).lstrip("vV")) for x in spec["edge_path"]]
                win_face_list = [topo["faces"][fi] for fi in win["faces"]]
                vpath = lod_pins.shortest_edge_path(V_cur, win_face_list, win_verts, wp)
                if not vpath:
                    return {"error": f"crease_line edge_path {wp} could not connect inside window {win['id']}"}
                pts_raw = [local_mm[vi].tolist() for vi in vpath]
            elif not pts_raw and spec.get("verts_path"):
                vpath = [int(str(x).lstrip("vV")) for x in spec["verts_path"]]
                bad_vp = [vi for vi in vpath if vi not in win_vset]
                if bad_vp:
                    return {"error": f"crease_line verts_path outside window {win['id']}: {bad_vp[:6]}"}
                pts_raw = [local_mm[vi].tolist() for vi in vpath]
            if not pts_raw:
                return {"error": "crease_line requires non-empty `points`, `edge_path`, or `verts_path`"}
            # Resolve optional "pin:name" waypoints inside `points`
            resolved_pts = []
            pins_cache = None
            for pt in pts_raw:
                if isinstance(pt, str):
                    pname = pt.strip()[4:] if pt.strip().startswith("pin:") else pt.strip()
                    if pins_cache is None:
                        pins_cache = lod_pins.eval_all_pins_mm(data, eval_res)
                    if pname not in pins_cache:
                        return {"error": f"crease_line waypoint pin '{pname}' not found"}
                    pm = np.array(pins_cache[pname], dtype=np.float64) / 1000.0
                    resolved_pts.append(_to_local_mm(np.array([pm]), frame)[0])
                else:
                    resolved_pts.append(np.array([float(c) for c in pt], dtype=np.float64))
            # Optional surface projection: snap waypoints onto nearest window vertices & connect via geodesic edge path!
            if bool(spec.get("project_to_surface", False)) and len(resolved_pts) >= 2 and win_verts:
                wp_vids = [min(win_verts, key=lambda vi: float(np.linalg.norm(local_mm[vi] - p_w))) for p_w in resolved_pts]
                win_face_list = [topo["faces"][fi] for fi in win["faces"]]
                vpath = lod_pins.shortest_edge_path(V_cur, win_face_list, win_verts, wp_vids)
                if vpath:
                    resolved_pts = [local_mm[vi] for vi in vpath]
                else:
                    resolved_pts = [local_mm[vi] for vi in wp_vids]
            poly = np.array(resolved_pts, dtype=np.float64)
            radius = max(1e-3, float(spec.get("radius_mm", 6.0)))
            depth = float(spec.get("depth_mm", -2.0))
            pinch = max(-0.85, min(0.85, float(spec.get("pinch", 0.35))))
            profile = str(spec.get("profile", "smooth")).lower().strip()

            n_override = spec.get("normal")
            if n_override is not None:
                n_dir = np.array([float(x) for x in n_override], dtype=np.float64)
                n_dir /= max(float(np.linalg.norm(n_dir)), 1e-12)
            else:
                n_dir = None

            facing_raw = spec.get("facing")
            if facing_raw is not None:
                f_dir = np.array([float(x) for x in facing_raw], dtype=np.float64)
                f_dir /= max(float(np.linalg.norm(f_dir)), 1e-12)
                f_min = float(spec.get("facing_min", 0.2))
            elif n_dir is not None:
                f_dir = n_dir
                f_min = float(spec.get("facing_min", 0.15))
            else:
                f_dir = None
                f_min = -1.0

            # Optional explicit vertex subset
            cl_vids = win_verts
            cl_use_rw = True
            if spec.get("verts") is not None:
                cl_vids = [int(x) for x in _parse_int_list(spec["verts"]) if int(x) in win_vset]
                cl_use_rw = False

            for vi in cl_vids:
                rw = _region_weight(vi) if cl_use_rw else 1.0
                if rw <= 0.0:
                    continue
                if f_dir is not None and float(np.dot(local_nrm[vi], f_dir)) < f_min:
                    continue
                p = local_mm[vi]
                dist, cp = _closest_point_on_polyline(p, poly)
                if dist >= radius:
                    continue
                u = dist / radius
                if profile == "sharp":
                    fall = (1.0 - u) ** 2
                else:
                    fall = (1.0 - u * u) ** 2
                w = rw * fall

                disp_n = n_dir if n_dir is not None else local_nrm[vi]
                # Tangential pinch vector toward closest point on polyline (projected perpendicular to disp_n)
                to_line = cp - p
                to_line_tan = to_line - float(np.dot(to_line, disp_n)) * disp_n
                p_new = p + (depth * w) * disp_n + (pinch * w) * to_line_tan
                local_mm[vi] = p_new
                edited_vids.add(vi)

    # 6b. Geodesic / Euclidean proportional Grab / Soft-Select Sculpt (`grab`)
    grab_spec = params.get("grab")
    if grab_spec is not None:
        grab_list = [grab_spec] if isinstance(grab_spec, dict) else (grab_spec if isinstance(grab_spec, list) else None)
        if grab_list is None:
            return {"error": "`grab` must be a dict or list of dicts"}

        for gs in grab_list:
            anchor = gs.get("anchor") if gs.get("anchor") is not None else gs.get("anchor_mm")
            radius_mm = max(0.5, float(gs.get("radius_mm", 25.0)))
            metric = str(gs.get("metric", "geodesic")).lower().strip()
            fall_kind = str(gs.get("falloff", "smooth")).lower().strip()
            space = str(gs.get("space", "local")).lower().strip()
            delta_v = gs.get("delta_mm")
            push_v = float(gs.get("push_mm", 0.0))
            sc_v = gs.get("scale")

            # Resolve anchor -> seed vertex IDs + anchor position in local mm
            if isinstance(anchor, str) and not anchor.lstrip("vV").isdigit():
                pname = anchor.strip()
                if pname.startswith("pin:"):
                    pname = pname[4:]
                pins_now = lod_pins.eval_all_pins_mm(data, eval_res)
                if pname not in pins_now:
                    return {"error": f"grab anchor pin '{pname}' not found. Available: {sorted(pins_now.keys())}"}
                pt_obj_m = np.array(pins_now[pname], dtype=np.float64) / 1000.0
                anchor_local_mm = _to_local_mm(np.array([pt_obj_m]), frame)[0]
                best_vi = min(win_verts, key=lambda vi: float(np.linalg.norm(local_mm[vi] - anchor_local_mm)))
                seed_vids = [best_vi]
            elif isinstance(anchor, (int, float)) or (isinstance(anchor, str) and anchor.lstrip("vV").isdigit()):
                aid = int(str(anchor).lstrip("vV"))
                if aid not in win_vset:
                    return {"error": f"grab anchor v{aid} is not in open window {win['id']}"}
                seed_vids = [aid]
                anchor_local_mm = local_mm[aid].copy()
            elif isinstance(anchor, (list, tuple)) and len(anchor) == 3:
                pt = np.array([float(c) for c in anchor], dtype=np.float64)
                if space == "object":
                    anchor_local_mm = _to_local_mm(np.array([pt / 1000.0]), frame)[0]
                else:
                    anchor_local_mm = pt
                # Find nearest vertex inside window as geodesic seed
                best_vi = min(win_verts, key=lambda vi: float(np.linalg.norm(local_mm[vi] - anchor_local_mm)))
                seed_vids = [best_vi]
            else:
                return {"error": "grab requires `anchor` (vertex ID, 'pin:name', or [x,y,z] mm)"}

            if delta_v is not None:
                d_arr = np.array([float(x) for x in delta_v], dtype=np.float64)
                if space == "object":
                    d_arr = _vec_to_local(np.array([d_arr]), frame)[0]
            else:
                d_arr = np.zeros(3, dtype=np.float64)

            if sc_v is not None:
                sc_arr = np.array([float(sc_v)] * 3) if isinstance(sc_v, (int, float)) else np.array([float(x) for x in sc_v])
            else:
                sc_arr = None

            facing_raw = gs.get("facing")
            if facing_raw is not None:
                f_dir = np.array([float(x) for x in facing_raw], dtype=np.float64)
                if space == "object":
                    f_dir = _vec_to_local(np.array([f_dir]), frame)[0]
                f_dir /= max(float(np.linalg.norm(f_dir)), 1e-12)
                f_min = float(gs.get("facing_min", 0.1))
            else:
                f_dir = None
                f_min = -1.0

            if metric == "geodesic":
                win_face_list = [topo["faces"][fi] for fi in win["faces"]]
                dist_map_m = lod_topo.geodesic_distances_from(V_cur, win_face_list, win_verts, seed_vids, radius_mm / 1000.0)
                cand_dists = {vi: dm * 1000.0 for vi, dm in dist_map_m.items()}
            else:
                cand_dists = {}
                for vi in win_verts:
                    d_mm = float(np.linalg.norm(local_mm[vi] - anchor_local_mm))
                    if d_mm < radius_mm:
                        cand_dists[vi] = d_mm

            for vi, d_mm in cand_dists.items():
                if pin_border and vi in border_set:
                    continue
                if f_dir is not None and float(np.dot(local_nrm[vi], f_dir)) < f_min:
                    continue
                u = min(1.0, max(0.0, d_mm / radius_mm))
                if fall_kind == "gaussian":
                    w = math.exp(-4.5 * u * u) * (1.0 - u * u)
                elif fall_kind == "sharp":
                    w = (1.0 - u) ** 2
                elif fall_kind == "dome":
                    w = math.sqrt(max(0.0, 1.0 - u * u))
                elif fall_kind == "linear":
                    w = 1.0 - u
                else:  # smooth (cubic Hermite)
                    w = 1.0 - 3.0 * u * u + 2.0 * u * u * u
                if w <= 1e-6:
                    continue
                p_cur = local_mm[vi]
                p_new = p_cur + w * d_arr
                if abs(push_v) > 1e-6:
                    p_new = p_new + local_nrm[vi] * (push_v * w)
                if sc_arr is not None:
                    p_scaled = anchor_local_mm + (p_new - anchor_local_mm) * sc_arr
                    p_new = p_new + w * (p_scaled - p_new)
                local_mm[vi] = p_new
                edited_vids.add(vi)

    # 6c. Inter-mesh clearance conforming (`conform`)
    conform_spec = params.get("conform")
    if isinstance(conform_spec, dict):
        moved_c, c_err = lod_multi.apply_conform_to_window(
            obj, win_verts, border_set, pin_border, frame, local_mm,
            _to_local_mm, _from_local_mm, conform_spec,
        )
        if c_err:
            return {"error": c_err}
        if moved_c:
            edited_vids.update(moved_c)

    # 7. Optional Laplacian smooth passes inside window (always pins border if present)
    smooth_iters = max(0, int(params.get("smooth_iters", 0)))
    smooth_factor = float(params.get("smooth_factor", 0.5))
    relax_iters = max(0, int(params.get("relax_iters", 0)))
    relax_factor = float(params.get("relax_factor", 0.5))
    if smooth_iters > 0 or relax_iters > 0:
        adj = {vi: set() for vi in win_verts}
        for fi in win["faces"]:
            f = topo["faces"][fi]
            m = len(f)
            for c in range(m):
                a, b = int(f[c]), int(f[(c + 1) % m])
                if a in adj and b in adj:
                    adj[a].add(b)
                    adj[b].add(a)
        for _ in range(smooth_iters):
            nxt = {}
            for vi in win_verts:
                if pin_border and vi in border_set:
                    continue
                nbs = adj.get(vi)
                if not nbs:
                    continue
                avg = sum((local_mm[nb] for nb in nbs), np.zeros(3)) / len(nbs)
                nxt[vi] = local_mm[vi] + smooth_factor * (avg - local_mm[vi])
            for vi, p in nxt.items():
                local_mm[vi] = p
                edited_vids.add(vi)
        # Volume-preserving tangential relaxation (fixes stretched quads without shrinking form!)
        for _ in range(relax_iters):
            nxt = {}
            for vi in win_verts:
                if pin_border and vi in border_set:
                    continue
                nbs = adj.get(vi)
                if not nbs:
                    continue
                avg = sum((local_mm[nb] for nb in nbs), np.zeros(3)) / len(nbs)
                disp = avg - local_mm[vi]
                n = local_nrm[vi]
                tan_disp = disp - float(np.dot(disp, n)) * n
                nxt[vi] = local_mm[vi] + relax_factor * tan_disp
            for vi, p in nxt.items():
                local_mm[vi] = p
                edited_vids.add(vi)

    # 8. Semi-sharp Catmull-Clark edge crease edits (`creases`, `creases_path`, and/or `crease_border`)
    creases_param = params.get("creases")
    creases_path_param = params.get("creases_path")
    crease_border = params.get("crease_border")
    creased_count = 0
    if creases_param is not None or creases_path_param is not None or crease_border is not None:
        edge_to_idx = topo.get("edge_to_idx") or {}
        lvl_creases = data.setdefault("creases", {}).setdefault(str(lvl), {})

        if creases_path_param is not None:
            cp_list = [creases_path_param] if isinstance(creases_path_param, dict) else list(creases_path_param)
            win_face_list = [topo["faces"][fi] for fi in win["faces"]]
            for cp_spec in cp_list:
                wp = [int(str(x).lstrip("vV")) for x in (cp_spec.get("edge_path") or cp_spec.get("verts") or [])]
                sval = max(0.0, float(cp_spec.get("sharpness", 1.5)))
                if len(wp) < 2:
                    return {"error": "creases_path requires `edge_path` with >= 2 vertex IDs"}
                vpath = lod_pins.shortest_edge_path(V_cur, win_face_list, win_verts, wp)
                if not vpath:
                    return {"error": f"creases_path {wp} could not connect inside window {win['id']}"}
                for idx_p in range(len(vpath) - 1):
                    a, b = vpath[idx_p], vpath[idx_p + 1]
                    ek = (a, b) if a < b else (b, a)
                    if ek in edge_to_idx:
                        ks = f"{ek[0]},{ek[1]}"
                        if sval <= 1e-6:
                            lvl_creases.pop(ks, None)
                        else:
                            lvl_creases[ks] = round(sval, 4)
                        creased_count += 1

        if crease_border is not None:
            cb_val = max(0.0, float(crease_border))
            for fi in win["faces"]:
                f = topo["faces"][fi]
                m = len(f)
                for c in range(m):
                    a, b = int(f[c]), int(f[(c + 1) % m])
                    if a in border_set and b in border_set:
                        ek = (a, b) if a < b else (b, a)
                        if ek in edge_to_idx:
                            ks = f"{ek[0]},{ek[1]}"
                            if cb_val <= 1e-6:
                                lvl_creases.pop(ks, None)
                            else:
                                lvl_creases[ks] = round(cb_val, 4)
                            creased_count += 1

        if creases_param is not None:
            pairs = []
            if isinstance(creases_param, dict):
                for k, v in creases_param.items():
                    pairs.append((_parse_edge_key(k), float(v)))
            elif isinstance(creases_param, list):
                for item in creases_param:
                    pairs.append((_parse_edge_key((item[0], item[1])), float(item[2])))
            else:
                return {"error": "`creases` must be a dict {'a,b': sharpness} or list [[a, b, sharpness], ...]"}

            for (a, b), sval in pairs:
                if a not in win_vset or b not in win_vset:
                    return {"error": f"Edge ({a},{b}) is not inside open window {win['id']}"}
                if (a, b) not in edge_to_idx:
                    return {"error": f"Edge ({a},{b}) does not exist at L{lvl}"}
                ks = f"{a},{b}"
                if sval <= 1e-6:
                    lvl_creases.pop(ks, None)
                else:
                    lvl_creases[ks] = round(float(sval), 4)
                creased_count += 1

    # 8b. Optional multires delta hygiene (`clear_deltas` or `damp_deltas` on finer levels inside window)
    clear_deltas = bool(params.get("clear_deltas", False))
    damp_deltas = params.get("damp_deltas")
    damped_count = 0
    if clear_deltas or damp_deltas is not None:
        factor = 0.0 if clear_deltas else max(0.0, min(1.0, float(damp_deltas)))
        cur_fset = set(win["faces"])
        topos = eval_res["topo"]
        for fine_l in range(max(1, lvl), int(data["max_level"]) + 1):
            if fine_l > lvl:
                pf = topos[fine_l]["parent_faces"]
                cur_fset = {cfi for cfi, pfi in enumerate(pf) if pfi in cur_fset}
            fine_faces = topos[fine_l]["faces"]
            fine_vids = {int(vi) for fi in cur_fset for vi in fine_faces[fi]}
            ld = (data.get("deltas") or {}).get(str(fine_l))
            if ld:
                for vi in fine_vids:
                    ks = str(vi)
                    if ks in ld:
                        if factor <= 1e-6:
                            ld.pop(ks, None)
                        else:
                            ld[ks] = [round(c * factor, 6) for c in ld[ks]]
                        damped_count += 1

    _edit_keys = (
        "set", "delta", "push", "translate", "scale", "rotate_deg", "flatten",
        "crease_line", "grab", "conform", "smooth_iters", "relax_iters",
        "creases", "creases_path", "crease_border", "clear_deltas", "damp_deltas",
    )
    if not edited_vids and creased_count == 0 and damped_count == 0:
        if any(params.get(k) not in (None, False, 0, "", [], {}) for k in _edit_keys):
            dl = int(data.get("display_level", data["max_level"]))
            return {
                "success": True,
                "window_id": win["id"],
                "object": obj.name,
                "level": lvl,
                "propagated_to": int(data["max_level"]),
                "display_level": dl,
                "moved_verts": 0,
                "creased_edges": 0,
                "max_delta_mm": 0.0,
                "display_verts": len(eval_res["V"][dl]),
                "display_faces": len(eval_res["topo"][dl]["faces"]),
                "note": "no vertices needed adjustment",
                "status_focus": obj.name,
            }
        return {"error": "No edits specified (provide set, delta, push, translate, scale, rotate_deg, flatten, crease_line, grab, conform, smooth_iters, relax_iters, creases, creases_path, crease_border, clear_deltas, or damp_deltas)"}

    # Convert edited window verts back to object space
    for vi in edited_vids:
        V_cur[vi] = _from_local_mm(np.array([local_mm[vi]]), frame)[0]

    # Optional object-space mirror across X=0:
    # - Single symmetric mesh: sparse KDTree (fast at L2/L3!) or topological BFS at L0
    # - Single-sided _L/_R twin object with sibling _R/_L object: auto-mirrors partner object!
    mirrored_partner = None
    want_mirror = bool(params.get("mirror_x", False))
    partner_obj = None
    if want_mirror:
        xs_all = V_before[:, 0]
        is_one_sided = (float(xs_all.min()) > -0.002) or (float(xs_all.max()) < 0.002)
        if is_one_sided and (obj.name.endswith("_L") or obj.name.endswith("_R")):
            pname = (obj.name[:-2] + "_R") if obj.name.endswith("_L") else (obj.name[:-2] + "_L")
            cand = bpy.data.objects.get(pname)
            if cand is not None and cand.type == 'MESH' and _load_lod(cand) is not None:
                partner_obj = cand

    if want_mirror and partner_obj is None:
        if lvl == 0 or len(edited_vids) >= len(V_before) // 4:
            mmap = lod_topo.build_mirror_map(V_before, faces=topo["faces"] if lvl == 0 else None)
        else:
            # Sparse KDTree mirror lookup ONLY for edited_vids (+ creased verts) -> 20x faster at L3!
            n_v_all = len(V_before)
            span_m = float(np.linalg.norm(V_before.max(axis=0) - V_before.min(axis=0)))
            tol_m = max(0.001, span_m * 0.008)
            ctr_tol = min(tol_m * 0.5, 0.0005)
            kd_m = KDTree(n_v_all)
            for i_v in range(n_v_all):
                p_v = V_before[i_v]
                kd_m.insert((float(p_v[0]), float(p_v[1]), float(p_v[2])), i_v)
            kd_m.balance()
            query_vids = set(edited_vids)
            if creased_count > 0:
                query_vids.update(win_vset)
            mmap = {}
            claimed = set()
            cands = []
            for vi in query_vids:
                p_v = V_before[vi]
                if abs(float(p_v[0])) <= ctr_tol:
                    mmap[vi] = vi
                    claimed.add(vi)
                    continue
                _co, j_v, dist = kd_m.find((-float(p_v[0]), float(p_v[1]), float(p_v[2])))
                if j_v is not None and dist <= tol_m:
                    cands.append((dist, vi, int(j_v)))
            cands.sort(key=lambda x: x[0])
            for _d, vi, j_v in cands:
                if vi not in mmap and j_v not in claimed:
                    mmap[vi] = j_v
                    claimed.add(j_v)

        for vi in list(edited_vids):
            twin = mmap.get(vi)
            if twin is None:
                continue
            p_new = V_cur[vi]
            if twin == vi:
                # Centerline vertex: keep on X=0 plane
                V_cur[vi, 0] = 0.0
            else:
                V_cur[twin] = np.array([-p_new[0], p_new[1], p_new[2]])
                edited_vids.add(twin)
        # Also mirror any creases set in this call
        if creased_count > 0:
            edge_to_idx = topo.get("edge_to_idx") or {}
            lvl_creases = data.setdefault("creases", {}).setdefault(str(lvl), {})
            for ks, sval in list(lvl_creases.items()):
                a, b = _parse_edge_key(ks)
                if a in win_vset and b in win_vset:
                    ma, mb = mmap.get(a), mmap.get(b)
                    if ma is not None and mb is not None and ma != mb:
                        ek = (ma, mb) if ma < mb else (mb, ma)
                        if ek in edge_to_idx:
                            lvl_creases[f"{ek[0]},{ek[1]}"] = sval

    # Commit back into LOD representation (L0 v0 directly, or L>=1 tangent-frame deltas!)
    max_move_mm = 0.0
    if edited_vids:
        if lvl == 0:
            for vi in edited_vids:
                d_mm = float(np.linalg.norm(V_cur[vi] - V_before[vi])) * 1000.0
                if d_mm > max_move_mm:
                    max_move_mm = d_mm
                data["v0"][vi] = [round(float(V_cur[vi, 0]), 6), round(float(V_cur[vi, 1]), 6), round(float(V_cur[vi, 2]), 6)]
        else:
            v_hat = eval_res["V_base"][lvl]
            T1, T2, N_f, scale_f = eval_res["frames"][lvl]
            lvl_key = str(lvl)
            lvl_deltas = data.setdefault("deltas", {}).setdefault(lvl_key, {})
            for vi in edited_vids:
                d_mm = float(np.linalg.norm(V_cur[vi] - V_before[vi])) * 1000.0
                if d_mm > max_move_mm:
                    max_move_mm = d_mm
                diff = V_cur[vi] - v_hat[vi]
                s = float(scale_f[vi])
                du = float(np.dot(diff, T1[vi])) / s
                dv = float(np.dot(diff, T2[vi])) / s
                dn = float(np.dot(diff, N_f[vi])) / s
                if abs(du) + abs(dv) + abs(dn) < 1e-8:
                    lvl_deltas.pop(str(vi), None)
                else:
                    lvl_deltas[str(vi)] = [round(du, 6), round(dv, 6), round(dn, 6)]

    dl_before = int(data.get("display_level", data["max_level"]))
    V_disp_before = eval_res["V"][dl_before].copy()
    new_eval = _sync_blender_mesh(obj, data)
    dl = int(data["display_level"])

    if partner_obj is not None:
        mirrored_partner = lod_multi.mirror_partner_lod(
            obj, data, new_eval, partner_obj, _load_lod, _evaluate_pyramid, _sync_blender_mesh
        )

    # Optional multi-object delta-field propagation (hair, lashes, clothes, eyeballs follow Body edits!)
    followed = []
    prop_spec = params.get("propagate_to")
    rigid_spec = params.get("rigid_follow")
    if edited_vids and (prop_spec or rigid_spec):
        follow_rad = float(params.get("follow_radius_mm", 85.0))
        followed = lod_multi.propagate_delta_field(
            obj, V_disp_before, new_eval["V"][dl],
            prop_spec, rigid_spec, follow_rad,
            _load_lod, _sync_blender_mesh,
        )

    out_res = {
        "success": True,
        "window_id": win["id"],
        "object": obj.name,
        "level": lvl,
        "propagated_to": int(data["max_level"]),
        "display_level": dl,
        "moved_verts": len(edited_vids),
        "creased_edges": creased_count,
        "max_delta_mm": round(max_move_mm, 2),
        "display_verts": len(new_eval["V"][dl]),
        "display_faces": len(new_eval["topo"][dl]["faces"]),
        "status_focus": obj.name,
    }
    if mirrored_partner:
        out_res["mirrored_partner"] = mirrored_partner
    if followed:
        out_res["followed_objects"] = followed
    return out_res


def lod_status(params=None):
    """Report LOD pyramid summary, regions/tags, stored deltas, creases, and open window stack."""
    params = params or {}
    obj, err = _resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = _load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}
    eval_res = _evaluate_pyramid(data)
    max_level = int(data["max_level"])
    levels = []
    for i in range(max_level + 1):
        nd = len((data.get("deltas") or {}).get(str(i), {})) if i > 0 else len(data["v0"])
        nc = len((data.get("creases") or {}).get(str(i), {}))
        levels.append({
            "level": i,
            "verts": len(eval_res["V"][i]),
            "faces": len(eval_res["topo"][i]["faces"]),
            "stored_deltas": nd if i > 0 else None,
            "stored_creases": nc if nc > 0 else None,
        })
    stack_info = [
        {"id": wid, "object": _WINDOWS[wid]["object"], "level": _WINDOWS[wid]["level"], "scope": _WINDOWS[wid]["scope"], "verts": len(_WINDOWS[wid]["verts"])}
        for wid in _STACK if wid in _WINDOWS
    ]
    return {
        "success": True,
        "object": obj.name,
        "max_level": max_level,
        "display_level": int(data["display_level"]),
        "levels": levels,
        "tags": _all_tag_names(data),
        "window_stack": stack_info,
    }


def lod_reset(params=None):
    reset()
    return {"success": True, "reset": True}


def get_window_render_spec(window_id=None):
    """Internal helper for `inspect_render.lod_focus_sheet`: returns world-space
    mesh/patch/frame geometry of the active LOD window."""
    win, err = _get_active_window(window_id)
    if err:
        return None, err
    obj = bpy.data.objects.get(win["object"])
    if obj is None:
        return None, f"Object '{win['object']}' not found"
    data = _load_lod(obj)
    if data is None:
        return None, f"Object '{obj.name}' has no LOD stack"

    eval_res = _evaluate_pyramid(data)
    lvl = win["level"]
    V_lvl = eval_res["V"][lvl]
    faces_lvl = eval_res["topo"][lvl]["faces"]
    dl = int(data["display_level"])
    V_disp = eval_res["V"][dl]
    faces_disp = eval_res["topo"][dl]["faces"]

    # Map active window faces down to display_level faces if dl > lvl
    disp_highlight = set(win["faces"])
    if dl > lvl:
        for step_lvl in range(lvl + 1, dl + 1):
            pf = eval_res["topo"][step_lvl]["parent_faces"]
            disp_highlight = {cfi for cfi, pfi in enumerate(pf) if pfi in disp_highlight}
    elif dl < lvl:
        # Map upward to parent faces
        for step_lvl in range(lvl, dl, -1):
            pf = eval_res["topo"][step_lvl]["parent_faces"]
            disp_highlight = {pf[fi] for fi in disp_highlight}

    return {
        "window": win,
        "object": obj,
        "level": lvl,
        "display_level": dl,
        "V_lvl": V_lvl,
        "faces_lvl": faces_lvl,
        "win_faces_lvl": win["faces"],
        "win_verts_lvl": win["verts"],
        "V_disp": V_disp,
        "faces_disp": faces_disp,
        "highlight_disp_faces": sorted(disp_highlight),
        "frame": win["frame"],
        "pins_mm": lod_pins.eval_all_pins_mm(data, eval_res),
    }, None


def lod_pin(params):
    return lod_pins.lod_pin(params, _resolve_obj, _load_lod, _save_lod, _evaluate_pyramid)


def lod_measure(params):
    return lod_pins.lod_measure(params, _resolve_obj, _load_lod, _evaluate_pyramid)


def lod_loops(params):
    return lod_pins.lod_loops(params, _resolve_obj, _load_lod, _evaluate_pyramid)


def lod_diagnose(params):
    return lod_multi.lod_diagnose(params, _resolve_obj, _load_lod, _evaluate_pyramid)


def lod_create_strand(params):
    return lod_multi.lod_create_strand(params, _sync_blender_mesh)


def lod_extract_shell(params):
    return lod_multi.lod_extract_shell(params, _resolve_obj, _load_lod, _evaluate_pyramid, _faces_for_tag, _sync_blender_mesh)


def lod_material(params):
    return lod_multi.lod_material(params, _resolve_obj, _load_lod, _evaluate_pyramid, _faces_for_tag)


def lod_loft(params):
    return lod_topo.lod_loft(params, _sync_blender_mesh)


def lod_inset(params):
    return lod_topo.lod_inset(params, _resolve_obj, _load_lod, _sync_blender_mesh, _parse_int_list)


def lod_loop_cut(params):
    return lod_topo.lod_loop_cut(params, _resolve_obj, _load_lod, _sync_blender_mesh)


def lod_delete_faces(params):
    return lod_topo.lod_delete_faces(params, _resolve_obj, _load_lod, _sync_blender_mesh, _parse_int_list)


def lod_bridge(params):
    return lod_topo.lod_bridge(params, _resolve_obj, _load_lod, _sync_blender_mesh, _parse_int_list)


def lod_symmetrize(params):
    return lod_topo.lod_symmetrize(params, _resolve_obj, _load_lod, _evaluate_pyramid, _sync_blender_mesh)


def lod_profile(params):
    return lod_topo.lod_profile(params, _resolve_obj, _load_lod, _evaluate_pyramid)


TOOLS = {
    "lod_init": lod_init,
    "lod_create_box": lod_create_box,
    "lod_loft": lod_loft,
    "lod_branch": lod_branch,
    "lod_inset": lod_inset,
    "lod_loop_cut": lod_loop_cut,
    "lod_delete_faces": lod_delete_faces,
    "lod_bridge": lod_bridge,
    "lod_symmetrize": lod_symmetrize,
    "lod_from_skeleton": lod_from_skeleton,
    "lod_tag": lod_tag,
    "lod_set_level": lod_set_level,
    "lod_open": lod_open,
    "lod_zoom": lod_zoom,
    "lod_up": lod_up,
    "lod_read": lod_read,
    "lod_edit": lod_edit,
    "lod_profile": lod_profile,
    "lod_pin": lod_pin,
    "lod_measure": lod_measure,
    "lod_loops": lod_loops,
    "lod_diagnose": lod_diagnose,
    "lod_create_strand": lod_create_strand,
    "lod_extract_shell": lod_extract_shell,
    "lod_material": lod_material,
    "lod_status": lod_status,
    "lod_reset": lod_reset,
}
