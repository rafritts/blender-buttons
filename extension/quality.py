"""Anti-triangle-soup asset quality gate for Blender Buttons v2.

Measures both the EDITABLE CAGE (quad/tri/ngon ratio, high-valence poles, loose
geometry, boundary/non-manifold counts, UV presence/stretch) and the EVALUATED
result (post-modifier verts/tris + Geometry Nodes instance counts, fixing G240).
"""

import math

import bmesh
import bpy

from .common import (
    boundary_loop_count,
    evaluated_instance_counts,
    evaluated_poly_counts,
    modifier_stack,
    resolve_targets,
    scene_mesh_objects,
)


def _uv_area_2d(coords):
    """Shoelace area of a 2D polygon [(u, v), ...]."""
    n = len(coords)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = coords[i]
        x2, y2 = coords[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) * 0.5


def analyze_object_quality(obj, inst_counts=None, depsgraph=None):
    """Compute topology, transform, material, UV, and evaluated-instance metrics."""
    if obj is None or obj.type != 'MESH' or obj.data is None:
        return None

    dg = depsgraph or bpy.context.evaluated_depsgraph_get()
    if inst_counts is None:
        inst_counts = evaluated_instance_counts(dg)

    owned = False
    if obj.mode == 'EDIT':
        bm = bmesh.from_edit_mesh(obj.data)
    else:
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        owned = True

    try:
        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()

        cage_verts = len(bm.verts)
        cage_edges = len(bm.edges)
        cage_faces = len(bm.faces)

        quads = 0
        tris = 0
        ngons = 0
        for f in bm.faces:
            nv = len(f.verts)
            if nv == 4:
                quads += 1
            elif nv == 3:
                tris += 1
            elif nv > 4:
                ngons += 1

        denom = max(cage_faces, 1)
        quad_pct = round(quads * 100.0 / denom, 1) if cage_faces else 0.0
        tri_pct = round(tris * 100.0 / denom, 1) if cage_faces else 0.0
        ngon_pct = round(ngons * 100.0 / denom, 1) if cage_faces else 0.0

        high_valence_poles = sum(1 for v in bm.verts if len(v.link_edges) >= 6)
        loose_verts = sum(1 for v in bm.verts if len(v.link_faces) == 0)
        loose_edges = sum(1 for e in bm.edges if len(e.link_faces) == 0)

        boundary_edges = 0
        non_manifold_edges = 0
        for e in bm.edges:
            lf = len(e.link_faces)
            if lf == 1:
                boundary_edges += 1
            elif lf != 2:
                non_manifold_edges += 1
        b_loops = boundary_loop_count(bm) if boundary_edges else 0

        # UV quality on the active UV layer
        uv_layers = [uv.name for uv in obj.data.uv_layers]
        has_uv = bool(uv_layers)
        uv_zero_area_faces = 0
        uv_out_of_bounds_pct = 0.0
        uv_stretch_p95 = None

        if has_uv and cage_faces > 0:
            uv_layer = bm.loops.layers.uv.active
            if uv_layer is not None:
                total_loops = 0
                oob_loops = 0
                total_3d_area = 0.0
                total_uv_area = 0.0
                face_pairs = []

                for f in bm.faces:
                    a3 = f.calc_area()
                    coords = []
                    for loop in f.loops:
                        total_loops += 1
                        uv = loop[uv_layer].uv
                        u, v = float(uv.x), float(uv.y)
                        coords.append((u, v))
                        if u < -1e-4 or u > 1.0001 or v < -1e-4 or v > 1.0001:
                            oob_loops += 1
                    auv = _uv_area_2d(coords)
                    if auv < 1e-10:
                        uv_zero_area_faces += 1
                    total_3d_area += a3
                    total_uv_area += auv
                    if a3 > 1e-10 and auv > 1e-10:
                        face_pairs.append((auv, a3))

                if total_loops > 0:
                    uv_out_of_bounds_pct = round(oob_loops * 100.0 / total_loops, 1)

                if len(face_pairs) >= 2 and total_3d_area > 1e-10 and total_uv_area > 1e-10:
                    ratios = []
                    for auv, a3 in face_pairs:
                        r = (auv / total_uv_area) / (a3 / total_3d_area)
                        ratios.append(max(r, 1.0 / max(r, 1e-12)))
                    ratios.sort()
                    idx95 = min(len(ratios) - 1, int(math.floor(0.95 * (len(ratios) - 1))))
                    uv_stretch_p95 = round(ratios[idx95], 2)
    finally:
        if owned:
            bm.free()

    eval_verts, _eval_faces, eval_tris = evaluated_poly_counts(obj, dg)
    gn_instances = int(inst_counts.get(obj.name, 0))
    mods = modifier_stack(obj)

    sx, sy, sz = (float(obj.scale.x), float(obj.scale.y), float(obj.scale.z))
    unapplied_scale = any(abs(s - 1.0) > 1e-3 for s in (sx, sy, sz))
    non_uniform_scale = (max(abs(sx), abs(sy), abs(sz)) - min(abs(sx), abs(sy), abs(sz))) > 1e-3
    negative_scale = any(s < 0.0 for s in (sx, sy, sz))

    has_material = bool(obj.data.materials) and any(m is not None for m in obj.data.materials)

    # Actionable warnings
    issues = []
    if cage_faces >= 16 and tri_pct > 25.0:
        issues.append(f"triangle-heavy topology ({tri_pct}% tris, {quad_pct}% quads)")
    if ngons > 0:
        issues.append(f"{ngons} n-gon(s) (>4 sides)")
    if high_valence_poles >= 16 or (
        cage_verts >= 150 and (high_valence_poles / max(cage_verts, 1)) > 0.08
    ):
        issues.append(f"{high_valence_poles} high-valence poles (valence >= 6)")
    if loose_verts > 0:
        issues.append(f"{loose_verts} loose vert(s)")
    if loose_edges > 0:
        issues.append(f"{loose_edges} loose edge(s)")
    # Geometry Nodes zero-output sanity check
    for m in obj.modifiers:
        if m.type == 'NODES' and m.show_viewport:
            if m.node_group is None:
                issues.append(f"GN modifier '{m.name}' has no node group assigned")
            elif eval_verts == 0 and gn_instances == 0:
                issues.append(f"GN modifier '{m.name}' produced 0 geometry/instances")
    # Shader output sanity check
    if has_material:
        for mat in obj.data.materials:
            if mat is None:
                continue
            nt = getattr(mat, "node_tree", None)
            if nt is not None:
                outs = [n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL']
                if not outs or not any(o.inputs['Surface'].is_linked for o in outs if 'Surface' in o.inputs):
                    issues.append(f"material '{mat.name}' has unlinked Surface output (renders black)")
    if negative_scale:
        issues.append(f"negative scale {[round(s, 3) for s in (sx, sy, sz)]}")
    elif non_uniform_scale:
        issues.append(f"unapplied non-uniform scale {[round(s, 3) for s in (sx, sy, sz)]}")
    elif unapplied_scale:
        issues.append(f"unapplied scale {[round(s, 3) for s in (sx, sy, sz)]}")
    if not has_material:
        issues.append("no material slot")
    if not has_uv:
        issues.append("no UV layer")
    else:
        if uv_zero_area_faces > 0:
            issues.append(f"{uv_zero_area_faces} zero-area UV face(s)")
        if uv_stretch_p95 is not None and uv_stretch_p95 > 4.0:
            issues.append(f"high UV stretch (p95={uv_stretch_p95}x)")

    return {
        "object": obj.name,
        "cage_verts": cage_verts,
        "cage_edges": cage_edges,
        "cage_faces": cage_faces,
        "quads": quads,
        "tris": tris,
        "ngons": ngons,
        "quad_pct": quad_pct,
        "tri_pct": tri_pct,
        "ngon_pct": ngon_pct,
        "high_valence_poles": high_valence_poles,
        "loose_verts": loose_verts,
        "loose_edges": loose_edges,
        "non_manifold_edges": non_manifold_edges,
        "boundary_edges": boundary_edges,
        "boundary_loops": b_loops,
        "eval_verts": eval_verts,
        "eval_tris": eval_tris,
        "gn_instances": gn_instances,
        "modifiers": mods,
        "scale": [round(sx, 4), round(sy, 4), round(sz, 4)],
        "unapplied_scale": unapplied_scale,
        "non_uniform_scale": non_uniform_scale,
        "negative_scale": negative_scale,
        "has_material": has_material,
        "uv_layers": uv_layers,
        "has_uv": has_uv,
        "uv_zero_area_faces": uv_zero_area_faces,
        "uv_out_of_bounds_pct": uv_out_of_bounds_pct,
        "uv_stretch_p95": uv_stretch_p95,
        "issues": issues,
        "clean": len(issues) == 0,
    }


def summarize_quality_reports(reports):
    """Build aggregate totals + compact one-line summary string."""
    total_cage_faces = sum(r["cage_faces"] for r in reports)
    total_quads = sum(r["quads"] for r in reports)
    total_eval_tris = sum(r["eval_tris"] for r in reports)
    total_gn_instances = sum(r["gn_instances"] for r in reports)
    avg_quad_pct = round(total_quads * 100.0 / total_cage_faces, 1) if total_cage_faces else 0.0

    bits = [f"{avg_quad_pct}% quads", f"{total_eval_tris:,} eval tris"]
    if total_gn_instances:
        bits.append(f"{total_gn_instances:,} GN inst")

    # Surface the top warnings succinctly
    flagged = []
    for r in reports:
        if r["issues"]:
            # Prioritize topology/scale/UV-stretch over informational missing material/UV
            hard = [
                i for i in r["issues"]
                if i not in ("no material slot", "no UV layer")
            ]
            if hard:
                flagged.append(f"{r['object']}: {hard[0]}")
    if flagged:
        shown = "; ".join(flagged[:3])
        extra = f" (+{len(flagged) - 3} more)" if len(flagged) > 3 else ""
        bits.append(f"⚠ {shown}{extra}")

    return {
        "total_cage_faces": total_cage_faces,
        "total_eval_tris": total_eval_tris,
        "total_gn_instances": total_gn_instances,
        "avg_quad_pct": avg_quad_pct,
        "summary_line": "quality: " + " · ".join(bits),
    }


def quality_report(params=None):
    """Run anti-triangle-soup + UV + scale + GN instance quality report."""
    params = params or {}
    targets = params.get("targets") or params.get("target")
    if targets:
        objs, err = resolve_targets(targets)
        if err:
            return {"error": err}
        objs = [o for o in objs if o.type == 'MESH']
    else:
        objs = scene_mesh_objects()

    if not objs:
        return {
            "success": True,
            "reports": [],
            "total_cage_faces": 0,
            "total_eval_tris": 0,
            "total_gn_instances": 0,
            "avg_quad_pct": 0.0,
            "summary_line": "quality: (no visible meshes)",
        }

    dg = bpy.context.evaluated_depsgraph_get()
    inst_counts = evaluated_instance_counts(dg)
    reports = []
    for o in objs:
        rep = analyze_object_quality(o, inst_counts=inst_counts, depsgraph=dg)
        if rep is not None:
            reports.append(rep)

    agg = summarize_quality_reports(reports)
    return {"success": True, "reports": reports, **agg}


TOOLS = {
    "quality_report": quality_report,
}
