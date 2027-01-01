"""Persistent Barycentric Surface Landmarks (Pins), Geodesic Edge Paths, and Loop Tracing.

Pins ride seamlessly on the multiresolution surface across ALL LOD edits (L0..L4),
enabling dead-reckoning-free spatial addressing, anatomical proportion auditing,
visual callout overlays, and landmark-anchored geodesic sculpting.
"""

import heapq
import math

import numpy as np
from mathutils.kdtree import KDTree


# ── Geodesic Shortest Edge Path on Active LOD Mesh ───────────────────────────

def shortest_edge_path(V, faces, win_verts, waypoints):
    """Compute shortest connected mesh-edge vertex sequence connecting `waypoints` inside `win_verts`.

    Returns list of vertex IDs [v0, v1, ..., vk] where every consecutive pair shares a mesh edge.
    """
    if len(waypoints) < 2:
        return [int(v) for v in waypoints]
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

    full_path = []
    for idx in range(len(waypoints) - 1):
        src = int(waypoints[idx])
        dst = int(waypoints[idx + 1])
        if src == dst:
            if not full_path:
                full_path.append(src)
            continue
        dist = {src: 0.0}
        prev = {}
        pq = [(0.0, src)]
        found = False
        while pq:
            d, u = heapq.heappop(pq)
            if u == dst:
                found = True
                break
            if d > dist.get(u, float("inf")) + 1e-12:
                continue
            for nb, w in adj.get(u, ()):
                nd = d + w
                if nd < dist.get(nb, float("inf")):
                    dist[nb] = nd
                    prev[nb] = u
                    heapq.heappush(pq, (nd, nb))
        if not found:
            return None
        seg = []
        cur = dst
        while cur != src:
            seg.append(cur)
            cur = prev[cur]
        seg.append(src)
        seg.reverse()
        if full_path:
            full_path.extend(seg[1:])
        else:
            full_path.extend(seg)
    return full_path


# ── Topological Quad Edge-Loop Tracer ────────────────────────────────────────

def trace_edge_loop(faces, v1, v2):
    """Trace a quad edge loop (collinear continuation across valence-4 vertices) from edge (v1, v2).

    Returns (ordered_verts, closed_bool, touching_face_ids).
    """
    v1, v2 = int(v1), int(v2)
    # Build vertex -> incident faces and edge -> incident faces
    v_faces = {}
    e_faces = {}
    for fi, f in enumerate(faces):
        m = len(f)
        for c in range(m):
            a, b = int(f[c]), int(f[(c + 1) % m])
            v_faces.setdefault(a, []).append(fi)
            ek = (a, b) if a < b else (b, a)
            e_faces.setdefault(ek, []).append(fi)

    ek0 = (v1, v2) if v1 < v2 else (v2, v1)
    if ek0 not in e_faces:
        return None, False, []

    def _next_vert(prev_v, cur_v):
        inc = v_faces.get(cur_v, [])
        # Collect all edges incident to cur_v
        adj_verts = {}
        for fi in inc:
            f = faces[fi]
            m = len(f)
            idx = list(f).index(cur_v)
            vn = int(f[(idx + 1) % m])
            vp = int(f[(idx - 1) % m])
            adj_verts.setdefault(vn, set()).add(fi)
            adj_verts.setdefault(vp, set()).add(fi)
        if len(adj_verts) != 4:
            # Boundary valence-3 continuation check
            if len(adj_verts) == 3 and len(inc) == 2:
                prev_fs = adj_verts.get(prev_v, set())
                cands = [nb for nb, fs in adj_verts.items() if nb != prev_v and not (fs & prev_fs)]
                return cands[0] if len(cands) == 1 else None
            return None
        prev_fs = adj_verts.get(prev_v, set())
        # Opposite edge at a valence-4 vertex shares NO faces with (prev_v, cur_v)!
        for nb, fs in adj_verts.items():
            if nb != prev_v and not (fs & prev_fs):
                return nb
        return None

    def _walk(a, b, limit=2000):
        chain = [a, b]
        visited_edges = {(a, b) if a < b else (b, a)}
        for _ in range(limit):
            nxt = _next_vert(chain[-2], chain[-1])
            if nxt is None:
                return chain, False
            if nxt == chain[0]:
                return chain, True
            ek = (chain[-1], nxt) if chain[-1] < nxt else (nxt, chain[-1])
            if ek in visited_edges:
                return chain, False
            visited_edges.add(ek)
            chain.append(nxt)
        return chain, False

    fwd, closed = _walk(v1, v2)
    if closed:
        ordered = fwd
    else:
        bwd, _ = _walk(v2, v1)
        # bwd starts with [v2, v1, ...], reverse tail before v1
        ordered = list(reversed(bwd[2:])) + fwd

    # Collect all faces touching any edge in this loop
    touching = set()
    n = len(ordered)
    edge_count = n if closed else (n - 1)
    for i in range(edge_count):
        a = ordered[i]
        b = ordered[(i + 1) % n]
        ek = (a, b) if a < b else (b, a)
        touching.update(e_faces.get(ek, ()))
    return ordered, closed, sorted(touching)


