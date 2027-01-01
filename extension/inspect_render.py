"""Visual checkpointing, 2x2 turnaround contact sheets, camera rig, and viewport tools.

Key v2 features:
- `turnaround_sheet`: renders a 2x2 contact sheet (FRONT / 3/4 / SIDE / BACK or ortho)
  in `clay`, `wireframe` (TRUE quad edge flow via Geometry Nodes, NOT triangulated),
  or `shaded` mode, using pure numpy + bpy.data.images (zero PIL dependency).
- Exact FOV-based `fit_camera_distance` (fixes v1's 2x-too-far `rig fit=True` bug).
- Always restores every temporary modifier, nodegroup, material, light, camera,
  override, and render setting in a `try ... finally:` block.
"""

import math
import os
import tempfile
import uuid

import bmesh
import bpy
import mathutils
import numpy as np

from .common import (
    eval_world_bbox,
    eval_world_bbox_corners,
    eval_world_center,
    is_collection_instance,
    iter_world_meshes,
    resolve_camera,
    resolve_targets,
    scene_mesh_objects,
    scene_renderable_objects,
    set_collection_excluded,
    split_target_names,
)

_FORMATS = {"PNG", "JPEG", "OPEN_EXR", "TIFF", "WEBP"}
_SHADING_TYPES = {"WIREFRAME", "SOLID", "MATERIAL", "RENDERED"}
_FOCUS_KEY = "bb_focus_target"

# Compact 5x7 bitmap font (rows top-to-bottom) for tile labels
_FONT_5X7 = {
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11100", "10010", "10001", "10001", "10001", "10010", "11100"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01110"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "10010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    "0": ["01110", "10011", "10101", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["01110", "10000", "11110", "10001", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00001", "01110"],
    "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    ":": ["00000", "01100", "01100", "00000", "01100", "01100", "00000"],
    "_": ["00000", "00000", "00000", "00000", "00000", "00000", "11111"],
    " ": ["00000", "00000", "00000", "00000", "00000", "00000", "00000"],
}


def _draw_label(canvas_topdown, text, x0, y0, scale=2):
    """Draw a dark translucent badge + crisp white bitmap label onto a top-down RGBA array."""
    text = text.upper()
    ch, cw, _ = canvas_topdown.shape
    pad = 4 * scale // 2
    char_w = 6 * scale
    tw = max(1, len(text) * char_w - scale)
    th = 7 * scale
    bx0 = max(0, x0)
    by0 = max(0, y0)
    bx1 = min(cw, bx0 + tw + 2 * pad)
    by1 = min(ch, by0 + th + 2 * pad)
    if bx1 > bx0 and by1 > by0:
        region = canvas_topdown[by0:by1, bx0:bx1, :3]
        canvas_topdown[by0:by1, bx0:bx1, :3] = region * 0.22 + np.array([0.05, 0.05, 0.07], dtype=np.float32) * 0.78
        canvas_topdown[by0:by1, bx0:bx1, 3] = 1.0

    cx = bx0 + pad
    cy = by0 + pad
    for ch_sym in text:
        glyph = _FONT_5X7.get(ch_sym, _FONT_5X7[" "])
        for ry, row in enumerate(glyph):
            for rx, bit in enumerate(row):
                if bit == "1":
                    px0 = cx + rx * scale
                    py0 = cy + ry * scale
                    px1 = min(cw, px0 + scale)
                    py1 = min(ch, py0 + scale)
                    if px0 >= 0 and py0 >= 0 and px1 > px0 and py1 > py0:
                        canvas_topdown[py0:py1, px0:px1, :] = 1.0
        cx += char_w


def _draw_overlay_items(tile_topdown, overlay):
    """Draw projected ruler lines, crosshairs, dots, and text tags onto a single tile."""
    if not overlay:
        return
    th, tw, _ = tile_topdown.shape
    for hl in overlay.get("hlines") or []:
        y = int(round(hl["y"]))
        col = np.array(hl.get("color", (0.25, 0.88, 0.95)), dtype=np.float32)
        alpha = float(hl.get("alpha", 0.55))
        if 0 <= y < th:
            tile_topdown[y, :, :3] = tile_topdown[y, :, :3] * (1.0 - alpha) + col * alpha
            if hl.get("label"):
                _draw_label(tile_topdown, hl["label"], 6, max(2, y - 10), scale=1)
    for vl in overlay.get("vlines") or []:
        x = int(round(vl["x"]))
        col = np.array(vl.get("color", (0.95, 0.35, 0.35)), dtype=np.float32)
        alpha = float(vl.get("alpha", 0.45))
        if 0 <= x < tw:
            tile_topdown[:, x, :3] = tile_topdown[:, x, :3] * (1.0 - alpha) + col * alpha
    for pt in overlay.get("points") or []:
        px, py = int(round(pt["x"])), int(round(pt["y"]))
        rad = int(pt.get("r", 3))
        col = np.array(pt.get("color", (1.0, 0.92, 0.2)), dtype=np.float32)
        y0, y1 = max(0, py - rad), min(th, py + rad + 1)
        x0, x1 = max(0, px - rad), min(tw, px + rad + 1)
        if y1 > y0 and x1 > x0:
            tile_topdown[y0:y1, x0:x1, :3] = col
            tile_topdown[y0:y1, x0:x1, 3] = 1.0
        if pt.get("label"):
            _draw_label(tile_topdown, pt["label"], min(tw - 30, px + rad + 2), max(2, py - 6), scale=1)


def _compose_grid_sheet(tile_paths, labels, out_path, cols=2, gap=4, overlays=None):
    """Stitch N equal-sized PNG tiles into a labeled cols×rows contact sheet using pure numpy."""
    imgs = []
    tiles_topdown = []
    try:
        for idx_p, p in enumerate(tile_paths):
            im = bpy.data.images.load(p, check_existing=False)
            imgs.append(im)
            w, h = im.size[0], im.size[1]
            arr = np.empty(w * h * 4, dtype=np.float32)
            im.pixels.foreach_get(arr)
            arr = arr.reshape((h, w, 4))[::-1, :, :].copy()
            if overlays and idx_p < len(overlays) and overlays[idx_p]:
                _draw_overlay_items(arr, overlays[idx_p])
            tiles_topdown.append(arr)

        th, tw, _ = tiles_topdown[0].shape
        n = len(tiles_topdown)
        cols = max(1, min(cols, n))
        rows = (n + cols - 1) // cols
        out_w = tw * cols + gap * max(0, cols - 1)
        out_h = th * rows + gap * max(0, rows - 1)
        canvas = np.empty((out_h, out_w, 4), dtype=np.float32)
        canvas[:, :, 0] = 0.06
        canvas[:, :, 1] = 0.06
        canvas[:, :, 2] = 0.075
        canvas[:, :, 3] = 1.0

        for idx, (tile, label) in enumerate(zip(tiles_topdown, labels)):
            r = idx // cols
            c = idx % cols
            ry = r * (th + gap)
            rx = c * (tw + gap)
            canvas[ry:ry + th, rx:rx + tw, :] = tile
            _draw_label(canvas, label, rx + 8, ry + 8, scale=max(2, tw // 256))

        out_img = bpy.data.images.new(f"_bb_sheet_{uuid.uuid4().hex[:6]}", width=out_w, height=out_h, alpha=True)
        imgs.append(out_img)
        out_img.pixels.foreach_set(canvas[::-1, :, :].ravel())
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        out_img.filepath_raw = out_path
        out_img.file_format = 'PNG'
        out_img.save()
        return out_w, out_h
    finally:
        for im in imgs:
            try:
                bpy.data.images.remove(im)
            except Exception:
                pass


def _compose_contact_sheet(tile_paths, labels, out_path, gap=4, overlays=None):
    """Stitch 4 equal-sized PNG tiles into a labeled 2x2 contact sheet using pure numpy."""
    return _compose_grid_sheet(tile_paths, labels, out_path, cols=2, gap=gap, overlays=overlays)


# ── Engine & Cycles helpers ───────────────────────────────────────────────────

def _available_engines():
    scene = bpy.context.scene
    names = set()
    try:
        names.update(e.identifier for e in type(scene.render).bl_rna.properties["engine"].enum_items)
    except Exception:
        pass
    for cls in bpy.types.RenderEngine.__subclasses__():
        bl_idname = getattr(cls, "bl_idname", None)
        if bl_idname:
            names.add(bl_idname)
    names.add(scene.render.engine)
    return sorted(names)


def _cycles_preflight():
    addon = bpy.context.preferences.addons.get("cycles")
    if addon is None:
        return {"addon_enabled": False, "gpu_devices_enabled": []}
    prefs = addon.preferences
    for refresh in ("refresh_devices", "get_devices"):
        fn = getattr(prefs, refresh, None)
        if fn is not None:
            try:
                fn()
                break
            except Exception:
                pass
    devices = [{"name": d.name, "type": d.type, "enabled": bool(d.use)} for d in getattr(prefs, "devices", [])]
    gpu_on = [d["name"] for d in devices if d["enabled"] and d["type"] != 'CPU']
    return {
        "addon_enabled": True,
        "compute_device_type": getattr(prefs, "compute_device_type", None),
        "devices": devices,
        "gpu_devices_enabled": gpu_on,
    }


def _ensure_cycles_gpu_if_available(scene):
    addon = bpy.context.preferences.addons.get("cycles")
    if addon is None:
        scene.cycles.device = 'CPU'
        return 'CPU'
    prefs = addon.preferences
    for backend in ('OPTIX', 'CUDA', 'HIP', 'METAL', 'ONEAPI'):
        try:
            prefs.compute_device_type = backend
        except TypeError:
            continue
        for refresh in ("refresh_devices", "get_devices"):
            fn = getattr(prefs, refresh, None)
            if fn is not None:
                try:
                    fn()
                    break
                except Exception:
                    pass
        matching = [d for d in getattr(prefs, "devices", []) if d.type == backend]
        if matching:
            for d in prefs.devices:
                d.use = (d.type == backend)
            scene.cycles.device = 'GPU'
            return backend
    scene.cycles.device = 'CPU'
    return 'CPU'


# ── Exact FOV-based camera fitting ────────────────────────────────────────────

def _union_eval_bounds(objs):
    xs0, ys0, zs0, xs1, ys1, zs1 = [], [], [], [], [], []
    all_corners = []
    for o in objs:
        bb = eval_world_bbox(o)
        xs0.append(bb[0])
        ys0.append(bb[1])
        zs0.append(bb[2])
        xs1.append(bb[3])
        ys1.append(bb[4])
        zs1.append(bb[5])
        all_corners.extend(eval_world_bbox_corners(o))
    lo = mathutils.Vector((min(xs0), min(ys0), min(zs0)))
    hi = mathutils.Vector((max(xs1), max(ys1), max(zs1)))
    center = (lo + hi) * 0.5
    diag = (hi - lo).length
    return center, diag, all_corners


def _camera_basis_from_angles(azimuth_deg, elevation_deg):
    """Return (dir_from_subject, forward_to_subject, right, up) vectors.

    azimuth=0 is front (-Y looking toward +Y); azimuth=90 is right (+X looking toward -X).
    """
    az = math.radians(float(azimuth_deg))
    el = math.radians(float(elevation_deg))
    cos_el = math.cos(el)
    dir_from_subj = mathutils.Vector((
        math.sin(az) * cos_el,
        -math.cos(az) * cos_el,
        math.sin(el),
    )).normalized()
    forward = -dir_from_subj
    world_up = mathutils.Vector((0.0, 0.0, 1.0))
    if abs(forward.dot(world_up)) > 0.995:
        world_up = mathutils.Vector((0.0, 1.0, 0.0))
    right = forward.cross(world_up).normalized()
    up = right.cross(forward).normalized()
    return dir_from_subj, forward, right, up


def _fov_half_tangents(cam_data, res_x, res_y):
    aspect = float(res_x) / max(float(res_y), 1.0)
    lens = max(float(cam_data.lens), 1.0)
    sw = float(cam_data.sensor_width)
    sh = float(cam_data.sensor_height)
    fit = getattr(cam_data, "sensor_fit", "AUTO")
    if fit == "HORIZONTAL" or (fit == "AUTO" and aspect >= 1.0):
        tan_h = (sw * 0.5) / lens
        tan_v = tan_h / aspect
    else:
        tan_v = (sh * 0.5) / lens
        tan_h = tan_v * aspect
    return tan_h, tan_v


def fit_camera_distance(cam_data, corners, center, azimuth_deg, elevation_deg,
                        res_x, res_y, fill=0.75):
    """Exact projection distance so every bbox corner fits inside `fill` fraction of frame."""
    _dir_from, forward, right, up = _camera_basis_from_angles(azimuth_deg, elevation_deg)
    tan_h, tan_v = _fov_half_tangents(cam_data, res_x, res_y)
    fill = max(0.2, min(0.95, float(fill)))

    need = 0.05
    for c in corners:
        rel = c - center
        rx = abs(rel.dot(right))
        ry = abs(rel.dot(up))
        rz = rel.dot(forward)  # >0 farther from cam, <0 closer to cam
        need_h = rx / (fill * tan_h) - rz
        need_v = ry / (fill * tan_v) - rz
        need = max(need, need_h, need_v)
    return max(need, 0.05)


def _aim_object_at(obj, pos, target):
    obj.location = pos
    direction = target - pos
    if direction.length < 1e-6:
        direction = mathutils.Vector((0.0, 1.0, 0.0))
    obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()


# ── Temporary Clay / True Quad-Wireframe / Studio Lights ──────────────────────

def _make_clay_material(name="_BB_Clay", color=(0.52, 0.50, 0.46, 1.0), roughness=0.62):
    mat = bpy.data.materials.new(name=name)
    if mat.node_tree is None:
        mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    bsdf = nt.nodes.new('ShaderNodeBsdfPrincipled')
    bsdf.inputs['Base Color'].default_value = color
    bsdf.inputs['Roughness'].default_value = roughness
    nt.links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])
    return mat


