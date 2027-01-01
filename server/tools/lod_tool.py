"""lod — multiresolution Catmull-Clark LOD + local-frame authoring tool."""

import json
import os
from typing import Literal

from mcp.server.fastmcp import Image

from server._core import call_blender, mcp
from ._common import pretty, tag, unknown

_OPS = [
    "init", "create_box", "branch", "from_skeleton", "tag", "set_level",
    "open", "zoom", "up", "read", "edit", "view", "status", "reset",
]


def _maybe_json(val):
    if val is None or val == "":
        return None
    if isinstance(val, (dict, list, int, float, bool)):
        return val
    s = str(val).strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        return val


def _fmt_levels(levels):
    return " → ".join(f"L{x['level']}({x['verts']}v/{x['faces']}f)" for x in (levels or []))


def _fmt_window(d: dict) -> str:
    if not d.get("success"):
        return d.get("error", pretty(d))
    fr = d["frame"]
    bd = d["bounds_local_mm"]
    sp = bd["span"]
    lines = [
        f"lod {d['window_id']} | {d['object']} @ L{d['level']} "
        f"({d['total_verts_at_level']}v/{d['total_faces_at_level']}f, disp=L{d['display_level']}) | "
        f"{d['scope']} ({d['n_verts']}v/{d['n_faces']}f: {d['n_border']} border, {d['n_interior']} interior)",
        f"  frame ({fr['kind']}, mm): origin={fr['origin_obj_mm']}  "
        f"+X={fr['X_in_obj']}  +Y={fr['Y_in_obj']}  +Z={fr['Z_in_obj']}",
        f"  bounds (local mm): X[{bd['X'][0]:+.1f}..{bd['X'][1]:+.1f}] "
        f"Y[{bd['Y'][0]:+.1f}..{bd['Y'][1]:+.1f}] Z[{bd['Z'][0]:+.1f}..{bd['Z'][1]:+.1f}]  "
        f"({sp[0]:.1f}×{sp[1]:.1f}×{sp[2]:.1f}mm)",
    ]
    if d.get("warning"):
        lines.append(f"  ⚠ {d['warning']}")
    lines.append("  verts (local mm; *=border, r=ring from border):")
    for v in d.get("verts") or []:
        mark = "*" if v["border"] else " "
        px, py, pz = v["pos_mm"]
        nx, ny, nz = v["normal"]
        lines.append(
            f"    v{v['id']:<4}{mark} ({px:+6.1f}, {py:+6.1f}, {pz:+6.1f})  "
            f"n=({nx:+.2f},{ny:+.2f},{nz:+.2f})  r{v['ring']}"
        )
    if d.get("truncated_verts"):
        lines.append(f"    ... ({d['n_verts'] - len(d['verts'])} more verts truncated)")
    faces = d.get("faces") or []
    if faces:
        chunks = [f"f{f['id']}:({','.join(str(x) for x in f['verts'])})[p{f['parent']}]" for f in faces]
        lines.append("  faces:")
        for i in range(0, len(chunks), 4):
            lines.append("    " + "  ".join(chunks[i:i + 4]))
    creases = d.get("creases") or []
    if creases:
        cstr = "  ".join(f"({c['edge'][0]},{c['edge'][1]}):{c['sharpness']}" for c in creases[:24])
        lines.append(f"  creases ({len(creases)}): {cstr}")
    return "\n".join(lines)


