"""lod — multiresolution Catmull-Clark LOD + local-frame authoring tool."""

import json
import os
from typing import Literal

from mcp.server.fastmcp import Image

from server._core import call_blender, mcp
from ._common import pretty, tag, unknown

_OPS = [
    "init", "create_box", "loft", "create_strand", "extract_shell", "branch", "inset", "loop_cut", "delete_faces", "bridge", "symmetrize",
    "from_skeleton", "tag", "set_level", "material",
    "open", "zoom", "up", "read", "edit", "pin", "measure", "loops", "diagnose", "profile", "view", "status", "reset",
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
        "init", "create_box", "loft", "create_strand", "extract_shell", "branch", "inset", "loop_cut", "delete_faces", "bridge", "symmetrize",
        "from_skeleton", "tag", "set_level", "material",
        "open", "zoom", "up", "read", "edit", "pin", "measure", "loops", "diagnose", "profile", "view", "status", "reset",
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
    roundness: tag(float, "[branch] 0..1 ovalize extruded rings (eliminates boxy limbs/fingers).") = 0.0,
    open_tip: tag(bool, "[branch] leave final extruded cap open (for bridging).") = False,
    sections: tag(str, "[loft] JSON list of cross-section stations {center_mm, rx_mm, ry_front_mm, ry_back_mm, shape, bumps, tag}.") = "",
    sides: tag(int, "[loft] even circumferential quad count around loft rings (default 16).") = 16,
    cap_start: tag(str, "[loft] start cap: quad | open.") = "quad",
    cap_end: tag(str, "[loft] end cap: quad | open.") = "quad",
    thickness_frac: tag(float, "[inset] fractional inset thickness (0.02..0.48).") = 0.22,
    depth_mm: tag(float, "[inset] inset depth offset in mm (<0 recess, >0 protrude).") = 0.0,
    rim_tag: tag(str, "[inset] optional semantic tag for created concentric rim quads.") = "",
    edge: tag(str, "[loop_cut] JSON [v1, v2] L0 edge across which to insert quad loop cut(s).") = "",
    cuts: tag(int, "[loop_cut] number of parallel loop cuts (default 1).") = 1,
    other_target: tag(str, "[bridge] optional second LOD object to join into target and bridge.") = "",
    loop_a: tag(str, "[bridge] optional comma-list vertex IDs of first boundary loop.") = "",
    loop_b: tag(str, "[bridge] optional comma-list vertex IDs of second boundary loop.") = "",
    bridge_segments: tag(int, "[bridge] bridge segment spans (default 1).") = 1,
    axis: tag(str, "[profile] slice axis X | Y | Z (default Z).") = "Z",
    heights_mm: tag(str, "[profile] optional JSON list of slice positions in mm.") = "",
    head_h_mm: tag(float, "[profile] head height in mm for head-unit proportion ratios.") = 240.0,
    nodes: tag(str, "[from_skeleton] JSON list of {id, pos_mm:[x,y,z], parent, rx_mm, rz_mm, tag}.") = "",
    branch_smoothing: tag(float, "[from_skeleton] Skin modifier branch smoothing (0..1).") = 0.35,
    # window selection
    region: tag(str, "[open] semantic region tag name (or comma-list union).") = "",
    seam: tag(str, "[open] 'regionA,regionB' to open a local window straddling their junction.") = "",
    from_selection: tag(bool, "[open] open window mapped from live Blender Edit/mesh selection.") = False,
    x_range_mm: tag(str, "[open] optional JSON [xmin, xmax] object-mm spatial face filter.") = "",
    y_range_mm: tag(str, "[open] optional JSON [ymin, ymax] object-mm spatial face filter.") = "",
    z_range_mm: tag(str, "[open/extract_shell] optional JSON [zmin, zmax] object-mm spatial face filter.") = "",
    plane_range: tag(str, "[open/extract_shell] optional JSON {origin_mm, axis, range_mm:[d0,d1]} oriented slice filter.") = "",
    pivot: tag(str, "[edit] optional 'pin:<name>' or JSON [x,y,z] mm custom pivot for scale/rotate_deg.") = "",
    blend_radius_mm: tag(float, "[edit] smooth organic joint-blend radius in mm around `pivot`.") = 0.0,
    propagate_to: tag(str, "[edit] comma-list/globs of linked soft meshes (e.g. 'Hair_*,Outfit_*') to follow this edit.") = "",
    rigid_follow: tag(str, "[edit] comma-list/globs of rigid meshes (e.g. 'Eyeball_*,Hair_Clip_*') to follow rigidly.") = "",
    follow_radius_mm: tag(float, "[edit] influence radius in mm for `propagate_to` / `rigid_follow` (default 85).") = 85.0,
    around_mm: tag(str, "[open] optional JSON [x,y,z] mm geodesic center for surface patch selection.") = "",
    around: tag(str, "[open] 'pin:<name>' or JSON [x,y,z] mm geodesic center for surface patch selection.") = "",
    loop_edge: tag(str, "[open] JSON [v1, v2] to open the quad face strip touching that edge loop.") = "",
    radius_mm: tag(float, "[open] geodesic radius in mm around `around` / `around_mm`.") = None,
    pins: tag(str, "[pin] JSON list of {name, pos_mm|vert, mirror_x} landmarks to attach.") = "",
    pin_action: tag(str, "[pin] set | list | delete | clear (default list).") = "list",
    pairs: tag(str, "[measure] JSON list of [pinA, pinB] pairs for distance/head-ratio reporting.") = "",
    creases_path: tag(str, "[edit] JSON dict or list of {edge_path:[v0,v1,...], sharpness} shortest-path edge creases.") = "",
    annotate: tag(str, "[view] none | verts | faces | pins | verts+pins projected ID callouts on patch tiles.") = "none",
    show_context: tag(bool, "[view] show other scene meshes dimmed behind/around patch for clearance checks.") = False,
    context_objects: tag(str, "[view] optional comma-list of specific neighbor meshes to show as context.") = "",
    facing: tag(str, "[open] optional JSON [nx,ny,nz] face normal direction filter.") = "",
    facing_min: tag(float, "[open] minimum dot product with `facing` (default 0.25).") = 0.25,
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
    grab: tag(str, "[edit] JSON dict or list of {anchor, delta_mm, push_mm, scale, radius_mm, metric:'geodesic'|'euclidean', falloff} soft sculpt.") = "",
    conform: tag(str, "[edit] JSON {target_object, min_clearance_mm, mode:'outside'|'shrinkwrap'|'band', strength} clearance wrap.") = "",
    clear_deltas: tag(bool, "[edit] clear stored finer-level deltas inside the active window.") = False,
    damp_deltas: tag(float, "[edit] scale stored finer-level deltas inside the active window by 0..1.") = None,
    against: tag(str, "[diagnose] optional comma-list of objects to check inter-mesh clearance/penetration against.") = "",
    points_mm: tag(str, "[create_strand] JSON list of 3D polyline spine points [[x,y,z],...] in mm.") = "",
    width_mm: tag(str, "[create_strand] scalar or JSON list of strand widths along spine in mm.") = "",
    thickness_mm: tag(str, "[create_strand/extract_shell] strand thickness or shell solidify thickness in mm.") = "",
    strand_profile: tag(str, "[create_strand] diamond | crescent | flat | oval.") = "diamond",
    align_to_object: tag(str, "[create_strand] optional reference mesh name to align strand normals/clearance to.") = "",
    offset_mm: tag(float, "[extract_shell] outward normal offset in mm.") = 4.0,
    flare_bottom_mm: tag(float, "[extract_shell] optional outward bottom flare in mm.") = 0.0,
    color: tag(str, "[material] JSON [r,g,b] or [r,g,b,a] base color (0..1).") = "",
    roughness: tag(float, "[material] Principled roughness (default 0.55).") = 0.55,
    creases: tag(str, "[edit] JSON {'a,b': sharpness} or [[a,b,sharpness],...] semi-sharp Catmull-Clark edge creases.") = "",
    crease_border: tag(float, "[edit] set semi-sharp edge crease weight along the window's border loop.") = None,
    smooth_iters: tag(int, "[edit] Laplacian relax passes inside the window.") = 0,
    relax_iters: tag(int, "[edit] volume-preserving tangential quad relax passes inside the window.") = 0,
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

    if o == "loft":
        p = {
            "name": name or target or "LODLoft",
            "sections": _maybe_json(sections),
            "sides": sides,
            "levels": levels,
            "cap_start": cap_start,
            "cap_end": cap_end,
        }
        if display_level is not None:
            p["display_level"] = display_level
        if tag_name:
            p["tag"] = tag_name
        d = call_blender("lod_loft", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        return f"✓ lod loft {d['object']} ({d['sections']} rings × {d['sides']} sides): {_fmt_levels(d['levels'])} tags={d.get('tags')}"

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
            "roundness": roundness,
            "open_tip": open_tip,
            "mirror_x": mirror_x,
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

    if o == "inset":
        p = {
            "target": target, "faces": faces, "region": region,
            "thickness_frac": thickness_frac, "depth_mm": depth_mm,
            "mirror_x": mirror_x, "tag": tag_name or name, "rim_tag": rim_tag,
        }
        d = call_blender("lod_inset", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        return f"✓ lod inset {d['object']}: inner={d['inner_faces_l0']} rim={len(d['rim_faces_l0'])}f {_fmt_levels(d['levels'])}"

    if o == "loop_cut":
        p = {"target": target, "edge": _maybe_json(edge), "cuts": cuts, "mirror_x": mirror_x}
        d = call_blender("lod_loop_cut", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        return f"✓ lod loop_cut {d['object']}: cut {d['ring_edges_cut']} ring edges × {d['cuts']} {_fmt_levels(d['levels'])}"

    if o == "delete_faces":
        p = {"target": target, "faces": faces, "region": region, "mirror_x": mirror_x}
        d = call_blender("lod_delete_faces", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        return f"✓ lod delete_faces {d['object']}: -{d['deleted_faces_l0']}f, loops={d['boundary_loops']}"

    if o == "bridge":
        p = {
            "target": target, "other_target": other_target,
            "loop_a": loop_a, "loop_b": loop_b,
            "segments": bridge_segments, "tag": tag_name or name or "bridge",
        }
        d = call_blender("lod_bridge", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        return f"✓ lod bridge {d['object']}: loops={d['bridged_loop_counts']} +{d['created_faces_l0']}f {_fmt_levels(d['levels'])}"

    if o == "symmetrize":
        d = call_blender("lod_symmetrize", {"target": target, "source_side": name or "+X", "rebuild_half": bool(mirror_x)})
        if not d.get("success"):
            return d.get("error", pretty(d))
        return f"✓ lod symmetrize {d['object']} ({d['source_side']}): paired {d['paired_l0_verts']}/{d['total_l0_verts']} L0v, synced {d['symmetrized_l0']} L0 + {d['symmetrized_fine']} fine"

    if o == "profile":
        p = {"target": target, "axis": axis, "steps": steps, "head_h_mm": head_h_mm}
        if level is not None:
            p["level"] = level
        if heights_mm:
            p["heights_mm"] = _maybe_json(heights_mm)
        d = call_blender("lod_profile", p)
        if not d.get("success"):
            return d.get("error", pretty(d))
        lines = [
            f"lod profile {d['object']} @ L{d['level']} ({d['axis']}): "
            f"span={d['bounds_mm']['span']}mm ({d.get('total_heads')}H)"
        ]
        for s in d["slices"]:
            if s.get("empty"):
                continue
            sh = f" [2 shells: L={s['shells']['left_w_mm']}×{s['shells']['left_d_mm']}]" if s.get("shells") else ""
            sq = f" sq={s['corner_ratio']}" if s.get("corner_ratio") is not None else ""
            lines.append(
                f"  Z={s['pos_mm']:6.1f} ({s.get('heads',0):4.2f}H) | W={s['width_mm']:5.1f} D={s['depth_mm']:5.1f} "
                f"Y[{s['y_front_mm']:+5.1f}..{s['y_back_mm']:+5.1f} ctr={s['y_center_mm']:+5.1f}]{sq}{sh}"
            )
        return "\n".join(lines)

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
        if x_range_mm:
            p["x_range_mm"] = _maybe_json(x_range_mm)
        if y_range_mm:
            p["y_range_mm"] = _maybe_json(y_range_mm)
        if z_range_mm:
            p["z_range_mm"] = _maybe_json(z_range_mm)
        if plane_range:
            p["plane_range"] = _maybe_json(plane_range)
        if around_mm:
            p["around_mm"] = _maybe_json(around_mm)
        if around:
            p["around"] = _maybe_json(around)
        if loop_edge:
            p["loop_edge"] = _maybe_json(loop_edge)
        if radius_mm is not None:
            p["radius_mm"] = radius_mm
        if facing:
            p["facing"] = _maybe_json(facing)
            p["facing_min"] = facing_min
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
            "relax_iters": relax_iters,
            "blend_radius_mm": blend_radius_mm,
            "follow_radius_mm": follow_radius_mm,
        }
        # Support inline one-shot scoping when window_id is omitted
        if target:
            p["target"] = target
        if level is not None:
            p["level"] = level
        if region:
            p["region"] = region
        if around:
            p["around"] = _maybe_json(around)
        if radius_mm is not None:
            p["radius_mm"] = radius_mm
        if plane_range:
            p["plane_range"] = _maybe_json(plane_range)
        if pivot:
            p["pivot"] = _maybe_json(pivot)
        if propagate_to:
            p["propagate_to"] = propagate_to
        if rigid_follow:
            p["rigid_follow"] = rigid_follow
        if grab:
            p["grab"] = _maybe_json(grab)
        if conform:
            p["conform"] = _maybe_json(conform)
        if clear_deltas:
            p["clear_deltas"] = True
        if damp_deltas is not None:
            p["damp_deltas"] = damp_deltas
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
        if creases_path:
            p["creases_path"] = _maybe_json(creases_path)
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

    if o == "pin":
        p = {"target": target, "action": pin_action, "mirror_x": mirror_x}
        if name:
            p["name"] = name
        if pins:
            p["pins"] = _maybe_json(pins)
        d = call_blender("lod_pin", p)
        return pretty(d) if not d.get("success") else pretty(d)

    if o == "measure":
        p = {"target": target, "head_h_mm": head_h_mm}
        if pairs:
            p["pairs"] = _maybe_json(pairs)
        return pretty(call_blender("lod_measure", p))

    if o == "loops":
        return pretty(call_blender("lod_loops", {"target": target, "level": level, "edge": _maybe_json(edge)}))

    if o == "diagnose":
        p = {"target": target, "against": against}
        if level is not None:
            p["level"] = level
        if z_range_mm:
            p["z_range_mm"] = _maybe_json(z_range_mm)
        return pretty(call_blender("lod_diagnose", p))

    if o == "create_strand":
        p = {
            "name": name or target or "LODStrand",
            "points_mm": _maybe_json(points_mm),
            "profile": strand_profile,
            "levels": levels,
            "mirror_x": mirror_x,
        }
        if width_mm:
            p["width_mm"] = _maybe_json(width_mm)
        if thickness_mm:
            p["thickness_mm"] = _maybe_json(thickness_mm)
        if align_to_object:
            p["align_to_object"] = align_to_object
        return pretty(call_blender("lod_create_strand", p))

    if o == "extract_shell":
        p = {
            "source": target, "name": name or f"{target}_Shell",
            "region": region, "offset_mm": offset_mm,
            "thickness_mm": float(_maybe_json(thickness_mm) or 3.0),
            "flare_bottom_mm": flare_bottom_mm, "levels": levels,
        }
        if z_range_mm:
            p["z_range_mm"] = _maybe_json(z_range_mm)
        if plane_range:
            p["plane_range"] = _maybe_json(plane_range)
        return pretty(call_blender("lod_extract_shell", p))

    if o == "material":
        p = {"target": target, "name": name or f"Mat_{target}", "region": region, "roughness": roughness}
        if color:
            p["color"] = _maybe_json(color)
        return pretty(call_blender("lod_material", p))

    if o == "view":
        p = {
            "window_id": window_id,
            "basis": basis,
            "wireframe": wireframe,
            "tile_size": tile_size,
            "samples": samples,
            "annotate": annotate,
            "show_context": show_context,
        }
        if context_objects:
            p["context_objects"] = context_objects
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