def _make_wire_material(name="_BB_Wire", color=(0.05, 0.06, 0.08, 1.0)):
    mat = bpy.data.materials.new(name=name)
    if mat.node_tree is None:
        mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    emit = nt.nodes.new('ShaderNodeEmission')
    emit.inputs['Color'].default_value = color
    emit.inputs['Strength'].default_value = 1.0
    nt.links.new(emit.outputs['Emission'], out.inputs['Surface'])
    return mat


def _build_quad_wire_nodegroup(clay_mat, wire_mat, radius):
    ng = bpy.data.node_groups.new(f"_BB_QuadWire_{uuid.uuid4().hex[:6]}", 'GeometryNodeTree')
    ng.interface.new_socket('Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')
    ng.interface.new_socket('Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
    ns = ng.nodes
    ls = ng.links
    gin = ns.new('NodeGroupInput')
    gout = ns.new('NodeGroupOutput')
    sm_clay = ns.new('GeometryNodeSetMaterial')
    sm_clay.inputs['Material'].default_value = clay_mat
    m2c = ns.new('GeometryNodeMeshToCurve')
    circ = ns.new('GeometryNodeCurvePrimitiveCircle')
    circ.inputs['Resolution'].default_value = 3
    circ.inputs['Radius'].default_value = float(radius)
    c2m = ns.new('GeometryNodeCurveToMesh')
    sm_wire = ns.new('GeometryNodeSetMaterial')
    sm_wire.inputs['Material'].default_value = wire_mat
    join = ns.new('GeometryNodeJoinGeometry')

    ls.new(gin.outputs[0], sm_clay.inputs['Geometry'])
    ls.new(gin.outputs[0], m2c.inputs['Mesh'])
    ls.new(m2c.outputs['Curve'], c2m.inputs['Curve'])
    ls.new(circ.outputs['Curve'], c2m.inputs['Profile Curve'])
    ls.new(c2m.outputs['Mesh'], sm_wire.inputs['Geometry'])
    ls.new(sm_clay.outputs['Geometry'], join.inputs['Geometry'])
    ls.new(sm_wire.outputs['Geometry'], join.inputs['Geometry'])
    ls.new(join.outputs['Geometry'], gout.inputs[0])
    return ng


def _spawn_studio_rig(scene, center, diag):
    """Create temporary soft 3-point AREA studio lights scaled to subject diagonal."""
    created = []
    r = max(diag * 2.2, 0.8)
    specs = [
        ("Key", 38.0, 42.0, r, 1.0, (1.0, 0.96, 0.92), 18.0 * r * r),
        ("Fill", -52.0, 22.0, r * 1.15, 1.4, (0.86, 0.92, 1.0), 7.5 * r * r),
        ("Rim", 155.0, 35.0, r * 1.05, 0.9, (0.95, 0.97, 1.0), 11.0 * r * r),
    ]
    for label, az, el, dist, size_scale, col, energy in specs:
        ld = bpy.data.lights.new(name=f"_BB_{label}", type='AREA')
        ld.energy = energy
        ld.color = col
        ld.size = max(diag * 0.85 * size_scale, 0.35)
        lo = bpy.data.objects.new(name=f"_BB_{label}", object_data=ld)
        scene.collection.objects.link(lo)
        dir_from, _, _, _ = _camera_basis_from_angles(az, el)
        _aim_object_at(lo, center + dir_from * dist, center)
        created.append(lo)
    return created


def _make_neutral_world():
    w = bpy.data.worlds.new(name=f"_BB_World_{uuid.uuid4().hex[:6]}")
    if w.node_tree is None:
        w.use_nodes = True
    nt = w.node_tree
    bg = next((n for n in nt.nodes if n.type == 'BACKGROUND'), None)
    if bg is not None:
        bg.inputs['Color'].default_value = (0.14, 0.145, 0.16, 1.0)
        bg.inputs['Strength'].default_value = 0.85
    return w


def _pick_render_engine(scene, requested_engine=None):
    if requested_engine:
        scene.render.engine = requested_engine
        if requested_engine == 'CYCLES':
            _ensure_cycles_gpu_if_available(scene)
        return scene.render.engine
    # Prefer Cycles GPU when available (super fast + clean material/clay parity on RTX);
    # otherwise fall back to BLENDER_EEVEE.
    avail = _available_engines()
    if 'CYCLES' in avail:
        scene.render.engine = 'CYCLES'
        backend = _ensure_cycles_gpu_if_available(scene)
        if backend != 'CPU':
            return 'CYCLES'
    if 'BLENDER_EEVEE' in avail:
        scene.render.engine = 'BLENDER_EEVEE'
        return 'BLENDER_EEVEE'
    return scene.render.engine


# ── Turnaround Contact Sheet ──────────────────────────────────────────────────

def turnaround_sheet(params=None):
    """Render a 2x2 turnaround contact sheet in clay, wireframe (true quad edges), or shaded."""
    params = params or {}
    style = (params.get("style") or "clay").lower().strip()
    if style not in ("clay", "wireframe", "shaded"):
        return {"error": f"style must be 'clay', 'wireframe', or 'shaded' (got {style!r})"}
    wireframe_basis = (params.get("wireframe_basis") or "cage").lower().strip()
    if wireframe_basis not in ("cage", "evaluated"):
        return {"error": f"wireframe_basis must be 'cage' or 'evaluated' (got {wireframe_basis!r})"}
    preset = (params.get("preset") or "standard").lower().strip()
    if preset == "ortho":
        angles = [
            ("FRONT", 0.0, 4.0),
            ("SIDE", 90.0, 4.0),
            ("TOP", 0.0, 86.0),
            ("3/4", 36.0, 26.0),
        ]
    elif preset == "proportions":
        angles = [
            ("FRONT", 0.0, 0.0),
            ("3/4", 35.0, 8.0),
            ("SIDE", 90.0, 0.0),
            ("BACK", 180.0, 0.0),
        ]
    else:
        angles = [
            ("FRONT", 0.0, 12.0),
            ("3/4", 38.0, 24.0),
            ("SIDE", 90.0, 12.0),
            ("BACK", 180.0, 16.0),
        ]

    targets_param = params.get("targets")
    if targets_param:
        objs, err = resolve_targets(targets_param, include_instances=True)
        if err:
            return {"error": err}
        objs = [o for o in objs if o.type == 'MESH' or is_collection_instance(o)]
    else:
        objs = scene_renderable_objects()
    if not objs:
        return {"error": "No visible mesh or instance objects to frame for turnaround"}

    tile_size = max(128, min(1024, int(params.get("tile_size") or 512)))
    lens = float(params.get("lens") or 50.0)
    fill = float(params.get("fill") or 0.74)
    samples = params.get("samples")
    if samples is None:
        samples = 16 if style in ("clay", "wireframe") else 32
    samples = max(1, int(samples))

    out_path = params.get("filepath")
    if out_path:
        out_path = os.path.abspath(os.path.expanduser(out_path))
    else:
        base_dir = os.path.expanduser("~/blender-designs/turnarounds")
        os.makedirs(base_dir, exist_ok=True)
        out_path = os.path.join(base_dir, f"turnaround_{style}_{uuid.uuid4().hex[:6]}.png")

    scene = bpy.context.scene
    vl = bpy.context.view_layer
    center, diag, corners = _union_eval_bounds(objs)

    # Optional tight crop framing (for instant head/face/torso/hand/foot close-ups!)
    crop_z = params.get("crop_z_mm")
    crop_x = params.get("crop_x_mm")
    crop_y = params.get("crop_y_mm")
    focus_pt = params.get("focus_point_mm")
    focus_rad = params.get("focus_radius_mm")
    if focus_pt is not None and len(focus_pt) == 3:
        fc = mathutils.Vector([float(c) / 1000.0 for c in focus_pt])
        fr = max(0.01, float(focus_rad or 120.0) / 1000.0)
        corners = [
            fc + mathutils.Vector((sx * fr, sy * fr, sz * fr))
            for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)
        ]
        center = fc
        diag = (corners[-1] - corners[0]).length
    elif crop_z is not None or crop_x is not None or crop_y is not None:
        dg_c = bpy.context.evaluated_depsgraph_get()
        pts_in = []
        z0 = float(crop_z[0]) / 1000.0 if crop_z else -1e9
        z1 = float(crop_z[1]) / 1000.0 if crop_z else 1e9
        x0 = float(crop_x[0]) / 1000.0 if crop_x else -1e9
        x1 = float(crop_x[1]) / 1000.0 if crop_x else 1e9
        y0 = float(crop_y[0]) / 1000.0 if crop_y else -1e9
        y1 = float(crop_y[1]) / 1000.0 if crop_y else 1e9
        for o in objs:
            if o.type != 'MESH':
                continue
            oe = o.evaluated_get(dg_c)
            me = oe.to_mesh()
            if me is None:
                continue
            mw_o = o.matrix_world
            for v in me.vertices:
                wp = mw_o @ v.co
                if x0 <= wp.x <= x1 and y0 <= wp.y <= y1 and z0 <= wp.z <= z1:
                    pts_in.append(wp)
            oe.to_mesh_clear()
        if pts_in:
            lo_c = mathutils.Vector((min(p.x for p in pts_in), min(p.y for p in pts_in), min(p.z for p in pts_in)))
            hi_c = mathutils.Vector((max(p.x for p in pts_in), max(p.y for p in pts_in), max(p.z for p in pts_in)))
            center = (lo_c + hi_c) * 0.5
            diag = max(0.02, (hi_c - lo_c).length)
            corners = [
                mathutils.Vector((cx, cy, cz))
                for cx in (lo_c.x, hi_c.x) for cy in (lo_c.y, hi_c.y) for cz in (lo_c.z, hi_c.z)
            ]

    ruler_step_mm = params.get("ruler_step_mm")
    if ruler_step_mm is None and params.get("grid_heads"):
        ruler_step_mm = float(params.get("head_h_mm") or 240.0)

    # Save scene state to restore cleanly in finally
    saved = {
        "engine": scene.render.engine,
        "rx": scene.render.resolution_x,
        "ry": scene.render.resolution_y,
        "rp": scene.render.resolution_percentage,
        "fmt": scene.render.image_settings.file_format,
        "filepath": scene.render.filepath,
        "camera": scene.camera,
        "world": scene.world,
        "mat_override": vl.material_override,
        "transparent": scene.render.film_transparent,
        "cycles_samples": scene.cycles.samples if hasattr(scene, "cycles") else None,
        "cycles_denoise": scene.cycles.use_denoising if hasattr(scene, "cycles") else None,
        "eevee_samples": scene.eevee.taa_render_samples if hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples") else None,
    }
    saved_lights_hide = []
    saved_subsurf_mods = []
    temp_objs = []
    temp_mats = []
    temp_ngs = []
    temp_mods = []
    temp_worlds = []
    skipped_wire = []
    tile_dir = tempfile.mkdtemp(prefix="bb_ta_")

    tex_limit = params.get("texture_limit")
    if tex_limit is not None and hasattr(scene, "cycles") and hasattr(scene.cycles, "texture_limit_render"):
        saved["use_simplify"] = bool(scene.render.use_simplify)
        saved["tex_limit_render"] = scene.cycles.texture_limit_render
        scene.render.use_simplify = True
        scene.cycles.texture_limit_render = str(tex_limit)
    try:
        try:
            engine = _pick_render_engine(scene, params.get("engine"))
        except TypeError:
            return {"error": f"render engine not available; available: {_available_engines()}"}

        scene.render.resolution_x = tile_size
        scene.render.resolution_y = tile_size
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = 'PNG'
        scene.render.film_transparent = False
        if engine == 'CYCLES':
            scene.cycles.samples = samples
            scene.cycles.use_denoising = True
        elif hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = samples

        # Temporary camera
        cam_data = bpy.data.cameras.new(name="_BB_TACam")
        cam_data.lens = lens
        cam_data.clip_start = max(0.001, diag * 0.002)
        cam_data.clip_end = max(100.0, diag * 100.0)
        cam_obj = bpy.data.objects.new(name="_BB_TACam", object_data=cam_data)
        scene.collection.objects.link(cam_obj)
        temp_objs.append(cam_obj)
        scene.camera = cam_obj

        # Lighting & material overrides per style
        has_lights = any(o.type == 'LIGHT' and not o.hide_render for o in scene.objects)
        if style in ("clay", "wireframe"):
            # Temporarily hide scene lights for clean neutral studio turnaround
            for o in scene.objects:
                if o.type == 'LIGHT' and not o.hide_render:
                    saved_lights_hide.append((o, o.hide_render))
                    o.hide_render = True
            temp_objs.extend(_spawn_studio_rig(scene, center, diag))
            tw = _make_neutral_world()
            temp_worlds.append(tw)
            scene.world = tw

        if style == "clay":
            clay_mat = _make_clay_material("_BB_Clay")
            temp_mats.append(clay_mat)
            vl.material_override = clay_mat
        elif style == "wireframe":
            clay_mat = _make_clay_material("_BB_WireClay", color=(0.76, 0.75, 0.72, 1.0), roughness=0.75)
            wire_mat = _make_wire_material("_BB_WireLine", color=(0.04, 0.05, 0.07, 1.0))
            temp_mats.extend([clay_mat, wire_mat])
            if wireframe_basis == "cage":
                # Temporarily disable SUBSURF/MULTIRES so wireframe shows crisp control-cage quads
                for o in objs:
                    if o.type != 'MESH':
                        continue
                    for m in o.modifiers:
                        if m.type in ('SUBSURF', 'MULTIRES') and (m.show_viewport or m.show_render):
                            saved_subsurf_mods.append((m, bool(m.show_viewport), bool(m.show_render)))
                            m.show_viewport = False
                            m.show_render = False
                bpy.context.view_layer.update()
            base_radius = max(diag * (0.0018 if wireframe_basis == "cage" else 0.0013), 0.00028)
            dg = bpy.context.evaluated_depsgraph_get()
            for o in objs:
                if o.type != 'MESH':
                    skipped_wire.append(o.name)
                    continue
                oe = o.evaluated_get(dg)
                me = oe.to_mesh()
                ecount = len(me.edges) if me is not None else 0
                if me is not None:
                    oe.to_mesh_clear()
                if ecount > 80_000:
                    skipped_wire.append(o.name)
                    continue
                scl = max(0.01, (abs(o.scale.x) + abs(o.scale.y) + abs(o.scale.z)) / 3.0)
                # Auto-thin wireframe tubes on denser meshes so clay stays clearly legible!
                density_scale = 1.0 / max(1.0, math.sqrt(max(ecount, 1) / 2200.0))
                ng = _build_quad_wire_nodegroup(clay_mat, wire_mat, (base_radius * density_scale) / scl)
                temp_ngs.append(ng)
                mod = o.modifiers.new(name="_BB_QuadWire", type='NODES')
                mod.node_group = ng
                temp_mods.append((o, mod))
        elif style == "shaded" and not has_lights:
            temp_objs.extend(_spawn_studio_rig(scene, center, diag))

        # Render 4 tiles
        from bpy_extras.object_utils import world_to_camera_view
        tile_paths = []
        labels = []
        tile_overlays = []
        z_lo_all = min(c.z for c in corners)
        z_hi_all = max(c.z for c in corners)
        for idx, (label, az, el) in enumerate(angles):
            dist = fit_camera_distance(
                cam_data, corners, center, az, el, tile_size, tile_size, fill=fill
            )
            dir_from, _, _, _ = _camera_basis_from_angles(az, el)
            _aim_object_at(cam_obj, center + dir_from * dist, center)
            bpy.context.view_layer.update()
            tp = os.path.join(tile_dir, f"tile_{idx}.png")
            scene.render.filepath = tp
            bpy.ops.render.render(write_still=True)
            tile_paths.append(tp)
            labels.append(label)

            ov = None
            if ruler_step_mm and float(ruler_step_mm) > 1.0 and abs(el) <= 15.0:
                step_m = float(ruler_step_mm) / 1000.0
                hlines = []
                z_cur = 0.0 if z_lo_all <= 0.05 else z_lo_all
                k_idx = 0
                while z_cur <= z_hi_all + step_m * 0.5 and k_idx < 20:
                    if z_cur >= z_lo_all - step_m * 0.25:
                        p_w = mathutils.Vector((center.x, center.y, z_cur))
                        ndc = world_to_camera_view(scene, cam_obj, p_w)
                        py = (1.0 - float(ndc.y)) * tile_size
                        if 10 < py < tile_size - 10:
                            lbl = f"{k_idx}H" if params.get("grid_heads") else f"{int(round(z_cur*1000))}"
                            hlines.append({"y": py, "label": lbl, "alpha": 0.42})
                    z_cur += step_m
                    k_idx += 1
                vlines = []
                if label in ("FRONT", "BACK"):
                    ndc0 = world_to_camera_view(scene, cam_obj, mathutils.Vector((0.0, center.y, center.z)))
                    vlines.append({"x": float(ndc0.x) * tile_size, "alpha": 0.35})
                ov = {"hlines": hlines, "vlines": vlines}
            tile_overlays.append(ov)

        out_w, out_h = _compose_contact_sheet(tile_paths, labels, out_path, overlays=tile_overlays)
        res_out = {
            "success": True,
            "filepath": out_path,
            "bytes": os.path.getsize(out_path) if os.path.isfile(out_path) else 0,
            "resolution": [out_w, out_h],
            "tile_size": tile_size,
            "style": style,
            "preset": preset,
            "engine": scene.render.engine,
            "samples": samples,
            "subjects": [o.name for o in objs],
            "skipped_wireframe": skipped_wire,
        }
        if style == "wireframe":
            res_out["wireframe_basis"] = wireframe_basis
        return res_out
    finally:
        # Remove temporary modifiers first
        for o, mod in temp_mods:
            try:
                o.modifiers.remove(mod)
            except Exception:
                pass
        # Restore any temporarily disabled subsurf/multires modifiers
        for m, prev_vp, prev_ren in saved_subsurf_mods:
            try:
                m.show_viewport = prev_vp
                m.show_render = prev_ren
            except Exception:
                pass
        # Restore hidden lights
        for o, prev in saved_lights_hide:
            try:
                o.hide_render = prev
            except Exception:
                pass
        # Restore scene state
        vl.material_override = saved["mat_override"]
        scene.camera = saved["camera"]
        scene.world = saved["world"]
        scene.render.engine = saved["engine"]
        scene.render.resolution_x = saved["rx"]
        scene.render.resolution_y = saved["ry"]
        scene.render.resolution_percentage = saved["rp"]
        scene.render.image_settings.file_format = saved["fmt"]
        scene.render.filepath = saved["filepath"]
        scene.render.film_transparent = saved["transparent"]
        if saved["cycles_samples"] is not None:
            scene.cycles.samples = saved["cycles_samples"]
        if saved["cycles_denoise"] is not None:
            scene.cycles.use_denoising = saved["cycles_denoise"]
        if saved["eevee_samples"] is not None and hasattr(scene, "eevee"):
            scene.eevee.taa_render_samples = saved["eevee_samples"]
        if "use_simplify" in saved:
            scene.render.use_simplify = saved["use_simplify"]
        if "tex_limit_render" in saved and hasattr(scene.cycles, "texture_limit_render"):
            scene.cycles.texture_limit_render = saved["tex_limit_render"]
        # Remove temporary datablocks
        for obj in temp_objs:
            data = obj.data
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except Exception:
                pass
            if data is not None:
                try:
                    if isinstance(data, bpy.types.Camera):
                        bpy.data.cameras.remove(data)
                    elif isinstance(data, bpy.types.Light):
                        bpy.data.lights.remove(data)
                except Exception:
                    pass
        for ng in temp_ngs:
            try:
                bpy.data.node_groups.remove(ng)
            except Exception:
                pass
        for mat in temp_mats:
            try:
                bpy.data.materials.remove(mat)
            except Exception:
                pass
        for tw in temp_worlds:
            try:
                bpy.data.worlds.remove(tw)
            except Exception:
                pass
        try:
            for fn in os.listdir(tile_dir):
                os.remove(os.path.join(tile_dir, fn))
            os.rmdir(tile_dir)
        except Exception:
            pass