@mcp.tool(name="lod")
def lod_tool(
    op: Literal[
        "init", "create_box", "branch", "from_skeleton", "tag", "set_level",
        "open", "zoom", "up", "read", "edit", "view", "status", "reset",
    ] = "status",
    target: tag(str, "Target mesh object name (empty = active).") = "",
    name: tag(str, "[create_box/from_skeleton/tag] new object name or region tag name.") = "",
    level: tag(int, "[open/tag] LOD level (0 = coarsest base cage).") = 0,
    levels: tag(int, "[init/create_box/from_skeleton] max subdivision levels (0..5, default 2).") = 2,
    max_level: tag(int, "[set_level] raise/set pyramid max_level (0..5).") = None,
    display_level: tag(int, "[init/set_level] LOD level materialized on the Blender mesh.") = None,
    # create_box / branch / from_skeleton
    size_mm: tag(str, "[create_box] JSON [width_x, length_y, thickness_z] in mm.") = "",
    nx: tag(int, "[create_box] grid divisions along X.") = 4,
    ny: tag(int, "[create_box] grid divisions along Y.") = 3,
    nz: tag(int, "[create_box] grid divisions along Z.") = 1,
    tag_name: tag(str, "[create_box/branch] semantic region tag for created faces.") = "",
    faces: tag(str, "[open/zoom/branch/tag] comma-list or range of face indices (e.g. '4,5,6' or '0-7').") = "",
    parent_faces: tag(str, "[open] L(level-1) parent face indices whose child quads to open.") = "",
    inset: tag(float, "[branch] fractional inset (0..0.45) before extruding (creates webbing collar).") = 0.0,
    segments: tag(str, "[branch] JSON list of {length_mm, scale, yaw_deg, pitch_deg, roll_deg, shift_x_mm, shift_z_mm}.") = "",
    length_mm: tag(float, "[branch] total extrusion length in mm (used if segments omitted).") = 60.0,
    steps: tag(int, "[branch] segment count (used if segments omitted).") = 3,
    taper: tag(float, "[branch] end-to-root scale ratio (used if segments omitted).") = 0.78,
    yaw_deg: tag(float, "[branch] initial root yaw rotation (deg).") = 0.0,
    pitch_deg: tag(float, "[branch] initial root pitch rotation (deg).") = 0.0,
    roll_deg: tag(float, "[branch] initial root roll rotation (deg).") = 0.0,
    nodes: tag(str, "[from_skeleton] JSON list of {id, pos_mm:[x,y,z], parent, rx_mm, rz_mm, tag}.") = "",
    branch_smoothing: tag(float, "[from_skeleton] Skin modifier branch smoothing (0..1).") = 0.35,
    # window selection
    region: tag(str, "[open] semantic region tag name (or comma-list union).") = "",
    seam: tag(str, "[open] 'regionA,regionB' to open a local window straddling their junction.") = "",
    from_selection: tag(bool, "[open] open window mapped from live Blender Edit/mesh selection.") = False,
    expand: tag(int, "[open/zoom] expand face selection by N neighbor rings.") = 0,
    frame: tag(str, "[open/zoom] auto (default: protrusion/patch local frame) | object.") = "auto",
    window_id: tag(str, "[read/edit/zoom/view] specific window id (empty = active top of stack).") = "",
    # editing (all in active window's local mm frame)
    set_coords: tag(str, "[edit] JSON dict {vid: [x,y,z]} exact local mm coords.") = "",
    delta: tag(str, "[edit] JSON dict {vid: [dx,dy,dz]} relative local mm offsets.") = "",
    push: tag(str, "[edit] JSON float (all interior) or {vid: dist_mm} normal push in mm.") = "",
    translate: tag(str, "[edit] JSON [dx,dy,dz] mm region translate.") = "",
    scale: tag(str, "[edit] JSON float or [sx,sy,sz] region scale about local origin.") = "",
    rotate_deg: tag(str, "[edit] JSON [rx,ry,rz] deg region rotation about local origin.") = "",
    flatten: tag(str, "[edit] JSON bool/float/{verts,normal,offset_mm,center_mm,strength,side,facing} planar flatten.") = "",
    crease_line: tag(str, "[edit] JSON dict or list of {points,radius_mm,depth_mm,pinch,normal,facing,profile} crease/ridge carve.") = "",
    creases: tag(str, "[edit] JSON {'a,b': sharpness} or [[a,b,sharpness],...] semi-sharp Catmull-Clark edge creases.") = "",
    crease_border: tag(float, "[edit] set semi-sharp edge crease weight along the window's border loop.") = None,
    smooth_iters: tag(int, "[edit] Laplacian relax passes inside the window.") = 0,
    pin_border: tag(bool, "[edit] keep border ring fixed during region ops/smoothing (default True).") = True,
    falloff: tag(str, "[edit] smooth (default) | none for region ops near border.") = "smooth",
    mirror_x: tag(bool, "[edit] mirror edits across object X=0.") = False,
    # view
    basis: tag(str, "[view] window_lod (default: active LOD quads) | display (final high-res mesh).") = "window_lod",
    wireframe: tag(bool, "[view] overlay true quad wireframe edges (default True).") = True,
    tile_size: tag(int, "[view] per-tile pixel size (default 512).") = 512,
    samples: tag(int, "[view] render samples (default 16).") = 16,
    filepath: tag(str, "[view] optional output PNG path.") = "",
    return_image: tag(bool, "[view] return inline MCP Image (default True).") = True,
):
    """
    Multiresolution Catmull-Clark LOD + local-frame coordinate authoring.

    Every finer LOD level stores tangent-frame deltas relative to its smooth parent,
    so editing at ANY level propagates ("follows along") through all finer levels
    with zero T-junctions and zero discarded detail.

      init / create_box / branch / from_skeleton — create or bootstrap an LOD stack
      tag / set_level / status                   — manage regions & display level
      open / zoom / up / read                    — inspect ~15-60 verts in local mm frame
      edit                                       — edit local coords / normals / transforms
      view                                       — 2×2 patch focus sheet + RGB local axes
    """
    o = op.lower().strip()
    if o == "init":
        p = {"target": target, "levels": levels}
        if display_level is not None:
            p["display_level"] = display_level
        d = call_blender("lod_init", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        return f"✓ lod init {d['object']}: {_fmt_levels(d['levels'])} (disp=L{d['display_level']}) tags={d.get('tags', [])}"

    if o == "create_box":
        p = {"name": name or target or "LODMesh", "nx": nx, "ny": ny, "nz": nz, "levels": levels}
        if size_mm:
            p["size_mm"] = _maybe_json(size_mm)
        if tag_name:
            p["tag"] = tag_name
        d = call_blender("lod_create_box", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        sides = "  ".join(f"{k}={v}" for k, v in (d.get("side_faces") or {}).items())
        return (
            f"✓ lod create_box {d['object']} {d['size_mm']}mm grid={d['grid']}: {_fmt_levels(d['levels'])}\n"
            f"  L0 sides: {sides}"
        )

    if o == "branch":
        p = {
            "target": target,
            "faces": faces,
            "inset": inset,
            "length_mm": length_mm,
            "steps": steps,
            "taper": taper,
            "yaw_deg": yaw_deg,
            "pitch_deg": pitch_deg,
            "roll_deg": roll_deg,
        }
        if tag_name or name:
            p["tag"] = tag_name or name
        if segments:
            p["segments"] = _maybe_json(segments)
        d = call_blender("lod_branch", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        return (
            f"✓ lod branch {d['object']} tag={d.get('tag')} "
            f"(+{d.get('branch_faces_l0')} L0f, tip={d.get('tip_faces_l0')}): {_fmt_levels(d['levels'])}"
        )

    if o == "from_skeleton":
        p = {
            "name": name or target or "LODSkelMesh",
            "nodes": _maybe_json(nodes),
            "levels": levels,
            "branch_smoothing": branch_smoothing,
        }
        d = call_blender("lod_from_skeleton", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        return f"✓ lod from_skeleton {d['object']}: {_fmt_levels(d['levels'])}  tags={d.get('tags')}"

    if o == "tag":
        d = call_blender("lod_tag", {"target": target, "name": name or tag_name, "level": level, "faces": faces})
        if not d.get("success"):
            return d.get("error", pretty(d))
        return f"✓ lod tag {d['object']} '{d['tag']}' @ L{d['level']} ({d['face_count']} faces)"

    if o == "set_level":
        p = {"target": target}
        if max_level is not None:
            p["max_level"] = max_level
        if display_level is not None:
            p["display_level"] = display_level
        d = call_blender("lod_set_level", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        return f"✓ lod level {d['object']}: disp=L{d['display_level']}/L{d['max_level']} ({d['verts']}v/{d['faces']}f)"

    if o == "open":
        p = {"target": target, "level": level, "frame": frame, "expand": expand}
        if from_selection:
            p["from_selection"] = True
        if region:
            p["region"] = region
        if seam:
            p["seam"] = seam
        if faces:
            p["faces"] = faces
        if parent_faces:
            p["parent_faces"] = parent_faces
        return _fmt_window(call_blender("lod_open", p))

    if o == "zoom":
        p = {"window_id": window_id, "faces": faces, "expand": expand, "frame": frame}
        return _fmt_window(call_blender("lod_zoom", p))

    if o == "up":
        return _fmt_window(call_blender("lod_up", {}))

    if o == "read":
        return _fmt_window(call_blender("lod_read", {"window_id": window_id}))

    if o == "edit":
        p = {
            "window_id": window_id,
            "pin_border": pin_border,
            "falloff": falloff,
            "mirror_x": mirror_x,
            "smooth_iters": smooth_iters,
        }
        if set_coords:
            p["set"] = _maybe_json(set_coords)
        if delta:
            p["delta"] = _maybe_json(delta)
        if push:
            p["push"] = _maybe_json(push)
        if translate:
            p["translate"] = _maybe_json(translate)
        if scale:
            p["scale"] = _maybe_json(scale)
        if rotate_deg:
            p["rotate_deg"] = _maybe_json(rotate_deg)
        if flatten:
            p["flatten"] = _maybe_json(flatten)
        if crease_line:
            p["crease_line"] = _maybe_json(crease_line)
        if creases:
            p["creases"] = _maybe_json(creases)
        if crease_border is not None:
            p["crease_border"] = crease_border
        d = call_blender("lod_edit", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        cr_s = f", creased {d['creased_edges']}e" if d.get("creased_edges") else ""
        return (
            f"✓ lod edit {d['window_id']} ({d['object']} @ L{d['level']} → L{d['propagated_to']}): "
            f"moved {d['moved_verts']}v{cr_s}, max Δ={d['max_delta_mm']}mm "
            f"(disp L{d['display_level']}: {d['display_verts']}v/{d['display_faces']}f)"
        )

    if o == "view":
        p = {
            "window_id": window_id,
            "basis": basis,
            "wireframe": wireframe,
            "tile_size": tile_size,
            "samples": samples,
        }
        if filepath:
            p["filepath"] = filepath
        res = call_blender("lod_focus_sheet", p, timeout=180.0)
        if not res.get("success"):
            return res.get("error", "lod view failed")
        summary = (
            f"✓ lod view {res['window_id']} ({res['object']} @ L{res['level']}, {res['basis']}) "
            f"{res['resolution'][0]}×{res['resolution'][1]} ({res['engine']}, {res['samples']}spp) "
            f"→ {res['filepath']} ({res['bytes']:,} bytes)"
        )
        if return_image and os.path.isfile(res["filepath"]):
            return [summary, Image(path=res["filepath"])]
        return summary

    if o == "status":
        d = call_blender("lod_status", {"target": target})
        if not d.get("success"):
            return d.get("error", pretty(d))
        lvls = ", ".join(
            f"L{x['level']}({x['verts']}v/{x['faces']}f"
            + (f", Δ={x['stored_deltas']}v" if x.get("stored_deltas") else "")
            + (f", c={x['stored_creases']}e" if x.get("stored_creases") else "")
            + ")"
            for x in d["levels"]
        )
        lines = [
            f"lod status {d['object']} (disp=L{d['display_level']}/L{d['max_level']}): {lvls}",
            f"  tags: {d.get('tags') or {}}",
        ]
        if d.get("window_stack"):
            st = " → ".join(f"{w['id']}(L{w['level']}:{w['scope']},{w['verts']}v)" for w in d["window_stack"])
            lines.append(f"  stack: {st}")
        return "\n".join(lines)

    if o == "reset":
        call_blender("lod_reset", {})
        return "✓ lod window stack reset"

    return unknown("lod", "op", op, _OPS)