# ── Persistent Surface Landmarks (Pins) ──────────────────────────────────────

def _project_point_onto_face_weights(pt, face_pts):
    """Return (dist, weights) for closest point on convex polygon `face_pts` (m x 3)."""
    m = len(face_pts)
    # Triangulate fan from vertex 0 and find closest triangle barycentric coords
    best_d2 = float("inf")
    best_w = None
    p0 = face_pts[0]
    for k in range(1, m - 1):
        p1, p2 = face_pts[k], face_pts[k + 1]
        ab = p1 - p0
        ac = p2 - p0
        ap = pt - p0
        d1 = float(np.dot(ab, ap))
        d2 = float(np.dot(ac, ap))
        if d1 <= 0.0 and d2 <= 0.0:
            u, v = 0.0, 0.0
        else:
            bp = pt - p1
            d3 = float(np.dot(ab, bp))
            d4 = float(np.dot(ac, bp))
            if d3 >= 0.0 and d4 <= d3:
                u, v = 1.0, 0.0
            else:
                vc = d1 * d4 - d3 * d2
                if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
                    u = d1 / max(d1 - d3, 1e-12)
                    v = 0.0
                else:
                    cp = pt - p2
                    d5 = float(np.dot(ab, cp))
                    d6 = float(np.dot(ac, cp))
                    if d6 >= 0.0 and d5 <= d6:
                        u, v = 0.0, 1.0
                    else:
                        vb = d5 * d2 - d1 * d6
                        if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
                            u = 0.0
                            v = d2 / max(d2 - d6, 1e-12)
                        else:
                            va = d3 * d6 - d5 * d4
                            if va <= 0.0 and (d4 - d3) >= 0.0 and (d5 - d6) >= 0.0:
                                w_e = (d4 - d3) / max((d4 - d3) + (d5 - d6), 1e-12)
                                u, v = 1.0 - w_e, w_e
                            else:
                                denom = 1.0 / max(va + vb + vc, 1e-12)
                                u = vb * denom
                                v = vc * denom
        w0 = max(0.0, 1.0 - u - v)
        cp_pt = w0 * p0 + u * p1 + v * p2
        d2_val = float(np.dot(pt - cp_pt, pt - cp_pt))
        if d2_val < best_d2:
            best_d2 = d2_val
            w = [0.0] * m
            w[0] = w0
            w[k] = u
            w[k + 1] = v
            best_w = w
    return math.sqrt(best_d2), best_w