# ── Single Render ─────────────────────────────────────────────────────────────

def render_to_file(params):
    filepath = params.get("filepath")
    if not filepath:
        base_dir = os.path.expanduser("~/blender-designs/renders")
        os.makedirs(base_dir, exist_ok=True)
        filepath = os.path.join(base_dir, f"render_{uuid.uuid4().hex[:6]}.png")

    scene = bpy.context.scene
    vl = bpy.context.view_layer
    cam, err = resolve_camera(params.get("camera"), scene)
    if err:
        return {"error": err}

    style = (params.get("style") or "shaded").lower().strip()
    wireframe_basis = (params.get("wireframe_basis") or "cage").lower().strip()
    saved_cam = scene.camera
    saved_override = vl.material_override
    saved_simplify = bool(scene.render.use_simplify)
    saved_tex_limit = getattr(scene.cycles, "texture_limit_render", None) if hasattr(scene, "cycles") else None
    saved_subsurf_mods = []
    temp_mats = []
    temp_ngs = []
    temp_mods = []
    try:
        scene.camera = cam
        tex_limit = params.get("texture_limit")
        if tex_limit is not None and hasattr(scene, "cycles") and hasattr(scene.cycles, "texture_limit_render"):
            scene.render.use_simplify = True
            scene.cycles.texture_limit_render = str(tex_limit)
        engine = params.get("engine")
        if engine:
            try:
                scene.render.engine = engine
                if engine == 'CYCLES':
                    _ensure_cycles_gpu_if_available(scene)
            except TypeError:
                return {"error": f"render engine '{engine}' unavailable; available: {_available_engines()}"}

        fmt = (params.get("format") or "PNG").upper()
        if fmt not in _FORMATS:
            return {"error": f"format must be one of {sorted(_FORMATS)}"}
        scene.render.image_settings.file_format = fmt
        if params.get("resolution_x") is not None:
            scene.render.resolution_x = int(params["resolution_x"])
        if params.get("resolution_y") is not None:
            scene.render.resolution_y = int(params["resolution_y"])
        scene.render.resolution_percentage = 100
        if params.get("samples") is not None:
            if scene.render.engine == 'CYCLES':
                scene.cycles.samples = int(params["samples"])
            elif hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
                scene.eevee.taa_render_samples = int(params["samples"])
        if params.get("transparent") is not None:
            scene.render.film_transparent = bool(params["transparent"])

        if style == "clay":
            cm = _make_clay_material("_BB_ClaySingle")
            temp_mats.append(cm)
            vl.material_override = cm
        elif style == "wireframe":
            cm = _make_clay_material("_BB_WireClaySingle", color=(0.76, 0.75, 0.72, 1.0))
            wm = _make_wire_material("_BB_WireLineSingle")
            temp_mats.extend([cm, wm])
            objs = scene_mesh_objects()
            if wireframe_basis == "cage":
                for o in objs:
                    for m in o.modifiers:
                        if m.type in ('SUBSURF', 'MULTIRES') and (m.show_viewport or m.show_render):
                            saved_subsurf_mods.append((m, bool(m.show_viewport), bool(m.show_render)))
                            m.show_viewport = False
                            m.show_render = False
                bpy.context.view_layer.update()
            _, diag, _ = _union_eval_bounds(objs)
            base_r = max(diag * (0.0018 if wireframe_basis == "cage" else 0.0013), 0.00028)
            for o in objs:
                scl = max(0.01, (abs(o.scale.x) + abs(o.scale.y) + abs(o.scale.z)) / 3.0)
                ng = _build_quad_wire_nodegroup(cm, wm, base_r / scl)
                temp_ngs.append(ng)
                mod = o.modifiers.new(name="_BB_QuadWire", type='NODES')
                mod.node_group = ng
                temp_mods.append((o, mod))

        ext = {"PNG": ".png", "JPEG": ".jpg", "OPEN_EXR": ".exr", "TIFF": ".tif", "WEBP": ".webp"}[fmt]
        path = os.path.abspath(os.path.expanduser(filepath))
        if not os.path.splitext(path)[1]:
            path += ext
        os.makedirs(os.path.dirname(path), exist_ok=True)
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        if not os.path.isfile(path):
            return {"error": f"render succeeded but no file at {path}"}
        res_single = {
            "success": True,
            "filepath": path,
            "bytes": os.path.getsize(path),
            "resolution": [scene.render.resolution_x, scene.render.resolution_y],
            "engine": scene.render.engine,
            "style": style,
            "camera": cam.name,
        }
        if style == "wireframe":
            res_single["wireframe_basis"] = wireframe_basis
        return res_single
    finally:
        for o, mod in temp_mods:
            try:
                o.modifiers.remove(mod)
            except Exception:
                pass
        for m, prev_vp, prev_ren in saved_subsurf_mods:
            try:
                m.show_viewport = prev_vp
                m.show_render = prev_ren
            except Exception:
                pass
        vl.material_override = saved_override
        scene.camera = saved_cam
        scene.render.use_simplify = saved_simplify
        if saved_tex_limit is not None and hasattr(scene, "cycles") and hasattr(scene.cycles, "texture_limit_render"):
            scene.cycles.texture_limit_render = saved_tex_limit
        for ng in temp_ngs:
            try:
                bpy.data.node_groups.remove(ng)
            except Exception:
                pass
        for m in temp_mats:
            try:
                bpy.data.materials.remove(m)
            except Exception:
                pass


