"""Clean, self-contained mesh shape reads: profile, section, and silhouette."""

import bmesh
import mathutils

from .common import eval_world_bmesh, resolve_targets


def _get_bmesh(obj, evaluated=True):
    if evaluated:
        bm = eval_world_bmesh(obj)
        if bm is not None:
            return bm
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.transform(obj.matrix_world)
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    return bm


def get_mesh_profile(params):
    """Cross-section width sweep along X/Y/Z, aggregated into bands."""
    axis = (params.get("axis") or "Z").upper()
    axis_idx = {"X": 0, "Y": 1, "Z": 2}.get(axis, 2)
    other = [(i, n) for i, n in enumerate(("X", "Y", "Z")) if i != axis_idx]
    win_min = float(params["min"]) if params.get("min") is not None else None
    win_max = float(params["max"]) if params.get("max") is not None else None
    nbands = max(1, int(params.get("bands") or 12))

    objs, err = resolve_targets(params.get("target"))
    if err:
        return {"error": err}
    objs = [o for o in objs if o.type == 'MESH']
    if not objs:
        return {"error": "profile needs a mesh target"}

    samples = []
    for o in objs:
        bm = _get_bmesh(o, evaluated=True)
        for v in bm.verts:
            p = v.co[axis_idx]
            if (win_min is not None and p < win_min) or (win_max is not None and p > win_max):
                continue
            samples.append((p, v.co[other[0][0]], v.co[other[1][0]]))
        bm.free()

    if not samples:
        return {"error": "no vertices in profile window"}
    lo = min(s[0] for s in samples)
    hi = max(s[0] for s in samples)
    span = max(hi - lo, 1e-9)

    buckets = [[] for _ in range(nbands)]
    for p, u, v in samples:
        idx = min(nbands - 1, int(((p - lo) / span) * nbands))
        buckets[idx].append((u, v))

    bands = []
    for i, pts in enumerate(buckets):
        if not pts:
            continue
        b0 = lo + (i / nbands) * span
        b1 = lo + ((i + 1) / nbands) * span
        us = [pt[0] for pt in pts]
        vs = [pt[1] for pt in pts]
        w_u = round((max(us) - min(us)) * 100.0, 2)
        w_v = round((max(vs) - min(vs)) * 100.0, 2)
        bands.append({
            f"{axis}_cm": [round(b0 * 100.0, 2), round(b1 * 100.0, 2)],
            f"{other[0][1]}_span_cm": w_u,
            f"{other[1][1]}_span_cm": w_v,
            "verts": len(pts),
        })

    return {
        "success": True,
        "target": ", ".join(o.name for o in objs),
        "axis": axis,
        "extent_cm": [round(lo * 100.0, 2), round(hi * 100.0, 2)],
        "bands": bands,
    }


def _cut_perimeter_and_area(cut_edges, axis_idx):
    others = [i for i in range(3) if i != axis_idx]
    perim = sum((e.verts[0].co - e.verts[1].co).length for e in cut_edges)
    # Build adjacency of cut edges to count loops & compute shoelace area per closed loop
    adj = {}
    for e in cut_edges:
        a, b = e.verts[0].index, e.verts[1].index
        adj.setdefault(a, []).append((b, e))
        adj.setdefault(b, []).append((a, e))
    vpos = {}
    for e in cut_edges:
        for v in e.verts:
            vpos[v.index] = (v.co[others[0]], v.co[others[1]])

    visited_edges = set()
    loops = 0
    total_area = 0.0
    for e in cut_edges:
        if e.index in visited_edges:
            continue
        loops += 1
        start = e.verts[0].index
        cur = start
        ring = []
        while True:
            ring.append(vpos[cur])
            nxt = None
            for nb, ne in adj.get(cur, ()):
                if ne.index not in visited_edges:
                    visited_edges.add(ne.index)
                    nxt = nb
                    break
            if nxt is None or nxt == start:
                break
            cur = nxt
        if len(ring) >= 3:
            s = 0.0
            n = len(ring)
            for i in range(n):
                x1, y1 = ring[i]
                x2, y2 = ring[(i + 1) % n]
                s += x1 * y2 - x2 * y1
            total_area += abs(s) * 0.5
    return perim, total_area, loops


