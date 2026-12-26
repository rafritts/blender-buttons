"""feel — tactile geometry calipers and named vertex-group handles (compact receipts)."""

from typing import Literal

from server._core import call_blender, mcp
from ._common import pretty, tag, unknown

_OPS = [
    "describe", "contacts", "resting", "clearance", "distance", "gap", "aligned",
    "symmetry", "profile", "section", "silhouette", "aim", "radial",
    "handle", "handles", "accept", "forget",
]


@mcp.tool(name="feel")
def feel_tool(
    op: Literal[
        "describe", "contacts", "resting", "clearance", "distance", "gap", "aligned",
        "symmetry", "profile", "section", "silhouette", "aim", "radial",
        "handle", "handles", "accept", "forget",
    ] = "contacts",
    target: tag(str, "Target mesh/object name (empty = active).") = "",
    targets: tag(str, "[contacts/resting] comma-list or collection (empty = all visible meshes).") = "",
    a: tag(str, "[distance/gap/aligned] first object.") = "",
    b: tag(str, "[distance/gap/aligned] second object.") = "",
    shell: tag(str, "[clearance] wrapping shell mesh.") = "",
    surface: tag(str, "[clearance] wrapped surface mesh.") = "",
    threshold: tag(float, "[clearance] optional min clearance in mm.") = None,
    axis: tag(str, "[profile/section/silhouette/symmetry/distance] X|Y|Z.") = "Z",
    side: tag(str, "[aligned] TOP|BOTTOM|LEFT|RIGHT|FRONT|BACK.") = "TOP",
    tolerance: tag(float, "[aligned] alignment tolerance (m).") = 0.001,
    bands: tag(int, "[profile] aggregation bands.") = 12,
    sections: tag(int, "[section] number of slices.") = 10,
    res: tag(int, "[silhouette] ASCII grid resolution.") = 28,
    face: tag(str, "[aim] bbox face to cast from: -Y|+Y|-X|+X|-Z|+Z.") = "-Y",
    u: tag(float, "[aim] normalized face U (0..1).") = 0.5,
    v: tag(float, "[aim] normalized face V (0..1).") = 0.5,
    anchor: tag(str, "[radial] object or handle name.") = "",
    angle: tag(float, "[radial] clock angle in degrees clockwise from 12 o'clock.") = 0.0,
    radius: tag(float, "[radial] fixed radial distance (m).") = None,
    crossing: tag(str, "[radial] 'outer' | 'inner' | 'rim'.") = "",
    name: tag(str, "[handle/accept/forget] handle name.") = "",
    as_handle: tag(str, "[aim/radial] mint hit point as a named handle.") = "",
    prune: tag(bool, "[handles] garbage-collect orphaned handles first.") = False,
) -> str:
    """
    Exact spatial measurements and named vertex-group handles.
    """
    o = op.lower().strip()
    if o == "describe":
        d = call_blender("describe", {"name": target})
        if d.get("error"):
            return d["error"]
        return d.get("description") or pretty(d)
    if o == "contacts":
        d = call_blender("check_contacts", {"targets": targets or None})
        if not d.get("success"):
            return d.get("error", "contacts failed")
        lines = [f"contacts ({len(d.get('contacts', []))} objects):"]
        for c in d.get("contacts", []):
            lines.append(f"  {c['object']}: {c.get('summary', c.get('relation'))}")
        return "\n".join(lines)
    if o == "resting":
        d = call_blender("check_resting", {"targets": targets or None})
        if not d.get("success"):
            return d.get("error", "resting failed")
        lines = [f"resting ({len(d.get('resting', []))} objects):"]
        for r in d.get("resting", []):
            tip = f"  TIP {r['tip_direction']}" if not r.get("com_over_support", True) else ""
            lines.append(
                f"  {r['object']}: {r['state']} on {r['support']} "
                f"(contacts={r['contacts']}, clr={r['clearance_mm']}mm){tip}"
            )
        return "\n".join(lines)
    if o == "clearance":
        p = {"shell": shell, "surface": surface}
        if threshold is not None:
            p["threshold"] = threshold
        d = call_blender("check_clearance", p)
        if not d.get("success"):
            return d.get("error", "clearance failed")
        verdict = ""
        if "clears" in d:
            verdict = "  PASS" if d["clears"] else f"  FAIL (<{d['threshold_mm']}mm)"
        return (
            f"clearance {d['shell']} vs {d['surface']}: "
            f"{round(d['fraction_outside'] * 100, 1)}% outside, "
            f"min={d['min_clearance_mm']}mm, mean={d['mean_clearance_mm']}mm, "
            f"penetrations={d['penetrations']}{verdict}"
        )
    if o == "distance":
        d = call_blender("distance_between", {"a": a, "b": b, "axis": axis})
        if d.get("error"):
            return d["error"]
        return f"distance {a}↔{b} ({d.get('axis', axis)}): {d.get('distance_mm', d.get('distance'))}mm"
    if o == "gap":
        d = call_blender("gap_between", {"a": a, "b": b})
        if d.get("error"):
            return d["error"]
        return f"gap {a}↔{b}: {d.get('gap_mm', d.get('gap'))}mm"
    if o == "aligned":
        d = call_blender("is_aligned", {"a": a, "b": b, "side": side, "tolerance": tolerance})
        if d.get("error"):
            return d["error"]
        ok = "YES" if d.get("aligned") else "NO"
        return f"aligned {a} vs {b} ({side}): {ok} (delta={d.get('delta_mm', '?')}mm)"
    if o == "symmetry":
        d = call_blender("check_symmetry", {"target": target or None, "axis": axis})
        if d.get("error"):
            return d["error"]
        ok = "SYMMETRIC" if d.get("symmetric") else "ASYMMETRIC"
        return f"symmetry {d.get('object', target)} ({axis}): {ok}  max_err={d.get('max_error_mm', '?')}mm"
    if o == "profile":
        d = call_blender("get_mesh_profile", {"target": target or None, "axis": axis, "bands": bands})
        if not d.get("success"):
            return d.get("error", "profile failed")
        lines = [f"profile {d['target']} along {d['axis']} ({d['extent_cm']}cm):"]
        for bd in d.get("bands", []):
            keys = [k for k in bd if k.endswith("_span_cm")]
            lines.append(f"  {bd[d['axis'] + '_cm']}cm: {keys[0][0]}={bd[keys[0]]}cm  {keys[1][0]}={bd[keys[1]]}cm  ({bd['verts']}v)")
        return "\n".join(lines)
    if o == "section":
        d = call_blender("get_section", {"target": target or None, "axis": axis, "sections": sections})
        if not d.get("success"):
            return d.get("error", "section failed")
        lines = [f"section {d['target']} along {d['axis']}:"]
        for s in d.get("sections", []):
            lines.append(f"  {d['axis']}={s[d['axis'] + '_cm']}cm: perim={s['perimeter_cm']}cm  area={s['area_cm2']}cm²  loops={s['loops']}")
        return "\n".join(lines)
    if o == "silhouette":
        d = call_blender("get_silhouette", {"target": target or None, "axis": axis, "res": res})
        if d.get("success") and d.get("grid"):
            return (
                f"silhouette {d['target']} (along {d['looking_along']}, "
                f"{d['horiz_axis']}×{d['vert_axis']} span={d['span_cm']}cm):\n"
                + d["grid"]
            )
        return d.get("error", pretty(d))
    if o == "aim":
        d = call_blender("aim_surface", {"target": target or None, "face": face, "u": u, "v": v, "as_handle": as_handle})
        if d.get("error"):
            return d["error"]
        return f"aim hit={d.get('hit')} point={d.get('point')} normal={d.get('normal')} region={d.get('region')}" + (f" handle={d['handle']}" if d.get("handle") else "")
    if o == "radial":
        p = {"anchor": anchor, "angle": angle, "axis": axis, "as_handle": as_handle}
        if radius is not None:
            p["radius"] = radius
        if crossing:
            p["crossing"] = crossing
        d = call_blender("radial_landmark", p)
        if d.get("error"):
            return d["error"]
        return f"radial point={d.get('point')} normal={d.get('normal')} r={d.get('radius')}" + (f" handle={d['handle']}" if d.get("handle") else "")
    if o == "handle":
        d = call_blender("mint_handle", {"name": name})
        return f"✓ handle '{d['name']}' ({d.get('vert_count', 0)} verts)" if d.get("success") else d.get("error", "failed")
    if o == "handles":
        if prune:
            call_blender("prune_handles", {})
        d = call_blender("list_handles", {})
        hs = d.get("handles", [])
        if not hs:
            return "(no handles)"
        return "\n".join(f"  {h['name']} [{h.get('state', '?')}] on {h.get('owner', '?')} pt={h.get('point')}" for h in hs)
    if o == "accept":
        d = call_blender("accept_handle", {"name": name})
        return f"✓ accepted handle '{name}'" if d.get("success") else d.get("error", "failed")
    if o == "forget":
        d = call_blender("forget_handle", {"name": name})
        return f"✓ forgot handle '{name}'" if d.get("success") else d.get("error", "failed")
    return unknown("feel", "op", op, _OPS)