# ── Accurate Rigging, Render Settings & Viewport Controls ─────────────────────

def rig_around(params):
    """Position+aim a camera or light around subject(s), with exact FOV-based fit=True."""
    name = params.get("name") or params.get("rig") or params.get("camera")
    subject = params.get("subject")
    if not name or not subject:
        return {"error": "rig requires both `rig` (object to move) and `subject` (target name/list/collection)"}
    obj = bpy.data.objects.get(name)
    if obj is None:
        return {"error": f"Object '{name}' not found"}

    subj_objs, err = resolve_targets(subject, include_instances=True)
    if err:
        return {"error": err}
    subj_objs = [o for o in subj_objs if o.type == 'MESH' or is_collection_instance(o)] or subj_objs
    center, diag, corners = _union_eval_bounds(subj_objs)

    az = float(params.get("azimuth", 35.0))
    el = float(params.get("elevation", 24.0))
    fit = bool(params.get("fit", False))
    fill = float(params.get("fill", 0.72))
    scene = bpy.context.scene

    if fit and obj.type == 'CAMERA':
        dist = fit_camera_distance(
            obj.data, corners, center, az, el,
            scene.render.resolution_x, scene.render.resolution_y, fill=fill
        )
    elif fit:
        dist = max(diag * 1.8, 0.5)
    else:
        dist = float(params.get("distance", 2.0))

    dir_from, _, _, _ = _camera_basis_from_angles(az, el)
    pos = center + dir_from * dist
    _aim_object_at(obj, pos, center)
    bpy.context.view_layer.update()

    # Refresh DOF snapshot if this camera tracks a focus target
    focus_note = None
    if obj.type == 'CAMERA' and obj.get(_FOCUS_KEY):
        ft = bpy.data.objects.get(obj.get(_FOCUS_KEY))
        if ft is not None:
            forward = (obj.matrix_world.to_3x3() @ mathutils.Vector((0, 0, -1))).normalized()
            fdist = max(0.01, (mathutils.Vector(eval_world_center(ft)) - obj.matrix_world.translation).dot(forward))
            obj.data.dof.focus_distance = fdist
            focus_note = f"refreshed DOF on {ft.name} ({round(fdist, 3)}m)"

    return {
        "success": True,
        "rigged": obj.name,
        "subject": ", ".join(o.name for o in subj_objs),
        "azimuth": az,
        "elevation": el,
        "distance": round(dist, 4),
        "fit": fit,
        "location": [round(x, 4) for x in obj.location],
        "focus_note": focus_note,
        "status_focus": obj.name,
    }