def _bind_pin_at_point(eval_res, lvl, pt_m):
    """Snap 3D point `pt_m` (meters) onto nearest face at `lvl` and return persistent pin dict."""
    V = eval_res["V"][lvl]
    topo = eval_res["topo"][lvl]
    faces = topo["faces"]

    # Build fast KDTree on face centroids, test top-16 nearest faces exactly
    n_f = len(faces)
    kd = KDTree(n_f)
    for fi, f in enumerate(faces):
        c = V[list(f)].mean(axis=0)
        kd.insert((float(c[0]), float(c[1]), float(c[2])), fi)
    kd.balance()

    cands = kd.find_n((float(pt_m[0]), float(pt_m[1]), float(pt_m[2])), min(24, n_f))
    best_d = float("inf")
    best_fi = 0
    best_w = None
    for _co, fi, _cd in cands:
        fpts = V[list(faces[fi])]
        d, w = _project_point_onto_face_weights(pt_m, fpts)
        if d < best_d:
            best_d = d
            best_fi = int(fi)
            best_w = w

    return {
        "level": int(lvl),
        "face": int(best_fi),
        "weights": [round(float(x), 6) for x in best_w],
        "root_f0": int(topo["root_faces"][best_fi]),
        "snap_dist_mm": round(best_d * 1000.0, 2),
    }


def eval_pin_pos_m(eval_res, pin_rec):
    """Evaluate a pin's live 3D object-space position (meters) and normal on the current mesh."""
    max_lvl = len(eval_res["V"]) - 1
    if "vert" in pin_rec and pin_rec["vert"] is not None:
        lvl = min(int(pin_rec.get("level", 0)), max_lvl)
        vi = int(pin_rec["vert"])
        V = eval_res["V"][lvl]
        if 0 <= vi < len(V):
            return V[vi].copy()
        return None
    lvl = min(int(pin_rec.get("level", 0)), max_lvl)
    fi = int(pin_rec["face"])
    topo = eval_res["topo"][lvl]
    faces = topo["faces"]
    if fi < 0 or fi >= len(faces):
        return None
    V = eval_res["V"][lvl]
    f = faces[fi]
    w = pin_rec["weights"]
    if len(w) != len(f):
        return V[list(f)].mean(axis=0)
    pos = np.zeros(3, dtype=np.float64)
    for vi, wi in zip(f, w):
        pos += float(wi) * V[int(vi)]
    return pos


def eval_all_pins_mm(data, eval_res):
    """Return dict {pin_name: [x_mm, y_mm, z_mm]} for all stored pins."""
    pins = data.get("pins") or {}
    out = {}
    for pname, rec in pins.items():
        p = eval_pin_pos_m(eval_res, rec)
        if p is not None:
            out[pname] = [round(float(c) * 1000.0, 2) for c in p]
    return out