def get_section(params):
    """True cross-section perimeter and enclosed area along X/Y/Z."""
    axis = (params.get("axis") or "Z").upper()
    axis_idx = {"X": 0, "Y": 1, "Z": 2}.get(axis, 2)
    n = max(1, int(params.get("sections") or 10))
    win_min = float(params["min"]) if params.get("min") is not None else None
    win_max = float(params["max"]) if params.get("max") is not None else None

    objs, err = resolve_targets(params.get("target"))
    if err:
        return {"error": err}
    objs = [o for o in objs if o.type == 'MESH']
    if not objs:
        return {"error": "section needs a mesh target"}

    combined = bmesh.new()
    for o in objs:
        sub = _get_bmesh(o, evaluated=True)
        vmap = {v: combined.verts.new(v.co) for v in sub.verts}
        for f in sub.faces:
            try:
                combined.faces.new([vmap[v] for v in f.verts])
            except ValueError:
                pass
        sub.free()

    try:
        vals = [v.co[axis_idx] for v in combined.verts]
        if not vals:
            return {"error": "mesh has no geometry"}
        lo = win_min if win_min is not None else min(vals)
        hi = win_max if win_max is not None else max(vals)
        if hi - lo <= 1e-9:
            return {"error": "no extent on this axis"}

        no = mathutils.Vector((0.0, 0.0, 0.0))
        no[axis_idx] = 1.0
        slices = []
        for i in range(n):
            pos = lo + ((i + 0.5) / n) * (hi - lo)
            co = mathutils.Vector((0.0, 0.0, 0.0))
            co[axis_idx] = pos
            bm = combined.copy()
            try:
                res = bmesh.ops.bisect_plane(
                    bm,
                    geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
                    plane_co=co,
                    plane_no=no,
                    clear_inner=False,
                    clear_outer=False,
                )
                cut_edges = [g for g in res["geom_cut"] if isinstance(g, bmesh.types.BMEdge)]
                bm.verts.ensure_lookup_table()
                bm.edges.ensure_lookup_table()
                if cut_edges:
                    perim, area, loops = _cut_perimeter_and_area(cut_edges, axis_idx)
                    slices.append({
                        f"{axis}_cm": round(pos * 100.0, 2),
                        "perimeter_cm": round(perim * 100.0, 2),
                        "area_cm2": round(area * 10000.0, 2),
                        "loops": loops,
                    })
            finally:
                bm.free()
        if not slices:
            return {"error": "no cross-sections found"}
        return {
            "success": True,
            "target": ", ".join(o.name for o in objs),
            "axis": axis,
            "sections": slices,
        }
    finally:
        combined.free()


def get_silhouette(params):
    """Orthographic ASCII occupancy silhouette looking along X/Y/Z."""
    axis = (params.get("axis") or "Y").upper()
    axis_idx = {"X": 0, "Y": 1, "Z": 2}.get(axis, 1)
    # Horizontal & vertical display axes
    u_idx, v_idx = ((1, 2) if axis_idx == 0 else (0, 2) if axis_idx == 1 else (0, 1))
    res = max(8, min(64, int(params.get("res") or 28)))

    objs, err = resolve_targets(params.get("target"))
    if err:
        return {"error": err}
    objs = [o for o in objs if o.type == 'MESH']
    if not objs:
        return {"error": "silhouette needs a mesh target"}

    pts = []
    for o in objs:
        bm = _get_bmesh(o, evaluated=True)
        for v in bm.verts:
            pts.append((v.co[u_idx], v.co[v_idx]))
        for f in bm.faces:
            c = f.calc_center_median()
            pts.append((c[u_idx], c[v_idx]))
        bm.free()

    if not pts:
        return {"error": "no geometry to project"}
    us = [p[0] for p in pts]
    vs = [p[1] for p in pts]
    umin, umax = min(us), max(us)
    vmin, vmax = min(vs), max(vs)
    du = max(umax - umin, 1e-9)
    dv = max(vmax - vmin, 1e-9)
    if du >= dv:
        w = res
        h = max(4, int(round(res * (dv / du))))
    else:
        h = res
        w = max(4, int(round(res * (du / dv))))

    grid = [["." for _ in range(w)] for _ in range(h)]
    for u, v in pts:
        col = min(w - 1, max(0, int(((u - umin) / du) * (w - 1))))
        row = min(h - 1, max(0, int(((v - vmin) / dv) * (h - 1))))
        grid[h - 1 - row][col] = "#"

    axes = ("X", "Y", "Z")
    return {
        "success": True,
        "target": ", ".join(o.name for o in objs),
        "looking_along": axis,
        "horiz_axis": axes[u_idx],
        "vert_axis": axes[v_idx],
        "span_cm": [round(du * 100.0, 2), round(dv * 100.0, 2)],
        "grid": "\n".join("".join(row) for row in grid),
    }


TOOLS = {
    "get_mesh_profile": get_mesh_profile,
    "get_section": get_section,
    "get_silhouette": get_silhouette,
}