def render_settings(params=None):
    scene = bpy.context.scene
    r = scene.render
    vs = scene.view_settings
    out = {
        "success": True,
        "engine": r.engine,
        "available_engines": _available_engines(),
        "resolution": [r.resolution_x, r.resolution_y],
        "format": r.image_settings.file_format,
        "film_transparent": r.film_transparent,
        "color": {
            "view_transform": vs.view_transform,
            "look": vs.look,
            "exposure": round(vs.exposure, 4),
            "gamma": round(vs.gamma, 4),
        },
    }
    if r.engine == 'CYCLES' and hasattr(scene, "cycles"):
        pre = _cycles_preflight()
        out["cycles"] = {
            "samples": scene.cycles.samples,
            "device": scene.cycles.device,
            "use_denoising": scene.cycles.use_denoising,
            "denoiser": scene.cycles.denoiser,
            "compute": pre,
        }
    elif hasattr(scene, "eevee"):
        ev = scene.eevee
        out["eevee"] = {
            "samples": getattr(ev, "taa_render_samples", None),
            "raytracing": getattr(ev, "use_raytracing", None),
        }
    return out


def _find_view3d_context():
    for window in bpy.context.window_manager.windows:
        screen = window.screen
        for area in screen.areas:
            if area.type == 'VIEW_3D':
                for region in area.regions:
                    if region.type == 'WINDOW':
                        return window, screen, area, region
    return None, None, None, None


def set_viewport_shading(params):
    mode = (params.get("mode") or "MATERIAL").upper()
    if mode not in _SHADING_TYPES:
        return {"error": f"mode must be one of {sorted(_SHADING_TYPES)}"}
    window, screen, area, region = _find_view3d_context()
    if area is None:
        return {"error": "No 3D viewport found (headless?)"}
    space = next((s for s in area.spaces if s.type == 'VIEW_3D'), None)
    if space is None:
        return {"error": "No VIEW_3D space found"}
    space.shading.type = mode
    return {"success": True, "mode": mode}


def set_viewport_angle(params):
    angle = (params.get("angle") or "FRONT").upper()
    window, screen, area, region = _find_view3d_context()
    if area is None:
        return {"error": "No 3D viewport found (headless?)"}
    with bpy.context.temp_override(window=window, screen=screen, area=area, region=region):
        if angle == "CAMERA":
            bpy.ops.view3d.view_camera()
        else:
            bpy.ops.view3d.view_axis(type=angle)
    return {"success": True, "angle": angle}


def orbit_viewport(params):
    window, screen, area, region = _find_view3d_context()
    if area is None:
        return {"error": "No 3D viewport found (headless?)"}
    r3d = next((s.region_3d for s in area.spaces if s.type == 'VIEW_3D'), None)
    if r3d is None:
        return {"error": "Could not access 3D viewport region"}

    azimuth = float(params.get("azimuth", 45.0))
    elevation = float(params.get("elevation", 25.0))
    distance = float(params.get("distance", 3.0))
    target_name = params.get("target")
    if target_name:
        objs, err = resolve_targets(target_name)
        if err:
            return {"error": err}
        center, diag, _ = _union_eval_bounds(objs)
        tx, ty, tz = center.x, center.y, center.z
        if params.get("auto_frame"):
            distance = max(diag * 1.5, 0.3)
    else:
        tx = float(params.get("target_x", 0.0))
        ty = float(params.get("target_y", 0.0))
        tz = float(params.get("target_z", 0.0))

    with bpy.context.temp_override(window=window, screen=screen, area=area, region=region):
        bpy.ops.view3d.view_axis(type='FRONT')
    r3d.view_perspective = 'PERSP'
    r3d.view_location = mathutils.Vector((tx, ty, tz))
    r3d.view_distance = distance
    q_az = mathutils.Quaternion((0.0, 0.0, 1.0), math.radians(azimuth))
    r3d.view_rotation = q_az @ r3d.view_rotation
    q_el = mathutils.Quaternion((1.0, 0.0, 0.0), math.radians(-elevation))
    r3d.view_rotation = r3d.view_rotation @ q_el
    return {"success": True, "azimuth": azimuth, "elevation": elevation, "distance": round(distance, 3)}


def set_active_camera(params):
    name = params.get("camera") or params.get("name")
    cam, err = resolve_camera(name)
    if err:
        return {"error": err}
    bpy.context.scene.camera = cam
    bpy.context.view_layer.update()
    return {"success": True, "camera": cam.name, "active": True}


def set_camera_lens(params):
    cam, err = resolve_camera(params.get("camera") or params.get("name"))
    if err:
        return {"error": err}
    lens = params.get("lens")
    if lens is None:
        return {"error": "'lens' (mm) is required"}
    cam.data.lens = float(lens)
    return {"success": True, "camera": cam.name, "lens": cam.data.lens}


def set_camera_dof(params):
    cam, err = resolve_camera(params.get("camera"))
    if err:
        return {"error": err}
    dof = cam.data.dof
    dof.use_dof = True
    dof.focus_object = None
    focus_obj_name = params.get("focus_object")
    if focus_obj_name:
        tgt = bpy.data.objects.get(focus_obj_name)
        if tgt is None:
            return {"error": f"focus_object '{focus_obj_name}' not found"}
        forward = (cam.matrix_world.to_3x3() @ mathutils.Vector((0, 0, -1))).normalized()
        dist = (mathutils.Vector(eval_world_center(tgt)) - cam.matrix_world.translation).dot(forward)
        if dist <= 1e-4:
            return {"error": f"'{tgt.name}' is behind camera '{cam.name}'"}
        dof.focus_distance = float(dist)
        cam[_FOCUS_KEY] = tgt.name
    elif params.get("focus_distance") is not None:
        dof.focus_distance = float(params["focus_distance"])
        if _FOCUS_KEY in cam:
            del cam[_FOCUS_KEY]
    if params.get("aperture") is not None:
        dof.aperture_fstop = float(params["aperture"])
    return {
        "success": True,
        "camera": cam.name,
        "focus_distance": round(float(dof.focus_distance), 4),
        "aperture_fstop": round(float(dof.aperture_fstop), 2),
        "focus_object": cam.get(_FOCUS_KEY),
    }


def dof_status(scene):
    cam = scene.camera
    if cam is None or cam.type != 'CAMERA' or not getattr(cam.data, "dof", None):
        return None
    dof = cam.data.dof
    if not dof.use_dof:
        return None
    info = {
        "camera": cam.name,
        "focus_distance": round(float(dof.focus_distance), 4),
        "aperture_fstop": round(float(dof.aperture_fstop), 2),
    }
    name = cam.get(_FOCUS_KEY)
    if name:
        info["focus_target"] = name
        tgt = bpy.data.objects.get(name)
        if tgt is None:
            info["stale"] = True
            info["missing_target"] = True
        else:
            forward = (cam.matrix_world.to_3x3() @ mathutils.Vector((0, 0, -1))).normalized()
            cur = (mathutils.Vector(eval_world_center(tgt)) - cam.matrix_world.translation).dot(forward)
            if cur > 1e-4 and abs(cur - float(dof.focus_distance)) > 0.001:
                info["stale"] = True
                info["current_m"] = round(cur, 4)
    return info