def lod_pin(params, resolve_obj, load_lod, save_lod, eval_fn):
    """Manage persistent barycentric surface landmarks (set / list / delete / clear)."""
    obj, err = resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    action = str(params.get("action", "list")).lower().strip()
    eval_res = eval_fn(data)
    pins_store = data.setdefault("pins", {})
    max_lvl = int(data["max_level"])
    disp_lvl = int(data.get("display_level", max_lvl))

    if action == "clear":
        n_old = len(pins_store)
        pins_store.clear()
        save_lod(obj, data)
        return {"success": True, "object": obj.name, "cleared": n_old}

    if action == "delete":
        names = params.get("names") or ([params.get("name")] if params.get("name") else [])
        if isinstance(names, str):
            names = [s.strip() for s in names.split(",") if s.strip()]
        removed = [n for n in names if pins_store.pop(n, None) is not None]
        save_lod(obj, data)
        return {"success": True, "object": obj.name, "removed": removed, "remaining": len(pins_store)}

    if action == "auto_strand":
        V_d = eval_res["V"][disp_lvl]
        if len(V_d) == 0:
            return {"error": f"Object '{obj.name}' has no vertices"}
        # Root = highest Z, Tip = lowest Z, Mid = closest vertex to midpoint Z
        idx_top = int(np.argmax(V_d[:, 2]))
        idx_bot = int(np.argmin(V_d[:, 2]))
        z_mid = 0.5 * (float(V_d[idx_top, 2]) + float(V_d[idx_bot, 2]))
        idx_mid = int(np.argmin(np.abs(V_d[:, 2] - z_mid)))
        added = {}
        for pname, p_m in (("root", V_d[idx_top]), ("mid", V_d[idx_mid]), ("tip", V_d[idx_bot])):
            rec = _bind_pin_at_point(eval_res, disp_lvl, p_m)
            pins_store[pname] = rec
            p_eval = eval_pin_pos_m(eval_res, rec)
            added[pname] = [round(float(c) * 1000.0, 2) for c in p_eval]
        save_lod(obj, data)
        return {"success": True, "object": obj.name, "added": added, "total_pins": len(pins_store)}

    if action == "set":
        specs = params.get("pins")
        if specs is None:
            # Single-pin convenience form
            if not params.get("name"):
                return {"error": "pin set requires `pins` list/dict or `name` + (`pos_mm` or `vert`)"}
            specs = [{
                "name": params["name"],
                "pos_mm": params.get("pos_mm"),
                "vert": params.get("vert"),
                "level": params.get("level"),
                "mirror_x": params.get("mirror_x", False),
            }]
        elif isinstance(specs, dict):
            if "name" in specs:
                specs = [specs]
            else:
                # Natural {pin_name: [x,y,z] | {"pos_mm": ...}} dict matching `list` output!
                norm = []
                for k_name, v_spec in specs.items():
                    if isinstance(v_spec, (list, tuple)) and len(v_spec) == 3:
                        norm.append({"name": str(k_name), "pos_mm": list(v_spec)})
                    elif isinstance(v_spec, dict):
                        item = dict(v_spec)
                        item.setdefault("name", str(k_name))
                        norm.append(item)
                specs = norm

        added = {}
        for sp in specs:
            pname = str(sp["name"]).strip()
            if not pname:
                continue
            plvl = disp_lvl if sp.get("level") is None else max(0, min(max_lvl, int(sp["level"])))
            mir = bool(sp.get("mirror_x", params.get("mirror_x", False)))

            if sp.get("vert") is not None:
                vi = int(sp["vert"])
                V_p = eval_res["V"][plvl]
                if vi < 0 or vi >= len(V_p):
                    return {"error": f"Pin '{pname}': vertex {vi} out of range at L{plvl}"}
                pt_m = V_p[vi]
                rec = {"level": plvl, "vert": vi}
            elif sp.get("pos_mm") is not None:
                pt_m = np.array([float(c) / 1000.0 for c in sp["pos_mm"]], dtype=np.float64)
                rec = _bind_pin_at_point(eval_res, plvl, pt_m)
            else:
                return {"error": f"Pin '{pname}' requires `pos_mm` or `vert`"}

            pins_store[pname] = rec
            p_eval = eval_pin_pos_m(eval_res, rec)
            added[pname] = [round(float(c) * 1000.0, 2) for c in p_eval]

            if mir and abs(float(p_eval[0])) > 0.002:
                if pname.endswith("_L"):
                    mname = pname[:-2] + "_R"
                elif pname.endswith("_R"):
                    mname = pname[:-2] + "_L"
                else:
                    mname = pname + "_mirror"
                mir_pt = np.array([-float(p_eval[0]), float(p_eval[1]), float(p_eval[2])], dtype=np.float64)
                mrec = _bind_pin_at_point(eval_res, plvl, mir_pt)
                pins_store[mname] = mrec
                mp_eval = eval_pin_pos_m(eval_res, mrec)
                added[mname] = [round(float(c) * 1000.0, 2) for c in mp_eval]

        save_lod(obj, data)
        return {
            "success": True,
            "object": obj.name,
            "added": added,
            "total_pins": len(pins_store),
        }

    # Default: list
    return {
        "success": True,
        "object": obj.name,
        "pins": eval_all_pins_mm(data, eval_res),
    }