def _make_axis_bar(name, start, end, color, thickness=0.02):
    vec = end - start
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new(name, me)
    obj.location = (start + end) * 0.5
    obj.scale = (max(abs(vec.x), thickness), max(abs(vec.y), thickness), thickness)
    mat = bpy.data.materials.new(name=f"_BB_CalMat_{uuid.uuid4().hex[:5]}")
    if mat.node_tree is None:
        mat.use_nodes = True
    bsdf = next((n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if bsdf is not None:
        bsdf.inputs['Base Color'].default_value = (*color, 1.0)
        bsdf.inputs['Emission Color'].default_value = (*color, 1.0)
        bsdf.inputs['Emission Strength'].default_value = 3.0
    obj.data.materials.append(mat)
    return obj, mat


def calibrate_assets(params=None):
    """Render an orientation & scale contact sheet (+X red, +Y green axis bars) for up to 12
    assets (objects, Collection Instances, or `Proto_*` collections). Each asset is framed
    in isolation with zero occlusion from neighbors."""
    params = params or {}
    targets_param = (params.get("targets") or "").strip()
    entries = []  # (label, obj_or_None, proto_col_or_None)

    if targets_param:
        for nm in split_target_names(targets_param):
            o = bpy.data.objects.get(nm)
            c = bpy.data.collections.get(nm)
            if o is not None and (o.type == 'MESH' or is_collection_instance(o)):
                entries.append((o.name, o, None))
            elif c is not None:
                if c.name == "_BB_Prototypes" or c.name == "_SimReady_Prototypes":
                    for sc in c.children:
                        entries.append((sc.name.replace("Proto_", ""), None, sc))
                elif c.name.startswith("Proto_"):
                    entries.append((c.name.replace("Proto_", ""), None, c))
                else:
                    for member in c.all_objects:
                        if member.type == 'MESH' or is_collection_instance(member):
                            entries.append((member.name, member, None))
            else:
                return {"error": f"Calibration target '{nm}' not found"}
    else:
        for proto_root_name in ("_BB_Prototypes", "_SimReady_Prototypes"):
            pr = bpy.data.collections.get(proto_root_name)
            if pr is not None and pr.children:
                for sc in pr.children:
                    entries.append((sc.name.replace("Proto_", ""), None, sc))
                break
        if not entries:
            for o in scene_renderable_objects():
                entries.append((o.name, o, None))

    if not entries:
        return {"error": "No meshes, instances, or prototype collections found to calibrate"}
    entries = entries[:12]

    tile_size = max(160, min(768, int(params.get("tile_size") or 512)))
    samples = max(1, int(params.get("samples") or 16))
    az = float(params.get("azimuth", 26.0))
    el = float(params.get("elevation", 22.0))
    out_path = params.get("filepath")
    if out_path:
        out_path = os.path.abspath(os.path.expanduser(out_path))
    else:
        base_dir = os.path.expanduser("~/blender-designs/turnarounds")
        os.makedirs(base_dir, exist_ok=True)
        out_path = os.path.join(base_dir, f"calibrate_{uuid.uuid4().hex[:6]}.png")

    scene = bpy.context.scene
    saved = {
        "engine": scene.render.engine,
        "rx": scene.render.resolution_x,
        "ry": scene.render.resolution_y,
        "rp": scene.render.resolution_percentage,
        "fmt": scene.render.image_settings.file_format,
        "filepath": scene.render.filepath,
        "camera": scene.camera,
        "world": scene.world,
        "cycles_samples": scene.cycles.samples if hasattr(scene, "cycles") else None,
        "cycles_denoise": scene.cycles.use_denoising if hasattr(scene, "cycles") else None,
        "simplify": bool(scene.render.use_simplify),
        "tex_limit": getattr(scene.cycles, "texture_limit_render", None) if hasattr(scene, "cycles") else None,
    }
    saved_hide_render = [(o, bool(o.hide_render)) for o in scene.objects]
    temp_objs = []
    temp_mats = []
    temp_worlds = []
    tile_dir = tempfile.mkdtemp(prefix="bb_cal_")
    tile_paths = []
    labels = []
    assets_meta = []

    try:
        try:
            engine = _pick_render_engine(scene, params.get("engine"))
        except TypeError:
            return {"error": f"render engine unavailable; available: {_available_engines()}"}

        scene.render.resolution_x = tile_size
        scene.render.resolution_y = tile_size
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = 'PNG'
        if params.get("texture_limit") is not None and hasattr(scene, "cycles") and hasattr(scene.cycles, "texture_limit_render"):
            scene.render.use_simplify = True
            scene.cycles.texture_limit_render = str(params["texture_limit"])
        if engine == 'CYCLES':
            scene.cycles.samples = samples
            scene.cycles.use_denoising = True

        tw = _make_neutral_world()
        temp_worlds.append(tw)
        scene.world = tw

        cam_data = bpy.data.cameras.new(name="_BB_CalCam")
        cam_data.lens = 38.0
        cam_obj = bpy.data.objects.new(name="_BB_CalCam", object_data=cam_data)
        scene.collection.objects.link(cam_obj)
        temp_objs.append(cam_obj)
        scene.camera = cam_obj

        for idx, (lbl, obj, pcol) in enumerate(entries):
            # Hide every existing scene object during this isolated tile
            for o, _prev in saved_hide_render:
                o.hide_render = True

            spawned = []
            target_obj = obj
            if pcol is not None:
                emp = bpy.data.objects.new(f"_BB_CalInst_{idx}", None)
                emp.instance_type = 'COLLECTION'
                emp.instance_collection = pcol
                scene.collection.objects.link(emp)
                temp_objs.append(emp)
                spawned.append(emp)
                target_obj = emp
            else:
                target_obj.hide_render = False
            for mo, _m in iter_world_meshes(target_obj):
                mo.hide_render = False
            bpy.context.view_layer.update()

            center, diag, corners = _union_eval_bounds([target_obj])
            bb = eval_world_bbox(target_obj)
            dims = [round(bb[i + 3] - bb[i], 4) for i in range(3)]
            axis_len = max(0.25, diag * 0.45)
            thick = max(0.012, diag * 0.015)
            base_pt = mathutils.Vector((center.x, center.y, bb[2] + thick * 0.5))
            ax_x, mx = _make_axis_bar(f"_BB_CalX_{idx}", base_pt, base_pt + mathutils.Vector((axis_len, 0, 0)), (1.0, 0.1, 0.1), thick)
            ax_y, my = _make_axis_bar(f"_BB_CalY_{idx}", base_pt, base_pt + mathutils.Vector((0, axis_len, 0)), (0.1, 1.0, 0.1), thick)
            scene.collection.objects.link(ax_x)
            scene.collection.objects.link(ax_y)
            temp_objs.extend([ax_x, ax_y])
            temp_mats.extend([mx, my])
            spawned.extend([ax_x, ax_y])

            lights = _spawn_studio_rig(scene, center, max(diag, 0.4))
            temp_objs.extend(lights)
            spawned.extend(lights)

            cam_data.clip_start = max(0.001, diag * 0.002)
            cam_data.clip_end = max(100.0, diag * 100.0)
            dist = fit_camera_distance(cam_data, corners, center, az, el, tile_size, tile_size, fill=0.70)
            dir_from, _, _, _ = _camera_basis_from_angles(az, el)
            _aim_object_at(cam_obj, center + dir_from * dist, center)

            tp = os.path.join(tile_dir, f"cal_{idx}.png")
            scene.render.filepath = tp
            bpy.ops.render.render(write_still=True)
            tile_paths.append(tp)
            labels.append(lbl[:24])
            assets_meta.append({
                "name": lbl,
                "dims": dims,
                "type": "PROTO" if pcol is not None else ("INSTANCE" if is_collection_instance(obj) else obj.type),
            })

            # Hide/remove per-tile temporary objects before next tile
            for s in spawned:
                if pcol is not None or s is not target_obj:
                    s.hide_render = True

        n = len(tile_paths)
        cols = 1 if n == 1 else (2 if n <= 4 else (3 if n <= 9 else 4))
        out_w, out_h = _compose_grid_sheet(tile_paths, labels, out_path, cols=cols)
        return {
            "success": True,
            "filepath": out_path,
            "bytes": os.path.getsize(out_path) if os.path.isfile(out_path) else 0,
            "resolution": [out_w, out_h],
            "cols": cols,
            "count": n,
            "assets": assets_meta,
        }
    finally:
        for o, prev in saved_hide_render:
            try:
                o.hide_render = prev
            except Exception:
                pass
        scene.camera = saved["camera"]
        scene.world = saved["world"]
        scene.render.engine = saved["engine"]
        scene.render.resolution_x = saved["rx"]
        scene.render.resolution_y = saved["ry"]
        scene.render.resolution_percentage = saved["rp"]
        scene.render.image_settings.file_format = saved["fmt"]
        scene.render.filepath = saved["filepath"]
        scene.render.use_simplify = saved["simplify"]
        if saved["tex_limit"] is not None and hasattr(scene, "cycles") and hasattr(scene.cycles, "texture_limit_render"):
            scene.cycles.texture_limit_render = saved["tex_limit"]
        if saved["cycles_samples"] is not None:
            scene.cycles.samples = saved["cycles_samples"]
        if saved["cycles_denoise"] is not None:
            scene.cycles.use_denoising = saved["cycles_denoise"]
        for obj in temp_objs:
            data = obj.data
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except Exception:
                pass
            if data is not None:
                try:
                    if isinstance(data, bpy.types.Camera):
                        bpy.data.cameras.remove(data)
                    elif isinstance(data, bpy.types.Light):
                        bpy.data.lights.remove(data)
                    elif isinstance(data, bpy.types.Mesh):
                        bpy.data.meshes.remove(data)
                except Exception:
                    pass
        for mat in temp_mats:
            try:
                bpy.data.materials.remove(mat)
            except Exception:
                pass
        for tw in temp_worlds:
            try:
                bpy.data.worlds.remove(tw)
            except Exception:
                pass
        try:
            for fn in os.listdir(tile_dir):
                os.remove(os.path.join(tile_dir, fn))
            os.rmdir(tile_dir)
        except Exception:
            pass


def _make_oriented_bar(name, start, direction, length, color, thickness=0.004):
    """Spawn a glowing cylinder/box bar along an arbitrary unit direction vector."""
    d = direction.normalized()
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=8,
        radius1=thickness,
        radius2=thickness * 0.85,
        depth=length,
    )
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new(name, me)
    obj.location = start + d * (length * 0.5)
    obj.rotation_euler = d.to_track_quat('Z', 'Y').to_euler()
    mat = bpy.data.materials.new(name=f"_BB_LodAxis_{uuid.uuid4().hex[:5]}")
    if mat.node_tree is None:
        mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    emit = nt.nodes.new('ShaderNodeEmission')
    emit.inputs['Color'].default_value = (*color, 1.0)
    emit.inputs['Strength'].default_value = 3.2
    nt.links.new(emit.outputs['Emission'], out.inputs['Surface'])
    obj.data.materials.append(mat)
    return obj, mat


def _build_overlay_wire_nodegroup(wire_mat, radius):
    """Keep the mesh's own per-face material slots while adding true quad wireframe tubes."""
    ng = bpy.data.node_groups.new(f"_BB_LodWire_{uuid.uuid4().hex[:6]}", 'GeometryNodeTree')
    ng.interface.new_socket('Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')
    ng.interface.new_socket('Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
    ns = ng.nodes
    ls = ng.links
    gin = ns.new('NodeGroupInput')
    gout = ns.new('NodeGroupOutput')
    m2c = ns.new('GeometryNodeMeshToCurve')
    circ = ns.new('GeometryNodeCurvePrimitiveCircle')
    circ.inputs['Resolution'].default_value = 3
    circ.inputs['Radius'].default_value = float(radius)
    c2m = ns.new('GeometryNodeCurveToMesh')
    sm_wire = ns.new('GeometryNodeSetMaterial')
    sm_wire.inputs['Material'].default_value = wire_mat
    join = ns.new('GeometryNodeJoinGeometry')

    ls.new(gin.outputs[0], join.inputs['Geometry'])
    ls.new(gin.outputs[0], m2c.inputs['Mesh'])
    ls.new(m2c.outputs['Curve'], c2m.inputs['Curve'])
    ls.new(circ.outputs['Curve'], c2m.inputs['Profile Curve'])
    ls.new(c2m.outputs['Mesh'], sm_wire.inputs['Geometry'])
    ls.new(sm_wire.outputs['Geometry'], join.inputs['Geometry'])
    ls.new(join.outputs['Geometry'], gout.inputs[0])
    return ng


def _fit_camera_along_dir(cam_data, corners, center, dir_from_subj, up_hint, res_x, res_y, fill=0.72):
    d = dir_from_subj.normalized()
    forward = -d
    up_h = up_hint.normalized()
    if abs(forward.dot(up_h)) > 0.98:
        up_h = mathutils.Vector((0.0, 0.0, 1.0))
        if abs(forward.dot(up_h)) > 0.98:
            up_h = mathutils.Vector((1.0, 0.0, 0.0))
    right = forward.cross(up_h).normalized()
    up = right.cross(forward).normalized()
    tan_h, tan_v = _fov_half_tangents(cam_data, res_x, res_y)
    fill = max(0.2, min(0.92, float(fill)))
    need = 0.03
    for c in corners:
        rel = c - center
        rx = abs(rel.dot(right))
        ry = abs(rel.dot(up))
        rz = rel.dot(forward)
        need = max(need, rx / (fill * tan_h) - rz, ry / (fill * tan_v) - rz)
    return max(need, 0.03), right, up


def _aim_camera_with_up(cam_obj, pos, target, up_hint):
    cam_obj.location = pos
    forward = (target - pos).normalized()
    up_h = up_hint.normalized()
    if abs(forward.dot(up_h)) > 0.98:
        up_h = mathutils.Vector((0.0, 0.0, 1.0))
        if abs(forward.dot(up_h)) > 0.98:
            up_h = mathutils.Vector((1.0, 0.0, 0.0))
    right = forward.cross(up_h).normalized()
    up = right.cross(forward).normalized()
    rot = mathutils.Matrix((
        (right.x, up.x, -forward.x),
        (right.y, up.y, -forward.y),
        (right.z, up.z, -forward.z),
    ))
    cam_obj.rotation_euler = rot.to_euler()


def lod_focus_sheet(params=None):
    """Render a 2x2 visual inspection sheet for the active LOD window.

    Shows the active patch highlighted in coral-amber over neutral clay with true
    quad wireframe and RGB local frame axis bars (+X red, +Y green, +Z blue):
      Tile 1: PATCH +Z (top/normal view)
      Tile 2: PATCH 3/4 (oblique view showing depth + RGB axes)
      Tile 3: PATCH +X (side/profile view)
      Tile 4: CONTEXT (whole object showing patch location & neighbors)
    """
    from . import lod as lod_mod

    params = params or {}
    spec, err = lod_mod.get_window_render_spec(params.get("window_id"))
    if err:
        return {"error": err}

    basis = (params.get("basis") or "window_lod").lower().strip()
    if basis not in ("window_lod", "display"):
        return {"error": "basis must be 'window_lod' or 'display'"}

    tile_size = max(160, min(768, int(params.get("tile_size") or 512)))
    samples = max(1, int(params.get("samples") or 16))
    show_wire = bool(params.get("wireframe", True))
    out_path = params.get("filepath")
    if out_path:
        out_path = os.path.abspath(os.path.expanduser(out_path))
    else:
        base_dir = os.path.expanduser("~/blender-designs/turnarounds")
        os.makedirs(base_dir, exist_ok=True)
        out_path = os.path.join(base_dir, f"lod_{spec['window']['id']}_{uuid.uuid4().hex[:5]}.png")

    obj = spec["object"]
    mw = obj.matrix_world
    rot_m = mw.to_3x3()
    frame = spec["frame"]
    orig_w = mw @ mathutils.Vector([float(c) for c in frame["origin"]])
    fx_w = (rot_m @ mathutils.Vector([float(c) for c in frame["X"]])).normalized()
    fy_w = (rot_m @ mathutils.Vector([float(c) for c in frame["Y"]])).normalized()
    fz_w = (rot_m @ mathutils.Vector([float(c) for c in frame["Z"]])).normalized()

    if basis == "window_lod":
        V_use = spec["V_lvl"]
        faces_use = spec["faces_lvl"]
        hl_set = set(spec["win_faces_lvl"])
    else:
        V_use = spec["V_disp"]
        faces_use = spec["faces_disp"]
        hl_set = set(spec["highlight_disp_faces"])

    # Compute world-space corners of the active patch AND whole object
    patch_vids = sorted({int(vi) for fi in hl_set for vi in faces_use[fi]})
    patch_pts_w = [mw @ mathutils.Vector((float(V_use[vi, 0]), float(V_use[vi, 1]), float(V_use[vi, 2]))) for vi in patch_vids]
    all_pts_w = [mw @ mathutils.Vector((float(p[0]), float(p[1]), float(p[2]))) for p in V_use]

    def _bbox_corners_from_pts(pts):
        xs = [p.x for p in pts]
        ys = [p.y for p in pts]
        zs = [p.z for p in pts]
        lo = mathutils.Vector((min(xs), min(ys), min(zs)))
        hi = mathutils.Vector((max(xs), max(ys), max(zs)))
        ctr = (lo + hi) * 0.5
        diag = max((hi - lo).length, 1e-4)
        corners = [
            mathutils.Vector((x, y, z))
            for x in (lo.x, hi.x)
            for y in (lo.y, hi.y)
            for z in (lo.z, hi.z)
        ]
        return ctr, diag, corners

    patch_ctr, patch_diag, patch_corners = _bbox_corners_from_pts(patch_pts_w)
    whole_ctr, whole_diag, whole_corners = _bbox_corners_from_pts(all_pts_w)

    scene = bpy.context.scene
    saved = {
        "engine": scene.render.engine,
        "rx": scene.render.resolution_x,
        "ry": scene.render.resolution_y,
        "rp": scene.render.resolution_percentage,
        "fmt": scene.render.image_settings.file_format,
        "filepath": scene.render.filepath,
        "camera": scene.camera,
        "world": scene.world,
        "cycles_samples": scene.cycles.samples if hasattr(scene, "cycles") else None,
        "cycles_denoise": scene.cycles.use_denoising if hasattr(scene, "cycles") else None,
    }
    saved_hide_render = [(o, bool(o.hide_render)) for o in scene.objects]
    temp_objs = []
    temp_mats = []
    temp_ngs = []
    temp_worlds = []
    tile_dir = tempfile.mkdtemp(prefix="bb_lod_")

    try:
        try:
            engine = _pick_render_engine(scene, params.get("engine"))
        except TypeError:
            return {"error": f"render engine unavailable; available: {_available_engines()}"}

        show_context = bool(params.get("show_context", False))
        ctx_names_raw = (params.get("context_objects") or "").strip()
        ctx_names = {s.strip() for s in ctx_names_raw.split(",") if s.strip()} if ctx_names_raw else None
        annotate = str(params.get("annotate") or "none").lower().strip()

        for o, _ in saved_hide_render:
            if o == obj:
                o.hide_render = True
            elif ctx_names is not None:
                o.hide_render = (o.name not in ctx_names)
            elif show_context and o.type == 'MESH':
                o.hide_render = False
            else:
                o.hide_render = True

        scene.render.resolution_x = tile_size
        scene.render.resolution_y = tile_size
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = 'PNG'
        if engine == 'CYCLES':
            scene.cycles.samples = samples
            scene.cycles.use_denoising = True

        tw = _make_neutral_world()
        temp_worlds.append(tw)
        scene.world = tw

        # Build temporary dual-material display mesh
        clay_mat = _make_clay_material("_BB_LodClay", color=(0.48, 0.47, 0.45, 1.0), roughness=0.62)
        hl_mat = _make_clay_material("_BB_LodHL", color=(0.94, 0.44, 0.16, 1.0), roughness=0.45)
        wire_mat = _make_wire_material("_BB_LodWireMat", color=(0.05, 0.06, 0.09, 1.0))
        temp_mats.extend([clay_mat, hl_mat, wire_mat])

        bm = bmesh.new()
        bverts = [bm.verts.new((float(p[0]), float(p[1]), float(p[2]))) for p in V_use]
        for fi, f in enumerate(faces_use):
            try:
                bf = bm.faces.new([bverts[i] for i in f])
                bf.material_index = 1 if fi in hl_set else 0
            except ValueError:
                pass
        bm.normal_update()
        tmp_me = bpy.data.meshes.new(f"_BB_LodProxy_{uuid.uuid4().hex[:5]}")
        bm.to_mesh(tmp_me)
        bm.free()
        for p in tmp_me.polygons:
            p.use_smooth = (basis == "display")
        tmp_me.materials.append(clay_mat)
        tmp_me.materials.append(hl_mat)

        proxy_obj = bpy.data.objects.new(f"_BB_LodProxy_{uuid.uuid4().hex[:5]}", tmp_me)
        proxy_obj.matrix_world = mw.copy()
        scene.collection.objects.link(proxy_obj)
        temp_objs.append(proxy_obj)

        if show_wire:
            w_rad = max(min(patch_diag * 0.0042, whole_diag * 0.0014), 0.00018)
            ng = _build_overlay_wire_nodegroup(wire_mat, w_rad)
            temp_ngs.append(ng)
            mod = proxy_obj.modifiers.new("_BB_LodWire", 'NODES')
            mod.node_group = ng

        # Spawn local RGB axis bars at window local origin (+X red, +Y green, +Z blue)
        # Scale strictly to patch_diag so zooming into an eyelid on a 1.6m character frames tightly!
        axis_len = max(patch_diag * 0.42, 0.008)
        axis_thick = max(patch_diag * 0.015, 0.00045)
        gizmo_orig_w = orig_w.copy()
        if frame.get("kind") == "auto-patch" and patch_pts_w:
            near_projs = [
                (p - orig_w).dot(fz_w)
                for p in patch_pts_w
                if ((p - orig_w) - fz_w * (p - orig_w).dot(fz_w)).length <= patch_diag * 0.35
            ]
            if near_projs:
                surf_z = max(near_projs)
                if surf_z > 0.0:
                    gizmo_orig_w = orig_w + fz_w * (surf_z + axis_thick * 0.8)
        ax_x, mx = _make_oriented_bar("_BB_LodAxX", gizmo_orig_w, fx_w, axis_len, (1.0, 0.10, 0.10), axis_thick)
        ax_y, my = _make_oriented_bar("_BB_LodAxY", gizmo_orig_w, fy_w, axis_len, (0.10, 0.95, 0.18), axis_thick)
        ax_z, mz = _make_oriented_bar("_BB_LodAxZ", gizmo_orig_w, fz_w, axis_len, (0.16, 0.42, 1.0), axis_thick)
        for ao in (ax_x, ax_y, ax_z):
            scene.collection.objects.link(ao)
            temp_objs.append(ao)
        temp_mats.extend([mx, my, mz])

        # Include axis endpoints in patch framing corners so axes never clip
        axis_pts = [gizmo_orig_w, gizmo_orig_w + fx_w * axis_len, gizmo_orig_w + fy_w * axis_len, gizmo_orig_w + fz_w * axis_len]
        frame_corners = patch_corners + axis_pts

        lights = _spawn_studio_rig(scene, whole_ctr, max(whole_diag, 0.25))
        temp_objs.extend(lights)

        cam_data = bpy.data.cameras.new(name="_BB_LodCam")
        cam_data.lens = 55.0
        cam_data.clip_start = max(0.0005, whole_diag * 0.001)
        cam_data.clip_end = max(50.0, whole_diag * 100.0)
        cam_obj = bpy.data.objects.new(name="_BB_LodCam", object_data=cam_data)
        scene.collection.objects.link(cam_obj)
        temp_objs.append(cam_obj)
        scene.camera = cam_obj

        bpy.context.view_layer.update()

        views = [
            ("PATCH +Z", fz_w, fy_w, patch_ctr, frame_corners, 0.68),
            ("PATCH 3/4", (fx_w * 0.55 - fy_w * 0.60 + fz_w * 0.65).normalized(), fz_w, patch_ctr, frame_corners, 0.68),
            ("PATCH +X", fx_w, fz_w, patch_ctr, frame_corners, 0.68),
            ("CONTEXT", mathutils.Vector((0.50, -0.65, 0.58)).normalized(), mathutils.Vector((0.0, 0.0, 1.0)), whole_ctr, whole_corners + axis_pts, 0.72),
        ]

        from bpy_extras.object_utils import world_to_camera_view
        from mathutils.bvhtree import BVHTree

        # Build BVH on proxy_obj for exact visibility/occlusion culling of projected ID annotations
        bvh_proxy = None
        if annotate != "none":
            bm_bvh = bmesh.new()
            bm_bvh.from_mesh(tmp_me)
            bm_bvh.transform(mw)
            bvh_proxy = BVHTree.FromBMesh(bm_bvh)
            bm_bvh.free()

        def _build_tile_annotations(cam_pos_w, is_context_tile):
            if annotate == "none" or is_context_tile:
                return None
            cands = []  # (priority, world_pt, label, color, r)
            show_pins = ("pin" in annotate)
            show_verts = ("vert" in annotate)
            show_faces = ("face" in annotate)

            if show_pins:
                for pname, pmm in (spec.get("pins_mm") or {}).items():
                    pw = mw @ mathutils.Vector((pmm[0] / 1000.0, pmm[1] / 1000.0, pmm[2] / 1000.0))
                    cands.append((0, pw, f"*{pname[:10]}", (0.15, 0.98, 0.92), 3))

            if show_verts:
                V_lvl = spec["V_lvl"]
                bset = set(spec["window"].get("border_verts") or [])
                for vi in spec["win_verts_lvl"]:
                    pw = mw @ mathutils.Vector((float(V_lvl[vi, 0]), float(V_lvl[vi, 1]), float(V_lvl[vi, 2])))
                    prio = 2 if vi in bset else 1
                    col = (1.0, 0.95, 0.25) if vi not in bset else (0.75, 0.85, 1.0)
                    cands.append((prio, pw, f"v{vi}", col, 2))

            if show_faces:
                V_lvl = spec["V_lvl"]
                faces_lvl = spec["faces_lvl"]
                for fi in spec["win_faces_lvl"]:
                    pts_f = V_lvl[list(faces_lvl[fi])]
                    c_obj = pts_f.mean(axis=0)
                    pw = mw @ mathutils.Vector((float(c_obj[0]), float(c_obj[1]), float(c_obj[2])))
                    cands.append((1, pw, f"f{fi}", (0.35, 1.0, 0.45), 2))

            cands.sort(key=lambda x: x[0])
            placed_boxes = []
            pts_out = []
            for _prio, pw, lbl, col, rad in cands:
                ndc = world_to_camera_view(scene, cam_obj, pw)
                if ndc.z <= 0.0:
                    continue
                px = float(ndc.x) * tile_size
                py = (1.0 - float(ndc.y)) * tile_size
                box_w = len(lbl) * 6 + 8
                box_h = 13
                if px < 10 or px + box_w > tile_size - 6 or py < 24 or py > tile_size - 10:
                    continue
                # Occlusion check against proxy mesh
                if bvh_proxy is not None:
                    ray_v = pw - cam_pos_w
                    ray_d = ray_v.length
                    if ray_d > 1e-5:
                        hit_loc, _hn, _hi, hit_d = bvh_proxy.ray_cast(cam_pos_w, ray_v / ray_d, ray_d)
                        if hit_loc is not None and hit_d < ray_d - max(patch_diag * 0.025, 0.0015):
                            continue
                bx0, by0, bx1, by1 = px - 2, py - 7, px + rad + box_w, py + box_h - 4
                if any(not (bx1 < ox0 or bx0 > ox1 or by1 < oy0 or by0 > oy1) for ox0, oy0, ox1, oy1 in placed_boxes):
                    continue
                placed_boxes.append((bx0, by0, bx1, by1))
                pts_out.append({"x": px, "y": py, "r": rad, "color": col, "label": lbl})
                if len(pts_out) >= 48:
                    break
            return {"points": pts_out} if pts_out else None

        tile_paths = []
        labels = []
        tile_overlays = []
        for idx, (lbl, d_from, up_h, ctr, crn, fl) in enumerate(views):
            dist, _, _ = _fit_camera_along_dir(cam_data, crn, ctr, d_from, up_h, tile_size, tile_size, fill=fl)
            cam_pos = ctr + d_from * dist
            _aim_camera_with_up(cam_obj, cam_pos, ctr, up_h)
            bpy.context.view_layer.update()
            tp = os.path.join(tile_dir, f"lod_{idx}.png")
            scene.render.filepath = tp
            bpy.ops.render.render(write_still=True)
            tile_paths.append(tp)
            labels.append(lbl)
            tile_overlays.append(_build_tile_annotations(cam_pos, is_context_tile=(lbl == "CONTEXT")))

        out_w, out_h = _compose_contact_sheet(tile_paths, labels, out_path, overlays=tile_overlays)
        return {
            "success": True,
            "window_id": spec["window"]["id"],
            "object": obj.name,
            "level": spec["level"],
            "basis": basis,
            "filepath": out_path,
            "bytes": os.path.getsize(out_path) if os.path.isfile(out_path) else 0,
            "resolution": [out_w, out_h],
            "engine": engine,
            "samples": samples,
        }
    finally:
        for o, prev in saved_hide_render:
            try:
                o.hide_render = prev
            except Exception:
                pass
        scene.camera = saved["camera"]
        scene.world = saved["world"]
        scene.render.engine = saved["engine"]
        scene.render.resolution_x = saved["rx"]
        scene.render.resolution_y = saved["ry"]
        scene.render.resolution_percentage = saved["rp"]
        scene.render.image_settings.file_format = saved["fmt"]
        scene.render.filepath = saved["filepath"]
        if saved["cycles_samples"] is not None:
            scene.cycles.samples = saved["cycles_samples"]
        if saved["cycles_denoise"] is not None:
            scene.cycles.use_denoising = saved["cycles_denoise"]
        for obj_t in temp_objs:
            data_t = obj_t.data
            try:
                bpy.data.objects.remove(obj_t, do_unlink=True)
            except Exception:
                pass
            if data_t is not None:
                try:
                    if isinstance(data_t, bpy.types.Camera):
                        bpy.data.cameras.remove(data_t)
                    elif isinstance(data_t, bpy.types.Light):
                        bpy.data.lights.remove(data_t)
                    elif isinstance(data_t, bpy.types.Mesh):
                        bpy.data.meshes.remove(data_t)
                except Exception:
                    pass
        for ng in temp_ngs:
            try:
                bpy.data.node_groups.remove(ng)
            except Exception:
                pass
        for mat in temp_mats:
            try:
                bpy.data.materials.remove(mat)
            except Exception:
                pass
        for tw in temp_worlds:
            try:
                bpy.data.worlds.remove(tw)
            except Exception:
                pass
        try:
            for fn in os.listdir(tile_dir):
                os.remove(os.path.join(tile_dir, fn))
            os.rmdir(tile_dir)
        except Exception:
            pass


TOOLS = {
    "turnaround_sheet": turnaround_sheet,
    "calibrate_assets": calibrate_assets,
    "lod_focus_sheet": lod_focus_sheet,
    "render_to_file": render_to_file,
    "rig_around": rig_around,
    "render_settings": render_settings,
    "set_viewport_shading": set_viewport_shading,
    "set_viewport_angle": set_viewport_angle,
    "orbit_viewport": orbit_viewport,
    "set_active_camera": set_active_camera,
    "set_camera_lens": set_camera_lens,
    "set_camera_dof": set_camera_dof,
}