def lod_measure(params, resolve_obj, load_lod, eval_fn):
    """Report anatomical landmark coordinates, pairwise distances/ratios, and L/R symmetry."""
    obj, err = resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    eval_res = eval_fn(data)
    dl = int(data.get("display_level", data["max_level"]))
    V_mm = eval_res["V"][dl] * 1000.0
    lo, hi = V_mm.min(axis=0), V_mm.max(axis=0)
    span = hi - lo
    head_h = float(params.get("head_h_mm", 240.0))

    pins_mm = eval_all_pins_mm(data, eval_res)

    # Auto-compute L/R symmetry deltas for every *_L / *_R pair
    symmetry = {}
    for nm, pL in sorted(pins_mm.items()):
        if nm.endswith("_L"):
            rnm = nm[:-2] + "_R"
            if rnm in pins_mm:
                pR = pins_mm[rnm]
                err_mm = math.sqrt((pL[0] + pR[0]) ** 2 + (pL[1] - pR[1]) ** 2 + (pL[2] - pR[2]) ** 2)
                width_mm = abs(pL[0] - pR[0])
                symmetry[nm[:-2]] = {
                    "span_x_mm": round(width_mm, 2),
                    "span_heads": round(width_mm / max(head_h, 1.0), 3),
                    "asym_mm": round(err_mm, 2),
                    "z_mm": round(0.5 * (pL[2] + pR[2]), 1),
                }

    # Explicit pairwise measurements
    pairs_out = []
    for pair in (params.get("pairs") or []):
        if len(pair) != 2:
            continue
        a, b = str(pair[0]), str(pair[1])
        if a in pins_mm and b in pins_mm:
            pa, pb = np.array(pins_mm[a]), np.array(pins_mm[b])
            d = float(np.linalg.norm(pb - pa))
            pairs_out.append({
                "a": a, "b": b,
                "dist_mm": round(d, 2),
                "heads": round(d / max(head_h, 1.0), 3),
                "delta_mm": [round(float(x), 2) for x in (pb - pa)],
            })

    return {
        "success": True,
        "object": obj.name,
        "level": dl,
        "head_h_mm": head_h,
        "bounds_mm": {
            "X": [round(float(lo[0]), 1), round(float(hi[0]), 1)],
            "Y": [round(float(lo[1]), 1), round(float(hi[1]), 1)],
            "Z": [round(float(lo[2]), 1), round(float(hi[2]), 1)],
            "span": [round(float(s), 1) for s in span],
            "total_heads": round(float(span[2]) / max(head_h, 1.0), 2),
        },
        "pins": pins_mm,
        "symmetry": symmetry,
        "pairs": pairs_out,
    }


def lod_loops(params, resolve_obj, load_lod, eval_fn):
    """Trace an ordered topological quad edge loop from edge [v1, v2] at any LOD level."""
    obj, err = resolve_obj(params.get("target"))
    if err:
        return {"error": err}
    data = load_lod(obj)
    if data is None:
        return {"error": f"Object '{obj.name}' has no LOD stack"}

    max_lvl = int(data["max_level"])
    lvl = max(0, min(max_lvl, int(params.get("level", 0))))
    edge = params.get("edge")
    if not edge or len(edge) != 2:
        return {"error": "lod_loops requires `edge`: [v1, v2]"}

    eval_res = eval_fn(data)
    topo = eval_res["topo"][lvl]
    V_mm = eval_res["V"][lvl] * 1000.0
    ordered, closed, touching_faces = trace_edge_loop(topo["faces"], int(edge[0]), int(edge[1]))
    if not ordered:
        return {"error": f"Edge ({edge[0]}, {edge[1]}) not found at L{lvl}"}

    pts = V_mm[ordered]
    ctr = pts.mean(axis=0)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    perim = sum(float(np.linalg.norm(pts[(i + 1) % len(pts)] - pts[i])) for i in range(len(pts) if closed else len(pts) - 1))

    return {
        "success": True,
        "object": obj.name,
        "level": lvl,
        "closed": closed,
        "count": len(ordered),
        "verts": ordered,
        "touching_faces": touching_faces,
        "center_mm": [round(float(c), 1) for c in ctr],
        "span_mm": [round(float(x), 1) for x in (hi - lo)],
        "perimeter_mm": round(perim, 1),
    }
